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
# The first Oracle dumps of a server take 6 seconds or more each, even of one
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

# What a user has that Django doesn't give, and what Django gives to it.
ORACLE_USER = """
    SELECT
        (SELECT COUNT(*) FROM dba_objects WHERE owner = username)
        + (SELECT COUNT(*) FROM dba_role_privs WHERE grantee = username)
        + (SELECT COUNT(*) FROM dba_tab_privs WHERE grantee = username)
        + (SELECT COUNT(*) FROM v$session s WHERE s.username = u.username),
        (SELECT COUNT(*) FROM dba_sys_privs WHERE grantee = username),
        (
            SELECT COUNT(*) FROM dba_tablespaces
            WHERE tablespace_name IN (default_tablespace, temporary_tablespace)
        )
    FROM dba_users u WHERE username = %s AND account_status = 'OPEN'
"""


def empty_oracle_test_user(connection):
    """Empty the test user, and return whether it is as Django creates it.

    It isn't when there is no user, when a run that was killed left it half
    made, when a test left there what this doesn't drop, when wrong passwords
    locked it, or when somebody is still connected as the user. Django then has
    to make the user again, and it stops the run when it can't.
    """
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

        cursor.execute(ORACLE_USER, [user])
        return cursor.fetchone() == (0, len(ORACLE_PRIVILEGES), 2)


def keep_oracle_user(connection, monkeypatch, name):
    """Make each new test database with the user of this name, emptied.

    It starts empty, for a test that asks Django to keep the database.
    """
    # A failed test may leave the connection as its test user. That also saves
    # the password of that user, so it comes before the settings of this one.
    oracle.restore_user(connection)
    test_settings = connection.settings_dict["TEST"]
    monkeypatch.setitem(test_settings, "USER", name)
    monkeypatch.setitem(test_settings, "TBLSPACE", name)
    monkeypatch.setitem(test_settings, "TBLSPACE_TMP", f"{name}_temp")
    # Django makes a password when there is none, and gives it to the user.
    monkeypatch.setitem(test_settings, "PASSWORD", None)
    if not empty_oracle_test_user(connection):
        _drop_oracle_test_user(connection)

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


@pytest.fixture
def new_oracle_test_user():
    """Start with no test user in Oracle, and let Django create and drop it.

    It is for a test of how that is done, also in another process. A test only
    has to ask for this fixture: `keep_oracle_test_user` then does nothing.
    """
    for connection in django.get_unique_connections():
        if connection.vendor == "oracle":
            _drop_oracle_test_user(connection)


@pytest.fixture(autouse=True)
def keep_oracle_test_user(request):
    """Make every test database of Oracle with the same user, emptied.

    Oracle keeps the queries that it parsed for a user until the user is
    dropped. Those of DBMS_METADATA take most of the time of a dump, and dumps
    take most of the time of these tests.

    The user has a name of its own, for a test with `new_oracle_test_user` to
    drop another one.
    """
    # Not the fixture of the same name: it would be there for each test, and
    # undone after the cleanup of the files, which needs the directory back.
    with pytest.MonkeyPatch.context() as monkeypatch:
        if "new_oracle_test_user" not in request.fixturenames:
            for connection in django.get_unique_connections():
                if connection.vendor == "oracle":
                    keep_oracle_user(connection, monkeypatch, "test_kept")
        yield


@pytest.fixture(autouse=True)
def drop_test_databases(
    remove_sqlite3_files,
    drop_postgresql_test_databases,
    drop_mysql_test_databases,
    keep_oracle_test_user,
):
    pass
