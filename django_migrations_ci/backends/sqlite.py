import os


def dump(connection, output_file):
    # The Python sqlite3 module dumps the database itself: the sqlite3 command
    # line tool isn't needed.
    connection.ensure_connection()
    with open(output_file, "w", encoding="utf-8") as f:
        f.writelines(f"{line}\n" for line in connection.connection.iterdump())


def database_exists(connection, database_name):
    return os.access(database_name, os.F_OK)
