"""Oracle backend.

Oracle doesn't have a client tool to dump a schema as SQL, like pg_dump or
mysqldump. The schema DDL comes from DBMS_METADATA and the data from queries.

The dump is a JSON Lines file with one statement per line. Statements with
rows are executed with `executemany`, binding the rows. Binds don't have SQL
literals limits, like 4000 bytes strings, and keep values exact.

Oracle test databases are users (schemas), so the dump and load run connected
as the test user.
"""

import decimal
import itertools
import json
import re
from contextlib import contextmanager

from django.conf import settings

BATCH_SIZE = 500

# Other object types make the dump fail, instead of caching an incomplete
# database.
SUPPORTED_OBJECT_TYPES = {
    "FUNCTION",
    "INDEX",
    "INDEX PARTITION",
    "INDEX SUBPARTITION",
    "LOB",
    "LOB PARTITION",
    "LOB SUBPARTITION",
    "PACKAGE",
    "PACKAGE BODY",
    "PROCEDURE",
    "SEQUENCE",
    "SYNONYM",
    "TABLE",
    "TABLE PARTITION",
    "TABLE SUBPARTITION",
    "TRIGGER",
    "TYPE",
    "TYPE BODY",
    "VIEW",
}

# PL/SQL object types to DBMS_METADATA object types, specs before bodies.
PLSQL_OBJECT_TYPES = {
    "TYPE": "TYPE_SPEC",
    "PACKAGE": "PACKAGE_SPEC",
    "FUNCTION": "FUNCTION",
    "PROCEDURE": "PROCEDURE",
    "TYPE BODY": "TYPE_BODY",
    "PACKAGE BODY": "PACKAGE_BODY",
}

# Column data types, without precision, to how their values are dumped.
KINDS = {
    "BINARY_DOUBLE": "float",
    "BINARY_FLOAT": "float",
    "BLOB": "blob",
    "BOOLEAN": "boolean",
    "CHAR": "text",
    "CLOB": "clob",
    "DATE": "date",
    "FLOAT": "number",
    "INTERVAL DAY TO SECOND": "interval_ds",
    "INTERVAL YEAR TO MONTH": "interval_ym",
    "JSON": "json",
    "NCHAR": "text",
    "NCLOB": "nclob",
    "NUMBER": "number",
    "NVARCHAR2": "text",
    "RAW": "raw",
    "TIMESTAMP": "timestamp",
    "TIMESTAMP WITH LOCAL TIME ZONE": "timestamp_tz",
    "TIMESTAMP WITH TIME ZONE": "timestamp_tz",
    "VARCHAR2": "text",
}

# Values without an exact Python type are dumped as text and converted back
# when loaded. python-oracledb fetches columns with IS JSON constraints, like
# Django JSONField, as dicts, so text and LOBs are converted to keep the text.
# Intervals are added to zero to normalize the ones stored with mixed signs,
# like python-oracledb binds timedelta(days=-1, seconds=1), because TO_CHAR
# formats them wrong.
SELECT_EXPRESSIONS = {
    "blob": "TO_BLOB({})",
    "clob": "TO_CLOB({})",
    "date": "TO_CHAR({}, 'SYYYY-MM-DD HH24:MI:SS')",
    "interval_ds": "TO_CHAR({} + INTERVAL '0' SECOND)",
    "interval_ym": "TO_CHAR({} + INTERVAL '0' MONTH)",
    "json": "JSON_SERIALIZE({} RETURNING CLOB)",
    "nclob": "TO_NCLOB({})",
    "number": "TO_CHAR({}, 'TM9', 'NLS_NUMERIC_CHARACTERS=''.,''')",
    "text": "{} || ''",
    "timestamp": "TO_CHAR({}, 'SYYYY-MM-DD HH24:MI:SS.FF9')",
    "timestamp_tz": "TO_CHAR({}, 'SYYYY-MM-DD HH24:MI:SS.FF9 TZR')",
}
BIND_EXPRESSIONS = {
    "date": "TO_DATE({}, 'SYYYY-MM-DD HH24:MI:SS')",
    "interval_ds": "TO_DSINTERVAL({})",
    "interval_ym": "TO_YMINTERVAL({})",
    "json": "JSON({})",
    "timestamp": "TO_TIMESTAMP({}, 'SYYYY-MM-DD HH24:MI:SS.FF9')",
    "timestamp_tz": "TO_TIMESTAMP_TZ({}, 'SYYYY-MM-DD HH24:MI:SS.FF9 TZR')",
}
# Bind LOBs as LOBs, to keep empty LOBs different from nulls, and floats as
# BINARY_DOUBLE, because NUMBER can't store NaN and infinity.
INPUT_SIZES = {
    "blob": "DB_TYPE_BLOB",
    "clob": "DB_TYPE_CLOB",
    "float": "DB_TYPE_BINARY_DOUBLE",
    "json": "DB_TYPE_CLOB",
    "nclob": "DB_TYPE_NCLOB",
}
# The bytes of the longest text of a JSON value that is bound as a text: a
# longer one is a temporary LOB. The text is a bind of the JSON function, which
# takes 32767 bytes (ORA-01461 for more).
MAX_JSON_TEXT = 32767
# python-oracledb 26 binds empty LOBs as nulls, so they are created in SQL.
EMPTY_LOB_EXPRESSIONS = {
    "blob": "COALESCE(TO_BLOB({}), EMPTY_BLOB())",
    "clob": "COALESCE(TO_CLOB({}), EMPTY_CLOB())",
    "nclob": "COALESCE(TO_NCLOB({}), TO_NCLOB(EMPTY_CLOB()))",
}

# A value of the JSON type can have a type that JSON text has not, such as a
# date or a double. Its text has a string or a number in that place, and that
# is what Oracle reads from it. Its extended text has an object, like
# {"$oracleDate": "2020-02-29T00:00:00"}, and Oracle reads the date from it
# when it reads the text as extended.
#
# True when the text of a JSON value keeps it: Oracle reads the same value from
# it, with the same types. What says it is the extended text of each of the two
# values, read as a text with no types. JSON_EQUAL of the two values themselves
# doesn't: for it a double is the same as a number of that size. JSON_EQUAL and
# not a comparison of texts: Oracle can give the keys of an object in another
# order when it reads the object from a text, and it is the same value. With
# ERROR ON ERROR a comparison that fails is an error. Without it, it is false:
# Oracle 21c says so of two texts that are only a scalar, like a number, which
# it doesn't compare (ORA-40441). What is known to fail here is not the
# comparison: Oracle doesn't read its own text of an object with two keys that
# are no Unicode text (ORA-40444), and that stops the dump too.
#
# The comparison is of what Oracle reads from its two texts. A string that is
# no Unicode text, like half of a surrogate pair, is U+FFFD in both of them, so
# it is kept for this query and is not after a load.
#
# It has a cost. For each value Oracle writes three texts and reads them, in
# the check of the column and again in the query of its rows.
JSON_TEXT_KEEPS = (
    "JSON_EQUAL(JSON(JSON_SERIALIZE({0} RETURNING CLOB EXTENDED)), "
    "JSON(JSON_SERIALIZE(JSON(JSON_SERIALIZE({0} RETURNING CLOB)) "
    "RETURNING CLOB EXTENDED)) ERROR ON ERROR)"
)
# The extended text of a JSON value that its text doesn't keep, and null for
# the others. A load reads it with EXTENDED_JSON.
EXTENDED_TEXT = (
    "CASE WHEN NOT " + JSON_TEXT_KEEPS + " "
    "THEN JSON_SERIALIZE({0} RETURNING CLOB EXTENDED) END"
)
EXTENDED_JSON = "JSON({} EXTENDED)"
# How many values of a JSON column are kept by none of the two texts, and the
# row of one of them. In an extended text Oracle reads every object of the
# extended form as a value of its type, also one that is an object in the
# table, like the {"$oid": "..."} of the Extended JSON of MongoDB. So a value
# with a date and such an object is another value after a load. And Oracle
# doesn't read some values back from its own extended text, like a vector of
# bits, some vectors of 64 bit floats or a negative zero. JSON_EQUAL has the
# values and not their texts: for Oracle 21c a text with only a date or a
# number is no JSON there. The ROWID of an index-organized table is no ROWID
# for ROWIDTOCHAR.
JSON_CHANGED = """
    SELECT COUNT(*), MIN('' || ROWID) FROM "{table}"
    WHERE NOT {text_keeps} AND NOT JSON_EQUAL(
        {column}, JSON(JSON_SERIALIZE({column} RETURNING CLOB EXTENDED) EXTENDED)
        ERROR ON ERROR
    )
"""

# The test user of Django, for a cursor of Django.
USERS = "SELECT 1 FROM all_users WHERE username = %s"

# Dropped objects stay in the recycle bin, with other names.
OBJECTS = """
    SELECT object_type, object_name FROM user_objects
    WHERE object_name NOT LIKE 'BIN$%' ORDER BY object_type, object_name
"""
# The sequences of identity columns are created with their tables.
SEQUENCES = """
    SELECT object_name FROM user_objects
    WHERE object_type = 'SEQUENCE' AND generated = 'N'
"""
# Nested, IOT overflow and secondary tables are created with their parents.
TABLES = """
    SELECT table_name FROM user_tables
    WHERE nested = 'NO' AND secondary = 'N' AND dropped = 'NO'
      AND (iot_type IS NULL OR iot_type = 'IOT')
"""
# Indexes of primary keys and unique constraints are created with the tables.
INDEXES = f"""
    SELECT index_name FROM user_indexes i
    WHERE index_type NOT IN ('LOB', 'IOT - TOP') AND table_name IN ({TABLES})
      AND NOT EXISTS (
        SELECT 1 FROM user_constraints c
        WHERE c.index_name = i.index_name AND c.constraint_type IN ('P', 'U')
      )
"""
FOREIGN_KEYS = f"""
    SELECT constraint_name FROM user_constraints
    WHERE constraint_type = 'R' AND table_name IN ({TABLES})
"""
COLUMNS = f"""
    SELECT table_name, column_name, data_type FROM user_tab_cols
    WHERE table_name IN ({TABLES})
      AND virtual_column = 'NO' AND user_generated = 'YES'
    ORDER BY table_name, internal_column_id
"""
PRIMARY_KEYS = """
    SELECT c.table_name, cc.column_name FROM user_constraints c
    JOIN user_cons_columns cc ON cc.constraint_name = c.constraint_name
    WHERE c.constraint_type = 'P'
    ORDER BY c.table_name, cc.position
"""
SYNONYMS = "SELECT synonym_name FROM user_synonyms"
# The objects of one of the PLSQL_OBJECT_TYPES.
PLSQL_OBJECTS = """
    SELECT object_name FROM user_objects
    WHERE object_type = '{}' AND generated = 'N'
"""
VIEWS = "SELECT view_name FROM user_views"
# What each object of the schema needs to compile, each one a name and a type.
# A view with a foreign key needs what the key refers to: that is from the
# constraints, because Oracle takes it out of the dependencies when the view
# compiles again. Only a foreign key refers to another constraint. What it
# refers to is named a view here also when it is a table, which needs no place
# among the views.
DEPENDENCIES = f"""
    SELECT name, type, referenced_name, referenced_type FROM user_dependencies
    WHERE referenced_owner = USER
    UNION ALL
    SELECT c.table_name, 'VIEW', r.table_name, 'VIEW'
    FROM user_constraints c
    JOIN user_constraints r
        ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
    WHERE c.table_name IN ({VIEWS})
"""
TRIGGERS = """
    SELECT trigger_name FROM user_triggers WHERE trigger_name NOT LIKE 'BIN$%'
"""
TABLE_COMMENTS = f"""
    SELECT table_name, comments FROM user_tab_comments
    WHERE comments IS NOT NULL AND table_name IN ({TABLES} UNION {VIEWS})
    ORDER BY table_name
"""
COLUMN_COMMENTS = f"""
    SELECT table_name, column_name, comments FROM user_col_comments
    WHERE comments IS NOT NULL AND table_name IN ({TABLES} UNION {VIEWS})
    ORDER BY table_name, column_name
"""
IDENTITY_COLUMNS = f"""
    SELECT i.table_name, i.column_name, i.generation_type, c.default_on_null,
           i.sequence_name, s.last_number, s.min_value, s.increment_by,
           s.cycle_flag
    FROM user_tab_identity_cols i
    JOIN user_tab_cols c
      ON c.table_name = i.table_name AND c.column_name = i.column_name
    JOIN user_sequences s ON s.sequence_name = i.sequence_name
    WHERE i.table_name IN ({TABLES})
    ORDER BY i.table_name, i.column_name
"""

# An identity that takes the ids of the rows of a dump, while they are loaded.
BY_DEFAULT = ("BY DEFAULT", "NO")

# DDL of all objects of a type: the name of an object and a statement of it,
# for each statement, all of them ended by NUL characters. An object can have
# more than one statement, and not all of them have its name.
# One handle for all of them: a DBMS_METADATA.GET_DDL call for each object is
# slower.
FETCH_DDL = """
DECLARE
    handle NUMBER;
    transform NUMBER;
    ddls sys.ku$_ddls;
BEGIN
    handle := DBMS_METADATA.OPEN(:object_type);
    DBMS_METADATA.SET_FILTER(handle, 'NAME_EXPR', :name_expr);
    -- A fetch gives the statements of one object: where an object ends.
    DBMS_METADATA.SET_COUNT(handle, 1);
    DBMS_METADATA.SET_PARSE_ITEM(handle, 'NAME');
    transform := DBMS_METADATA.ADD_TRANSFORM(handle, 'DDL');
    DBMS_METADATA.SET_TRANSFORM_PARAM(transform, 'PRETTY', FALSE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(transform, 'SQLTERMINATOR', FALSE);
    DBMS_METADATA.SET_TRANSFORM_PARAM(transform, 'EMIT_SCHEMA', FALSE);
    IF :object_type IN ('TABLE', 'INDEX') THEN
        -- Create them in the test user default tablespace.
        DBMS_METADATA.SET_TRANSFORM_PARAM(
            transform, 'SEGMENT_ATTRIBUTES', FALSE
        );
    END IF;
    IF :object_type = 'TABLE' THEN
        -- Foreign keys are created after the data.
        DBMS_METADATA.SET_TRANSFORM_PARAM(transform, 'REF_CONSTRAINTS', FALSE);
    END IF;
    DBMS_LOB.CREATETEMPORARY(:statements, TRUE);
    LOOP
        ddls := DBMS_METADATA.FETCH_DDL(handle);
        EXIT WHEN ddls IS NULL;
        FOR i IN 1 .. ddls.COUNT LOOP
            -- The first statement of an object creates it, and has its name.
            DBMS_LOB.APPEND(
                :statements, TO_CLOB(ddls(1).parsedItems(1).value || CHR(0))
            );
            DBMS_LOB.APPEND(:statements, ddls(i).ddlText);
            DBMS_LOB.WRITEAPPEND(:statements, 1, CHR(0));
        END LOOP;
    END LOOP;
    DBMS_METADATA.CLOSE(handle);
END;
"""

# Objects created before their dependencies are invalid until compiled.
COMPILE_SCHEMA = """
BEGIN
    DBMS_UTILITY.COMPILE_SCHEMA(schema => USER, compile_all => FALSE);
END;
"""


def dump(connection, output_file):
    connection.ensure_connection()
    with (
        connection.connection.cursor() as cursor,
        open(output_file, "wb") as f,
    ):
        f.writelines(
            # JSON in ASCII: the same bytes in the encoding of any reader.
            json.dumps(entry).encode() + b"\n"
            # Database is python-oracledb, or cx_Oracle in Django 5.2 without it.
            for entry in _dump(cursor, connection.Database)
        )


def load(connection, content):
    connection.ensure_connection()
    for line in content.split("\n"):
        if not line:
            continue
        entry = json.loads(line)
        with connection.connection.cursor() as cursor:
            if "rows" not in entry:
                cursor.execute(entry["sql"])
                continue
            kinds = entry["binds"]
            input_sizes = [INPUT_SIZES.get(kind) for kind in kinds]
            rows = [
                [_decode(kind, value) for kind, value in zip(kinds, row, strict=True)]
                for row in entry["rows"]
            ]
            for batch in _batches(connection, kinds, rows):
                # Before each statement. The documentation of python-oracledb
                # doesn't say for how many statements the sizes are.
                cursor.setinputsizes(
                    *(
                        size and getattr(connection.Database, size)
                        for size in input_sizes
                    )
                )
                cursor.executemany(entry["sql"], batch)


def database_exists(connection, database_name):
    # The test database is the test user, database_name is the service name.
    username = connection.creation._test_database_user().upper()
    with connection.creation._maindb_connection.cursor() as cursor:
        cursor.execute(USERS, [username])
        return cursor.fetchone() is not None


@contextmanager
def test_user(connection):
    """Connect as the test user, like Django does when running tests."""
    creation = connection.creation
    user = creation._test_database_user()
    password = creation._test_database_passwd()
    saved = (connection.settings_dict["USER"], connection.settings_dict["PASSWORD"])
    _set_credentials(connection, user, password, saved=saved)
    try:
        yield
    finally:
        _set_credentials(connection, *saved)


def restore_user(connection):
    """Undo Django's switch to the test user, done when creating it.

    Django creates the test user with a random password when TEST["PASSWORD"]
    is not set, so it is saved there to connect again with `test_user`. A
    password that was set there is the one that Django used.
    """
    settings_dict = connection.settings_dict
    if "SAVED_USER" not in settings_dict:
        return
    for test_settings in (
        settings_dict["TEST"],
        settings.DATABASES[connection.alias]["TEST"],
    ):
        test_settings["PASSWORD"] = settings_dict["PASSWORD"]
    _set_credentials(
        connection,
        settings_dict["SAVED_USER"],
        settings_dict["SAVED_PASSWORD"],
    )


def _set_credentials(connection, user, password, saved=None):
    for settings_dict in (
        connection.settings_dict,
        settings.DATABASES[connection.alias],
    ):
        settings_dict["USER"] = user
        settings_dict["PASSWORD"] = password
        if saved:
            settings_dict["SAVED_USER"], settings_dict["SAVED_PASSWORD"] = saved
        else:
            settings_dict.pop("SAVED_USER", None)
            settings_dict.pop("SAVED_PASSWORD", None)
    connection.close()


def _dump(cursor, database):
    _check_object_types(cursor)
    # Before the DDL of the tables, which has where their identities start.
    identity_columns = _settle_identities(cursor)

    def ddl(object_type, names):
        return _fetch_ddl(cursor, database, object_type, names)

    yield from ddl("SEQUENCE", SEQUENCES)
    yield from ddl("TABLE", TABLES)

    # Like pg_dump, load the data before creating indexes and foreign keys,
    # so rows are inserted in any order and indexes are built once.
    primary_keys = _group_by_table(cursor, PRIMARY_KEYS)
    for table, columns in _group_by_table(cursor, COLUMNS).items():
        yield from _dump_rows(
            cursor,
            table,
            columns,
            [column for (column,) in primary_keys.get(table, [])],
            identity_columns.get(table, []),
        )

    yield from ddl("SYNONYM", SYNONYMS)
    compiled = []
    for object_type, metadata_object_type in PLSQL_OBJECT_TYPES.items():
        compiled += ddl(metadata_object_type, PLSQL_OBJECTS.format(object_type))
    # The constraints of a view are inside its statement. A foreign key needs
    # the view that it refers to, and that one to compile, when it is created.
    compiled += _fetch_ddl(cursor, database, "VIEW", VIEWS, _dependencies)
    yield from compiled
    yield from ddl("INDEX", INDEXES)
    yield from ddl("REF_CONSTRAINT", FOREIGN_KEYS)
    # Triggers are created after the data, so they don't fire while loading.
    triggers = ddl("TRIGGER", TRIGGERS)
    yield from triggers
    yield from _dump_comments(cursor)
    if compiled or triggers:
        yield {"sql": COMPILE_SCHEMA}


def _dump_rows(cursor, table, columns, primary_key, identity_columns):
    # The name of each column and the kind of its values.
    columns = [
        (column, _column_kind(table, column, data_type))
        for column, data_type in columns
    ]
    # The JSON columns first, in the query and in the statements of a load.
    # There the text of a JSON value is a bind of a function, and after the
    # bind of a long value of a LOB column a text of more than 8191 bytes is
    # ORA-24816, for all the rows of the statement.
    columns.sort(key=lambda column: column[1] != "json")
    for column, kind in columns:
        if kind == "json":
            _check_json(cursor, table, column)
    # The names between quotes, for the statements.
    columns = [(f'"{column}"', kind) for column, kind in columns]
    kinds = [kind for _, kind in columns]
    json_positions = [
        position for position, kind in enumerate(kinds, start=1) if kind == "json"
    ]
    # After the values of a row, the extended text of each of its JSON values
    # that needs it.
    select_list = ", ".join(
        [
            *(
                SELECT_EXPRESSIONS.get(kind, "{}").format(name)
                for name, kind in columns
            ),
            *(EXTENDED_TEXT.format(name) for name, kind in columns if kind == "json"),
        ]
    )
    query = f'SELECT {select_list} FROM "{table}"'
    if primary_key:
        order = ", ".join(f'"{column}"' for column in primary_key)
        query += f" ORDER BY {order}"

    column_list = ", ".join(name for name, _ in columns)

    def insert(empty_lobs, extended):
        binds = []
        for position, kind in enumerate(kinds, start=1):
            if position in empty_lobs:
                expression = EMPTY_LOB_EXPRESSIONS[kind]
            elif position in extended:
                expression = EXTENDED_JSON
            else:
                expression = BIND_EXPRESSIONS.get(kind, "{}")
            binds.append(expression.format(f":{position}"))
        return f'INSERT INTO "{table}" ({column_list}) VALUES ({", ".join(binds)})'

    with cursor.connection.cursor() as data_cursor:
        data_cursor.arraysize = BATCH_SIZE
        # The rows of a batch come in one round trip, the first batch with
        # the statement. By default two rows come with it and the others of
        # their batch in a fetch, and Oracle 21c frees the text of a JSON
        # value at the next fetch of rows: before those two were read.
        data_cursor.prefetchrows = BATCH_SIZE
        data_cursor.execute(query)
        rows = data_cursor.fetchmany()
        if not rows:
            return

        for column, generation_type, _, _ in identity_columns:
            if generation_type == "ALWAYS":
                # To load the ids of the rows.
                yield {"sql": _identity_sql(table, column, *BY_DEFAULT)}

        while rows:
            # Rows with empty LOBs are inserted apart, to create the empty LOBs,
            # and so are the ones with a JSON value that is read as extended.
            # So a load can leave the rows of a table in another order, for a
            # query that doesn't order them.
            batches = {}
            # A row is what the query asked for: a value for each column, and
            # then an extended text or nothing for each JSON column.
            for row in map(list, rows):
                extended = []
                for position in json_positions:
                    text = row.pop(len(kinds))
                    if text is not None:
                        # In the place of the text of the value, which is not
                        # read then: each LOB that is read is a round trip.
                        row[position - 1] = text
                        extended.append(position)
                values = [
                    _encode(kind, value) for kind, value in zip(kinds, row, strict=True)
                ]
                empty_lobs = tuple(
                    position
                    for position, kind in enumerate(kinds, start=1)
                    if kind in EMPTY_LOB_EXPRESSIONS and values[position - 1] == ""
                )
                batches.setdefault((empty_lobs, tuple(extended)), []).append(values)
            for (empty_lobs, extended), batch in batches.items():
                yield {
                    "sql": insert(empty_lobs, extended),
                    "binds": kinds,
                    "rows": batch,
                }
            rows = data_cursor.fetchmany()

    # Identities continue where they were in the dumped database. The highest
    # id isn't it: the ids of deleted rows would be given again.
    for column, generation_type, default_on_null, next_value in identity_columns:
        yield {
            "sql": _identity_sql(
                table,
                column,
                generation_type,
                default_on_null,
                next_value,
            )
        }


def _settle_identities(cursor):
    """Find the next value of every identity column and restart it there.

    Oracle only tells the next value of a sequence by giving it, with NEXTVAL.
    What it stores, LAST_NUMBER, is the end of the values it keeps in memory,
    and it can drop them at any time and continue from there. So a sequence
    that was used gives its next value here and restarts at it. The dumped
    database and the ones loaded from the dump then continue at the same value.

    Return the identity columns of each table, with their next values.
    """
    identity_columns = {}
    restarts = []
    for (
        table,
        column,
        generation_type,
        default_on_null,
        sequence,
        last_number,
        min_value,
        increment_by,
        cycle_flag,
    ) in _rows(cursor, IDENTITY_COLUMNS):
        if cycle_flag == "N" and increment_by >= 1 and last_number == min_value:
            # Never used: nothing in memory, and no DDL to run. Most tables of
            # a migrated database are like this.
            next_value = last_number
        else:
            cursor.execute(f'SELECT "{sequence}".NEXTVAL FROM DUAL')
            (next_value,) = cursor.fetchone()
            restarts.append(
                _identity_sql(
                    table,
                    column,
                    generation_type,
                    default_on_null,
                    next_value,
                )
            )
        identity_columns.setdefault(table, []).append(
            (column, generation_type, default_on_null, int(next_value))
        )
    if restarts:
        # Views and PL/SQL that use a changed table are invalid until compiled.
        for statement in [*restarts, COMPILE_SCHEMA]:
            cursor.execute(statement)
    return identity_columns


def _identity_sql(table, column, generation_type, default_on_null, start_with=None):
    on_null = " ON NULL" if default_on_null == "YES" else ""
    options = "" if start_with is None else f" (START WITH {int(start_with)})"
    return (
        f'ALTER TABLE "{table}" MODIFY ("{column}" '
        f"GENERATED {generation_type}{on_null} AS IDENTITY{options})"
    )


def _dump_comments(cursor):
    for name, comment in _rows(cursor, TABLE_COMMENTS):
        yield {"sql": f'COMMENT ON TABLE "{name}" IS {_literal(comment)}'}

    for name, column, comment in _rows(cursor, COLUMN_COMMENTS):
        yield {"sql": f'COMMENT ON COLUMN "{name}"."{column}" IS {_literal(comment)}'}


def _check_object_types(cursor):
    unsupported = [
        f"{object_type} {name}"
        for object_type, name in _rows(cursor, OBJECTS)
        if object_type not in SUPPORTED_OBJECT_TYPES
    ]
    if unsupported:
        msg = f"Can't dump Oracle objects: {', '.join(unsupported)}."
        raise NotImplementedError(msg)


def _column_kind(table, column, data_type):
    # Remove precisions, e.g. TIMESTAMP(6) WITH TIME ZONE.
    kind = KINDS.get(re.sub(r"\(\d+\)", "", data_type))
    if kind is None:
        msg = f"Can't dump Oracle {data_type} column {table}.{column}."
        raise NotImplementedError(msg)
    return kind


def _check_json(cursor, table, column):
    """Stop the dump of a JSON column with a value that a load would change.

    Oracle says which ones, from what it reads in its own texts. It doesn't
    say it for the region of a time zone, which is its offset after a load, nor
    for a negative zero in a vector of 32 bit floats. And this query doesn't ask
    it for a string that is no Unicode text, like half of a surrogate pair:
    Oracle writes U+FFFD in that place, in the two texts of the value.
    """
    name = f'"{column}"'
    query = JSON_CHANGED.format(
        table=table, column=name, text_keeps=JSON_TEXT_KEEPS.format(name)
    )
    ((changed, rowid),) = _rows(cursor, query)
    if changed:
        msg = (
            f"Can't dump Oracle JSON column {table}.{column}: a load would change "
            f"{changed} of its values, like the one of the row with ROWID {rowid}. "
            "Oracle reads another value from the JSON text of such a value and "
            "from its extended text. It can have a type that JSON text has not, "
            'like a date, and also an object like {"$oid": "..."}. Or Oracle '
            "doesn't read it back from its own text, like a vector of bits, some "
            "vectors of 64 bit floats or a negative zero."
        )
        raise NotImplementedError(msg)


def _encode(kind, value):
    if hasattr(value, "read"):
        value = value.read()
    if value is None:
        return None
    if kind in ("blob", "raw"):
        return value.hex()
    if kind == "number" and re.fullmatch(r"-?\d+", value):
        return int(value)
    return value


def _batches(connection, kinds, rows):
    """Give the rows for each statement of a load, in the order that they have.

    The text of a JSON value is a bind of the JSON function, which takes no
    text of more than 32767 bytes. A temporary LOB works for every length, with
    two more round trips to create it. A bind is a LOB in all the rows of a
    statement or in none, so the rows with a long text that come one after the
    other go in a statement of their own, with a LOB for each of their JSON
    values.
    """
    texts = [position for position, kind in enumerate(kinds) if kind == "json"]

    def has_long_text(row):
        return any(
            row[position] is not None and len(row[position].encode()) > MAX_JSON_TEXT
            for position in texts
        )

    for long, group in itertools.groupby(rows, has_long_text):
        batch = list(group)
        if long:
            for row in batch:
                for position in texts:
                    if row[position] is not None:
                        row[position] = _lob(connection, row[position])
        yield batch


def _lob(connection, text):
    lob = connection.connection.createlob(connection.Database.DB_TYPE_CLOB)
    lob.write(text)
    return lob


def _decode(kind, value):
    if value is None:
        return None
    if kind in ("blob", "raw"):
        return bytes.fromhex(value)
    if kind == "number" and isinstance(value, str):
        return decimal.Decimal(value)
    return value


def _fetch_ddl(cursor, database, object_type, names, read_needs=None):
    """Return the DDL of the objects of a type, in the order of their names.

    Oracle gives them in any order, and not always in the same one. A load
    creates them in the order of the dump, so with the order of Oracle the dump
    of a loaded database could be another file.

    `names` is a query for the names of the objects. `read_needs` is a function
    that reads what each object of the schema needs. With it, an object comes
    after the ones that it needs, and it is the order of the names for the rest.

    A constraint with no name has the one that Oracle gave it. The statements
    of an object, and what is inside a statement, such as the constraints of a
    table, stay in the order that Oracle gives.
    """
    statements = cursor.var(database.DB_TYPE_CLOB)
    cursor.execute(
        FETCH_DDL,
        object_type=object_type,
        name_expr=f"IN ({names})",
        statements=statements,
    )
    parts = statements.getvalue().read().split("\0")[:-1]
    # The statements of each object. An object is a name and a type, as in what
    # the objects need: two objects of two types can have the same name.
    by_object = {}
    # The name of an object, and then a statement of it.
    for name, statement in zip(parts[::2], parts[1::2], strict=True):
        by_object.setdefault((name, object_type), []).append({"sql": statement.strip()})
    # One object has no order, so most schemas never read what theirs need.
    needs = read_needs(cursor) if read_needs and len(by_object) > 1 else {}
    return [
        statement
        for key in _in_order(by_object, needs)
        # What an object needs can be of another type, with no statement here.
        for statement in by_object.get(key, ())
    ]


def _in_order(keys, needs):
    """Return the keys in their order, each one after the ones that it needs.

    `needs` has the keys that each key needs. What a key needs comes too, in
    its place, also when it is not one of the keys. In a circle no order is
    right: the one that closes it comes first.
    """
    ordered = []
    seen = set()
    for first in sorted(keys):
        # A list and not a function that calls itself, which Python stops after
        # a thousand calls. With each key, whether what it needs came already.
        waiting = [(first, False)]
        while waiting:
            key, after_its_needs = waiting.pop()
            if after_its_needs:
                ordered.append(key)
            elif key not in seen:
                seen.add(key)
                waiting.append((key, True))
                # The last of the list is the next one: the first in the order.
                waiting += [
                    (needed, False)
                    for needed in sorted(needs.get(key, ()), reverse=True)
                ]
    return ordered


def _dependencies(cursor):
    """Return what each object of the schema needs: names with their types."""
    needs = {}
    for name, object_type, needed_name, needed_type in _rows(cursor, DEPENDENCIES):
        needs.setdefault((name, object_type), set()).add((needed_name, needed_type))
    return needs


def _group_by_table(cursor, query):
    groups = {}
    for table, *values in _rows(cursor, query):
        groups.setdefault(table, []).append(values)
    return groups


def _rows(cursor, query):
    cursor.execute(query)
    return cursor.fetchall()


def _literal(value):
    return "'{}'".format(value.replace("'", "''"))
