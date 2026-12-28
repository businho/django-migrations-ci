# Rules for a pull request

Most of the code of this project is written by AI agents now. The maintainer reads the text
of a pull request and its tests, not every line of the code, and trusts the checks for the
rest. These rules are what makes that safe. They apply to every pull request that changes
the package or the tests, whoever writes it.

## 1. A change of behaviour comes with a test that fails without it

* For a bug, write the test first. Run it and see it fail for the reason of the bug. Then
  fix the bug.
* For a new behaviour it is the same: the test fails on `main` and passes on the branch.
* A test that passes with and without the change says nothing about the change.
* The pull request names each of these tests, with the line of its failure on `main`.

To see it again at the end, run the test with the package as it was where the branch
started. Commit your work first: these commands replace the package in the work tree and in
the index, and what is not committed there is lost. Run the second `git restore` also when
the test fails as it should.

```bash
git status --short  # Nothing, or stop here and commit.
git restore --source="$(git merge-base origin/main HEAD)" --staged --worktree -- django_migrations_ci
pytest tests/test_shell.py::test_shell_error  # The new test: it has to fail.
git restore --source=HEAD --staged --worktree -- django_migrations_ci
git status --short  # Nothing again.
```

## 2. An existing test changes in the open

* When a test fails, either the code is wrong or what the project promises has changed.
  Find out which one before touching the test.
* Never change, skip or delete a test only to make a check pass.
* When an existing test has to change, the pull request names it and says why. That is for
  a test, a fixture, a helper and a file that the tests read.
* It is the same for what reaches the tests that were there without changing them: a new
  fixture or hook of pytest, a `setup_function`, a `pytestmark`, a `conftest.py`.
* It is the same for a line taken out of a check, with `# pragma: no cover`,
  `# pragma: no mutate`, `# noqa` or `# type: ignore`, in the package or in the tests: the
  comment on the line says why, and the pull request names the file. Write the test or fix
  the code instead, whenever that is possible.
* It is the same for the checks themselves: the workflows, `tox.ini` and any other file of
  settings, the settings of pytest, coverage, mutmut, ruff and mypy and the `dev` group in
  `pyproject.toml`, the template of a pull request and this file.

`python tests/pull_request.py` lists what the pull request has to name, also from changes
that are not committed. Each name goes between backticks, or in a block of code, in the
section "Existing tests and checks changed". The lines that the script prints can go there
as they are. CI runs the script with the text of the pull request, and fails when a name is
missing there, or when the package or the tests changed and a section of the template is
missing or empty.

The script is a list for who reads the pull request, not a proof, and the rule is what
counts. Some of what it doesn't see:

* What a test module imports: a new file, or a fixture of another module. Only for a
  `conftest.py` it lists each new import.
* A hook in the pytest plugin of the package itself.
* Code that mutmut skips with no comment on its line: a function with a decorator, a new
  line in a block that was already skipped, a constant of a module, such as a query of the
  Oracle backend.
* Whether the reason you give is a good one.

CI runs the script that `main` has, called as the workflow of the pull request says. A pull
request that changes how the script is called, or what it needs, can fail that check: say
so in its text, for the maintainer to merge it knowing why.

## 3. Every line runs in a test, and a test notices when it changes

* `tox -e coverage` joins the coverage of the databases and fails under 100%. No database
  runs all the code, so a line has to run on at least one of them. Run it in the same
  command as the test environments, after the last change: it counts what they left, also
  from a run before the change.
* `tox -e mutation` changes the code a piece at a time and fails when no test notices a
  change. A line that only runs is not enough: a test has to check what it does. On Oracle
  only the tests of `tests/test_oracle*.py` count for it, so code that only runs on Oracle
  has its test there.
* Both run in CI on every pull request.

## 4. Someone without your context reads the change

Who wrote the code reads it with the same mistaken idea that wrote it, and writes tests with
that idea too. Before the pull request is ready:

* Start a new session of an agent, one that has not seen your conversation. Give it the
  branch and these rules, not your summary of the change.
* Ask it what is wrong, not whether the change is right. Ask it to run each new test
  without the change, to look for an existing test that became weaker, and to look for a case
  that the change breaks and no test covers.
* Fix each finding, or say why it is not a problem.
* The pull request says who read the change, what they found and what was done about it.

## 5. The pull request says what was checked and what was not

* Which databases the tests ran on, and where: locally or only in CI.
* What did not run, or ran before the last commit.
* No sentence says that something works without the run that showed it.

The template in `.github/pull_request_template.md` has a section for each of these.

## Commands

sqlite needs no server. The other databases are the services of
`.github/workflows/python-package.yml`, with the same users and passwords, and
`POSTGRES_HOST`, `MYSQL_HOST` and `ORACLE_HOST` say where they are when not on `localhost`.
`ORACLE_SERVICE` is the database of the Oracle server when it is not `FREEPDB1`: the server
of the `Oracle 21` job has `XEPDB1`. The workflow also gives Oracle a larger shared pool:
without it the tests pass too, and take longer.

```bash
tox -e lint,mypy
tox -e py314-djlatest-sqlite
# The four databases, and then the coverage of all of them.
tox -e py314-djlatest-sqlite,py314-djlatest-postgresql,py314-djlatest-mysql,py314-djlatest-oracle,coverage
# On the four databases, one after the other. CI runs it in five parts.
tox -e mutation
tox -e mutation -- sqlite
tox -e mutation -- --part 2/5
# What the text of the pull request has to name, and then whether a text in a
# file names it. It needs coverage, which the tests install.
python tests/pull_request.py
python tests/pull_request.py origin/main text.md
```
