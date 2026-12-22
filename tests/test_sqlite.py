import contextlib
import os
import sqlite3

import pytest
from django.db import connections

from django_migrations_ci import django
from django_migrations_ci.backends import sqlite
from tests.test_migrateci_command import CHECKSUM_0002, cli

pytestmark = pytest.mark.skipif(
    os.getenv("DATABASES_MODULE", "sqlite") != "sqlite",
    reason="sqlite backend tests.",
)


def test_cache_is_a_copy_of_the_database_file(tmpdir):
    cli(location=tmpdir)

    cached = tmpdir / f"migrateci-sqlite-default-{CHECKSUM_0002}"
    assert cached.read_binary().startswith(sqlite.FILE_HEADER)
    with contextlib.closing(sqlite3.connect(cached)) as database:
        assert database.execute("SELECT * FROM testapp_bus").fetchall() == [
            (1, "BUS3R")
        ]


def test_load_cache_as_sql_of_older_versions():
    connection = connections["default"]
    django.create_test_db(connection, verbosity=0)
    with django.test_db(connection):
        sqlite.load(
            connection,
            b"BEGIN TRANSACTION;\n"
            b"CREATE TABLE child (parent_id REFERENCES parent (id));\n"
            b"INSERT INTO child VALUES (1);\n"
            b"CREATE TABLE parent (id PRIMARY KEY);\n"
            b"INSERT INTO parent VALUES (1);\n"
            b"COMMIT;\n",
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT parent_id FROM child")
            assert cursor.fetchall() == [(1,)]


def test_clones_for_django_keep_the_names_that_django_gives(mocker, tmpdir):
    rename = mocker.spy(os, "rename")
    cli(location=tmpdir, parallel=1)
    rename.assert_not_called()
