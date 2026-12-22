import textwrap

from django.db import migrations

# Code that runs inside the database, for each one: (create, drop). A dump has
# its own way to write it. The one of MySQL puts commands of the mysql client
# around each of these, and only writes routines and events when asked to.
# Oracle isn't here: tests/test_oracle.py has its triggers and functions.
CODE = {
    "mysql": [
        (
            """
            CREATE TRIGGER richapp_route_code BEFORE INSERT ON richapp_route
            FOR EACH ROW
            BEGIN
                IF NEW.code = '' THEN
                    SET NEW.code = 'none';
                END IF;
            END
            """,
            "DROP TRIGGER richapp_route_code",
        ),
        (
            """
            CREATE PROCEDURE richapp_count_routes(OUT total INT)
            BEGIN
                SELECT COUNT(*) INTO total FROM richapp_route;
            END
            """,
            "DROP PROCEDURE richapp_count_routes",
        ),
        (
            """
            CREATE FUNCTION richapp_double(n INT) RETURNS INT DETERMINISTIC
            RETURN n * 2
            """,
            "DROP FUNCTION richapp_double",
        ),
        (
            # It starts far ahead: it never runs in a test.
            """
            CREATE EVENT richapp_cleanup
            ON SCHEDULE EVERY 1 YEAR STARTS '2100-01-01 00:00:00'
            DO DELETE FROM richapp_route WHERE code = 'never'
            """,
            "DROP EVENT richapp_cleanup",
        ),
    ],
    "postgresql": [
        (
            """
            CREATE FUNCTION richapp_route_code() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.code = '' THEN
                    NEW.code := 'none';
                END IF;
                RETURN NEW;
            END
            $$
            """,
            "DROP FUNCTION richapp_route_code()",
        ),
        (
            """
            CREATE TRIGGER richapp_route_code BEFORE INSERT ON richapp_route
            FOR EACH ROW EXECUTE FUNCTION richapp_route_code()
            """,
            "DROP TRIGGER richapp_route_code ON richapp_route",
        ),
    ],
    "sqlite": [
        (
            """
            CREATE TRIGGER richapp_route_code AFTER INSERT ON richapp_route
            WHEN NEW.code = ''
            BEGIN
                UPDATE richapp_route SET code = 'none' WHERE code = NEW.code;
            END
            """,
            "DROP TRIGGER richapp_route_code",
        ),
    ],
}


def create_code(apps, schema_editor):
    for create, _ in CODE.get(schema_editor.connection.vendor, []):
        schema_editor.execute(textwrap.dedent(create).strip())


def drop_code(apps, schema_editor):
    for _, drop in reversed(CODE.get(schema_editor.connection.vendor, [])):
        schema_editor.execute(drop)


class Migration(migrations.Migration):
    dependencies = [
        ("richapp", "0002_load_data"),
    ]

    operations = [
        # Objects that aren't tables: the dump must bring them too.
        migrations.RunSQL(
            "CREATE VIEW richapp_depot_names AS SELECT id, name FROM richapp_zz_depot",
            "DROP VIEW richapp_depot_names",
        ),
        # Not atomic: it is DDL, which MySQL doesn't run in a transaction.
        migrations.RunPython(create_code, drop_code, atomic=False),
    ]
