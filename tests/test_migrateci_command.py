import logging
import os
import re
import shutil
from pathlib import Path
from typing import ClassVar

import pytest
from django.conf import settings
from django.core.files.storage import FileSystemStorage, InMemoryStorage
from django.core.management import execute_from_command_line
from django.db import connections
from django.db.utils import OperationalError
from django.test import override_settings

from django_migrations_ci import django
from django_migrations_ci.management.commands import migrateci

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
    if verbosity is not None:
        args.append(f"-v{verbosity}")
    if depth is not None:
        args.append(f"--depth={depth}")
    if reuse_db:
        args.append("--reuse-db")
    if checksum:
        args.append("--checksum")

    execute_from_command_line(args)


def _test_db_name(connection):
    with django.test_db(connection):
        return connection.settings_dict["NAME"]


def _cached_file(connection, checksum=CHECKSUM_0002):
    return f"migrateci-{connection.vendor}-{connection.alias}-{checksum}"


def _printed_lines(capsys):
    printed = capsys.readouterr()
    return [*printed.out.splitlines(), *printed.err.splitlines()]


def _check_lines(lines, verbosity, expected):
    """Check that each line is there from its verbosity on, and not before."""
    for line_verbosity, line in expected:
        assert (line in lines) is (verbosity >= line_verbosity), line


def test_migrateci(tmpdir):
    cli(location=tmpdir)
    _check_db(connections["default"])


def test_migrateci_short_option_of_parallel(tmpdir):
    args = ["manage.py", "migrateci", "-n", "1", f"--location={tmpdir}"]
    if not connections["default"].features.can_clone_databases:
        with pytest.raises(SystemExit):
            execute_from_command_line(args)
        return
    execute_from_command_line(args)
    _check_db(connections["default"], suffix="1")


def test_migrateci_help(capsys):
    with pytest.raises(SystemExit):
        execute_from_command_line(["manage.py", "migrateci", "--help"])
    printed = capsys.readouterr().out
    for option in (
        "-n",
        "--parallel PARALLEL",
        "--pytest",
        "--location LOCATION",
        "--storage STORAGE_CLASS",
        "--depth DEPTH",
        "--reuse-db",
    ):
        assert option in printed
    assert re.search(
        r"^ +--checksum +Prints the current checksum and exits\.$",
        printed,
        re.MULTILINE,
    )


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
def test_migrateci_parallel_auto(mocker, tmpdir):
    mocker.patch.object(migrateci, "get_max_test_processes", return_value=2)
    cli(location=tmpdir, parallel="auto")
    connection = connections["default"]
    _check_db(connection, suffix="1")
    _check_db(connection, suffix="2")


@requires_clone
def test_migrateci_parallel_again_replaces_the_clones(tmpdir):
    cli(location=tmpdir, parallel=1)
    connection = connections["default"]
    with django.test_db(connection, suffix="1"):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO testapp_bus VALUES (2, 'Hogwarts knight bus');")

    cli(location=tmpdir, parallel=1)

    _check_db(connection, suffix="1")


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


def test_migrateci_depth(mocker, tmpdir):
    """With depth 0, a cache without the last migration isn't used."""
    connection = connections["default"]
    partial_cache = Path(__file__).parent / f"dump/0001/{connection.vendor}.sql"
    shutil.copyfile(partial_cache, tmpdir / _cached_file(connection, CHECKSUM_0001))
    load_spy = mocker.spy(django, "load")
    cli(location=tmpdir, depth=0)
    load_spy.assert_not_called()
    _check_db(connection)


def test_migrateci_cached_partial(capsys, mocker, tmpdir):
    """Apply one cached migration and setup after that."""
    connection = connections["default"]
    migration_file = Path(__file__).parent / f"dump/0001/{connection.vendor}.sql"
    migration_cached = tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0001}"
    shutil.copyfile(migration_file, migration_cached)
    load_spy = mocker.spy(django, "load")
    setup_test_db_spy = mocker.spy(django, "setup_test_db")
    # Django names the migrations it applies from verbosity 2 on.
    cli(location=tmpdir, verbosity=2)
    setup_test_db_spy.assert_called_once()
    load_spy.assert_called_once()
    assert load_spy.call_args[0][1] == migration_cached.basename
    _check_db(connections["default"])
    # Only the migration that the cache doesn't have.
    lines = _printed_lines(capsys)
    assert any("Applying testapp.0002_create_bus" in line for line in lines)
    assert not any("Applying testapp.0001_initial" in line for line in lines)


def test_migrateci_location(tmpdir):
    cli(location=tmpdir)
    connection = connections["default"]
    _check_db(connection)
    migration_cached = tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0002}"
    assert migration_cached.exists()


def test_migrateci_location_is_created(tmpdir):
    location = tmpdir / "not" / "there"
    cli(location=location)
    assert (location / _cached_file(connections["default"])).exists()


@pytest.mark.parametrize("verbosity", [0, 1, 2, 3])
def test_migrateci_verbose(capsys, tmpdir, verbosity):
    connection = connections["default"]
    db = _test_db_name(connection)
    storage_class = (
        "storage_class=<class 'django.core.files.storage.filesystem.FileSystemStorage'>"
    )
    current_checksum = f"current_checksum='{CHECKSUM_0002}'"

    cli(location=tmpdir, verbosity=verbosity)

    _check_db(connection)
    lines = _printed_lines(capsys)
    # The database is new: nothing was there to reuse.
    assert f"Reusing database {db}." not in lines
    _check_lines(
        lines,
        verbosity,
        [
            (1, f"Migrations current checksum is {CHECKSUM_0002}."),
            (1, "Database cache does not exist."),
            (1, f"Dump {db} to {_cached_file(connection)}."),
            (2, f"Using storage {storage_class} on location='{tmpdir}'."),
            (2, f"Migrations cache NOT found for checksum {CHECKSUM_0002}."),
            (2, f"Migrations cache NOT found for checksum {CHECKSUM_0001}."),
            (2, f"Setup test db from cached_checksum=None to {current_checksum}."),
            (3, "Files in storage: set()"),
        ],
    )
    # With 0, not even the commands of the dump tools.
    assert any("Running shell command" in line for line in lines) is (
        verbosity > 0 and connection.vendor in ("mysql", "postgresql")
    )


# The messages are the same for every database, and Oracle is the slowest.
not_on_oracle = pytest.mark.skipif(
    os.getenv("DATABASES_MODULE") == "oracle",
    reason="It is about what the command prints, not the database.",
)


@not_on_oracle
@pytest.mark.parametrize("verbosity", [0, 1, 2, 3])
def test_migrateci_verbose_with_a_cache(capsys, tmpdir, verbosity):
    connection = connections["default"]
    db = _test_db_name(connection)
    cached_file = _cached_file(connection)
    cli(location=tmpdir, verbosity=0)
    capsys.readouterr()

    cli(location=tmpdir, verbosity=verbosity)

    lines = _printed_lines(capsys)
    _check_lines(
        lines,
        verbosity,
        [
            (1, f"Migrations current checksum is {CHECKSUM_0002}."),
            (1, f"Migrations cache found with checksum {CHECKSUM_0002}."),
            (1, f"Load {cached_file} to {db}"),
            (3, f"Files in storage: {{'{cached_file}'}}"),
            (3, f"Calculated checksum {CHECKSUM_0001} not evaluated."),
        ],
    )
    for never in ("Database cache does not exist.", f"Reusing database {db}."):
        assert never not in lines
    assert not any(line.startswith(("Setup test db", "Dump ")) for line in lines)


@not_on_oracle
@pytest.mark.parametrize("verbosity", [1, 2])
def test_migrateci_verbose_with_reuse_db(capsys, tmpdir, verbosity):
    connection = connections["default"]
    db = _test_db_name(connection)
    cli(location=tmpdir, verbosity=0)
    capsys.readouterr()

    cli(location=tmpdir, verbosity=verbosity, reuse_db=True)

    lines = _printed_lines(capsys)
    _check_lines(lines, verbosity, [(2, f"Reusing database {db}.")])
    assert not any(line.startswith("Load ") for line in lines)


@requires_clone
@pytest.mark.parametrize("verbosity", [0, 1, 2])
def test_migrateci_verbose_with_parallel(capsys, tmpdir, verbosity):
    cli(location=tmpdir, verbosity=verbosity, parallel=1)
    lines = _printed_lines(capsys)
    _check_lines(lines, verbosity, [(2, "Clone test db for parallel=1.")])
    # What Django says when it clones a database.
    cloning = [line for line in lines if line.startswith("Cloning test database")]
    assert len(cloning) == (1 if verbosity else 0)


def test_migrateci_logs_each_message_once(capsys, tmpdir):
    cli(location=tmpdir)
    capsys.readouterr()
    # Again in the same process, as a test suite or a script does.
    cli(location=tmpdir)
    logged = capsys.readouterr().err
    assert logged.count("Migrations cache found with checksum") == 1


def test_migrateci_leaves_the_logging_of_the_project_alone(monkeypatch, tmpdir):
    root = logging.getLogger()
    # As a project that set nothing up, whatever the tests before left there.
    monkeypatch.setattr(root, "level", logging.WARNING)
    monkeypatch.setattr(root, "handlers", [])
    cli(location=tmpdir)
    assert root.level == logging.WARNING
    assert root.handlers == []


@pytest.mark.usefixtures("new_oracle_test_user")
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
    assert StorageSpy.initialized_with[-1] == str(tmpdir / ".migrateci")
    assert any((tmpdir / ".migrateci").listdir())


class MemoryStorageSpy(InMemoryStorage):
    """A storage that is not on the file system, as one of a cloud is not."""

    instances: ClassVar[list["MemoryStorageSpy"]] = []

    def __init__(self, location):
        super().__init__(location)
        self.initialized_with = location
        self.instances.append(self)


def test_storage_that_is_not_on_the_file_system(monkeypatch, tmpdir):
    monkeypatch.chdir(tmpdir)
    cli(storage="tests.test_migrateci_command.MemoryStorageSpy", location="a/cache")
    storage = MemoryStorageSpy.instances[-1]
    # The location is for the storage to read as it wants: it is not a
    # directory of this machine to make.
    assert storage.initialized_with == "a/cache"
    assert not (tmpdir / "a").exists()
    _, files = storage.listdir("")
    assert [name for name in files if name.startswith("migrateci-")]


def test_storages_alias_without_options(tmpdir):
    storages = {
        **settings.STORAGES,
        "migrateci": {"BACKEND": "tests.test_migrateci_command.StorageSpy"},
    }
    with override_settings(STORAGES=storages):
        cli(storage="migrateci", location=tmpdir)
    assert StorageSpy.initialized_with[-1] == str(tmpdir)
    assert any(Path(tmpdir).glob("migrateci-*"))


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


@pytest.mark.usefixtures("new_oracle_test_user")
def test_recreate_db(mocker, tmpdir):
    # It replaces the database without asking, as nobody is there to answer.
    mocker.patch("builtins.input", side_effect=AssertionError("It asked."))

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
        storage = FileSystemStorage(location=str(tmpdir))
        django.dump(connection, cached_file, storage, verbosity=0)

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
