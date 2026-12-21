import os
import shutil
from pathlib import Path
from typing import ClassVar

import pytest
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.management import execute_from_command_line
from django.db import connections
from django.db.utils import OperationalError
from django.test import override_settings

from django_migrations_ci import django

CHECKSUM_0001 = "e7cc3570aebddf921af899fc45ba3e9c"
CHECKSUM_0002 = "8c1c0190533e18f1e694d8b0be5c46ad"

requires_clone = pytest.mark.skipif(
    os.getenv("DATABASES_MODULE") == "oracle",
    reason="Oracle test databases can't be cloned.",
)


def _check_db(connection, *, suffix="", new_data=None):
    expected_data = [(1, "BUS3R")]
    if new_data:
        expected_data.extend(new_data)

    with django.test_db(connection, suffix=suffix):
        with connection.cursor() as conn:
            conn.execute("SELECT * FROM testapp_bus ORDER BY id")
            # Oracle returns TextField values as LOBs.
            result = [
                tuple(v.read() if hasattr(v, "read") else v for v in row)
                for row in conn.fetchall()
            ]
    assert list(result) == expected_data


def cli(
    *,
    parallel=None,
    pytest=False,
    storage=None,
    location=None,
    depth=None,
    reuse_db=False,
    verbosity=None,
    checksum=None,
):
    args = ["manage.py", "migrateci"]
    if parallel is not None:
        args.append(f"--parallel={parallel}")
    if pytest:
        args.append("--pytest")
    if location:
        args.append(f"--location={location}")
    if storage:
        args.append(f"--storage={storage}")
    if verbosity:
        args.append(f"-v{verbosity}")
    if depth:
        args.append(f"--depth={depth}")
    if reuse_db:
        args.append("--reuse-db")
    if checksum:
        args.append("--checksum")

    execute_from_command_line(args)


def test_migrateci(tmpdir):
    cli(location=tmpdir)
    _check_db(connections["default"])


@requires_clone
def test_migrateci_parallel(tmpdir):
    cli(location=tmpdir, parallel=1)
    connection = connections["default"]
    _check_db(connection)
    _check_db(connection, suffix="1")
    try:
        _check_db(connection, suffix="2")
    except OperationalError:
        pass
    else:  # pragma: nocover
        pytest.fail("Database 2 should not exist here.")


@requires_clone
def test_migrateci_pytest(tmpdir):
    cli(location=tmpdir, parallel=1, pytest=True)
    connection = connections["default"]
    _check_db(connection)
    _check_db(connection, suffix="gw0")
    try:
        _check_db(connection, suffix="gw1")
    except OperationalError:
        pass
    else:  # pragma: nocover
        pytest.fail("Database gw1 should not exist here.")


def test_migrateci_parallel_without_clone(capsys, mocker, tmpdir):
    connection = connections["default"]
    mocker.patch.object(connection.features, "can_clone_databases", False)
    with pytest.raises(SystemExit):
        cli(location=tmpdir, parallel=1)
    assert "can't be cloned to run tests in parallel" in capsys.readouterr().err


def test_migrateci_cached(mocker, tmpdir):
    """Apply all cached migrations, no setup needed after that."""
    connection = connections["default"]
    migration_file = Path(__file__).parent / f"dump/0002/{connection.vendor}.sql"
    migration_cached = tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0002}"
    shutil.copyfile(migration_file, migration_cached)
    setup_test_db_mock = mocker.patch("django_migrations_ci.django.setup_test_db")
    cli(location=tmpdir)
    setup_test_db_mock.assert_not_called()
    _check_db(connections["default"])


def test_migrateci_cached_partial(mocker, tmpdir):
    """Apply one cached migration and setup after that."""
    connection = connections["default"]
    migration_file = Path(__file__).parent / f"dump/0001/{connection.vendor}.sql"
    migration_cached = tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0001}"
    shutil.copyfile(migration_file, migration_cached)
    load_spy = mocker.spy(django, "load")
    setup_test_db_spy = mocker.spy(django, "setup_test_db")
    cli(location=tmpdir)
    setup_test_db_spy.assert_called_once()
    load_spy.assert_called_once()
    assert load_spy.call_args[0][1] == migration_cached.basename
    _check_db(connections["default"])


def test_migrateci_location(tmpdir):
    cli(location=tmpdir)
    connection = connections["default"]
    _check_db(connection)
    migration_cached = tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0002}"
    assert migration_cached.exists()


@pytest.mark.parametrize("verbosity", [0, 1, 2, 3])
def test_migrateci_verbose(tmpdir, verbosity):
    cli(location=tmpdir, verbosity=verbosity)
    _check_db(connections["default"])


def test_migrateci_reuse_db(mocker, tmpdir):
    load_spy = mocker.spy(django, "load")
    cli(location=tmpdir, reuse_db=True)
    load_spy.assert_not_called()


def test_checksum(capsys, mocker, tmpdir):
    cli(location=tmpdir, checksum=True)
    result = capsys.readouterr()
    assert result.out.strip() == CHECKSUM_0002
    assert not result.err


class StorageSpy(FileSystemStorage):
    initialized_with: ClassVar[list[str]] = []

    def __init__(self, location):
        super().__init__(location)
        self.initialized_with.append(location)


def test_default_location(monkeypatch, tmpdir):
    # Not the home of who runs the tests, where a cache of another run can be.
    monkeypatch.setenv("HOME", str(tmpdir))
    cli(storage="tests.test_migrateci_command.StorageSpy")
    assert StorageSpy.initialized_with[0] == str(tmpdir / ".migrateci")
    assert any((tmpdir / ".migrateci").listdir())


@pytest.mark.parametrize("location", [None, "other"])
def test_storages_alias(tmpdir, location):
    storages = {
        **settings.STORAGES,
        "migrateci": {
            "BACKEND": "tests.test_migrateci_command.StorageSpy",
            "OPTIONS": {"location": str(tmpdir / "cache")},
        },
    }
    if location:
        location = str(tmpdir / location)
    with override_settings(STORAGES=storages):
        cli(storage="migrateci", location=location)
    expected_location = location or str(tmpdir / "cache")
    assert StorageSpy.initialized_with[-1] == expected_location
    assert any(Path(expected_location).glob("migrateci-*"))


def test_recreate_db(tmpdir):
    # Create database.
    cli(location=tmpdir)

    # Add some new data to it.
    connection = connections["default"]
    with django.test_db(connection):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO testapp_bus VALUES (2, 'Hogwarts knight bus');")

    # Recreate database.
    cli(location=tmpdir)

    # New data is not here.
    _check_db(connection)


def test_dump_and_load_many_rows(tmpdir):
    cli(location=tmpdir)

    connection = connections["default"]
    new_data = [
        (2, "Hogwarts knight bus"),
        (3, "It's a\n\\restrict bus"),
        (4, "Ônibus"),
    ]
    with django.test_db(connection):
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO testapp_bus VALUES (%s, %s)", new_data)
        # Replace the cache with a dump of these rows.
        cached_file = f"migrateci-{connection.vendor}-default-{CHECKSUM_0002}"
        django.dump(connection, cached_file, FileSystemStorage(location=str(tmpdir)))

    # Recreate the database from the cache.
    cli(location=tmpdir)

    _check_db(connection, new_data=new_data)


def test_reuse_db(tmpdir):
    # Create database.
    cli(location=tmpdir)

    connection = connections["default"]
    with django.test_db(connection):
        with connection.cursor() as cursor:
            # Add some new data to it.
            cursor.execute("INSERT INTO testapp_bus VALUES (2, 'Hogwarts knight bus');")

    # Reuse database.
    cli(location=tmpdir, reuse_db=True)

    # New data is here.
    _check_db(connection, new_data=[(2, "Hogwarts knight bus")])
