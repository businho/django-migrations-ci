import os


def dump(connection, output_file):
    # The Python sqlite3 module dumps the database itself: the sqlite3 command
    # line tool isn't needed.
    connection.ensure_connection()
    with open(output_file, "w", encoding="utf-8") as f:
        f.writelines(f"{line}\n" for line in connection.connection.iterdump())


def load(connection, sql):
    # The dump creates and fills the tables in name order, so a table can come
    # before the tables it references: with foreign keys on, its rows fail
    # with "no such table".
    with connection.constraint_checks_disabled(), connection.cursor() as cursor:
        # sqlite3 can't use execute() to run many statements, it fails with
        # sqlite3.Warning: You can only execute one statement at a time.
        cursor.executescript(sql)


def database_exists(connection, database_name):
    return os.access(database_name, os.F_OK)
