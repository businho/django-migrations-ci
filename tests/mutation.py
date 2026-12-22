"""Check that the tests notice when the code changes.

mutmut changes the code of the package, a piece at a time, and runs the tests
that reach that piece. A change that no test notices is a mutant that survives:
code that the tests run and don't check.

Each database runs the tests of its own backend, so a mutant is only a survivor
when it survives on all of them. The first database tries every mutant and each
of the others tries what is left:

    python tests/mutation.py sqlite postgresql mysql

The exit code is 1 when a mutant is left, and their diffs are printed.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

MUTANTS = Path("mutants")
# A mutant was also noticed when a test never ends (timeout), and when pytest
# doesn't start (suspicious), as with a wrong name in an option of the plugin.
NOTICED = {"killed", "timeout", "suspicious"}


def mutmut(*args, database=None, **kwargs):
    env = dict(os.environ)
    if database:
        env["DATABASES_MODULE"] = database
    command = [sys.executable, "-m", "mutmut", *args]
    return subprocess.run(command, env=env, check=True, **kwargs)


def mutants_left():
    """Return the status of each mutant that no database killed so far."""
    results = mutmut("results", capture_output=True, text=True).stdout
    left = {}
    for line in results.splitlines():
        name, _, status = line.strip().rpartition(": ")
        if name and status not in NOTICED:
            left[name] = status
    return left


def main(databases):
    # The results of another run are of other code and other tests.
    shutil.rmtree(MUTANTS, ignore_errors=True)
    left = {}
    for database in databases:
        print(f"\n# {database}: {len(left) or 'all'} mutants", flush=True)
        # Which tests reach each function is different on each database.
        (MUTANTS / "mutmut-stats.json").unlink(missing_ok=True)
        # One at a time: the tests share a database and files.
        mutmut("run", "--max-children", "1", *left, database=database)
        left = mutants_left()
        if not left:
            break

    for name, status in left.items():
        print(f"\n# {status}: {name}", flush=True)
        mutmut("show", name)
    print(f"\n{len(left)} mutants left on {', '.join(databases)}.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["sqlite"]))
