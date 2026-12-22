import tempfile

from django.db.backends.utils import strip_quotes

from django_migrations_ci import shell


def has_gtids(connection):
    """Return whether the server gives each transaction a global id (GTID).

    MySQL 9.7 does by default, and MySQL 8.4 doesn't. MariaDB has GTIDs of
    another kind and no such variable.
    """
    with connection.cursor() as cursor:
        cursor.execute("SHOW GLOBAL VARIABLES LIKE 'gtid_mode'")
        row = cursor.fetchone()
    return row is not None and row[1] != "OFF"


def _dump_parameters(connection, output_file):
    parameters = [
        f"--result-file={output_file}",
        # Binary values as hex: the bytes themselves aren't valid UTF-8.
        "--hex-blob",
    ]
    if has_gtids(connection):
        # mysqldump would also write the GTIDs of all the transactions of the
        # server, and the server refuses to load them. Loose, because the
        # mysqldump of MariaDB doesn't know the option and then only warns.
        parameters.append("--loose-set-gtid-purged=OFF")
    return parameters


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "mysqldump",
        parameters=_dump_parameters(connection, output_file),
    )


def load(connection, sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        # The script has many statements, and execute() only raises the error
        # of the first one. The error of another one comes with its result,
        # and Django discards what isn't read when it closes the cursor.
        while cursor.nextset():
            pass


def copy(connection, source_database_name, target_database_name):
    """Copy a database to an empty one of the same server.

    It is what Django does to clone a test database, also with mysqldump. On a
    server with GTIDs Django's copy fails, because it doesn't leave them out of
    the dump.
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
                *_dump_parameters(connection, f.name),
                # Not only the tables, as in Django's copy.
                "--routines",
                "--events",
            ],
            env,
        )
        # The mysql client, as in Django's copy: a script with a trigger or a
        # routine has commands of the client, which the server doesn't run.
        shell.exec(["mysql", *connection_args, target_database_name], env, stdin=f)


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
            [strip_quotes(database_name)],
        )
        return cursor.fetchone() is not None
