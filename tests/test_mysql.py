import os

import pytest
from django.db import DatabaseError, connections

from django_migrations_ci import django
from django_migrations_ci.backends import mysql

pytestmark = pytest.mark.skipif(
    os.getenv("DATABASES_MODULE") != "mysql",
    reason="mysql backend tests.",
)


@pytest.fixture
def connection():
    connection = connections["default"]
    django.create_test_db(connection, verbosity=0)
    with django.test_db(connection):
        yield connection


@pytest.fixture
def table_with_trigger(connection):
    """Make a table whose trigger sets a column, with a row of binary data."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE copied (id int PRIMARY KEY, data blob, n int)")
        cursor.execute(
            "CREATE TRIGGER copied_n BEFORE INSERT ON copied FOR EACH ROW SET NEW.n = 7"
        )
        cursor.execute("INSERT INTO copied (id, data) VALUES (1, %s)", [b"\x00\xff"])


def _rows_after_an_insert(connection, database_name):
    table = f"{connection.ops.quote_name(database_name)}.copied"
    with connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {table} (id) VALUES (2)")  # noqa: S608
        cursor.execute(f"SELECT id, data, n FROM {table} ORDER BY id")  # noqa: S608
        return cursor.fetchall()


def test_load_fails_when_a_statement_after_the_first_fails(connection):
    script = (
        "CREATE TABLE loaded (id int);\n"
        "INSERT INTO no_such_table VALUES (1);\n"
        "CREATE TABLE not_loaded (id int);\n"
    )
    with pytest.raises(DatabaseError, match="no_such_table"):
        mysql.load(connection, script)


def test_dump_has_no_gtids(connection, tmp_path):
    """It is about a server with GTIDs: without them mysqldump writes none."""
    dump_file = tmp_path / "dump.sql"
    mysql.dump(connection, dump_file)
    assert "GTID_PURGED" not in dump_file.read_text()


def test_copy(connection, table_with_trigger):
    source = connection.settings_dict["NAME"]
    target = f"{source}_copy"
    quoted_target = connection.ops.quote_name(target)
    with connection.cursor() as cursor:
        cursor.execute(f"DROP DATABASE IF EXISTS {quoted_target}")
        cursor.execute(f"CREATE DATABASE {quoted_target}")
    try:
        mysql.copy(connection, source, target)
        # The second row has what the trigger sets, so the trigger was copied.
        assert _rows_after_an_insert(connection, target) == (
            (1, b"\x00\xff", 7),
            (2, None, 7),
        )
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP DATABASE {quoted_target}")


def test_clone_on_a_server_with_gtids_is_our_copy(
    connection, table_with_trigger, mocker
):
    """Run on any server what a server with GTIDs needs."""
    mocker.patch.object(mysql, "has_gtids", return_value=True)
    copy = mocker.spy(mysql, "copy")
    source = connection.settings_dict["NAME"]
    clone = f"{source}_1"
    try:
        django.clone_test_db(connection, parallel=1, verbosity=0)

        copy.assert_called_once_with(connection, source, clone)
        assert _rows_after_an_insert(connection, clone) == (
            (1, b"\x00\xff", 7),
            (2, None, 7),
        )
        # Django has its own copy back.
        assert "_clone_db" not in vars(connection.creation)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP DATABASE {connection.ops.quote_name(clone)}")
