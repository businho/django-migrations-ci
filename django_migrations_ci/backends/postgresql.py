from django_migrations_ci import shell


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "pg_dump",
        options=["--no-owner", "--inserts", "-f", output_file],
    )


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        return connection.creation._database_exists(cursor, database_name)
