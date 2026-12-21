import contextlib
import os
import sqlite3
import tempfile

# The first bytes of a SQLite database file.
FILE_HEADER = b"SQLite format 3\x00"


def dump(connection, output_file):
    # A copy of the database file, made by SQLite itself. A dump as SQL isn't
    # exact: SQLite writes a float far from 1 with one digit less than it has,
    # and cuts a text at its first NUL character.
    connection.ensure_connection()
    with contextlib.closing(sqlite3.connect(output_file)) as output:
        connection.connection.backup(output)


def load(connection, content):
    if not content.startswith(FILE_HEADER):
        # A dump as SQL, which is what older versions wrote to the cache.
        _load_sql(connection, content.decode())
        return

    connection.ensure_connection()
    with tempfile.NamedTemporaryFile(prefix="migrateci", suffix=".sqlite3") as f:
        f.write(content)
        f.flush()
        with contextlib.closing(sqlite3.connect(f.name)) as source:
            source.backup(connection.connection)


def _load_sql(connection, sql):
    # The dump creates and fills the tables in name order, so a table can come
    # before the tables it references: with foreign keys on, its rows fail
    # with "no such table".
    with connection.constraint_checks_disabled(), connection.cursor() as cursor:
        # sqlite3 can't use execute() to run many statements, it fails with
        # sqlite3.Warning: You can only execute one statement at a time.
        cursor.executescript(sql)


def database_exists(connection, database_name):
    return os.access(database_name, os.F_OK)
