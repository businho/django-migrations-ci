from django_migrations_ci import shell

# The server_version_num of PostgreSQL 17, which added transaction_timeout.
TRANSACTION_TIMEOUT_VERSION = 170000


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "pg_dump",
        options=["--no-owner", "--inserts", "-f", output_file],
    )


def loadable_sql(connection, sql):
    """Remove from a pg_dump script what the server can't run."""
    lines = sql.splitlines()
    # psql meta-commands, like the \restrict from pg_dump 17.6+, aren't SQL.
    lines = [line for line in lines if not line.lstrip().startswith("\\")]
    if connection.pg_version < TRANSACTION_TIMEOUT_VERSION:
        # pg_dump 17+ sets transaction_timeout even when it dumps an older
        # server, which fails with "unrecognized configuration parameter".
        lines = [
            line for line in lines if not line.startswith("SET transaction_timeout ")
        ]
    return "\n".join(lines)


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        return connection.creation._database_exists(cursor, database_name)
