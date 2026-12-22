import io
import os

import pytest
from django.core.files.storage import FileSystemStorage
from django.db import connections

from django_migrations_ci import django, shell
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
        b"CREATE TABLE loaded (id int);\n"
        b"INSERT INTO no_such_table VALUES (1);\n"
        b"CREATE TABLE not_loaded (id int);\n"
    )
    with pytest.raises(shell.MigrateCIShellException, match="no_such_table"):
        mysql.load(connection, io.BytesIO(script))


def test_dump_and_load_a_trigger_and_the_table_after_it(
    connection, table_with_trigger, tmp_path
):
    """A dump has each trigger after its table, between commands of the client."""
    storage = FileSystemStorage(location=tmp_path)
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE copied_after (id int PRIMARY KEY)")
        cursor.execute("INSERT INTO copied_after VALUES (3)")
        django.dump(connection, "dump", storage, verbosity=0)
        cursor.execute("DROP TABLE copied, copied_after")

        django.load(connection, "dump", storage, verbosity=0)

        cursor.execute("SELECT id FROM copied_after")
        assert cursor.fetchall() == ((3,),)
    source = connection.settings_dict["NAME"]
    assert _rows_after_an_insert(connection, source) == (
        (1, b"\x00\xff", 7),
        (2, None, 7),
    )


def test_code_options(connection):
    database_name = connection.settings_dict["NAME"]
    assert mysql.code_options(connection, database_name) == []

    with connection.cursor() as cursor:
        cursor.execute("CREATE PROCEDURE noop() SELECT 1")
    assert mysql.code_options(connection, database_name) == ["--routines"]

    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE EVENT far_ahead ON SCHEDULE AT '2100-01-01 00:00:00' DO SELECT 1"
        )
    assert mysql.code_options(connection, database_name) == ["--routines", "--events"]


def test_has_gtids(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT @@GLOBAL.gtid_mode")
        (gtid_mode,) = cursor.fetchone()
    assert mysql.has_gtids(connection) is (gtid_mode != "OFF")


@pytest.mark.parametrize(
    "row,expected",
    [
        (("gtid_mode", "OFF"), False),
        (("gtid_mode", "ON"), True),
        (("gtid_mode", "ON_PERMISSIVE"), True),
        # MariaDB has no such variable.
        (None, False),
    ],
)
def test_has_gtids_of_each_server(mocker, row, expected):
    """With the answer of each kind of server, as the tests run on one."""
    server = mocker.MagicMock()
    server.cursor.return_value.__enter__.return_value.fetchone.return_value = row
    assert mysql.has_gtids(server) is expected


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
        cursor.execute("CREATE PROCEDURE noop() SELECT 1")
        cursor.execute(f"DROP DATABASE IF EXISTS {quoted_target}")
        cursor.execute(f"CREATE DATABASE {quoted_target}")
    try:
        mysql.copy(connection, source, target)
        # The second row has what the trigger sets, so the trigger was copied.
        assert _rows_after_an_insert(connection, target) == (
            (1, b"\x00\xff", 7),
            (2, None, 7),
        )
        # And the procedure, which mysqldump only writes when asked to.
        assert mysql.code_options(connection, target) == ["--routines"]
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
