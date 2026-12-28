"""Check that the tests notice when the code changes.

mutmut changes the code of the package, a piece at a time, and runs the tests
that reach that piece. A change that no test notices is a mutant that survives:
code that the tests run and don't check.

Each database runs the tests of its own backend, so a mutant is only a survivor
when it survives on all of them. The first database tries every mutant and each
of the others tries what is left. With no database named, the four of them:

    python tests/mutation.py sqlite postgresql mysql oracle

On Oracle only the tests of tests/test_oracle*.py run: a test of a command
takes more than 10 seconds there, and one mutant can need many of them.

All of it takes long, so CI runs a part of the mutants in each of its jobs:

    python tests/mutation.py --part 2/5

The exit code is 1 when a mutant is left, and their diffs are printed. It is
also 1 when a database doesn't answer after its mutants: a test fails for that
too, and every mutant tried since then looks noticed.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

MUTANTS = Path("mutants")
DATABASES = ["sqlite", "postgresql", "mysql", "oracle"]
# The tests that run on a database, for pytest -k, when not all of them.
SELECTION = {"oracle": "test_oracle"}
# A mutant was also noticed when a test never ends (timeout), and when pytest
# doesn't start (suspicious), as with a wrong name in an option of the plugin.
NOTICED = {"killed", "timeout", "suspicious"}
MOST_PARTS = 10
# A test that every database runs and that creates its test database, and one
# with the user that nearly all the tests have on Oracle.
ANSWERS = [
    (
        "tests/test_django.py"
        "::test_create_test_db_replaces_the_database_when_not_told_to_keep_it"
    ),
    "tests/test_oracle.py::test_test_databases_with_the_same_user",
]


def mutmut(*args, database=None, **kwargs):
    env = dict(os.environ)
    if database:
        env["DATABASES_MODULE"] = database
    if database in SELECTION:
        env["PYTEST_ADDOPTS"] = f"-k {SELECTION[database]}"
    command = [sys.executable, "-m", "mutmut", *args]
    return subprocess.run(command, env=env, check=True, **kwargs)


def answers(database):
    """Run some tests with no mutant, and return whether they pass."""
    env = dict(os.environ, DATABASES_MODULE=database)
    options = ["--no-cov", "-p", "no:cacheprovider", "-q"]
    command = [sys.executable, "-m", "pytest", *ANSWERS, *options]
    return subprocess.run(command, env=env, check=False).returncode == 0


def mutants_left(digits):
    """Return the status of each mutant of the part that no database killed."""
    results = mutmut("results", capture_output=True, text=True).stdout
    left = {}
    for line in results.splitlines():
        name, _, status = line.strip().rpartition(": ")
        if name and name[-1] in digits and status not in NOTICED:
            left[name] = status
    return left


def part(value):
    """Return the last digits of the numbers of the mutants of a part.

    The mutants of a function are numbered from 1, and the name of a mutant
    ends with its number: a part has the mutants whose number ends with one of
    its digits. Of 2, 5 or 10 parts, each one has as many digits as the others.
    """
    try:
        number, parts = map(int, value.split("/"))
    except ValueError:
        number, parts = 0, 0
    if not 1 <= number <= parts <= MOST_PARTS:
        message = f"{value!r} is not a part, from 1/1 to 10/10."
        raise argparse.ArgumentTypeError(message)
    return "".join(str(digit) for digit in range(10) if digit % parts == number - 1)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument(
        "--part",
        type=part,
        default="1/1",
        dest="digits",
        metavar="NUMBER/PARTS",
    )
    parser.add_argument("databases", nargs="*", default=DATABASES)
    args = parser.parse_args(argv)

    # The results of another run are of other code and other tests.
    shutil.rmtree(MUTANTS, ignore_errors=True)
    # The mutants don't exist yet: their names are given with wildcards.
    names = [f"*__mutmut_*[{args.digits}]"]
    left = {}
    for database in args.databases:
        print(f"\n# {database}: {len(left) or 'all'} mutants", flush=True)
        # Which tests reach each function is different on each database.
        (MUTANTS / "mutmut-stats.json").unlink(missing_ok=True)
        # One at a time: the tests share a database and files.
        mutmut("run", "--max-children", "1", *names, database=database)
        if not answers(database):
            print(f"\nA test fails on {database} with no mutant, after its mutants.")
            return 1
        left = mutants_left(args.digits)
        names = list(left)
        if not left:
            break

    for name, status in left.items():
        print(f"\n# {status}: {name}", flush=True)
        mutmut("show", name)
    print(f"\n{len(left)} mutants left on {', '.join(args.databases)}.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
