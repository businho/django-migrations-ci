from django.db.backends.utils import strip_quotes

from django_migrations_ci import shell


def dump(connection, output_file):
    shell.exec_client(
        connection,
        "mysqldump",
        parameters=[
            f"--result-file={output_file}",
            # Binary values as hex: the bytes themselves aren't valid UTF-8.
            "--hex-blob",
        ],
    )


def database_exists(connection, database_name):
    with connection.creation._nodb_cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
            [strip_quotes(database_name)],
        )
        return cursor.fetchone() is not None
