import functools
import hashlib
import importlib
import itertools
import logging
import os
import re
import shutil
import tempfile
from contextlib import contextmanager

from django.conf import settings
from django.db import connections
from django.db.migrations.loader import MigrationLoader
from django.test.utils import setup_databases

logger = logging.getLogger(__name__)


def _get_db_backend(connection):
    vendor_map = {
        "mysql": "django_migrations_ci.backends.mysql",
        "oracle": "django_migrations_ci.backends.oracle",  # pragma: no mutate
        "postgresql": "django_migrations_ci.backends.postgresql",
        "sqlite": "django_migrations_ci.backends.sqlite",
    }
    return importlib.import_module(vendor_map[connection.vendor])


def create_test_db(connection, *, keepdb=False, verbosity):
    backend = _get_db_backend(connection)
    test_database_name = connection.creation._get_test_db_name()
    database_created = not keepdb or not backend.database_exists(
        connection, test_database_name
    )
    database_name = connection.creation._create_test_db(
        verbosity=verbosity,
        autoclobber=True,
        keepdb=keepdb,
    )
    if connection.vendor == "oracle":  # pragma: no mutate block
        backend.restore_user(connection)
    return database_name, database_created


def get_unique_connections():
    return [
        connection
        for connection in connections.all()
        # Django fills TEST and its MIRROR for every database.
        if not connection.settings_dict["TEST"]["MIRROR"]
    ]


def setup_test_db(*, verbosity):
    # Based on https://github.com/django/django/blob/d62563cbb194c420f242bfced52b37d6638e67c6/django/test/runner.py#L1051-L1054
    unique_connections = get_unique_connections()
    database_names = {
        connection.alias: connection.settings_dict["NAME"]
        for connection in unique_connections
    }
    setup_databases(
        verbosity=verbosity,
        # Django only asks before it drops a database, and with keepdb it
        # drops none.
        interactive=False,  # pragma: no mutate
        keepdb=True,
        # Django reads every row of the database to memory here, for tests that
        # run in this process to roll back to. No tests run in this process.
        serialized_aliases=[],
    )

    # Django setup_databases change original settings and don't care about it
    # because it run the setup only one time and other parts of testing understand that.
    for connection in unique_connections:
        _use_database(connection, database_names[connection.alias])
        if connection.vendor == "oracle":  # pragma: no mutate block
            _get_db_backend(connection).restore_user(connection)


def clone_test_db(connection, parallel, is_pytest=False, *, verbosity):
    backend = _get_db_backend(connection)
    creation = connection.creation
    own_copy = connection.vendor == "mysql" and backend.has_gtids(connection)
    if own_copy:
        # Django clones a database with a copy that fails on a server with
        # GTIDs, see backend.copy.
        creation._clone_db = functools.partial(backend.copy, connection)
    try:
        _clone_test_db(connection, parallel, is_pytest, verbosity=verbosity)
    finally:
        if own_copy:
            # Back to the method of Django.
            del creation._clone_db


def _clone_test_db(connection, parallel, is_pytest, *, verbosity):
    for index in range(parallel):
        if is_pytest:
            # pytest-django use test_db_gwN, from 0 to N-1.
            # e.g. test_db_gw0, test_db_gw1, ...
            # https://github.com/pytest-dev/pytest-django/blob/e0c77b391ea54c3b8d6ffbb593aa25188a0ce7e9/pytest_django/fixtures.py#L61
            suffix = f"gw{index}"
        else:
            # Django use test_db_N, from 1 to N.
            # e.g. test_db_1, test_db_2, ...
            suffix = f"{index + 1}"

        # Without keepdb: a clone of another run is replaced.
        connection.creation.clone_test_db(suffix=suffix, verbosity=verbosity)

        if connection.vendor == "sqlite":
            settings_dict = connection.creation.get_test_db_clone_settings(suffix)
            django_db_name = settings_dict["NAME"]
            if is_pytest and "." in django_db_name:
                # Move db_gw0.sqlite3 to db.sqlite3_gw0.
                os.rename(django_db_name, _fix_sqlite_pytest_suffix(django_db_name))


def _fix_sqlite_pytest_suffix(db_name):
    # Django clone_test_db create file db_gw0.sqlite3, but pytest-django
    # expects db.sqlite3_gw0. Lets rename the file.
    return re.sub(r"(_gw\d+)\.(.+)$", r".\2\1", str(db_name))


@contextmanager
def test_db(connection, suffix=""):  # noqa: PT028
    if connection.vendor == "oracle":
        # Oracle test databases are users in the same database.
        with _get_db_backend(connection).test_user(connection):
            yield
        return

    # Django clone_test_db trust setup_databases already changed original settings,
    # so I have to do that here.
    db_name = connection.settings_dict["NAME"]
    _use_database(connection, _test_db_name(connection, suffix))
    try:
        yield
    finally:
        _use_database(connection, db_name)


def _test_db_name(connection, suffix):
    """Return the name of the test database, or of a clone of it."""
    # TEST["NAME"] of the settings, or the name Django makes when it isn't set.
    test_db_name = connection.creation._get_test_db_name()
    if suffix:
        if connection.vendor == "sqlite":
            test_db_name = _transform_sqlite_db_name(test_db_name, suffix=suffix)
        else:
            test_db_name += f"_{suffix}"
    return test_db_name


def _use_database(connection, name):
    """Make the next query of the connection go to another database."""
    # In both, as Django does when it creates a test database. They are the
    # same dict, unless the project replaced its settings after the connection
    # was made.
    for settings_dict in (
        settings.DATABASES[connection.alias],
        connection.settings_dict,
    ):
        settings_dict["NAME"] = name
    connection.close()


def _transform_sqlite_db_name(db_name, *, suffix):
    if suffix:
        # The name Django clone_test_db gives: db.sqlite3 to db_1.sqlite3,
        # with the same os.path.splitext.
        root, ext = os.path.splitext(db_name)  # noqa: PTH122
        db_name = f"{root}_{suffix}{ext}"
    # pytest-django names: db_gw1.sqlite3 to db.sqlite3_gw1.
    return _fix_sqlite_pytest_suffix(db_name)


def load(connection, input_file, storage, *, verbosity):
    if verbosity:
        db_name = connection.settings_dict["NAME"]
        logger.info(f"Load {input_file} to {db_name}")
    backend = _get_db_backend(connection)
    # As bytes, which is how a storage opens a file when not told how.
    with storage.open(input_file) as f:
        if connection.vendor == "mysql":
            # Its own client reads the file.
            backend.load(connection, f)
            return
        content = f.read()
    if connection.vendor == "sqlite":
        # A copy of the database file, not text.
        backend.load(connection, content)
        return

    sql = content.decode()
    if connection.vendor == "oracle":  # pragma: no mutate block
        backend.load(connection, sql)
        return

    with connection.cursor() as cursor:
        cursor.execute(backend.loadable_sql(connection, sql))
    # The script of pg_dump empties the search_path of the session, and then no
    # table is found by its name.
    connection.close()


def dump(connection, output_file, storage, *, verbosity):
    if verbosity:
        db_name = connection.settings_dict["NAME"]
        logger.info(f"Dump {db_name} to {output_file}.")

    backend = _get_db_backend(connection)

    # Dump to a temp file because backends expect a filename instead of a file object.
    with tempfile.NamedTemporaryFile(prefix="migrateci", suffix=".sql") as tmp_sql_fp:
        backend.dump(connection, tmp_sql_fp.name)
        tmp_sql_fp.flush()

        # Copy it to the storage in chunks.
        with (
            open(tmp_sql_fp.name, "rb") as input_fp,
            storage.open(output_file, "wb") as output_fp,
        ):
            shutil.copyfileobj(input_fp, output_fp)


def hash_files(depth=0):
    """Generate checksums based on migrations graph.

    Yield many checksums first based on all migrations, after that it tries to
    remove `depth` migrations per app.
    """
    loader = MigrationLoader(None, ignore_no_migrations=True)
    nodes = loader.graph.leaf_nodes()
    plan = loader.graph._generate_plan(nodes, at_end=True)

    checksums = {}
    for app_label, migration_name in plan:
        migration = loader.get_migration(app_label, migration_name)
        module = importlib.import_module(migration.__module__)
        filename = module.__file__

        # Calculate checksum for each migration to limit memory usage.
        with open(filename, "rb") as f:
            checksum = hashlib.md5(f.read(), usedforsecurity=False).hexdigest()

        app_checksums = checksums.setdefault(app_label, [])
        app_checksums.append(checksum)

    for n in range(depth + 1):
        combinations = itertools.combinations_with_replacement(checksums, n)
        for apps_to_remove_migration in combinations:
            copy_checksums = checksums.copy()
            for app_label in apps_to_remove_migration:
                # Remove last migration from selected app.
                remaining_checksums = copy_checksums[app_label][:-1]
                copy_checksums[app_label] = remaining_checksums

            checksum = hashlib.md5(usedforsecurity=False)
            # Sort apps to be deterministic.
            # Django enforce migration dependencies ordering, but it is not
            # deterministic for migrations without direct dependency.
            for _, app_checksums in sorted(copy_checksums.items()):
                checksum.update("".join(app_checksums).encode())
            yield checksum.hexdigest()
