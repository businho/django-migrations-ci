# django-migrations-ci

Reuse database state on CI. Run migrations on CI tests only for changes.

Migrations are slow, but you have to run it on CI for testing reasons, so avoid
to run them when the database state was already tested.

## Install

Install the package with pip:

```shell
pip install django-migrations-ci
```

Add `django_migrations_ci` to Django settings `INSTALLED_APPS`.

```python
INSTALLED_APPS = [
    ...,  # other packages
    "django_migrations_ci",
]
```

## How to use

The command `migrateci` execute all migrations and save dump files `migrateci-*`.

If these files already exist on disk, they are used to prepare the database
without running all migrations again.

## Workflow

This is how the "run test" CI job should work.

```shell
./manage.py migrateci
./manage.py test --keepdb
```

It works with `pytest-django` too as a plugin:

```shell
pytest --migrateci --reuse-db
```

The recommended way to work with it is configuring default [pytest `addopts`](https://docs.pytest.org/en/stable/example/simple.html#how-to-change-command-line-options-defaults) with `--migrateci --reuse-db` to run without recreating database. When you want to recreate, run pytest with `--create-db` that has precedence over `--reuse-db`.

With `--migrateci`, `pytest-django` uses the databases that `migrateci` made and
keeps them after the run. Without `--reuse-db`, every run makes them again from
the cache.


## Parallel tests

```shell
./manage.py migrateci --parallel $(nproc)
./manage.py test --keepdb --parallel $(nproc)
```

### Parallel tests with pytest-django

Parallel tests with pytest use [pytest-xdist](https://pypi.org/project/pytest-xdist)
and its `-n` option:

```shell
pytest --migrateci --reuse-db -n $(nproc)
```

Also check [database names for parallel tests](#database-names-for-parallel-tests).

## Settings

##### `MIGRATECI_STORAGE="django.core.files.storage.FileSystemStorage"`

File storage: a key of the Django [`STORAGES`](https://docs.djangoproject.com/en/stable/ref/settings/#std-setting-STORAGES)
setting, or the path of a storage class. The [django-storages](https://pypi.org/project/django-storages/) package has many backends implemented.

Saving cache files to an external storage allow the lib to reuse partial migrations.
When you write a new migration, it will try to get a cache without this
last migration and load from it, running only the new migrations.

An S3 example, but it works with any custom backend:

```python
STORAGES = {
    # ... "default" and "staticfiles"
    "migrateci": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": "mybucket-migrateci-cache",
            "region_name": "us-east-1",
            "object_parameters": {
                "StorageClass": "REDUCED_REDUNDANCY",
            },
        },
    },
}

MIGRATECI_STORAGE = "migrateci"
```

A storage class works too, like `MIGRATECI_STORAGE = "myproject.storages.MigrateCIStorage"`
for this one:

```python
from storages.backends.s3 import S3Storage


class MigrateCIStorage(S3Storage):
    bucket_name = "mybucket-migrateci-cache"
    region_name = "us-east-1"
    object_parameters = {
        "StorageClass": "REDUCED_REDUNDANCY",
    }
```

##### `MIGRATECI_LOCATION=""`

[File storage API](https://docs.djangoproject.com/en/stable/ref/files/storage/#the-filesystemstorage-class) has a location arg that all backend use in some way.

If no storage is defined, it defaults to `~/.migrateci` to make it easy to work local.

`migrateci` never deletes cache files: a dump per migration state accumulates
there. Delete old files whenever you want, the next run dumps what it misses.

##### `MIGRATECI_PYTEST=False`

The [`pytest-django`](https://pypi.org/project/pytest-django) package use custom test database names.

If you use it and don't change their default fixtures, just use `MIGRATECI_PYTEST=True`.


#### `MIGRATECI_PARALLEL=None`

Before tests, Django execute all migrations in one database and clone it to be able to run parallel tests.
Use `MIGRATECI_PARALLEL="auto"` to create one database per process or define the exact number of processes with `MIGRATECI_PARALLEL=4`.

It supports how Django test and how [pytest-xdist](https://pypi.org/project/pytest-xdist) works.

#### `MIGRATECI_DEPTH=1`

This is how we decide which migration cache to use.

First, it'll try to find a cache with all migration files, but in some cases it's not possible,
like when you just pushed a new migration.

For `MIGRATECI_DEPTH=1`, it'll remove one migration a time for each Django app installed and check if some cached migration exists. It support the most common use case and it's reasonably fast.

Bigger values cause a cost operation, it'll remove N migrations a time and check if some cached migration exists. It's a combination of every Django app. E.g. for 10 apps, it'll take at most 10^N checks, with some hashing operations.

### Command line settings

All below settings can be defined through command line args.

```
manage.py migrateci [-h] [-n PARALLEL] [--storage STORAGE_CLASS] [--location LOCATION]
[--pytest] [--depth DEPTH] [-v {0,1,2,3}]

options:
  -h, --help            show this help message and exit
  -n PARALLEL, --parallel PARALLEL
  --storage STORAGE_CLASS
  --location LOCATION
  --pytest
  --depth DEPTH
  --checksum            Prints the current checksum and exits.
  -v {0,1,2,3}
```

## Local migration caching

As a stretch of this package, it's possible to use the same strategy during local
development. It'll by default cache files at `~/.migrateci`.

```shell
./manage.py migrateci --parallel $(nproc)
./manage.py test --keepdb --parallel $(nproc)
```

## Why migrations are slow?

Django migrations are slow because of state recreation for every migration and other internal Django magic.

In the past, I tried to optimize that on Django core, but learnt it's a [running issue](https://code.djangoproject.com/ticket/29898).

## Supported databases

* mysql
* oracle
* postgresql
* sqlite3

The tests run with PostgreSQL 15 to 19, MySQL 8.4, 9.7 and its newest release,
Oracle Database 21c Express Edition and the newest Oracle Database Free. They
run on every change and also every week, because a new release of a database or
of a dump tool can break `migrateci`. Oracle Database 19c, the oldest release
that Django supports, is not tested.

PostgreSQL and MySQL dumps run their client tools, `pg_dump` and
`mysqldump`, so they must be installed. MySQL also needs the `mysql` client, to
load the cache: around each trigger, procedure, function and event of the
database, a dump has commands that only that client knows. The tools connect
with the same settings as `manage.py dbshell`, including a Unix socket when
`HOST` is empty.

A MySQL server with GTIDs, which MySQL 9.7 has by default, refuses a dump with
the GTIDs of the server, so `migrateci` leaves them out. Django's clone of a
test database fails on these servers for the same reason, so there `migrateci`
copies the database itself to run tests in parallel, with `mysqldump` and
`mysql`.

sqlite3 needs no tool: its cache is a copy of the database file, made by SQLite
itself. A cache that an older version of `migrateci` made, as SQL, still loads.

Django default run sqlite3 tests as in memory database and does not work because
`migrateci` runs in a different process. Add a test database name to settings,
like [sqlite test settings](tests/testapp/settings_sqlite.py).

Oracle doesn't have a dump tool like `pg_dump`, so `migrateci` dumps the test
user schema with `DBMS_METADATA` and its data with queries. It dumps tables,
sequences, indexes, constraints, views, triggers, PL/SQL code, synonyms and
comments, and fails with other objects, like materialized views. Django can't
clone Oracle test databases, so parallel tests are not supported.

Oracle only tells the next value of an identity column by giving it. So the
dump takes the next value of each identity column that was used and restarts
the column at that value. The dumped database gives the same ids as before, and
the databases restored from the cache continue at the same ids.

A value in an Oracle column of the `JSON` type can have a type that JSON text
doesn't have, like a date or a double, and Oracle reads a string or a number
from its JSON text. For a value that its JSON text doesn't keep, the dump has
the extended text of Oracle, where a date is the object
`{"$oracleDate": "2020-02-29T00:00:00"}`. In an extended text Oracle reads every
object of that form as the value it stands for, also one that is an object in
the column, like the `{"$oid": "..."}` of the Extended JSON of MongoDB. So no
text keeps a value that has a date and an object like that. And Oracle doesn't
read some values back from its own text, like a vector of bits, some vectors of
64 bit floats or a negative zero. Before it reads a `JSON` column, the dump asks
Oracle whether a load would change one of its values, and fails if so instead
of caching another value in its place.

On Oracle, a query with no `ORDER BY` can give the rows of a table in another
order after a load. The dump reads the rows in the order of the primary key, if
the table has one. And a load inserts apart from the others the rows with an
empty LOB and the rows with a `JSON` value that the dump has as extended text.

A database restored from the cache has the same rows as the one the migrations
create, with these known exceptions:

* On MySQL, a number inside a JSON value can change in its last digits if it
  has a fraction or doesn't fit in 64 bits: `mysqldump` writes the text MySQL
  makes of the number, and MySQL can read another number from that text. It was
  seen with numbers smaller than 0.000001 or larger than 1e30, and with
  integers that don't fit in 64 bits.
* On Oracle, a timestamp inside a value of a `JSON` column has the offset of
  its time zone after a load, like `+01:00`, and not its region, like
  `Europe/Lisbon`. It is the same moment. The texts that Oracle makes of the
  value have only the offset.
* On Oracle, a negative zero in a vector of 32 bit floats inside a value of a
  `JSON` column is a zero with no sign after a load. Oracle says that the two
  vectors are the same.
* On Oracle, an object inside a value of a `JSON` column can have its keys in
  another order after a load. Oracle orders the keys when it reads an object
  from a text, and says that the two values are the same. It was seen with
  objects of more than ten keys that python-oracledb wrote.
* On Oracle, a string inside a value of a `JSON` column can have what is no
  Unicode text, like half of a surrogate pair. Oracle writes the character
  U+FFFD in that place in the text of the value, and that is what a load reads.
  An object with two keys like that can't be dumped: Oracle doesn't read its
  own text of it.

## Database names for parallel tests

Django test framework has a `--parallel N` flag to test with N parallel processes,
naming databases from 1 to N.

* On sqlite3, a `db.sqlite3` generate `db_N.sqlite3` files.
* On other databases, a `db` generate `test_db_N`.

Pytest `pytest-django` use `pytest-xdist` for parallel support, naming databases
from 0 to N-1.

* On sqlite3, a `db.sqlite3` generate `db.sqlite3_gwN` files.
* On other databases, a `db` generate `test_db_gwN`.

## Pull requests

[AGENTS.md](AGENTS.md) has the rules for a pull request, written for the AI agents that
write most of the code now, and valid for a person too. In short: a change comes with a test
that fails without it, an existing test only changes in the open, and someone without the
context of the author reads the change. CI checks what a machine can check:

* `tox -e coverage` joins the coverage of the databases and fails under 100%.
* `tox -e mutation` fails when the tests don't notice a change to the code, see below.
* The `Pull request` workflow fails when the text of the pull request doesn't name an
  existing test or a check that it changes. `python tests/pull_request.py` lists them.

## Mutation tests

`tox -e mutation` checks the tests themselves. [mutmut](https://github.com/boxed/mutmut)
changes the code of the package, a piece at a time, and each change has to make a test fail.
A change that no test notices is printed at the end, and the run fails. It also fails when
a database doesn't answer after its changes, because a test fails for that too.

It runs the tests on sqlite, PostgreSQL, MySQL and Oracle, one after the other: each
database only tries the changes that the ones before didn't notice. On Oracle, where a test
of a command takes more than 10 seconds, only the tests of `tests/test_oracle*.py` run:
the code that only runs on Oracle has its tests there.

It takes long, most of the time on Oracle. CI runs it on every pull request in five jobs,
each with a part of the changes:

```bash
tox -e mutation
# Only one database, or one of the five parts.
tox -e mutation -- sqlite
tox -e mutation -- --part 2/5
```

For a change that is left, write the test that notices it. When no test could, because the
changed code does the same as the original, mark the line with `# pragma: no mutate` and say
why in a comment.

What it doesn't cover yet:

* Functions with a decorator, such as a context manager: mutmut doesn't change them.
* The constants of a module, such as the queries of the Oracle backend: mutmut only changes
  the code of a function. The tests have objects that a query has to find and objects that
  it has to leave out, but not for each of its conditions.
* The pytest plugin when it runs in another process: only the tests that call it in the
  process of the test count.
