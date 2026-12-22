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

To see it again at the end, run the test with the package of `main`. Commit your work
first: the first command replaces the package in the work tree.

```bash
git checkout origin/main -- django_migrations_ci
pytest tests/test_shell.py::test_shell_error  # The new test: it has to fail.
git checkout HEAD -- django_migrations_ci
```

## 2. An existing test changes in the open

* When a test fails, either the code is wrong or what the project promises has changed.
  Find out which one before touching the test.
* Never change, skip or delete a test only to make a check pass.
* When an existing test has to change, the pull request names it and says why. That is for
  a test, a fixture, a helper and a file that the tests read.
* It is the same for a line taken out of a check, with `# pragma: no cover` or
  `# pragma: no mutate`: the comment on the line says why, and the pull request names the
  file. Write the test instead whenever a test can reach the line.
* It is the same for the checks themselves: the workflows, `tox.ini`, the settings of
  coverage and of mutmut in `pyproject.toml`, and this file.

`python tests/pull_request.py` lists the tests and the lines that the pull request has to
name. CI runs it with the text of the pull request, and fails when a name is missing or when
a section of the template is empty.

## 3. Every line runs in a test, and a test notices when it changes

* `tox -e coverage` joins the coverage of the databases and fails under 100%. No database
  runs all the code, so a line has to run on at least one of them.
* `tox -e mutation` changes the code a piece at a time and fails when no test notices a
  change. A line that only runs is not enough: a test has to check what it does.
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

```bash
tox -e lint,mypy
tox -e py314-djlatest-sqlite
# The four databases, and then the coverage of all of them.
tox -e py314-djlatest-sqlite,py314-djlatest-postgresql,py314-djlatest-mysql,py314-djlatest-oracle,coverage
tox -e mutation
# What the text of the pull request has to name.
python tests/pull_request.py
```
