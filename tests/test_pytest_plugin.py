"""The pytest plugin, tested with pytest itself.

Most tests here make a small Django project and run pytest on it in another
process, with pytest-django and pytest-xdist like their users have them. The
project tells what happened in two files: its migration writes a line when it
runs, and each of its tests writes the database it used and the rows it found.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import sentinel

import django as djangoframework
import pytest
from django.db import connections

from django_migrations_ci import django, pytest_plugin
from tests.conftest import drop_all_test_databases
from tests.test_migrateci_command import requires_clone

pytest_plugins = ["pytester"]

REPOSITORY = Path(__file__).parent.parent

# The tests of the project, which all pass when its table is there.
PROJECT_TESTS = 6

PROJECT = {
    # The same databases as the tests of this repository.
    "project_settings": """
        from tests.testapp.settings import *

        INSTALLED_APPS = ["django_migrations_ci", "projectapp"]
    """,
    "projectapp/__init__": "",
    "projectapp/models": """
        from django.db import models


        class Thing(models.Model):
            name = models.CharField(max_length=30)
    """,
    "projectapp/migrations/__init__": "",
    "projectapp/migrations/0001_initial": """
        import os
        from pathlib import Path

        from django.db import migrations, models


        def write_a_row(apps, schema_editor):
            connection = schema_editor.connection
            Thing = apps.get_model("projectapp", "Thing")
            Thing.objects.using(connection.alias).create(name="from the migration")
            # Tell the test that the migrations ran, and where.
            with Path(os.environ["MIGRATIONS_LOG"]).open("a") as f:
                f.write(f"{connection.settings_dict['NAME']}\\n")


        class Migration(migrations.Migration):
            initial = True
            dependencies = []
            operations = [
                migrations.CreateModel(
                    "Thing",
                    fields=[
                        ("id", models.BigAutoField(primary_key=True)),
                        ("name", models.CharField(max_length=30)),
                    ],
                ),
                migrations.RunPython(write_a_row, migrations.RunPython.noop),
            ]
    """,
    "test_project": f"""
        import json
        import os
        from pathlib import Path

        import pytest
        from django.db import connection

        from projectapp.models import Thing


        @pytest.mark.django_db
        @pytest.mark.parametrize("number", range({PROJECT_TESTS}))
        def test_the_table_is_there(number):
            rows = [thing.name for thing in Thing.objects.order_by("id")]
            # Tell the test which database this is and what it has.
            with Path(os.environ["TESTS_LOG"]).open("a") as f:
                f.write(json.dumps([str(connection.settings_dict["NAME"]), rows]))
                f.write("\\n")
    """,
}

# What a project without pytest-django has to do by itself.
SETUP_DJANGO = """
    import django

    django.setup()
"""


@dataclass
class Run:
    """What a run of pytest on the project did."""

    # The databases where the migrations ran, one for each time.
    migrated: list
    # For each database that the tests used, the rows they found in it.
    tested: dict
    # All that pytest and migrateci wrote.
    output: str


class Project:
    def __init__(self, pytester, monkeypatch):
        self.pytester = pytester
        self.cache = pytester.path / "cache"
        self.migrations_log = pytester.path / "migrations.log"
        self.tests_log = pytester.path / "tests.log"
        pytester.makepyfile(**PROJECT)
        # Its own configuration, not one of a directory above.
        pytester.makefile(".ini", pytest="[pytest]\n")
        # The tests of this repository have their settings in the environment,
        # and pytest-django reads it before the configuration file.
        monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "project_settings")
        # For the settings that the project imports, and for migrateci.
        monkeypatch.setenv("PYTHONPATH", str(REPOSITORY))
        monkeypatch.setenv("MIGRATIONS_LOG", str(self.migrations_log))
        monkeypatch.setenv("TESTS_LOG", str(self.tests_log))

    def pytest(self, *args, passed=PROJECT_TESTS):
        """Run pytest on the project with a cache of its own, and check it passed."""
        migrations_before = len(_lines(self.migrations_log))
        self.tests_log.unlink(missing_ok=True)

        result = self.pytester.runpytest_subprocess(
            f"--migrateci-location={self.cache}",
            *args,
            timeout=600,
        )
        result.assert_outcomes(passed=passed)

        tested = {}
        for line in _lines(self.tests_log):
            database, rows = json.loads(line)
            # Every test of a database finds the same rows.
            assert tested.setdefault(database, rows) == rows
        return Run(
            migrated=_lines(self.migrations_log)[migrations_before:],
            tested=tested,
            output=result.stdout.str() + result.stderr.str(),
        )

    def cache_files(self):
        if not self.cache.exists():
            return []
        return sorted(path.name for path in self.cache.iterdir())


def _lines(path):
    return path.read_text().splitlines() if path.exists() else []


@pytest.fixture(autouse=True)
def setup_django():
    djangoframework.setup()


@pytest.fixture
def project(pytester, monkeypatch, new_oracle_test_user):
    pytest.importorskip("pytest_django")
    return Project(pytester, monkeypatch)


def database_name(suffix=""):
    """Return the name of the test database, or of one of its clones."""
    connection = connections["default"]
    with django.test_db(connection, suffix=suffix):
        return str(connection.settings_dict["NAME"])


def is_the_cache_of_one_database(files):
    """Return whether the files are one cache, of the database of these tests."""
    vendor = connections["default"].vendor
    return len(files) == 1 and files[0].startswith(f"migrateci-{vendor}-default-")


def rows():
    """Read the rows of the test database from here, not from the project."""
    connection = connections["default"]
    with django.test_db(connection), connection.cursor() as cursor:
        cursor.execute("SELECT name FROM projectapp_thing ORDER BY id")
        return [name for (name,) in cursor.fetchall()]


def add_row(name):
    connection = connections["default"]
    with django.test_db(connection), connection.cursor() as cursor:
        cursor.execute("INSERT INTO projectapp_thing (name) VALUES (%s)", [name])


# With and without the option of pytest-django to keep the database.
reuse_db_or_not = pytest.mark.parametrize(
    "options",
    [["--reuse-db"], []],
    ids=["reuse-db", "no-reuse-db"],
)

# Tests about the options of pytest, which are the same for every database.
# They don't run on Oracle, the slowest one. Some of them couldn't: they read
# the test database from here, and on Oracle each process gives a new password
# to the test user.
not_on_oracle = pytest.mark.skipif(
    os.getenv("DATABASES_MODULE") == "oracle",
    reason="It is about pytest, not the database.",
)


def test_without_the_option_the_plugin_does_nothing(project):
    """Check the project itself: pytest-django runs its migrations."""
    run = project.pytest()

    assert run.migrated == [database_name()]
    assert run.tested == {database_name(): ["from the migration"]}
    assert project.cache_files() == []


@reuse_db_or_not
def test_the_first_run_migrates_and_the_next_ones_load_the_cache(project, options):
    first = project.pytest("--migrateci", *options)
    # Once: pytest-django didn't make the database again.
    assert first.migrated == [database_name()]
    assert first.tested == {database_name(): ["from the migration"]}
    cache = project.cache_files()
    assert is_the_cache_of_one_database(cache)

    # A CI job starts like this: it has the cache and no database.
    drop_all_test_databases()

    second = project.pytest("--migrateci", *options)
    assert second.migrated == []
    assert second.tested == {database_name(): ["from the migration"]}
    assert project.cache_files() == cache


@requires_clone
@reuse_db_or_not
def test_each_xdist_worker_has_a_database_from_the_cache(project, options):
    pytest.importorskip("xdist")
    workers = {
        database_name("gw0"): ["from the migration"],
        database_name("gw1"): ["from the migration"],
    }

    first = project.pytest("--migrateci", "-n", "2", *options)
    # Once, and not in the database of a worker: they are copies.
    assert first.migrated == [database_name()]
    assert first.tested == workers

    drop_all_test_databases()

    second = project.pytest("--migrateci", "-n", "2", *options)
    assert second.migrated == []
    assert second.tested == workers

    # And once more, over the databases that the run before left.
    third = project.pytest("--migrateci", "-n", "2", *options)
    assert third.migrated == []
    assert third.tested == workers


@not_on_oracle
def test_reuse_db_keeps_the_database_and_create_db_replaces_it(project):
    name = database_name()
    project.pytest("--migrateci", "--reuse-db")
    add_row("added after the run")

    kept = project.pytest("--migrateci", "--reuse-db")
    assert kept.tested == {name: ["from the migration", "added after the run"]}

    replaced = project.pytest("--migrateci", "--reuse-db", "--create-db")
    assert replaced.tested == {name: ["from the migration"]}
    # The new database came from the cache.
    assert replaced.migrated == []


@not_on_oracle
def test_without_reuse_db_every_run_has_a_new_database(project):
    project.pytest("--migrateci")
    # The database stays after the run, as it was when migrateci made it.
    assert rows() == ["from the migration"]
    add_row("added after the run")

    run = project.pytest("--migrateci")
    assert run.tested == {database_name(): ["from the migration"]}
    assert run.migrated == []


@not_on_oracle
@pytest.mark.parametrize(
    "options,logs",
    [
        ([], False),
        (["-q"], False),
        (["-v"], True),
        (["-v", "--migrateci-verbose=0"], False),
        (["--migrateci-verbose=1"], True),
        (["-q", "--migrateci-verbose=1"], True),
    ],
)
def test_migrateci_says_what_it_does_when_asked(project, options, logs):
    run = project.pytest("--migrateci", "--reuse-db", *options)
    assert ("Migrations current checksum is" in run.output) is logs


@not_on_oracle
@pytest.mark.parametrize("installed", [True, False], ids=["unused", "not-installed"])
def test_without_pytest_django_it_makes_the_database(project, installed):
    """Nothing else is promised: the project has to use that database itself."""
    conftest = SETUP_DJANGO
    if not installed:
        conftest += """
    import sys

    sys.modules["pytest_django"] = None
"""
    project.pytester.makeconftest(conftest)
    # Without pytest-django, the tests of the project have no database.
    project.pytester.makepyfile(test_nothing="def test_nothing(): pass")

    run = project.pytest(
        "--migrateci",
        "-p",
        "no:django",
        "test_nothing.py",
        passed=1,
    )

    assert run.migrated == [database_name()]
    assert rows() == ["from the migration"]
    assert is_the_cache_of_one_database(project.cache_files())


# The tests from here run in this process: the ones above run the plugin in
# another process, where a tool that measures this one doesn't see it.

# pytest-django, when loaded, blocks the database of this process too.
IN_THIS_PROCESS = ["-p", "no:django"]


def test_options(pytester):
    config = pytester.parseconfig(
        *IN_THIS_PROCESS,
        "--migrateci",
        "--migrateci-location=there",
        "--migrateci-storage=a.Storage",
        "--migrateci-depth=2",
        "--migrateci-verbose=3",
    )
    assert config.option.migrateci is True
    assert config.option.migrateci_location == "there"
    assert config.option.migrateci_storage == "a.Storage"
    assert config.option.migrateci_depth == 2
    assert config.option.migrateci_verbose == 3


def test_options_not_given(pytester):
    config = pytester.parseconfig(*IN_THIS_PROCESS)
    assert config.option.migrateci is False
    assert config.option.migrateci_location is None
    assert config.option.migrateci_storage is None
    assert config.option.migrateci_depth is None
    assert config.option.migrateci_verbose is None


def test_options_are_in_the_help(pytester):
    result = pytester.runpytest_inprocess(*IN_THIS_PROCESS, "--help")
    result.stdout.fnmatch_lines(
        [
            "migrateci:",
            "*--migrateci * run migrateci before tests",
            "*--migrateci-location=MIGRATECI_LOCATION",
            "*--migrateci-storage=MIGRATECI_STORAGE",
            "*--migrateci-depth=MIGRATECI_DEPTH",
            "*--migrateci-verbose=MIGRATECI_VERBOSE",
        ]
    )


# The tests from here call the plugin with a config made here, to check each
# option it gives to the command. They don't run pytest.


@pytest.fixture
def config(mocker):
    # MagicMock, because the plugin reads config.stash[key] of pytest-django.
    return mocker.MagicMock(
        # Not a mock: it would have every option, also one that doesn't exist.
        option=SimpleNamespace(
            help=None,
            migrateci=True,
            migrateci_depth=None,
            migrateci_location=None,
            migrateci_storage=None,
            migrateci_verbose=None,
            numprocesses=None,
            verbose=1,
            create_db=False,
            reuse_db=True,
        ),
    )


@pytest.fixture
def call_comand_mock(mocker):
    return mocker.patch("django_migrations_ci.pytest_plugin.call_command")


@pytest.fixture
def pytest_xdist_worker(mocker):
    mocker.patch.dict(os.environ, {"PYTEST_XDIST_WORKER": "42"})


def test_pytest_configure(config, call_comand_mock):
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_with(
        "migrateci", pytest=True, verbosity=1, reuse_db=True
    )


def test_pytest_configure_unblocks_the_database_of_pytest_django(
    config, call_comand_mock, mocker
):
    pytest_django_plugin = pytest.importorskip("pytest_django.plugin")
    blocker = mocker.MagicMock()
    # Not a mock, which has a value for any key.
    config.stash = pytest.Stash()
    config.stash[pytest_django_plugin.blocking_manager_key] = blocker

    def during_the_command(*args, **kwargs):
        # pytest-django blocks the database outside of a test: the command
        # runs after the block is lifted and before it is back.
        blocker.unblock.return_value.__enter__.assert_called_once_with()
        blocker.unblock.return_value.__exit__.assert_not_called()

    call_comand_mock.side_effect = during_the_command
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_once()
    blocker.unblock.return_value.__exit__.assert_called_once()


def test_pytest_configure_with_pytest_django_before_4_7(
    config, call_comand_mock, mocker, monkeypatch
):
    # It kept what blocks the database in its module, not in the config.
    pytest_django_plugin = pytest.importorskip("pytest_django.plugin")
    blocker = mocker.MagicMock()
    monkeypatch.delattr(pytest_django_plugin, "blocking_manager_key")
    monkeypatch.setattr(
        pytest_django_plugin, "_blocking_manager", blocker, raising=False
    )

    def during_the_command(*args, **kwargs):
        blocker.unblock.return_value.__enter__.assert_called_once_with()
        blocker.unblock.return_value.__exit__.assert_not_called()

    call_comand_mock.side_effect = during_the_command
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_once()
    blocker.unblock.return_value.__exit__.assert_called_once()


def test_pytest_configure_all_options(config, call_comand_mock):
    config.option.numprocesses = 2
    config.option.verbose = 3
    config.option.migrateci_storage = sentinel.migrateci_storage
    config.option.migrateci_location = "foo"
    config.option.migrateci_depth = 3
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_with(
        "migrateci",
        pytest=True,
        storage_class=sentinel.migrateci_storage,
        location="foo",
        parallel=2,
        depth=3,
        verbosity=3,
        reuse_db=True,
    )


@pytest.mark.parametrize(
    "pytest_verbose,migrateci_verbose,verbosity",
    [
        # pytest -q is -1, and the command has nothing quieter than 0.
        (-1, None, 0),
        (0, None, 0),
        (2, None, 2),
        (2, 0, 0),
        (-1, 3, 3),
    ],
)
def test_pytest_configure_verbosity(
    config, call_comand_mock, pytest_verbose, migrateci_verbose, verbosity
):
    config.option.verbose = pytest_verbose
    config.option.migrateci_verbose = migrateci_verbose
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_with(
        "migrateci", pytest=True, verbosity=verbosity, reuse_db=True
    )


def test_pytest_configure_without_pytest_django_and_xdist(config, call_comand_mock):
    # No reuse_db and create_db, of pytest-django, and no numprocesses, of xdist.
    config.option = SimpleNamespace(
        help=None,
        migrateci=True,
        migrateci_depth=None,
        migrateci_location=None,
        migrateci_storage=None,
        migrateci_verbose=None,
        verbose=1,
    )
    pytest_plugin.pytest_configure(config)
    # A new database: nobody asked to keep the one of the run before.
    call_comand_mock.assert_called_with("migrateci", pytest=True, verbosity=1)


@pytest.mark.parametrize(
    "reuse_db,create_db",
    [(False, False), (False, True), (True, True)],
)
def test_pytest_configure_makes_a_new_database(
    config, call_comand_mock, reuse_db, create_db
):
    config.option.reuse_db = reuse_db
    config.option.create_db = create_db
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_called_with("migrateci", pytest=True, verbosity=1)
    # pytest-django keeps the database that migrateci made.
    assert config.option.reuse_db is True
    assert config.option.create_db is False


def test_pytest_xdist_worker_do_not_execute_command(
    config, call_comand_mock, pytest_xdist_worker
):
    config.option.reuse_db = False
    config.option.create_db = True
    pytest_plugin.pytest_configure(config)
    call_comand_mock.assert_not_called()
    # The worker keeps its database too.
    assert config.option.reuse_db is True
    assert config.option.create_db is False
