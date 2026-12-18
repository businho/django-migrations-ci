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
    connection = SimpleNamespace(pg_version=170006)
    assert postgresql.loadable_sql(connection, DUMP) == (
        "SET statement_timeout = 0;\n"
        "SET transaction_timeout = 0;\n"
        "SET client_encoding = 'UTF8';\n"
        "INSERT INTO public.testapp_bus VALUES (1, 'BUS3R');"
    )
