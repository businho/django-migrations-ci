"""Any value a model can store must be the same after a dump and a load.

The equivalence tests compare databases whose rows were written by hand, see
tests/richapp. Here Hypothesis writes the rows. It looks for the values that
break a dump, and reduces the ones it finds to the smallest row that fails.
"""

import datetime as dt
import decimal
import logging
import sys

import django as djangoframework
from django.core.files.storage import FileSystemStorage
from django.db import IntegrityError, connections, models
from django.test.utils import isolate_apps
from hypothesis import example, given
from hypothesis import strategies as st

from django_migrations_ci import django
from tests import snapshot
from tests.test_equivalence import assert_same_database

DUMP = "round-trip-dump"

# The largest value of DecimalField(max_digits=20, decimal_places=6).
MAX_DECIMAL = decimal.Decimal("99999999999999.999999")

# Databases that store a duration as a 64 bit number of microseconds can't
# store a longer one.
MAX_DURATION = dt.timedelta(days=10**8)

# Ids of rows inserted with an id, far ahead of the ids the database gives.
IDS_AHEAD = st.integers(1000, 1010)


def sample_model():
    """Return a model with a column of each kind, in no app registry."""
    with isolate_apps("tests.testapp"):

        class Sample(models.Model):
            text = models.TextField(null=True)
            short_text = models.CharField(max_length=50, null=True)
            integer = models.BigIntegerField(null=True)
            decimal = models.DecimalField(max_digits=20, decimal_places=6, null=True)
            real = models.FloatField(null=True)
            flag = models.BooleanField(null=True)
            data = models.JSONField(null=True)
            binary = models.BinaryField(null=True)
            day = models.DateField(null=True)
            moment = models.DateTimeField(null=True)
            hour = models.TimeField(null=True)
            span = models.DurationField(null=True)
            uid = models.UUIDField(null=True)

            class Meta:
                app_label = "testapp"

    return Sample


def texts(vendor, **kwargs):
    # Surrogates aren't characters: no database stores them.
    excluded = {"exclude_categories": ["Cs"]}
    if vendor == "postgresql":
        # PostgreSQL has no NUL character in its texts.
        excluded["exclude_characters"] = "\x00"
    return st.text(st.characters(**excluded), **kwargs)


# The smallest and the largest float, zero apart, that a database stores and
# that is the same after a dump and a load. The default is any float that isn't
# subnormal.
ANY_FLOAT = (sys.float_info.min, sys.float_info.max)
FLOAT_LIMITS = {
    # Oracle stores a float as a decimal number, with a smaller range.
    "oracle": (1e-125, 1e125),
}
JSON_FLOAT_LIMITS = {
    **FLOAT_LIMITS,
    # See json_numbers.
    "mysql": (1e-6, 1e30),
}


def floats(limits):
    smallest, largest = limits
    return (
        st.just(0.0)
        | st.floats(min_value=smallest, max_value=largest)
        | st.floats(min_value=-largest, max_value=-smallest)
    )


def json_numbers(vendor):
    numbers = floats(JSON_FLOAT_LIMITS.get(vendor, ANY_FLOAT))
    if vendor != "mysql":
        return st.integers() | numbers
    # MySQL stores a JSON number that has a fraction, or that doesn't fit in 64
    # bits, as a float. mysqldump writes it as the text MySQL makes of it, and
    # when MySQL reads that text it can get another float, one digit away.
    # Numbers with 15 digits, not too small or large, are read exactly.
    return st.integers(-(2**63), 2**63 - 1) | numbers.map(
        lambda number: float(f"{number:.15g}")
    )


def json_values(vendor):
    text = texts(vendor, max_size=20)
    scalars = st.none() | st.booleans() | json_numbers(vendor) | text
    return st.recursive(
        scalars,
        lambda values: (
            st.lists(values, max_size=4) | st.dictionaries(text, values, max_size=4)
        ),
        max_leaves=10,
    )


def rows(vendor):
    """Make rows of the sample model, with any value in any column."""
    values = {
        "text": texts(vendor),
        # Oracle counts the 50 in UTF-16 code units, and a character can be two.
        "short_text": texts(vendor, max_size=25),
        "integer": st.integers(-(2**63), 2**63 - 1),
        "decimal": st.decimals(
            min_value=-MAX_DECIMAL,
            max_value=MAX_DECIMAL,
            places=6,
            allow_nan=False,
            allow_infinity=False,
        ),
        "real": floats(FLOAT_LIMITS.get(vendor, ANY_FLOAT)),
        "flag": st.booleans(),
        "data": json_values(vendor),
        "binary": st.binary(),
        "day": st.dates(),
        "moment": st.datetimes(timezones=st.just(dt.timezone.utc)),
        "hour": st.times(),
        "span": st.timedeltas(min_value=-MAX_DURATION, max_value=MAX_DURATION),
        "uid": st.uuids(),
    }
    # None first: a failing row is reduced to the columns that make it fail.
    return st.fixed_dictionaries(
        {name: st.none() | value for name, value in values.items()}
    )


def known_case(vendor, blank):
    """Return an example with the rows that failed before, for every run."""
    rows = [
        # In a dump as SQL, SQLite wrote this float with a digit less.
        {**blank, "real": 1.154080667357334e-125},
    ]
    if vendor != "postgresql":
        # In a dump as SQL, SQLite cut these texts at the NUL character.
        rows.append({**blank, "text": "a\x00b", "short_text": "\x00"})
    if vendor != "mysql":
        # MySQL changes these numbers when it reads its own dump, see
        # json_numbers.
        numbers = [-5.960464477539063e-08, 9_200_279_170_617_439_744_000]
        rows.append({**blank, "data": numbers})
    return {
        # The next ids: after the id of a deleted row, the last one here, and
        # not after an id that a row was inserted with.
        "ahead": [1005],
        "rows": [*((row, False) for row in rows), (blank, True)],
    }


def test_generated_rows_are_the_same_after_dump_and_load(caplog, tmp_path):
    # Not a line for each command of each example.
    caplog.set_level(logging.WARNING, logger="django_migrations_ci")
    djangoframework.setup()
    connection = connections["default"]
    storage = FileSystemStorage(location=tmp_path)
    Sample = sample_model()  # noqa: N806
    samples = Sample.objects.using(connection.alias)

    def next_ids(connection):
        try:
            return samples.create().pk
        except IntegrityError as e:
            return f"IntegrityError: {e}"

    def drop_table():
        if Sample._meta.db_table in connection.introspection.table_names():
            with connection.schema_editor() as editor:
                editor.delete_model(Sample)
        if connection.vendor == "oracle":
            # Dropped tables go to the recycle bin, one for each example.
            with connection.cursor() as cursor:
                cursor.execute("PURGE RECYCLEBIN")

    def check(ahead, rows):
        # Not after the example: a failed one stops anywhere.
        drop_table()
        with connection.schema_editor() as editor:
            editor.create_model(Sample)
        for pk in ahead:
            samples.create(pk=pk)
        created = [samples.create(**row) for row, _ in rows]
        for sample, (_, deleted) in zip(created, rows, strict=True):
            if deleted:
                sample.delete()

        django.dump(connection, DUMP, storage, verbosity=0)
        dumped = snapshot.read(connection, next_ids=next_ids)

        drop_table()
        django.load(connection, DUMP, storage, verbosity=0)
        loaded = snapshot.read(connection, next_ids=next_ids)

        assert_same_database(loaded, dumped)

    vendor = connection.vendor
    check = given(
        ahead=st.lists(IDS_AHEAD, unique=True, max_size=2),
        # A row and whether it is deleted after all are inserted.
        rows=st.lists(st.tuples(rows(vendor), st.booleans()), max_size=10),
    )(check)
    blank = dict.fromkeys(
        field.name for field in Sample._meta.fields if not field.primary_key
    )
    check = example(**known_case(vendor, blank))(check)

    django.create_test_db(connection, verbosity=0)
    with django.test_db(connection):
        check()
