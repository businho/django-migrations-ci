"""Rows with the values a dump is most likely to get wrong.

Every value is fixed: two runs of this migration write the same rows.
"""

import datetime as dt
import uuid
from decimal import Decimal

from django.db import migrations

UTC = dt.timezone.utc

VEHICLES = 1500
DELETED_VEHICLES = 10

TEXTS = [
    "plain",
    "",
    "It's a \"quoted\" 'bus'",
    "line one\nline two\r\nline three\ttabbed",
    "a backslash \\ and a \\n that is not a newline",
    "after a newline\n\\restrict abc123\n\\.\n\\N\n\\unrestrict abc123",
    "100% of %s and %(name)s",
    "a semicolon; -- a comment /* a block */ $$ dollars $tag$",
    "INSERT INTO richapp_vehicle VALUES (1, 'x');\nCOMMIT;",
    "Ônibus elétrico, São Paulo: ç ã é",
    "バス 公共汽车 автобус 🚌",
    "  spaces around  ",
    "NULL",
    "x" * 20_000,
]

SPECS = [
    {},
    [],
    {"wifi": True, "doors": 3, "tags": ["a", "b"], "none": None},
    {"name": 'Zé "o" motorista 🚌', "nested": {"pi": 3.14159, "list": [1, [2]]}},
    "a string",
    0,
]

PHOTOS = [
    None,
    b"",
    bytes(range(256)),
    b"\x00\x01\xff'\"\\\n\r\x1a%s",
]

PRICES = [
    Decimal("0.00"),
    Decimal("-1234567890.12"),
    Decimal("9999999999.99"),
    Decimal("0.01"),
]

ODOMETERS = [0, -(2**63), 2**63 - 1, 1]

CONSUMPTIONS = [0.0, 0.1, 1 / 3, 1e-7, 123456789.123456789, -2.5e100]

BOUGHT_AT = [
    dt.datetime(2024, 2, 29, 23, 59, 59, 999999, tzinfo=UTC),
    dt.datetime(1970, 1, 1, tzinfo=UTC),
    dt.datetime(2099, 12, 31, 12, 0, tzinfo=UTC),
]

FIRST_DEPARTURES = [None, dt.time(0, 0), dt.time(23, 59, 59, 999999)]

WARRANTIES = [
    None,
    dt.timedelta(0),
    dt.timedelta(days=365, seconds=1, microseconds=1),
    -dt.timedelta(hours=1),
]


def _pick(values, index):
    return values[index % len(values)]


def load_data(apps, schema_editor):
    Depot = apps.get_model("richapp", "Depot")
    Vehicle = apps.get_model("richapp", "Vehicle")
    Route = apps.get_model("richapp", "Route")
    db = schema_editor.connection.alias

    depots = [
        # No capacity: the database default fills it.
        Depot.objects.using(db).create(
            name="Central",
            slug="central",
            opened_on=dt.date(2000, 2, 29),
        ),
        Depot.objects.using(db).create(
            name='São João\'s "north" depot',
            slug="sao-joao",
            opened_on=dt.date(1999, 12, 31),
            capacity=250,
        ),
        Depot.objects.using(db).create(
            name="車庫 🚌",
            slug="garage",
            opened_on=dt.date(2038, 1, 19),
            capacity=1,
        ),
    ]

    Vehicle.objects.using(db).bulk_create(
        [
            Vehicle(
                depot=_pick(depots, index),
                uid=uuid.UUID(int=index),
                plate=f"BUS{index:04d}",
                seats=1 + index % 80,
                price=_pick(PRICES, index),
                odometer=_pick(ODOMETERS, index),
                consumption=_pick(CONSUMPTIONS, index),
                is_active=index % 3 != 0,
                notes=_pick(TEXTS, index),
                specs=_pick(SPECS, index),
                photo=_pick(PHOTOS, index),
                bought_at=_pick(BOUGHT_AT, index),
                first_departure=_pick(FIRST_DEPARTURES, index),
                warranty=_pick(WARRANTIES, index),
            )
            for index in range(VEHICLES)
        ],
        batch_size=100,
    )
    ids = list(
        Vehicle.objects.using(db).order_by("id").values_list("id", flat=True),
    )

    # Rows that reference a row inserted after them, and themselves.
    Vehicle.objects.using(db).filter(id=ids[0]).update(replaces_id=ids[5])
    Vehicle.objects.using(db).filter(id=ids[1]).update(replaces_id=ids[1])
    Vehicle.objects.using(db).filter(id=ids[7]).update(replaces_id=ids[2])

    # The last ids are free again, but the sequence must not give them back.
    last_ids = ids[-DELETED_VEHICLES:]
    Vehicle.objects.using(db).filter(id__in=last_ids).delete()

    for number, code in enumerate(["N1", "42", "São/João", "x' OR 1=1"]):
        route = Route.objects.using(db).create(code=code)
        route.vehicles.add(*ids[number : number * 10 + 3])


class Migration(migrations.Migration):
    dependencies = [
        ("richapp", "0001_initial"),
    ]

    operations = [migrations.RunPython(load_data, migrations.RunPython.noop)]
