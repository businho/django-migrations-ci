"""Read all that a test run can see of a database, to compare two of them.

A snapshot has, for every table and view, what Django's introspection says of
it and its rows. It also has the schema as the database's own tools show it,
and the ids the next rows get, which is where the sequences are.
"""

import datetime as dt
import re
import uuid

from django.apps import apps
from django.db import IntegrityError
from django.db.migrations.recorder import MigrationRecorder

from django_migrations_ci import django, shell

PG_RESTRICT = ("\\restrict ", "\\unrestrict ")

# Where MySQL lists the code of a database, and the column with its name.
MYSQL_CODE = {
    "TRIGGERS": "TRIGGER_SCHEMA",
    "ROUTINES": "ROUTINE_SCHEMA",
    "PARAMETERS": "SPECIFIC_SCHEMA",
    "EVENTS": "EVENT_SCHEMA",
}
# The columns of those lists that say when, not what.
MYSQL_CODE_TIMES = {"CREATED", "LAST_ALTERED", "LAST_EXECUTED"}

# The names Oracle gives to what was created without one: identity sequences,
# constraints, hidden columns of indexes and LOB segments. Each has a number
# that changes from a database to the next.
ORACLE_SYSTEM_NAME = re.compile(
    r"(ISEQ\$\$_|SYS_C|SYS_NC|SYS_IL|SYS_LOB)\d+(C\d+)?",
    re.IGNORECASE,
)


def snapshot(connection, *, suffix="", ignore=()):
    """Read the test database of a connection.

    `suffix` reads one of its clones. `ignore` has the (table, column) pairs
    whose values aren't read. Reading the next ids writes rows, so a database
    can only be read once.
    """
    with django.test_db(connection, suffix=suffix):
        return read(connection, ignore=ignore)


def read(connection, *, ignore=(), next_ids=None):
    """Read the database a connection is in.

    `next_ids` inserts rows and returns their ids. The default knows the tables
    of tests/richapp.
    """
    return {
        "tables": _tables(connection, ignore),
        "native schema": _native_schema(connection),
        "next ids": (next_ids or _next_ids)(connection),
    }


def _tables(connection, ignore):
    introspection = connection.introspection
    tables = {}
    with connection.cursor() as cursor:
        for table in sorted(introspection.get_table_list(cursor)):
            name = table.name
            is_table = table.type == "t"
            description = introspection.get_table_description(cursor, name)
            constraints = (
                introspection.get_constraints(cursor, name) if is_table else {}
            )
            sequences = introspection.get_sequences(cursor, name) if is_table else []
            schema = {
                "info": tuple(table),
                "columns": [tuple(column) for column in description],
                # A list, because two constraints can have the same name once
                # their numbers are gone.
                "constraints": sorted(constraints.items(), key=repr),
                "sequences": sequences,
            }
            if connection.vendor == "oracle":
                schema = _without_oracle_numbers(schema)
                schema["constraints"].sort(key=repr)
            tables[name] = {
                **schema,
                "rows": _rows(connection, cursor, name, ignore),
            }
    return tables


def _without_oracle_numbers(value):
    """Remove the number of Oracle's system names from every name in a schema."""
    if isinstance(value, str):
        return ORACLE_SYSTEM_NAME.sub(r"\1", value)
    if isinstance(value, dict):
        return {
            _without_oracle_numbers(key): _without_oracle_numbers(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(_without_oracle_numbers(item) for item in value)
    return value


def _rows(connection, cursor, table_name, ignore):
    # The table name comes from the database's own list of tables.
    cursor.execute(f"SELECT * FROM {connection.ops.quote_name(table_name)}")  # noqa: S608
    columns = [column[0].lower() for column in cursor.description]
    ignored = {
        index
        for index, column in enumerate(columns)
        if (table_name.lower(), column) in ignore
    }
    rows = [
        tuple(
            None if index in ignored else _value(value)
            for index, value in enumerate(row)
        )
        for row in cursor.fetchall()
    ]
    # The order rows come in can change, their values can't.
    return columns, sorted(rows, key=repr)


def _value(value):
    if hasattr(value, "read"):
        # An Oracle LOB.
        return value.read()
    if isinstance(value, memoryview):
        return bytes(value)
    return value


def _native_schema(connection):
    """Return the schema as the database's own tools show it."""
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "ORDER BY type, name",
            )
            schema = cursor.fetchall()
            cursor.execute("SELECT name, seq FROM sqlite_sequence ORDER BY name")
            return schema, cursor.fetchall()

    if connection.vendor == "mysql":
        with connection.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            names = sorted(name for (name,) in cursor.fetchall())
            schema = []
            for name in names:
                cursor.execute(f"SHOW CREATE TABLE {connection.ops.quote_name(name)}")
                schema.append(cursor.fetchone())
            return schema, _mysql_code(cursor)

    if connection.vendor == "postgresql":
        dump = shell.exec_client(
            connection,
            "pg_dump",
            options=["--schema-only", "--no-owner"],
        )
        return [
            line
            for line in dump.decode().splitlines()
            # pg_dump 17.6+ writes these lines with a random key.
            if not line.startswith(PG_RESTRICT)
        ]

    # Oracle has no tool to show a schema as text.
    return None


def _mysql_code(cursor):
    """Return the triggers, routines and events of the database of a cursor."""
    code = {}
    for table, schema_column in MYSQL_CODE.items():
        cursor.execute(
            f"SELECT * FROM information_schema.{table} "  # noqa: S608
            f"WHERE {schema_column} = DATABASE()",
        )
        columns = [column[0].upper() for column in cursor.description]
        kept = [
            index
            for index, column in enumerate(columns)
            # A clone has another name.
            if not column.endswith("_SCHEMA") and column not in MYSQL_CODE_TIMES
        ]
        rows = [tuple(row[index] for index in kept) for row in cursor.fetchall()]
        code[table] = [columns[index] for index in kept], sorted(rows, key=repr)
    return code


def _next_ids(connection):
    """Insert a row in every table with a sequence and return the ids they get."""
    db = connection.alias
    Depot = apps.get_model("richapp", "Depot")
    Vehicle = apps.get_model("richapp", "Vehicle")
    Route = apps.get_model("richapp", "Route")
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    migrations = MigrationRecorder(connection).migration_qs.using(db)

    ids = {}

    def insert(name, create):
        try:
            ids[name] = create().pk
        except IntegrityError as e:
            # A sequence behind its table gives an id that is already there.
            ids[name] = f"IntegrityError: {e}"

    insert(
        "depot",
        lambda: Depot.objects.using(db).create(
            name="next id",
            slug="next-id",
            opened_on=dt.date(2000, 1, 1),
        ),
    )
    depot = Depot.objects.using(db).order_by("id").first()
    insert(
        "vehicle",
        lambda: Vehicle.objects.using(db).create(
            depot=depot,
            uid=uuid.UUID(int=2**64),
            plate="NEXT ID",
            seats=1,
            price=0,
            odometer=0,
            consumption=0,
            remarks="next id",
            specs={},
            bought_at=dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc),
        ),
    )
    vehicle = Vehicle.objects.using(db).order_by("id").first()
    route = Route.objects.using(db).create(code="next id")
    insert(
        "route_vehicles",
        lambda: Route.vehicles.through.objects.using(db).create(
            route=route,
            vehicle=vehicle,
        ),
    )
    insert(
        "content type",
        lambda: ContentType.objects.using(db).create(
            app_label="next_id",
            model="next_id",
        ),
    )
    content_type = ContentType.objects.using(db).order_by("id").first()
    insert(
        "permission",
        lambda: Permission.objects.using(db).create(
            content_type=content_type,
            codename="next_id",
            name="next id",
        ),
    )
    insert(
        "migration",
        lambda: migrations.create(app="next_id", name="next_id"),
    )
    return ids
