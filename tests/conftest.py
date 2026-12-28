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
# The first Oracle dumps of a test user take 6 seconds or more each, even of one
# table, and so do all of them when the server has a small shared pool.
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


# How to drop each type of object, in an order that Oracle accepts. The others,
# such as an index or the sequence of an identity, go with their table.
ORACLE_DROPS = {
    "MATERIALIZED VIEW": "",
    "TABLE": "CASCADE CONSTRAINTS",
    "VIEW": "CASCADE CONSTRAINTS",
    "SYNONYM": "",
    "SEQUENCE": "",
    "FUNCTION": "",
    "PROCEDURE": "",
    "PACKAGE": "",
    "TYPE": "FORCE",
}

# What Django lets the test user do.
ORACLE_PRIVILEGES = {
    "CREATE MATERIALIZED VIEW",
    "CREATE PROCEDURE",
    "CREATE SEQUENCE",
    "CREATE SESSION",
    "CREATE TABLE",
    "CREATE TRIGGER",
    "CREATE VIEW",
}


def empty_oracle_test_user(connection):
    """Leave the test user as Django creates it, without dropping it.

    Return whether nothing is left there. Something is when a test creates an
    object of a type that is not in ORACLE_DROPS, or a table is locked.
    """
    # The connection of a test may be the one of the test user.
    oracle.restore_user(connection)
    params = connection.creation._get_test_db_params()
    user = params["user"].upper()
    with connection.cursor() as cursor:
        for object_type, options in ORACLE_DROPS.items():
            cursor.execute(
                """
                SELECT object_name FROM dba_objects
                WHERE owner = %s AND object_type = %s
                """,
                [user, object_type],
            )
            for (name,) in cursor.fetchall():
                # Some go with another one, as the table of a materialized view
                # does. What counts is what is left at the end.
                with contextlib.suppress(DatabaseError):
                    cursor.execute(f'DROP {object_type} {user}."{name}" {options}')
        # Dropped tables go to the recycle bin. Before the first test there is no
        # tablespace.
        with contextlib.suppress(DatabaseError):
            cursor.execute(f"PURGE TABLESPACE {params['tblspace']} USER {user}")

        cursor.execute("SELECT privilege FROM dba_sys_privs WHERE grantee = %s", [user])
        for (privilege,) in cursor.fetchall():
            if privilege not in ORACLE_PRIVILEGES:
                cursor.execute(f"REVOKE {privilege} FROM {user}")

        cursor.execute("SELECT COUNT(*) FROM dba_objects WHERE owner = %s", [user])
        (left,) = cursor.fetchone()
    return left == 0


def empty_instead_of_drop(connection, monkeypatch):
    """Make Django keep the test user of Oracle for a new test database.

    What can't be emptied is for Django, which drops the user.
    """
    creation = connection.creation
    create_test_db = creation._create_test_db

    def _create_test_db(verbosity=1, autoclobber=False, keepdb=False):
        keepdb = keepdb or empty_oracle_test_user(connection)
        return create_test_db(verbosity, autoclobber, keepdb)

    monkeypatch.setattr(creation, "_create_test_db", _create_test_db)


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


@pytest.fixture
def new_oracle_test_user():
    """Start with no test user in Oracle, and let Django create and drop it.

    It is for a test of how that is done, also in another process. The other
    tests have the user of `keep_oracle_test_user`.
    """


@pytest.fixture(autouse=True)
def keep_oracle_test_user(request, monkeypatch, drop_oracle_test_user):
    """Make every test database of Oracle with the same user, emptied.

    Oracle keeps the queries that it parsed for a user until the user is
    dropped. Those of DBMS_METADATA take most of the time of a dump, and dumps
    take most of the time of these tests.

    The user has a name of its own, for a test with `new_oracle_test_user` to
    drop another one.
    """
    if "new_oracle_test_user" in request.fixturenames:
        return
    for connection in django.get_unique_connections():
        if connection.vendor == "oracle":
            _keep_oracle_test_user(connection, monkeypatch)


def _keep_oracle_test_user(connection, monkeypatch):
    test_settings = connection.settings_dict["TEST"]
    monkeypatch.setitem(test_settings, "USER", "test_kept")
    monkeypatch.setitem(test_settings, "TBLSPACE", "test_kept")
    monkeypatch.setitem(test_settings, "TBLSPACE_TMP", "test_kept_temp")
    # Django makes a password when there is none, and gives it to the user.
    monkeypatch.setitem(test_settings, "PASSWORD", None)
    if not empty_oracle_test_user(connection):
        _drop_oracle_test_user(connection)
    empty_instead_of_drop(connection, monkeypatch)


@pytest.fixture(autouse=True)
def drop_test_databases(
    remove_sqlite3_files,
    drop_postgresql_test_databases,
    drop_mysql_test_databases,
    drop_oracle_test_user,
    keep_oracle_test_user,
):
    pass
