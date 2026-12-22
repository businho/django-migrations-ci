import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

from tests import pull_request

REPOSITORY = Path(__file__).parent.parent

TEST_MODULE = dedent(
    """
    import pytest

    LIMIT = 3


    @pytest.fixture
    def bus():
        return "bus"


    def test_one(bus):
        assert bus == "bus"


    class TestGroup:
        def test_two(self):
            assert LIMIT == 3
    """,
)

COMPLETE_TEXT = dedent(
    """
    ## What changes

    The limit.

    ## Tests that fail without this change

    `test_three`: AssertionError.

    ## Existing tests changed

    {changed}

    ## Review

    A new session read the diff and found nothing.
    """,
)


def _changed(replace, by):
    assert replace in TEST_MODULE
    return pull_request.changed(TEST_MODULE, TEST_MODULE.replace(replace, by))


def test_changed_is_nothing_for_the_same_module():
    assert pull_request.changed(TEST_MODULE, TEST_MODULE) == ([], False)


def test_changed_is_nothing_for_formatting_and_comments():
    assert _changed('assert bus == "bus"', "assert bus == 'bus'  # The same.") == (
        [],
        False,
    )


def test_changed_names_a_test_with_another_body():
    assert _changed('assert bus == "bus"', "assert bus") == (["test_one"], False)


def test_changed_names_a_test_with_a_new_decorator():
    assert _changed("def test_one", "@pytest.mark.skip\ndef test_one") == (
        ["test_one"],
        False,
    )


def test_changed_names_a_test_that_is_gone():
    assert _changed("def test_one", "def test_other") == (["test_one"], False)


def test_changed_names_a_fixture():
    assert _changed('return "bus"', 'return "car"') == (["bus"], False)


def test_changed_names_a_method_with_its_class():
    assert _changed("assert LIMIT == 3", "assert LIMIT") == (
        ["TestGroup.test_two"],
        False,
    )


def test_changed_is_nothing_for_what_is_new():
    new = TEST_MODULE + dedent(
        """
        import os

        OTHER = 4


        def test_three():
            assert OTHER == 4
        """,
    )

    assert pull_request.changed(TEST_MODULE, new) == ([], False)


def test_changed_tells_of_another_statement():
    assert _changed("LIMIT = 3", "LIMIT = 4") == ([], True)


def test_changed_tells_of_the_decorator_of_a_class():
    assert _changed("class TestGroup", "@pytest.mark.skip\nclass TestGroup") == (
        [],
        True,
    )


def test_changed_names_every_function_of_a_module_that_is_gone():
    assert pull_request.changed(TEST_MODULE, None) == (
        ["bus", "test_one", "TestGroup.test_two"],
        True,
    )


def test_changed_tells_of_a_module_that_python_cannot_read():
    assert pull_request.changed(TEST_MODULE, "def test_one(:") == ([], True)


def test_changed_compares_every_function_of_the_same_name():
    twice = "def test_one():\n    assert 1\n\n\ndef test_one():\n    assert 2\n"

    assert pull_request.changed(twice, twice) == ([], False)
    assert pull_request.changed(twice, twice.replace("assert 1", "assert 3")) == (
        ["test_one"],
        False,
    )


def test_new_exclusions():
    old = dedent(
        """
        def f():
            a = 1  # pragma: no cover
            return a
        """,
    )
    new = dedent(
        """
        def g():
            return 2  # pragma: no mutate


        def f():
            a = 1  # pragma: no cover
            if a:  # pragma:no branch
                return a  # Not a pragma: no check reads this.
        """,
    )

    assert pull_request.new_exclusions(old, new) == [
        (3, "return 2  # pragma: no mutate"),
        (8, "if a:  # pragma:no branch"),
    ]
    assert pull_request.new_exclusions(new, old) == []


def test_new_exclusions_counts_lines_with_the_same_text():
    one = "a = 1  # pragma: no cover\n"

    assert pull_request.new_exclusions(one, one + one) == [
        (2, "a = 1  # pragma: no cover"),
    ]


def test_sections():
    body = dedent(
        """
        Before any title.

        ## Review

        <!-- Who read
        the change. -->

        A new session.

        ### Findings

        None.

        ## Existing tests changed
        <!-- Each test. -->
        """,
    )

    assert pull_request.sections(pull_request.visible(body)) == {
        "Review": "A new session.\n\n### Findings\n\nNone.",
        "Existing tests changed": "",
    }


def test_unnamed():
    body = "Changed `test_one`, tests/conftest.py and test_two_more."

    assert pull_request.unnamed(body, ["test_one", "tests/conftest.py"]) == []
    # Not as a part of another name.
    assert pull_request.unnamed(body, ["test_two", "one"]) == ["test_two", "one"]


def test_sections_of_the_template():
    template = REPOSITORY / ".github" / "pull_request_template.md"

    texts = pull_request.sections(pull_request.visible(template.read_text()))

    # The template has each section that the check asks for, with nothing in
    # it but a comment: whoever opens a pull request has to write it.
    assert {
        title: texts.get(title) for title in pull_request.SECTIONS
    } == dict.fromkeys(
        pull_request.SECTIONS,
        "",
    )


class Repository:
    """A git repository with a base commit, to make a pull request from."""

    def __init__(self, path):
        self.path = path
        self.git("init", "--quiet")
        self.write("README.md", "# A project\n")
        self.write("tests/test_bus.py", TEST_MODULE)
        self.write("tests/dump/bus.sql", "SELECT 1;\n")
        self.write(
            "django_migrations_ci/bus.py",
            "def bus():\n    return 1  # pragma: no cover\n",
        )
        self.commit()
        self.git("tag", "base")

    def git(self, *args):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
        command = ["git", *identity, *args]
        subprocess.run(command, cwd=self.path, check=True, capture_output=True)  # noqa: S603

    def write(self, name, content):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "A commit")


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PULL_REQUEST_BODY", raising=False)
    return Repository(tmp_path)


def _check(capsys, body=None, monkeypatch=None):
    if body is not None:
        monkeypatch.setenv("PULL_REQUEST_BODY", body)
    exit_code = pull_request.main("base")
    return exit_code, capsys.readouterr().out


def test_main_without_a_change(repository, capsys, monkeypatch):
    repository.write("README.md", "# Another title\n")
    repository.commit()

    # No text is needed for a change outside of the package and of the tests.
    exit_code, output = _check(capsys, "", monkeypatch)

    assert exit_code == 0
    assert "No existing test changed and no line was taken out of a check." in output
    assert "The text of the pull request names all of that." in output


def test_main_only_lists_without_the_text(repository, capsys):
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.commit()

    exit_code, output = _check(capsys)

    assert exit_code == 0
    assert "  tests/test_bus.py: TestGroup.test_two\n" in output
    assert "the text of the pull request was not checked" in output


def test_main_asks_for_the_sections_when_the_package_changes(
    repository,
    capsys,
    monkeypatch,
):
    repository.write("django_migrations_ci/car.py", "def car():\n    return 2\n")
    repository.commit()

    exit_code, output = _check(capsys, "It adds a car.", monkeypatch)

    assert exit_code == 1
    for title in pull_request.SECTIONS:
        assert f'It has no "## {title}" section, or the section is empty.' in output

    exit_code, output = _check(
        capsys,
        COMPLETE_TEXT.format(changed="None."),
        monkeypatch,
    )

    assert exit_code == 0


def test_main_asks_for_the_sections_when_a_test_is_new(
    repository,
    capsys,
    monkeypatch,
):
    repository.write("tests/test_car.py", "def test_car():\n    assert True\n")
    repository.commit()

    # A section with only the comment of the template is empty.
    body = COMPLETE_TEXT.format(changed="None.").replace(
        "A new session read the diff and found nothing.",
        "<!-- Who read the change. -->",
    )
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 1
    assert 'It has no "## Review" section, or the section is empty.' in output
    assert "It has no" not in output.replace('It has no "## Review"', "")


def test_main_asks_for_each_changed_test(repository, capsys, monkeypatch):
    changed = TEST_MODULE.replace("LIMIT == 3", "LIMIT").replace(
        "def test_one",
        "def test_first",
    )
    repository.write("tests/test_bus.py", changed)
    repository.write("tests/dump/bus.sql", "SELECT 2;\n")
    repository.write("tests/dump/car.sql", "SELECT 3;\n")
    repository.commit()

    # A name in a comment is not in the text that someone reads.
    body = COMPLETE_TEXT.format(
        changed="`test_one` has another name. <!-- TestGroup.test_two -->",
    )
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 1
    assert "  tests/test_bus.py: test_one, TestGroup.test_two\n" in output
    # A file of the tests that is not Python is named as a whole, and a new
    # one is not.
    assert "  tests/dump/bus.sql\n" in output
    assert "car.sql" not in output
    assert "  It doesn't name: TestGroup.test_two, tests/dump/bus.sql.\n" in output

    body = COMPLETE_TEXT.format(
        changed=(
            "`test_one` has another name, `TestGroup.test_two` asserts less "
            "and tests/dump/bus.sql has another query."
        ),
    )
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 0


def test_main_asks_for_a_deleted_test_module(repository, capsys, monkeypatch):
    (repository.path / "tests" / "test_bus.py").unlink()
    repository.commit()

    body = COMPLETE_TEXT.format(changed="bus, test_one and TestGroup.test_two.")
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 1
    assert "  It doesn't name: tests/test_bus.py.\n" in output


def test_main_asks_for_a_new_exclusion(repository, capsys, monkeypatch):
    repository.write(
        "django_migrations_ci/bus.py",
        "def bus():\n    return 1  # pragma: no cover\n\n\n"
        "def car():\n    return 2  # pragma: no mutate\n",
    )
    repository.write(
        "django_migrations_ci/train.py",
        "def train():  # pragma: no cover\n    return 3\n",
    )
    # Only the package is measured, so a comment in a test excludes nothing.
    repository.write("tests/test_car.py", "CAR = 2  # pragma: no cover\n")
    repository.commit()

    body = COMPLETE_TEXT.format(changed="None.")
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 1
    assert "  django_migrations_ci/bus.py:6: return 2  # pragma: no mutate\n" in output
    assert (
        "  django_migrations_ci/train.py:1: def train():  # pragma: no cover\n"
        in output
    )
    # The one that was already there is not new.
    assert "bus.py:2" not in output
    assert (
        "  It doesn't name: django_migrations_ci/bus.py, "
        "django_migrations_ci/train.py.\n"
    ) in output

    body += "\nNo test can reach django_migrations_ci/bus.py"
    body += " and django_migrations_ci/train.py there."
    exit_code, output = _check(capsys, body, monkeypatch)

    assert exit_code == 0


def test_main_compares_with_where_the_branch_started(repository, capsys, monkeypatch):
    repository.git("checkout", "--quiet", "-b", "branch")
    repository.write("README.md", "# Another title\n")
    repository.commit()
    # After the branch started, the base changes a test.
    repository.git("checkout", "--quiet", "-b", "target", "base")
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.commit()
    repository.git("checkout", "--quiet", "branch")

    monkeypatch.setenv("PULL_REQUEST_BODY", "")
    exit_code = pull_request.main("target")

    # That change is not of the branch.
    assert exit_code == 0
    assert "No existing test changed" in capsys.readouterr().out
