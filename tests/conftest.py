import contextlib
import os
from pathlib import Path

import hypothesis
import pytest
from django.db import DatabaseError

from django_migrations_ci import django
from django_migrations_ci.backends import oracle

# The tests with generated values, like tests/test_round_trip.py, try the same
# examples in every run: a test that fails is about the change being tested.
# To look for new bugs, run them with --hypothesis-profile=explore.
# The first Oracle dumps of a test database take 6 seconds or more each, even of
# one table, and so do all of them when the server has a small shared pool.
_slow_database = os.getenv("DATABASES_MODULE") == "oracle"
hypothesis.settings.register_profile(
    "fixed",
    derandomize=True,
    deadline=None,
    max_examples=3 if _slow_database else 50,
)
hypothesis.settings.register_profile(
    "explore",
    deadline=None,
    max_examples=100 if _slow_database else 1000,
    print_blob=True,
)
hypothesis.settings.load_profile("fixed")


@pytest.fixture(scope="session", autouse=True)
def setup_env():
    os.environ["DJANGO_SETTINGS_MODULE"] = "tests.testapp.settings"


def _rm(pathname):
    for filename in Path().glob(pathname):
        Path(filename).unlink()


@pytest.fixture(autouse=True)
def remove_cached_files():
    pathname = "migrateci-*"
    _rm(pathname)
    yield
    _rm(pathname)


@pytest.fixture(autouse=True)
def remove_sqlite3_files():
    pathname = "dbtest*.sqlite3*"
    _rm(pathname)
    yield
    _rm(pathname)


def _drop_databases_named_test(connection, list_databases):
    with connection.cursor() as cursor:
        cursor.execute(list_databases)
        dbs = {db for (db,) in cursor.fetchall()}

    for db in dbs:
        if db.startswith("test_"):
            connection.creation._destroy_test_db(db, verbosity=True)


def _drop_oracle_test_user(connection):
    # A failed test may leave the connection as the test user.
    oracle.restore_user(connection)
    params = connection.creation._get_test_db_params()
    with connection.cursor() as cursor:
        for statement in (
            "DROP USER %(user)s CASCADE",
            "DROP TABLESPACE %(tblspace)s INCLUDING CONTENTS AND DATAFILES",
            "DROP TABLESPACE %(tblspace_temp)s INCLUDING CONTENTS AND DATAFILES",
        ):
            with contextlib.suppress(DatabaseError):
                cursor.execute(statement % params)


def drop_all_test_databases():
    """Drop the test databases of every vendor, and their clones.

    The cache stays: it is how a CI job starts when it restores the cache.
    The sqlite files are the ones of the current directory.
    """
    _rm("dbtest*.sqlite3*")
    for connection in django.get_unique_connections():
        if connection.vendor == "postgresql":
            _drop_databases_named_test(connection, "select datname FROM pg_database")
        elif connection.vendor == "mysql":
            _drop_databases_named_test(connection, "SHOW DATABASES")
        elif connection.vendor == "oracle":
            _drop_oracle_test_user(connection)


@pytest.fixture(autouse=True)
def drop_postgresql_test_databases():
    for connection in django.get_unique_connections():
        if connection.vendor == "postgresql":
            _drop_databases_named_test(connection, "select datname FROM pg_database")


@pytest.fixture(autouse=True)
def drop_mysql_test_databases():
    for connection in django.get_unique_connections():
        if connection.vendor == "mysql":
            _drop_databases_named_test(connection, "SHOW DATABASES")


@pytest.fixture(autouse=True)
def drop_oracle_test_user():
    for connection in django.get_unique_connections():
        if connection.vendor == "oracle":
            _drop_oracle_test_user(connection)


@pytest.fixture(autouse=True)
def drop_test_databases(
    remove_sqlite3_files,
    drop_postgresql_test_databases,
    drop_mysql_test_databases,
    drop_oracle_test_user,
):
    pass
