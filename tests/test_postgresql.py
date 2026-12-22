from types import SimpleNamespace

from django_migrations_ci.backends import postgresql

DUMP = """\\restrict abc123
SET statement_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
INSERT INTO public.testapp_bus VALUES (1, 'BUS3R');
\\unrestrict abc123"""


def test_loadable_sql_before_postgresql_17():
    connection = SimpleNamespace(pg_version=140019)
    assert postgresql.loadable_sql(connection, DUMP) == (
        "SET statement_timeout = 0;\n"
        "SET client_encoding = 'UTF8';\n"
        "INSERT INTO public.testapp_bus VALUES (1, 'BUS3R');"
    )


def test_loadable_sql_keeps_transaction_timeout_on_postgresql_17():
    # 17.0, the first release with it.
    connection = SimpleNamespace(pg_version=170000)
    assert postgresql.loadable_sql(connection, DUMP) == (
        "SET statement_timeout = 0;\n"
        "SET transaction_timeout = 0;\n"
        "SET client_encoding = 'UTF8';\n"
        "INSERT INTO public.testapp_bus VALUES (1, 'BUS3R');"
    )


def test_loadable_sql_keeps_backslash_lines_in_values():
    connection = SimpleNamespace(pg_version=170006)
    sql = (
        "INSERT INTO public.testapp_bus VALUES\n"
        "\t(1, 'line\n\\restrict-ish'),\n"
        "\t(2, 'line\n\\restrict abc');"
    )
    assert postgresql.loadable_sql(connection, sql) == sql


def test_loadable_sql_only_changes_the_header():
    connection = SimpleNamespace(pg_version=140019)
    rows = (
        "INSERT INTO public.testapp_bus VALUES (1, 'a\r\nb\rc\x0cd\x1ce\n"
        "\\restrict other\n"
        "SET transaction_timeout = 0;\n"
        "\\unrestrict other');"
    )
    sql = (
        "--\n"
        "\\restrict abc123\n"
        "\n"
        "SET transaction_timeout = 0;\n"
        f"{rows}\n"
        "\\unrestrict abc123\n"
    )
    assert postgresql.loadable_sql(connection, sql) == f"--\n\n{rows}\n"


def test_loadable_sql_of_a_dump_with_no_objects():
    connection = SimpleNamespace(pg_version=170000)
    sql = "--\n-- PostgreSQL database dump\n--\n\nSET statement_timeout = 0;\n"
    assert postgresql.loadable_sql(connection, sql) == sql


def test_loadable_sql_of_a_dump_without_restrict():
    """What pg_dump wrote before 17.6. Its blank lines stay."""
    connection = SimpleNamespace(pg_version=170000)
    sql = "SET statement_timeout = 0;\n\nCREATE TABLE a ();\n\nCREATE TABLE b ();\n"
    assert postgresql.loadable_sql(connection, sql) == sql
