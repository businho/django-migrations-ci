import re

from django_migrations_ci import shell

# The server_version_num of PostgreSQL 17, which added transaction_timeout.
TRANSACTION_TIMEOUT_VERSION = 170000

# The psql meta-commands pg_dump 17.6+ writes around the dump, with a random key.
RESTRICT_LINE = re.compile(r"\\(un)?restrict [A-Za-z0-9]+")


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "pg_dump",
        # INSERT statements, because a COPY can't run through a cursor, with
        # many rows each to load faster.
        options=["--no-owner", "--rows-per-insert=1000", "-f", output_file],
    )


def loadable_sql(connection, sql):
    """Remove from a pg_dump script what the server can't run."""
    lines = sql.splitlines()
    # psql meta-commands aren't SQL. Match whole lines: a line of a string
    # value can start with a backslash too.
    lines = [line for line in lines if not RESTRICT_LINE.fullmatch(line)]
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
