import os
from contextlib import nullcontext

from django.core.management import call_command


def pytest_addoption(parser):
    group = parser.getgroup("migrateci")
    group.addoption(
        "--migrateci",
        action="store_true",
        help="run migrateci before tests",
    )
    group.addoption("--migrateci-location")
    group.addoption("--migrateci-storage")
    group.addoption("--migrateci-depth", type=int)
    group.addoption("--migrateci-verbose", type=int)


def _db_unblock(config):
    """Return what lets migrateci use the database, which pytest-django blocks."""
    try:
        from pytest_django import plugin  # noqa: PLC0415
    except ImportError:
        # Without pytest-django nothing blocks the database.
        return nullcontext

    try:
        return config.stash[plugin.blocking_manager_key].unblock
    except AttributeError:
        # pytest-django<4.7 doesn't have `blocking_manager_key` defined,
        # raising `AttributeError`.
        return plugin._blocking_manager.unblock
    except KeyError:
        # pytest-django is installed and not used: -p no:django.
        return nullcontext


def pytest_configure(config):
    if config.option.help or not config.option.migrateci:
        return

    # What the user asked with the options of pytest-django, which may not be
    # there: keep the database of the run before, or a new one.
    has_pytest_django = hasattr(config.option, "reuse_db")
    keep_db = (
        has_pytest_django and config.option.reuse_db and not config.option.create_db
    )

    # migrateci makes the databases, so pytest-django must keep them. With
    # another value in any of these two, it drops the database migrateci made
    # and runs all the migrations again.
    # It must be changed even inside the xdist worker.
    config.option.create_db = False
    config.option.reuse_db = True

    # I want to execute only on controller (without worker_id) to avoid multiple runs.
    # It also works without pytest-xdist.
    worker_id = os.environ.get("PYTEST_XDIST_WORKER")
    if worker_id is not None:
        return

    db_unblock = _db_unblock(config)

    verbosity = config.option.migrateci_verbose
    if verbosity is None:
        # pytest -q is -1, and the command has nothing quieter than 0.
        verbosity = max(config.option.verbose, 0)

    command_kwargs = {"pytest": True}

    # Option numprocesses is from pytest-xdist and doesn't exist if it is not installed.
    parallel = getattr(config.option, "numprocesses", None)
    if parallel:
        command_kwargs["parallel"] = parallel

    if keep_db:
        command_kwargs["reuse_db"] = True

    if config.option.migrateci_location:
        command_kwargs["location"] = config.option.migrateci_location
    if config.option.migrateci_storage:
        command_kwargs["storage_class"] = config.option.migrateci_storage
    if config.option.migrateci_depth is not None:
        command_kwargs["depth"] = config.option.migrateci_depth
    if verbosity is not None:
        command_kwargs["verbosity"] = verbosity

    with db_unblock():
        call_command("migrateci", **command_kwargs)
