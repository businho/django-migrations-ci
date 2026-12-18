import logging
from pathlib import Path

from django.conf import settings as django_settings
from django.core.files.storage import FileSystemStorage
from django.core.management.base import BaseCommand, CommandError
from django.test.runner import get_max_test_processes
from django.utils.module_loading import import_string

from django_migrations_ci import django
from django_migrations_ci.conf import settings

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("-n", "--parallel", default=settings.parallel)
        parser.add_argument(
            "--pytest",
            dest="is_pytest",
            action="store_true",
            default=settings.is_pytest,
        )
        parser.add_argument("--location", default=settings.location)
        parser.add_argument(
            "--storage",
            dest="storage_class",
            default=settings.storage_class,
        )
        parser.add_argument("--depth", type=int, default=settings.depth)
        parser.add_argument("--reuse-db", action="store_true", default=False)
        parser.add_argument(
            "--checksum",
            dest="only_print_checksum",
            action="store_true",
            default=False,
            help="Prints the current checksum and exits.",
        )

    def _setup_logging(self):
        lib_logger = logging.getLogger("django_migrations_ci")
        lib_logger.setLevel(logging.INFO)
        lib_logger.addHandler(logging.StreamHandler())

    def handle(
        self,
        *args,
        parallel,
        is_pytest,
        location,
        storage_class,
        depth,
        verbosity,
        reuse_db,
        only_print_checksum,
        **options,
    ):
        self._setup_logging()

        if parallel == "auto":
            parallel = get_max_test_processes()
        elif parallel is not None:
            parallel = int(parallel)

        storage_class, storage_options = _storage_config(storage_class, location)
        if verbosity >= 2:
            location = storage_options.get("location")
            logger.info(f"Using storage {storage_class=} on {location=}.")
        storage = storage_class(**storage_options)

        _, files = storage.listdir("")
        files = set(files)
        if verbosity >= 3:
            logger.info(f"Files in storage: {files}")

        unique_connections = django.get_unique_connections()

        if parallel:
            for connection in unique_connections:
                if not connection.features.can_clone_databases:
                    msg = (
                        f"Database {connection.alias} ({connection.vendor}) can't "
                        "be cloned to run tests in parallel."
                    )
                    raise CommandError(msg)

        current_checksum = None
        checksums = django.hash_files(depth)

        for cached_checksum in checksums:
            # If run with --checksum, print the current checksum and exit.
            if only_print_checksum:
                self.stdout.write(cached_checksum)
                return 0

            # Current checksum is the first result returned from hash_files.
            if current_checksum is None:
                current_checksum = cached_checksum
                if verbosity:
                    logger.info(f"Migrations current checksum is {current_checksum}.")

            cached_files = {
                connection.alias: _migration_filename(connection, cached_checksum)
                for connection in unique_connections
            }
            if all(f in files for f in cached_files.values()):
                if verbosity:
                    logger.info(
                        f"Migrations cache found with checksum {cached_checksum}.",
                    )
                if verbosity >= 3:
                    for other_checksum in checksums:
                        logger.info(
                            f"Calculated checksum {other_checksum} not evaluated.",
                        )
                break

            if verbosity >= 2:
                logger.info(
                    f"Migrations cache NOT found for checksum {cached_checksum}.",
                )

        else:
            cached_checksum = None
            cached_files = None
            if verbosity:
                logger.info("Database cache does not exist.")

        for connection in unique_connections:
            database_name, db_created = django.create_test_db(
                connection,
                verbosity=verbosity,
                keepdb=reuse_db,
            )
            if cached_files and db_created:
                cached_file = cached_files[connection.alias]
                with django.test_db(connection):
                    django.load(
                        connection,
                        cached_file,
                        storage,
                        verbosity=verbosity,
                    )
            elif verbosity >= 2:
                logger.info(f"Reusing database {database_name}.")

        if current_checksum != cached_checksum:
            if verbosity >= 2:
                logger.info(
                    f"Setup test db from {cached_checksum=} to {current_checksum=}.",
                )

            django.setup_test_db(verbosity=verbosity)
            for connection in unique_connections:
                current_file = _migration_filename(connection, current_checksum)
                with django.test_db(connection):
                    django.dump(connection, current_file, storage, verbosity=verbosity)

        if parallel:
            if verbosity >= 2:
                logger.info(f"Clone test db for {parallel=}.")
            for connection in unique_connections:
                with django.test_db(connection):
                    django.clone_test_db(
                        connection=connection,
                        parallel=parallel,
                        is_pytest=is_pytest,
                        verbosity=verbosity,
                    )
        return 0


def _migration_filename(connection, checksum):
    return f"migrateci-{connection.vendor}-{connection.alias}-{checksum}"


def _storage_config(storage, location):
    """Return the storage class and its options.

    `storage` is a key of the STORAGES setting or the path of a storage class.
    """
    storage = storage or "default"
    if storage in django_settings.STORAGES:
        config = django_settings.STORAGES[storage]
        storage_class = import_string(config["BACKEND"])
        options = dict(config.get("OPTIONS", {}))
        if location:
            options["location"] = location
    else:
        storage_class = import_string(storage)
        options = {"location": location}

    if issubclass(storage_class, FileSystemStorage):
        location_path = Path(options.get("location") or "~/.migrateci").expanduser()
        location_path.mkdir(parents=True, exist_ok=True)
        options["location"] = str(location_path)

    return storage_class, options
