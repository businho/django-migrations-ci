import logging
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db.backends.mysql.client import DatabaseClient as MySQLClient
from django.db.backends.postgresql.client import DatabaseClient as PostgreSQLClient

from django_migrations_ci import shell
from django_migrations_ci.backends import mysql, postgresql


def _python(code):
    return [sys.executable, "-c", code]


def test_shell_ok(tmp_path):
    (tmp_path / "a file").touch()
    # The directory is a Path: arguments don't have to be strings.
    stdout = shell.exec(["ls", tmp_path])
    assert stdout == b"a file\n"


def test_shell_not_found():
    with pytest.raises(shell.MigrateCIShellException, match=r"oof.+not found"):
        shell.exec(["oof"])


def test_shell_error():
    code = "import sys; sys.stderr.write('oof\\n'); sys.exit(2)"
    with pytest.raises(shell.MigrateCIShellException, match=r"^oof$"):
        shell.exec(_python(code))


def test_shell_error_with_bytes_that_are_not_text():
    code = "import sys; sys.stderr.buffer.write(b'caf\\xe9'); sys.exit(2)"
    with pytest.raises(shell.MigrateCIShellException) as error:
        shell.exec(_python(code))
    # The Unicode replacement character, where the byte is.
    assert str(error.value) == "caf\ufffd"


def test_shell_error_without_stderr():
    with pytest.raises(shell.MigrateCIShellException) as error:
        shell.exec(_python("import sys; sys.exit(3)"))
    assert str(error.value) == f"{sys.executable} exited with status 3"


def test_shell_logs_the_command(caplog):
    with caplog.at_level(logging.INFO, logger="django_migrations_ci.shell"):
        shell.exec(["echo", "a b"])
    assert caplog.messages == ["Running shell command echo 'a b'"]


def test_shell_warning_is_not_an_error(caplog):
    code = "import sys; print('ok'); sys.stderr.write('Warning: careful\\n')"
    with caplog.at_level(logging.WARNING, logger="django_migrations_ci.shell"):
        stdout = shell.exec(_python(code))
    assert stdout.strip() == b"ok"
    assert "Warning: careful" in caplog.text


def test_shell_custom_env():
    stdout = shell.exec(
        _python("import os; print(os.environ['FOO'])"), env={"FOO": "BAR"}
    )
    assert stdout == b"BAR\n"


def test_shell_stdin(tmp_path):
    script = tmp_path / "script"
    script.write_text("from a file")
    with script.open("rb") as stdin:
        stdout = shell.exec(_python("import sys; print(sys.stdin.read())"), stdin=stdin)
    assert stdout == b"from a file\n"


def test_shell_reads_nothing_without_stdin(tmp_path):
    # Not even what this process has to read, which is in this file.
    not_for_the_command = tmp_path / "stdin"
    not_for_the_command.write_text("not for the command")
    stdin_of_this_process = os.dup(0)
    try:
        with not_for_the_command.open() as f:
            os.dup2(f.fileno(), 0)
            stdout = shell.exec(_python("import sys; print(repr(sys.stdin.read()))"))
    finally:
        os.dup2(stdin_of_this_process, 0)
        os.close(stdin_of_this_process)
    assert stdout == b"''\n"


def test_shell_args_are_not_parsed_by_a_shell():
    stdout = shell.exec([*_python("import sys; print(sys.argv[1])"), "a b; $FOO"])
    assert stdout == b"a b; $FOO\n"


def _connection(client, **settings_dict):
    settings_dict = {
        "NAME": "test_db",
        "USER": "",
        "PASSWORD": "",
        "HOST": "",
        "PORT": "",
        "OPTIONS": {},
        **settings_dict,
    }
    return SimpleNamespace(client=client, settings_dict=settings_dict)


def _dump_command(backend, connection, *, gtids=False, code=()):
    with (
        patch.object(shell, "exec") as exec_mock,
        # They ask the server, and these connections have none.
        patch.object(mysql, "has_gtids", return_value=gtids),
        patch.object(mysql, "code_options", return_value=list(code)),
    ):
        backend.dump(connection, "/path/to/dump.sql")
    (args, env), _ = exec_mock.call_args
    return args, env


def test_postgresql_dump_without_host():
    connection = _connection(PostgreSQLClient, USER="postgres")
    args, env = _dump_command(postgresql, connection)
    assert args == [
        "pg_dump",
        "--no-owner",
        "--rows-per-insert=1000",
        "-f",
        "/path/to/dump.sql",
        "-U",
        "postgres",
        "test_db",
    ]
    assert env is None


def test_postgresql_dump_with_host_and_password():
    connection = _connection(
        PostgreSQLClient,
        USER="postgres",
        PASSWORD="secret",  # noqa: S106
        HOST="db.example.com",
        PORT="5433",
        OPTIONS={"sslmode": "require"},
    )
    args, env = _dump_command(postgresql, connection)
    assert args == [
        "pg_dump",
        "--no-owner",
        "--rows-per-insert=1000",
        "-f",
        "/path/to/dump.sql",
        "-U",
        "postgres",
        "-h",
        "db.example.com",
        "-p",
        "5433",
        "test_db",
    ]
    assert env == {"PGPASSWORD": "secret", "PGSSLMODE": "require"}


def test_mysql_dump_without_host():
    connection = _connection(MySQLClient, USER="root")
    args, env = _dump_command(mysql, connection)
    assert args == [
        "mysqldump",
        "--user=root",
        "test_db",
        "--result-file=/path/to/dump.sql",
        "--hex-blob",
    ]
    assert env is None


def test_mysql_dump_with_socket_and_password():
    connection = _connection(
        MySQLClient,
        USER="root",
        PASSWORD="secret",  # noqa: S106
        HOST="/var/run/mysqld/mysqld.sock",
    )
    args, env = _dump_command(mysql, connection)
    assert args == [
        "mysqldump",
        "--user=root",
        "--socket=/var/run/mysqld/mysqld.sock",
        "test_db",
        "--result-file=/path/to/dump.sql",
        "--hex-blob",
    ]
    assert env == {"MYSQL_PWD": "secret"}


def test_mysql_dump_of_a_server_with_gtids():
    connection = _connection(MySQLClient, USER="root")
    args, _ = _dump_command(mysql, connection, gtids=True)
    assert args == [
        "mysqldump",
        "--user=root",
        "test_db",
        "--result-file=/path/to/dump.sql",
        "--hex-blob",
        "--loose-set-gtid-purged=OFF",
    ]


def test_mysql_dump_of_a_database_with_routines_and_events():
    connection = _connection(MySQLClient, USER="root")
    args, _ = _dump_command(mysql, connection, code=["--routines", "--events"])
    assert args == [
        "mysqldump",
        "--user=root",
        "test_db",
        "--result-file=/path/to/dump.sql",
        "--hex-blob",
        "--routines",
        "--events",
    ]


def test_mysql_load_with_socket_and_password(tmp_path):
    connection = _connection(
        MySQLClient,
        USER="root",
        PASSWORD="secret",  # noqa: S106
        HOST="/var/run/mysqld/mysqld.sock",
    )
    dump_file = tmp_path / "dump.sql"
    dump_file.write_bytes(b"SELECT 1;\n")

    def exec_spy(args, env, *, stdin):
        assert stdin.read() == b"SELECT 1;\n"

    with (
        patch.object(shell, "exec", side_effect=exec_spy) as exec_mock,
        dump_file.open("rb") as f,
    ):
        mysql.load(connection, f)

    (args, env), _ = exec_mock.call_args
    assert args == [
        "mysql",
        "--user=root",
        "--socket=/var/run/mysqld/mysqld.sock",
        "test_db",
        "--binary-mode",
    ]
    assert env == {"MYSQL_PWD": "secret"}


def test_mysql_copy_with_socket_and_password():
    connection = _connection(
        MySQLClient,
        USER="root",
        PASSWORD="secret",  # noqa: S106
        HOST="/var/run/mysqld/mysqld.sock",
    )
    with (
        patch.object(shell, "exec") as exec_mock,
        patch.object(mysql, "has_gtids", return_value=True),
        patch.object(mysql, "code_options", return_value=["--routines"]),
    ):
        mysql.copy(connection, "test_db", "test_db_1")

    (dump_args, dump_env), _ = exec_mock.call_args_list[0]
    dump_file = dump_args[4].removeprefix("--result-file=")
    assert dump_args == [
        "mysqldump",
        "--user=root",
        "--socket=/var/run/mysqld/mysqld.sock",
        "test_db",
        f"--result-file={dump_file}",
        "--hex-blob",
        "--routines",
        "--loose-set-gtid-purged=OFF",
    ]
    (load_args, load_env), load_kwargs = exec_mock.call_args_list[1]
    assert load_args == [
        "mysql",
        "--user=root",
        "--socket=/var/run/mysqld/mysqld.sock",
        "test_db_1",
        "--binary-mode",
    ]
    assert load_kwargs["stdin"].name == dump_file
    assert dump_env == load_env == {"MYSQL_PWD": "secret"}
