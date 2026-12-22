"""The MIGRATECI_ settings of the README: each one is the default of an option."""

import shutil
from contextlib import contextmanager
from pathlib import Path

from django.db import connections
from django.test import override_settings
from django.utils.functional import empty

from django_migrations_ci import conf, django
from tests.test_migrateci_command import (
    CHECKSUM_0001,
    CHECKSUM_0002,
    StorageSpy,
    _check_db,
    cli,
    requires_clone,
)


@contextmanager
def migrateci_settings(**settings):
    """Set Django settings and make the lib read them, which it does only once."""
    with override_settings(**settings):
        conf.settings._wrapped = empty
        try:
            yield
        finally:
            conf.settings._wrapped = empty


def test_defaults():
    with migrateci_settings():
        assert conf.settings.location == ""
        assert conf.settings.depth == 1
        assert conf.settings.is_pytest is False
        assert conf.settings.parallel is None
        assert (
            conf.settings.storage_class == "django.core.files.storage.FileSystemStorage"
        )


def test_location(tmpdir):
    location = tmpdir / "cache"
    with migrateci_settings(MIGRATECI_LOCATION=str(location)):
        cli()
    vendor = connections["default"].vendor
    assert (location / f"migrateci-{vendor}-default-{CHECKSUM_0002}").exists()


def test_storage(tmpdir):
    with migrateci_settings(MIGRATECI_STORAGE="tests.test_settings.StorageSpy"):
        cli(location=tmpdir)
    assert StorageSpy.initialized_with[-1] == str(tmpdir)


def test_storage_not_set_is_the_default_storage_of_the_project(tmpdir):
    with migrateci_settings(MIGRATECI_STORAGE=None):
        cli(location=tmpdir)
    vendor = connections["default"].vendor
    assert (tmpdir / f"migrateci-{vendor}-default-{CHECKSUM_0002}").exists()


def test_depth(mocker, tmpdir):
    """With depth 0, a cache without the last migration isn't used."""
    connection = connections["default"]
    partial_cache = Path(__file__).parent / f"dump/0001/{connection.vendor}.sql"
    shutil.copyfile(
        partial_cache,
        tmpdir / f"migrateci-{connection.vendor}-default-{CHECKSUM_0001}",
    )
    load_spy = mocker.spy(django, "load")
    with migrateci_settings(MIGRATECI_DEPTH=0):
        cli(location=tmpdir)
    load_spy.assert_not_called()
    _check_db(connection)


@requires_clone
def test_parallel(tmpdir):
    with migrateci_settings(MIGRATECI_PARALLEL=1):
        cli(location=tmpdir)
    # The name Django gives to the database of its first test process.
    _check_db(connections["default"], suffix="1")


@requires_clone
def test_pytest(tmpdir):
    with migrateci_settings(MIGRATECI_PARALLEL=1, MIGRATECI_PYTEST=True):
        cli(location=tmpdir)
    # The name pytest-django gives to the database of its first worker.
    _check_db(connections["default"], suffix="gw0")
