import shutil
import tempfile

from django.db.backends.utils import strip_quotes

from django_migrations_ci import shell

# What mysqldump only writes when asked to, and where MySQL lists it.
CODE_OPTIONS = {
    "--routines": ("ROUTINES", "ROUTINE_SCHEMA"),
    "--events": ("EVENTS", "EVENT_SCHEMA"),
}

# The mysql client changes nothing in the script: it has no other command than
# DELIMITER, and its line ends stay as they are.
LOAD_PARAMETERS = ["--binary-mode"]


def has_gtids(connection):
    """Return whether the server gives each transaction a global id (GTID).

    MySQL 9.7 does by default, and MySQL 8.4 doesn't. MariaDB has GTIDs of
    another kind and no such variable.
    """
    with connection.cursor() as cursor:
        cursor.execute("SHOW GLOBAL VARIABLES LIKE 'gtid_mode'")
        row = cursor.fetchone()
    return row is not None and row[1] != "OFF"


def code_options(connection, database_name):
    """Return the mysqldump options for the routines and events of a database.

    Only for what the database has: a database with no events is dumped by a
    user that can't see events, and --events fails for that user.
    """
    options = []
    with connection.cursor() as cursor:
        for option, (table, schema_column) in CODE_OPTIONS.items():
            cursor.execute(
                f"SELECT 1 FROM information_schema.{table} "  # noqa: S608
                f"WHERE {schema_column} = %s LIMIT 1",
                [database_name],
            )
            if cursor.fetchone():
                options.append(option)
    return options


def _dump_parameters(connection, database_name, output_file):
    parameters = [
        f"--result-file={output_file}",
        # Binary values as hex: the bytes themselves aren't valid UTF-8.
        "--hex-blob",
        *code_options(connection, database_name),
    ]
    if has_gtids(connection):
        # mysqldump would also write the GTIDs of all the transactions of the
        # server, and the server refuses to load them. Loose, because the
        # mysqldump of MariaDB doesn't know the option and then only warns.
        parameters.append("--loose-set-gtid-purged=OFF")
    return parameters


def dump(connection, output_file):
    database_name = connection.settings_dict["NAME"]
    shell.exec_client(
        connection,
        "mysqldump",
        parameters=_dump_parameters(connection, database_name, output_file),
    )


def load(connection, dump_file):
    """Load a dump, a file open to read bytes, with the mysql client.

    A dump is a script for that client. Around a trigger, a routine or an
    event it has DELIMITER commands, which the server doesn't know.
    """
    # A file of this machine for the client to read: the storage can be remote.
    with tempfile.TemporaryFile(prefix="migrateci") as stdin:
        shutil.copyfileobj(dump_file, stdin)
        stdin.seek(0)
        shell.exec_client(
            connection,
            "mysql",
            parameters=LOAD_PARAMETERS,
            stdin=stdin,
        )


def copy(connection, source_database_name, target_database_name):
    """Copy a database to an empty one of the same server.

    It is what Django does to clone a test database, also with mysqldump and
    mysql. On a server with GTIDs Django's copy fails, because it doesn't leave
    them out of the dump.
    """
    args, env = connection.client.settings_to_cmd_args_env(
        connection.settings_dict,
        [],
    )
    # As Django does: the first one is the client, the last one the database.
    connection_args = args[1:-1]
    with tempfile.NamedTemporaryFile(prefix="migrateci", suffix=".sql") as f:
        shell.exec(
            [
                "mysqldump",
                *connection_args,
                source_database_name,
                *_dump_parameters(connection, source_database_name, f.name),
            ],
            env,
        )
        shell.exec(
            ["mysql", *connection_args, target_database_name, *LOAD_PARAMETERS],
            env,
            stdin=f,
        )


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
            [strip_quotes(database_name)],
        )
        return cursor.fetchone() is not None
