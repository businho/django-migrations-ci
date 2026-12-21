"""The promise of migrateci, tested with Django itself as the reference.

A database that comes from the cache must be equal to the database its
migrations create: same schema, same rows and same sequences. These tests
build both and compare all that can be read from them, with an app made of
what a dump is likely to get wrong, see tests/richapp.
"""

import os
import shutil
from pathlib import Path

import django as djangoframework
import pytest
from django.conf import settings
from django.core.checks.registry import registry
from django.db import connections
from django.test import override_settings
from django.test.utils import override_system_checks

from django_migrations_ci import django
from tests.snapshot import snapshot
from tests.test_migrateci_command import cli, requires_clone

RICH_APPS = [
    # Real migrations, and rows that a signal writes after the migrations.
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "tests.richapp",
]

ORACLE_IDENTITIES = (
    "On Oracle the next ids can differ: the migrated database may skip to the "
    "end of its sequence cache, and the restored one restarts after its "
    "highest id, so it uses the ids of deleted rows again."
)

# When each migration ran and in which order. A new migration runs after the
# ones in the cache, whatever its place in a run of all migrations.
MIGRATION_RUNS = {("django_migrations", "id"), ("django_migrations", "applied")}


@pytest.fixture(autouse=True)
def rich_apps():
    djangoframework.setup()
    installed_apps = [*settings.INSTALLED_APPS, *RICH_APPS]
    # The contrib apps register system checks when they load, and those fail
    # in the other tests, where the apps aren't installed.
    checks = list(registry.registered_checks)
    with (
        override_system_checks(checks),
        override_settings(INSTALLED_APPS=installed_apps),
    ):
        yield


def assert_same_database(actual, expected):
    """Compare two snapshots part by part, to fail with the part that differs."""
    assert sorted(actual["tables"]) == sorted(expected["tables"])
    for name, expected_table in expected["tables"].items():
        actual_table = actual["tables"][name]
        for part in ("info", "columns", "constraints", "sequences"):
            assert actual_table[part] == expected_table[part], f"{name}: {part}"

        actual_columns, actual_rows = actual_table["rows"]
        expected_columns, expected_rows = expected_table["rows"]
        assert actual_columns == expected_columns, f"{name}: columns of the rows"
        assert len(actual_rows) == len(expected_rows), f"{name}: number of rows"
        for actual_row, expected_row in zip(actual_rows, expected_rows, strict=True):
            assert actual_row == expected_row, f"{name}: a row"

    assert actual["native schema"] == expected["native schema"]


def assert_same_next_ids(connection, actual, expected):
    if connection.vendor == "oracle" and actual["next ids"] != expected["next ids"]:
        # A known difference. All the rest was compared before this.
        pytest.xfail(ORACLE_IDENTITIES)
    assert actual["next ids"] == expected["next ids"]


def test_snapshot_reads_the_rich_app(tmpdir):
    """Check the snapshot itself: it must see what the migrations wrote."""
    connection = connections["default"]
    cli(location=tmpdir)
    tables = snapshot(connection)["tables"]

    assert {
        "auth_permission",
        "django_content_type",
        "django_migrations",
        "richapp_depot_names",
        "richapp_route",
        "richapp_route_vehicles",
        "richapp_vehicle",
        "richapp_zz_depot",
        "testapp_bus",
    } <= set(tables)
    _, vehicles = tables["richapp_vehicle"]["rows"]
    assert len(vehicles) == 1500 - 10 + 20 - 1
    _, depot_names = tables["richapp_depot_names"]["rows"]
    assert len(depot_names) == 4
    assert tables["richapp_vehicle"]["constraints"]


def test_restored_database_equals_migrated_database(mocker, tmpdir):
    connection = connections["default"]

    # No cache: the migrations create the database, and it goes to the cache.
    cli(location=tmpdir)
    migrated = snapshot(connection)

    setup_test_db = mocker.spy(django, "setup_test_db")
    load = mocker.spy(django, "load")
    cli(location=tmpdir)
    # This time it all came from the cache.
    setup_test_db.assert_not_called()
    load.assert_called_once()
    restored = snapshot(connection)

    assert_same_database(restored, migrated)
    assert_same_next_ids(connection, restored, migrated)


@requires_clone
@pytest.mark.parametrize(
    "is_pytest,suffixes",
    [
        (False, ["1", "2"]),
        (True, ["gw0", "gw1"]),
    ],
)
def test_cloned_databases_equal_migrated_database(tmpdir, is_pytest, suffixes):
    connection = connections["default"]
    cli(location=tmpdir)
    migrated = snapshot(connection)

    # The databases of the parallel test workers.
    cli(location=tmpdir, parallel=2, pytest=is_pytest)

    for suffix in suffixes:
        cloned = snapshot(connection, suffix=suffix)
        assert_same_database(cloned, migrated)
        assert_same_next_ids(connection, cloned, migrated)


@pytest.mark.xfail(
    os.getenv("DATABASES_MODULE") == "oracle",
    raises=AssertionError,
    strict=True,
    reason=ORACLE_IDENTITIES,
)
def test_partial_cache_and_new_migration_equal_migrated_database(
    mocker,
    monkeypatch,
    tmpdir,
):
    """Restore a cache made before the last migration existed, then migrate."""
    connection = connections["default"]
    cache = tmpdir / "cache"

    # The cache of the day before: the last migration wasn't written yet.
    migrations = Path(__file__).parent / "richapp" / "migrations"
    *older, _ = sorted(migrations.glob("0*.py"))
    package = Path(tmpdir) / "richapp_migrations_before"
    package.mkdir()
    (package / "__init__.py").touch()
    for migration in older:
        shutil.copyfile(migration, package / migration.name)
    monkeypatch.syspath_prepend(str(tmpdir))
    with override_settings(MIGRATION_MODULES={"richapp": package.name}):
        cli(location=cache)

    # Today: the cache has all migrations but the new one.
    setup_test_db = mocker.spy(django, "setup_test_db")
    load = mocker.spy(django, "load")
    cli(location=cache)
    load.assert_called_once()
    setup_test_db.assert_called_once()
    restored = snapshot(connection, ignore=MIGRATION_RUNS)

    # The reference: all migrations, with no cache.
    cli(location=tmpdir / "no-cache")
    load.assert_called_once()
    migrated = snapshot(connection, ignore=MIGRATION_RUNS)

    # The new migration writes rows: their ids come from the restored sequences.
    assert_same_database(restored, migrated)
    assert_same_next_ids(connection, restored, migrated)
