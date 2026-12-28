import copy
import hashlib

import django as djangoframework
import pytest
from django.db import connections
from django.test import override_settings

from django_migrations_ci import django


@pytest.mark.parametrize(
    "db_name,expected_db_name",
    [
        ("db", "db"),
        ("db_gw0", "db_gw0"),
        ("db_gw0.sqlite3", "db.sqlite3_gw0"),
    ],
)
def test_fix_sqlite_pytest_suffix(db_name, expected_db_name):
    assert django._fix_sqlite_pytest_suffix(db_name) == expected_db_name


@pytest.mark.parametrize(
    "db_name,suffix,expected_db_name",
    [
        ("db", "", "db"),
        ("db_1", "", "db_1"),
        ("db_1.sqlite3", "", "db_1.sqlite3"),
        ("db_gw0.sqlite3", "", "db.sqlite3_gw0"),
        ("db_gw12.sqlite3", "", "db.sqlite3_gw12"),
        ("db.sqlite3", "1", "db_1.sqlite3"),
        ("db.sqlite3", "gw0", "db.sqlite3_gw0"),
        ("db", "1", "db_1"),
        ("db", "gw0", "db_gw0"),
    ],
)
def test_transform_sqlite_name(db_name, suffix, expected_db_name):
    assert django._transform_sqlite_db_name(db_name, suffix=suffix) == expected_db_name


def test_hash_files():
    djangoframework.setup()
    it = django.hash_files(1)
    assert next(it) == "8c1c0190533e18f1e694d8b0be5c46ad"
    assert next(it) == "e7cc3570aebddf921af899fc45ba3e9c"
    with pytest.raises(StopIteration):
        next(it)


def test_hash_files_of_all_migrations_by_default():
    djangoframework.setup()
    assert list(django.hash_files()) == ["8c1c0190533e18f1e694d8b0be5c46ad"]


def test_hash_files_of_an_app_without_its_migrations_module():
    """A way to turn off the migrations of an app: a module that isn't there."""
    djangoframework.setup()
    with override_settings(MIGRATION_MODULES={"testapp": "testapp.not_there"}):
        (checksum,) = django.hash_files()
    assert checksum == hashlib.md5(usedforsecurity=False).hexdigest()


def test_hash_files_where_md5_is_forbidden_for_security(mocker):
    djangoframework.setup()
    md5 = mocker.spy(hashlib, "md5")
    list(django.hash_files())
    # A file per migration and one for all of them.
    assert md5.call_count == 3
    assert all(call.kwargs == {"usedforsecurity": False} for call in md5.call_args_list)


def test_get_unique_connections_leaves_mirrors_out(mocker):
    djangoframework.setup()
    replica = copy.deepcopy(connections.settings["default"])
    replica["TEST"]["MIRROR"] = "default"
    mocker.patch.dict(connections.settings, {"replica": replica})
    try:
        assert {connection.alias for connection in connections.all()} == {
            "default",
            "replica",
        }
        unique = django.get_unique_connections()
        assert [connection.alias for connection in unique] == ["default"]
    finally:
        connections["replica"].close()
        del connections["replica"]


@pytest.mark.usefixtures("new_oracle_test_user")
def test_create_test_db_replaces_the_database_when_not_told_to_keep_it():
    djangoframework.setup()
    connection = connections["default"]
    django.create_test_db(connection, verbosity=0)
    with django.test_db(connection), connection.cursor() as cursor:
        cursor.execute("CREATE TABLE left_behind (id int)")

    _, created = django.create_test_db(connection, verbosity=0)

    assert created is True
    with django.test_db(connection):
        assert "left_behind" not in connection.introspection.table_names()

    _, created = django.create_test_db(connection, keepdb=True, verbosity=0)
    assert created is False
