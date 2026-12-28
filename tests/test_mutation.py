"""Tests of tests/mutation.py, the script of the mutation tests."""

import argparse
from types import SimpleNamespace

import pytest

from tests import mutation, test_django, test_oracle


@pytest.mark.parametrize(
    "value,digits",
    [
        ("1/1", "0123456789"),
        ("1/2", "02468"),
        ("2/2", "13579"),
        ("1/5", "05"),
        ("5/5", "49"),
        ("3/3", "258"),
        ("10/10", "9"),
    ],
)
def test_part(value, digits):
    assert mutation.part(value) == digits


@pytest.mark.parametrize("parts", range(1, 11))
def test_every_mutant_is_in_one_part(parts):
    digits = "".join(
        mutation.part(f"{number}/{parts}") for number in range(1, parts + 1)
    )

    assert sorted(digits) == list("0123456789")


@pytest.mark.parametrize("value", ["0/5", "6/5", "1/11", "2", "1/2/3", "a/b", ""])
def test_part_that_is_not_one(value):
    with pytest.raises(argparse.ArgumentTypeError, match="is not a part"):
        mutation.part(value)


def test_answers_runs_tests_that_exist():
    modules = {
        "tests/test_django.py": test_django,
        "tests/test_oracle.py": test_oracle,
    }
    tests = [test.partition("::") for test in mutation.ANSWERS]

    assert [path for path, _, _ in tests] == list(modules)
    for path, _, name in tests:
        assert callable(getattr(modules[path], name))


@pytest.mark.parametrize(
    "returncode,expected",
    # 5 is the exit code of pytest when it runs no test.
    [(0, True), (1, False), (5, False)],
)
def test_answers(mocker, returncode, expected):
    run = mocker.patch(
        "subprocess.run", return_value=SimpleNamespace(returncode=returncode)
    )

    assert mutation.answers("mysql") is expected

    (command,), options = run.call_args
    assert [arg for arg in command if "::" in arg] == mutation.ANSWERS
    assert options["env"]["DATABASES_MODULE"] == "mysql"


@pytest.fixture
def run(mocker, monkeypatch, tmp_path):
    # With no mutmut, and in a directory of its own: main() removes ./mutants.
    monkeypatch.chdir(tmp_path)
    return SimpleNamespace(
        mutmut=mocker.patch.object(mutation, "mutmut"),
        answers=mocker.patch.object(mutation, "answers", return_value=True),
        mutants_left=mocker.patch.object(mutation, "mutants_left", return_value={}),
    )


def test_main_with_no_mutant_left(run, capsys):
    assert mutation.main(["mysql", "oracle"]) == 0

    # Nothing is left for the next database.
    run.answers.assert_called_once_with("mysql")
    assert "0 mutants left on mysql, oracle." in capsys.readouterr().out


def test_main_with_a_mutant_left(run, capsys):
    run.mutants_left.return_value = {"x_dump__mutmut_1": "survived"}

    assert mutation.main(["mysql", "oracle"]) == 1

    assert [call.args for call in run.answers.call_args_list] == [
        ("mysql",),
        ("oracle",),
    ]
    assert "1 mutants left on mysql, oracle." in capsys.readouterr().out


def test_main_with_a_database_that_does_not_answer(run, capsys):
    """Its tests failed for that, and not for the mutants: nothing was tried."""
    run.answers.return_value = False

    assert mutation.main(["mysql", "oracle"]) == 1

    run.answers.assert_called_once_with("mysql")
    run.mutants_left.assert_not_called()
    assert "A test fails on mysql with no mutant" in capsys.readouterr().out
