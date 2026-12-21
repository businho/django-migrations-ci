import re

from django_migrations_ci import shell

# The server_version_num of PostgreSQL 17, which added transaction_timeout.
TRANSACTION_TIMEOUT_VERSION = 170000

# The psql meta-command pg_dump 17.6+ writes before the SQL, with a random key.
# It ends the dump with \unrestrict and the same key.
RESTRICT_LINE = re.compile(r"\\restrict (\S+)")

# What pg_dump writes before the first object, besides blank lines.
HEADER_PREFIXES = ("--", "SET ", "SELECT pg_catalog.set_config(")


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "pg_dump",
        # INSERT statements, because a COPY can't run through a cursor, with
        # many rows each to load faster.
        options=["--no-owner", "--rows-per-insert=1000", "-f", output_file],
    )


def loadable_sql(connection, sql):
    """Remove from a pg_dump script what the server can't run.

    It only changes the header of the script and removes the meta-command that
    ends it. All the rest can be rows, where a line of a text value can look
    like anything, and must stay as it is.
    """
    # Not splitlines(): it also splits at the \r and other characters of a
    # value, and they would come back as \n.
    lines = sql.split("\n")
    old_server = connection.pg_version < TRANSACTION_TIMEOUT_VERSION

    header = []
    body = []
    unrestrict = None
    for index, line in enumerate(lines):
        restrict = RESTRICT_LINE.fullmatch(line)
        if restrict:
            # psql meta-commands aren't SQL.
            unrestrict = f"\\unrestrict {restrict[1]}"
        elif old_server and line.startswith("SET transaction_timeout "):
            # pg_dump 17+ sets transaction_timeout even when it dumps an older
            # server, which fails with "unrecognized configuration parameter".
            pass
        elif not line or line.startswith(HEADER_PREFIXES):
            header.append(line)
        else:
            body = lines[index:]
            break

    if unrestrict in body:
        # The last one: the key is random, so no value has a line like it.
        del body[len(body) - 1 - body[::-1].index(unrestrict)]
    return "\n".join([*header, *body])


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        return connection.creation._database_exists(cursor, database_name)
