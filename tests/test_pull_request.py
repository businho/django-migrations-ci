import ast
import os
import subprocess
import time
import unicodedata
from pathlib import Path
from textwrap import dedent

import pytest

from tests import pull_request

REPOSITORY = Path(__file__).parent.parent

TEST_MODULE = dedent(
    '''
    """Tests of a bus."""

    import pytest

    LIMIT = 3


    @pytest.fixture
    def bus():
        return "bus"


    def test_one(bus):
        assert bus == "bus"


    async def test_later():
        assert LIMIT


    class TestGroup:
        def test_two(self):
            assert LIMIT == 3
    ''',
)

COMPLETE_TEXT = dedent(
    """
    ## What changes

    The limit.

    ## Tests that fail without this change

    `test_three`: AssertionError.

    ## Existing tests and checks changed

    {changed}

    ## Review

    A new session read the diff and found nothing.

    ## Checked and not checked

    The tests ran on sqlite.
    """,
)


def _changed(replace, by):
    assert replace in TEST_MODULE
    return pull_request.changed(TEST_MODULE, TEST_MODULE.replace(replace, by))


def _appended(statement):
    """Return what a statement at the end of the module changes, and its line."""
    line = len(TEST_MODULE.splitlines()) + 2
    start = ast.unparse(ast.parse(statement)).splitlines()[0]
    changed = pull_request.changed(TEST_MODULE, f"{TEST_MODULE}\n{statement}\n")
    return changed, f"line {line}: {start}"


def test_changed_is_nothing_for_the_same_module():
    assert pull_request.changed(TEST_MODULE, TEST_MODULE) == ([], [])


@pytest.mark.parametrize(
    ("replace", "by"),
    [
        ('assert bus == "bus"', "assert bus == 'bus'  # The same."),
        ("Tests of a bus.", "Tests of every bus."),
        ("def test_one(bus):", 'def test_one(bus):\n    "It is a bus."'),
        ("def test_two(self):", 'def test_two(self):\n        "Two."'),
    ],
)
def test_changed_is_nothing_for_formatting_comments_and_docstrings(replace, by):
    assert _changed(replace, by) == ([], [])


@pytest.mark.parametrize(
    ("replace", "by", "name"),
    [
        ('assert bus == "bus"', "assert bus", "test_one"),
        ("def test_one", "@pytest.mark.skip\ndef test_one", "test_one"),
        # With another name it is a new test, and the one that was there is gone.
        ("def test_one", "def test_other", "test_one"),
        ('return "bus"', 'return "car"', "bus"),
        ("assert LIMIT\n", "assert LIMIT or True\n", "test_later"),
        ("assert LIMIT == 3", "assert LIMIT", "TestGroup.test_two"),
    ],
)
def test_changed_names_a_function(replace, by, name):
    assert _changed(replace, by) == ([name], [])


def test_changed_is_nothing_for_what_is_new():
    new = TEST_MODULE.replace("import pytest", "import os\nimport pytest") + dedent(
        '''
        from pathlib import Path

        if TYPE_CHECKING:
            from collections.abc import Iterator

        OTHER = 4
        NAMES: list = ["a", OTHER]
        """A text that nothing reads."""
        HERE = Path(__file__).parent
        PATTERN = re.compile("a")
        logger = logging.getLogger(__name__)


        def helper():
            return OTHER


        @contextlib.contextmanager
        def environment():
            yield


        class Car:
            wheels = 4


        @pytest.mark.usefixtures("bus")
        @mock.patch("tests.fixtures.path")
        def test_three():
            assert helper() == 4


        @mock.patch("tests.fixtures.path")
        def testing():
            assert helper() == 4


        class TestOther:
            pytestmark = pytest.mark.slow

            def test_four(self):
                assert Car.wheels == 4
        ''',
    )

    assert pull_request.changed(TEST_MODULE, new) == ([], [])


@pytest.mark.parametrize(
    "function",
    [
        "@pytest.fixture(autouse=True)\ndef car():\n    return 1",
        "@fixture\ndef test_car():\n    return 1",
        "@pytest.fixture(autouse=True)\ndef test_car():\n    return 1",
        # A fixture under another name, maybe.
        "@each(autouse=True)\ndef car():\n    return 1",
        "def pytest_collection_modifyitems(items):\n    items.clear()",
        "def pytest_pyfunc_call(pyfuncitem):\n    return True",
        "def setup_function():\n    pytest.skip()",
        "def setup_module():\n    pytest.skip()",
    ],
)
def test_changed_names_a_new_function_that_pytest_calls(function):
    name = function.split("def ")[1].split("(")[0]

    assert pull_request.changed(TEST_MODULE, f"{TEST_MODULE}\n\n{function}\n") == (
        [name],
        [],
    )


def test_changed_names_a_new_function_that_pytest_calls_in_a_class():
    assert _changed(
        "class TestGroup:",
        "class TestGroup:\n    def setup_method(self):\n        pytest.skip()\n",
    ) == (["TestGroup.setup_method"], [])


@pytest.mark.parametrize(
    "method",
    [
        # A name that Python has, which a method doesn't take the place of.
        "def open(self):\n        return 1",
        "@property\n    def name(self):\n        return 1",
        "@functools.cached_property\n    def name(self):\n        return 1",
    ],
)
def test_changed_is_nothing_for_a_new_method_of_a_class(method):
    assert _changed("class TestGroup:", f"class TestGroup:\n    {method}\n") == (
        [],
        [],
    )


@pytest.mark.parametrize(
    "statement",
    [
        "pytestmark = pytest.mark.skip",
        "pytest.skip('Not now.', allow_module_level=True)",
        "django = pytest.importorskip('django')",
        "HERE = Path(pytest.skip('Not now.', allow_module_level=True))",
        "OTHER = (pytestmark := pytest.mark.skip)",
        "collect_ignore = ['test_bus.py']",
        "LIMIT = 4",
        "LIMIT += 1",
        "test_one = pytest.mark.skip(test_one)",
        "del test_one",
        "class test_one:\n    pass",
        "def LIMIT():\n    pass",
        "def print():\n    pass",
        "import os as pytest",
        "from os import path as LIMIT",
        "from os import *",
        "print = None",
        "if LIMIT:\n    OTHER = 4",
        "if LIMIT:\n    import os",
        "if TYPE_CHECKING:\n    OTHER = 4",
        "if TYPE_CHECKING:\n    import os\nelse:\n    OTHER = 4",
        "TestGroup.test_two = None",
    ],
)
def test_changed_tells_of_a_new_statement_that_reaches_the_tests(statement):
    changed, line = _appended(statement)

    assert changed == ([], [line])


@pytest.mark.parametrize(
    ("replace", "by", "others"),
    [
        (
            "LIMIT = 3",
            "LIMIT = 4",
            ["line 6: LIMIT = 4", "line 6 of the base, gone: LIMIT = 3"],
        ),
        ("LIMIT = 3\n", "", ["line 6 of the base, gone: LIMIT = 3"]),
        # A fixture is used without its name in a line.
        ("import pytest", "import os", ["line 4 of the base, gone: import pytest"]),
        (
            "class TestGroup",
            "@pytest.mark.skip\nclass TestGroup",
            ["line 23: @pytest.mark.skip class TestGroup:"],
        ),
        (
            "class TestGroup",
            "class TestGroup(Base)",
            ["line 22: class TestGroup(Base):"],
        ),
        (
            "class TestGroup:",
            "class TestGroup:\n    __test__ = False\n",
            ["line 23, in TestGroup: __test__ = False"],
        ),
        (
            "class TestGroup:",
            "class TestGroup:\n    __unittest_skip__ = True\n",
            ["line 23, in TestGroup: __unittest_skip__ = True"],
        ),
    ],
)
def test_changed_tells_of_another_change(replace, by, others):
    assert _changed(replace, by) == ([], others)


def test_changed_tells_of_the_name_of_an_import_that_is_gone():
    old = "from os import path, sep\n" + TEST_MODULE
    new = "from os import sep\n" + TEST_MODULE

    assert pull_request.changed(old, new) == (
        [],
        ["line 1 of the base, gone: from os import path"],
    )


def test_changed_tells_of_every_new_import_when_asked():
    new = "from tests.fixtures import later, sooner\n" + TEST_MODULE

    # A new test may need it, and an import of a fixture looks the same.
    assert pull_request.changed(TEST_MODULE, new) == ([], [])
    assert pull_request.changed(TEST_MODULE, new, every_import=True) == (
        [],
        [
            "line 1: from tests.fixtures import later",
            "line 1: from tests.fixtures import sooner",
        ],
    )


def test_changed_tells_of_a_statement_of_a_class_that_is_gone():
    old = TEST_MODULE.replace("class TestGroup:", "class TestGroup:\n    limit = 3\n")

    assert pull_request.changed(old, TEST_MODULE) == (
        [],
        ["line 23 of the base, in TestGroup, gone: limit = 3"],
    )


def test_changed_puts_the_statements_in_the_order_of_their_lines():
    new = TEST_MODULE.replace("LIMIT = 3\n", "").replace(
        "class TestGroup:",
        "class TestGroup:\n    __test__ = False\n",
    )
    new += "\npytestmark = pytest.mark.skip\n"

    assert pull_request.changed(TEST_MODULE, new) == (
        [],
        [
            "line 22, in TestGroup: __test__ = False",
            "line 27: pytestmark = pytest.mark.skip",
            "line 6 of the base, gone: LIMIT = 3",
        ],
    )


def test_changed_tells_of_the_start_of_a_long_statement():
    values = ", ".join(["'aaaaaaaa'"] * 20)

    (_, (line,)), start = _appended(f"LIMIT = [{values}]")

    assert len(start) > len(line) == len("line 25: ") + 100
    assert line == start[: len(line) - 3] + "..."


def test_changed_names_every_function_of_a_class_that_is_gone():
    assert _changed("class TestGroup", "class TestOther") == (
        ["TestGroup.test_two"],
        ["line 22 of the base, gone: class TestGroup:"],
    )


def test_changed_tells_of_a_class_that_is_there_twice():
    again = TEST_MODULE + "\n\nclass TestGroup:\n    pass\n"

    assert pull_request.changed(TEST_MODULE, again) == (
        [],
        ["line 27: class TestGroup:"],
    )


def test_changed_tells_of_a_module_that_python_cannot_read():
    cannot = ([], ["Python cannot read it"])

    assert pull_request.changed(TEST_MODULE, "def test_one(:") == cannot
    # git gives the bytes of a file, in any encoding.
    latin = b"NAME = '\xe9'\n"
    assert pull_request.changed(latin, latin) == cannot
    latin = b"# -*- coding: latin-1 -*-\n" + latin
    assert pull_request.changed(latin, latin) == ([], [])
    # More in one statement than Python goes into.
    deep = "LIMIT = " + " + ".join(["1"] * 5000)
    assert pull_request.changed(TEST_MODULE, deep) == cannot
    assert pull_request.reaches_out(f"pytest_plugins = [{deep}]") == []


def test_changed_compares_every_function_of_the_same_name():
    twice = "def test_one():\n    assert 1\n\n\ndef test_one():\n    assert 2\n"

    assert pull_request.changed(twice, twice) == ([], [])
    # Python keeps the last one, and the first one can have a decorator that
    # does something.
    for assertion in ("assert 1", "assert 2"):
        assert pull_request.changed(twice, twice.replace(assertion, "assert 3")) == (
            ["test_one"],
            [],
        )


def test_reaches_out():
    source = dedent(
        """
        import pytest

        pytest_plugins = ["tests.wheels"]
        pytestmark = pytest.mark.slow
        collect_ignore = ["test_bus.py"]
        collect_ignore_glob = ["test_*.py"]


        @pytest.fixture(autouse=True)
        def car():
            return 1


        def pytest_collection_modifyitems(items):
            items.clear()
        """,
    )

    # What is for the tests of the module itself doesn't count.
    assert pull_request.reaches_out(source) == [
        "line 4: pytest_plugins = ['tests.wheels']",
        "line 6: collect_ignore = ['test_bus.py']",
        "line 7: collect_ignore_glob = ['test_*.py']",
        "line 15: def pytest_collection_modifyitems(items):",
    ]
    assert pull_request.reaches_out("def test_one(:") == []


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa",
        "#noqa: E501",
        "# ruff: noqa",
        "# flake8: noqa",
        "# type: ignore[assignment]",
        "# mypy: ignore-errors",
        "# fmt: off",
        "# fmt: skip",
        "# isort: skip_file",
    ],
)
def test_ignored(comment):
    assert pull_request.IGNORED.search(comment)
    assert not pull_request.IGNORED.search(comment.replace("#", "# Not"))


def test_settings():
    old = dedent(
        """
        [project]
        name = "bus"

        [dependency-groups]
        dev = ["pytest"]

        [tool.coverage.report]
        fail_under = 100  # All of it.

        [tool.poetry]
        version = "1"
        """,
    )

    assert pull_request.settings(old) == {
        "dependency-groups": {"dev": ["pytest"]},
        "coverage": {"report": {"fail_under": 100}},
        "mutmut": None,
        "mypy": None,
        "pytest": None,
        "ruff": None,
    }
    # A file that is not TOML is not the same as any other.
    assert pull_request.settings("[tool") == "[tool"


def test_sections():
    body = dedent(
        """
        Before any title.

        ## Review:

        <!-- Who read
        the change. -->

        A new session, with `one
        span` and `` another ` one ``.

        ### Findings

        None.

        ##  existing tests AND checks changed ##
        <!-- Each test. -->
        [//]: # (`tests/test_bus.py`)

        ## What changes

        ```python
        ## Not a title
        <!-- Not a comment
        ```
        ```inline``` and `<!--` are code too.

        ~~~
        A block
        ~~~

        ## Notes

        A section that is not asked for, with a stray ` in a paragraph.

        And another ` in the next one: not a span.

        ## Checked and not checked

        <!-- A comment that never ends hides the rest.

        The tests.

        ## Tests that fail without this change

        All.
        """,
    )

    review = (
        "A new session, with one\nspan and  another ` one .\n\n### Findings\n\nNone."
    )
    block = "## Not a title\n<!-- Not a comment\n"
    stray = "A section that is not asked for, with a stray ` in a paragraph."
    stray += "\n\nAnd another ` in the next one: not a span."
    assert pull_request.sections(body) == {
        "review": (review, ["one\nspan", " another ` one "]),
        "notes": (stray, []),
        # Nothing that a reader sees.
        "existing tests and checks changed": ("", []),
        "what changes": (
            block + "\ninline and <!-- are code too.\n\nA block",
            [block, "inline", "<!--", "A block\n"],
        ),
        "checked and not checked": ("", []),
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # The line ends of a text that was written in a browser.
        (
            "## Review\r\n\r\n```\r\ncode\r\n```\r\nText `a`.\r\n\r\n## Notes\rOld\r",
            {"review": ("code\n\nText a.", ["code\n", "a"]), "notes": ("Old", [])},
        ),
        # Not what this script marks the code with.
        ("## Review\n\n\0000\000 and `real`", {"review": ("0 and real", ["real"])}),
        (
            "## Review\n\nFirst.\n\n## Notes\n\n## Review\n\nThen `more`.",
            {"review": ("First.\n\n\nThen more.", ["more"]), "notes": ("", [])},
        ),
        # A block that never ends takes the rest, as a reader sees it.
        (
            "## Review\n\n~~~\ncode\n\n## Notes\n",
            {"review": ("code\n\n## Notes", ["code\n\n## Notes\n"])},
        ),
        (
            (
                " ## Review\na\n##\tNotes\nb\n## **More**\nc\n   ## Last ## #\nd\n"
                "    ## Not one\n##Not\n### Not\n"
            ),
            {
                "review": ("a", []),
                "notes": ("b", []),
                "more": ("c", []),
                "last": ("d\n    ## Not one\n##Not\n### Not", []),
            },
        ),
        # Only a line end starts a line.
        (
            "## Review\n\nText\u2028## Notes\fmore",
            {"review": ("Text\u2028## Notes\fmore", [])},
        ),
        # In a list and in a quote.
        (
            (
                "## Review\n\n- A list:\n\n      ```\n      one\n\n      two\n"
                "      ```\n> ```\n> three\n> ```\n"
            ),
            {
                "review": (
                    "- A list:\n\n      one\n\n      two\n\n> three",
                    ["      one\n\n      two\n", "> three\n"],
                ),
            },
        ),
    ],
)
def test_sections_of_other_texts(body, expected):
    assert pull_request.sections(body) == expected


def test_sections_without_what_a_reader_does_not_see():
    body = dedent(
        """
        ## Review

        None. <a name="`tox.ini` `test_one`"></a> ![`tox.ini`
        `test_two`](https://example.com/bus.png)

        [1]: https://example.com
          "`tox.ini` `test_three`"
        [2]: https://example.com 'a `test_four`'
        [3]: <https://example.com> (`test_five`)

        [`setup.cfg`]: a new environment.
        <details><summary>More</summary>`test_six`</details>
        Python < 3.12 runs `test_seven`, and > 3.12 doesn't.
        """,
    )

    assert pull_request.sections(body)["review"][1] == [
        "setup.cfg",
        "test_six",
        "test_seven",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "## " + "#" * 60000 + "x",
        "`" * 12000,
        "`" * 10000 + "x" * 20000,
        "<a " * 100000,
        "![" * 120000,
        '[1]: x "\n' * 8000,
        "~~~\n" * 15000,
        "<!--" * 15000,
    ],
)
def test_sections_of_a_long_text_without_an_end(text):
    start = time.perf_counter()

    pull_request.sections(f"## Review\n\n{text}")

    # A moment. Each of the first three took more than eight seconds once.
    assert time.perf_counter() - start < 3


def test_unnamed():
    code = [
        "test_one",
        "pytest tests/test_bus.py::TestGroup::test_two -q",
        "./tox.ini, (test_six)\ntests/dump/bus.sql",
        "test_fourth",
        "Other.test_five config.option.verbose",
        "tests/conftest.py.old more/tests/test_car.py",
        unicodedata.normalize("NFD", "tests/trém.py"),
        # As this script prints them, and as pytest does.
        "  django_migrations_ci/bus.py:9: stops += 1",
        "  tests/test_tram.py: test_seven, test_eight",
        "tests/test_tram.py::TestTram::test_nine[sqlite-1].",
        "test_ten;[test_eleven] setup.cfg:3:1.",
    ]

    assert not pull_request.unnamed(
        code,
        [
            "test_one",
            "TestGroup.test_two",
            "test_six",
            "test_seven",
            "test_eight",
            "TestTram.test_nine",
            "test_ten",
            "test_eleven",
        ],
        [
            "tests/test_bus.py",
            "tests/dump/bus.sql",
            "tox.ini",
            "tests/trém.py",
            "django_migrations_ci/bus.py",
            "tests/test_tram.py",
            "setup.cfg",
        ],
    )
    # Not as a part of another name.
    names = ["test_three", "test_four", "test_five", "Group.test_two", "config", "bus"]
    names += ["sqlite-1", "TestTram"]
    paths = ["tests/conftest.py", "tests/test_car.py", "tests/dump"]
    assert pull_request.unnamed(code, names, paths) == [*names, *paths]


def test_sections_of_the_template():
    template = REPOSITORY / ".github" / "pull_request_template.md"

    texts = pull_request.sections(template.read_text())

    # The template has each section that the check asks for, with nothing in
    # it but a comment: whoever opens a pull request has to write it.
    assert texts == dict.fromkeys(pull_request.SECTIONS, ("", []))
    assert pull_request.NAMED_IN in pull_request.SECTIONS


class Repository:
    """A git repository with a base commit, to make a pull request from."""

    def __init__(self, path):
        self.path = path
        path.mkdir()
        self.git("init", "--quiet")
        self.write("README.md", "# A project\n")
        self.write("pyproject.toml", '[project]\nname = "bus"\n')
        self.write("tox.ini", "[tox]\nenvlist = py314\n")
        self.write("tests/test_bus.py", TEST_MODULE)
        self.write("tests/dump/bus.sql", "SELECT 1;\n")
        self.write(
            "django_migrations_ci/bus.py",
            "def bus(stops):\n"
            "    if stops:  # pragma: no cover\n"
            "        return 1\n"
            "    return 2\n",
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
        path.write_text(content, encoding="utf-8")

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "A commit")

    def check(self, capsys, text=None, base="base"):
        """Run the check, with a text of a pull request when there is one."""
        text_file = None
        if text is not None:
            text_file = self.path.parent / "text.md"
            text_file.write_text(text)
        exit_code = pull_request.main(base, text_file)
        return exit_code, capsys.readouterr().out


@pytest.fixture
def repository(tmp_path, monkeypatch):
    # Not the settings of who runs the tests: a hook, or a key to sign with.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    repository = Repository(tmp_path / "repository")
    monkeypatch.chdir(repository.path)
    return repository


NOTHING = "No existing test or check changed, and no line was taken out of a check."
NAMES_ALL = "The text of the pull request names all of that."
DOES_NOT_HAVE = (
    '  The section "Existing tests and checks changed" doesn\'t have, '
    "between backticks: "
)


def test_main_without_a_change(repository, capsys):
    repository.write("README.md", "# Another title\n")
    repository.write("pyproject.toml", '[project]\nname = "car"\n')
    repository.commit()

    # No text is needed for a change outside of the package, of the tests and
    # of the checks.
    exit_code, output = repository.check(capsys, "")

    assert exit_code == 0
    assert NOTHING in output
    assert NAMES_ALL in output


def test_main_only_lists_without_the_text(repository, capsys, monkeypatch):
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.commit()

    exit_code, output = repository.check(capsys)

    assert exit_code == 0
    assert "  tests/test_bus.py: TestGroup.test_two\n" in output
    assert "The text of the pull request was not checked" in output

    # In CI there is always a text to check.
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    exit_code, output = repository.check(capsys)

    assert exit_code == 2
    assert "No file with the text of the pull request was given." in output


def test_main_without_the_file_of_the_text(repository, capsys):
    exit_code = pull_request.main("base", "no-text.md")

    assert exit_code == 2
    assert "FileNotFoundError" in capsys.readouterr().out

    # No name of a file is no file.
    exit_code = pull_request.main("base", "")

    assert exit_code == 0
    assert "The text of the pull request was not checked" in capsys.readouterr().out


def test_main_with_a_text_in_another_encoding(repository, capsys):
    text_file = repository.path.parent / "text.md"
    text_file.write_bytes("## Review\n\nNão.\n".encode("latin-1"))

    exit_code = pull_request.main("base", text_file)

    assert exit_code == 2
    assert "UnicodeDecodeError" in capsys.readouterr().out


def test_main_with_the_line_ends_of_a_browser(repository, capsys):
    repository.write("tox.ini", "[tox]\nenvlist = py313\n")
    text_file = repository.path.parent / "text.md"
    text = "## Existing tests and checks changed\n\n```\ntox.ini\n```\n\n## Review\n"
    text_file.write_bytes(text.replace("\n", "\r\n").encode())

    exit_code = pull_request.main("base", text_file)

    assert exit_code == 0
    assert NAMES_ALL in capsys.readouterr().out


def test_run(repository, capsys):
    assert pull_request.run(["base", "text.md", "more"]) == 2
    assert capsys.readouterr().out == "python tests/pull_request.py [BASE [TEXT]]\n"

    assert pull_request.run(["base"]) == 0
    assert NOTHING in capsys.readouterr().out
    assert pull_request.run(["base", "no-text.md"]) == 2


@pytest.mark.parametrize("change", ["new", "gone", "moved"])
def test_main_asks_for_the_sections_when_the_package_changes(
    repository,
    capsys,
    change,
):
    if change == "new":
        repository.write("django_migrations_ci/car.py", "def car():\n    return 2\n")
    elif change == "gone":
        (repository.path / "django_migrations_ci" / "bus.py").unlink()
    else:
        repository.git("mv", "django_migrations_ci/bus.py", "bus.py")
    repository.commit()

    exit_code, output = repository.check(capsys, "It changes the package.")

    assert exit_code == 1
    assert NOTHING in output
    for section in COMPLETE_TEXT.split("## ")[1:]:
        title = section.splitlines()[0]
        assert f'  There is no "## {title}" section, or it is empty.\n' in output
    assert output.count("There is no") == len(pull_request.SECTIONS) == 5

    exit_code, output = repository.check(capsys, COMPLETE_TEXT.format(changed="None."))

    assert exit_code == 0
    assert NAMES_ALL in output


def test_main_asks_for_the_sections_when_a_test_is_new(repository, capsys):
    repository.write("tests/test_car.py", "def test_car():\n    assert True\n")
    repository.commit()

    # A section with only the comment of the template is empty.
    text = COMPLETE_TEXT.format(changed="None.").replace(
        "A new session read the diff and found nothing.",
        "<!-- Who read the change. -->",
    )
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 1
    assert '  There is no "## Review" section, or it is empty.\n' in output
    assert output.count("There is no") == 1


def test_main_asks_for_each_changed_test(repository, capsys):
    changed = TEST_MODULE.replace("LIMIT == 3", "LIMIT").replace(
        "def test_one",
        "def test_first",
    )
    repository.write("tests/test_bus.py", changed)
    repository.write("tests/dump/bus.sql", "SELECT 2;\n")
    repository.write("tests/dump/car.sql", "SELECT 3;\n")
    repository.commit()

    # Not a name in a comment, in the definition of a link, as a word of a
    # sentence or in another section.
    text = COMPLETE_TEXT.format(
        changed=(
            "`test_one` has another name. <!-- `TestGroup.test_two` --> test_two\n"
            "[//]: # (`TestGroup.test_two`)"
        ),
    ).replace("The limit.", "The limit of `TestGroup.test_two`, `tests/dump/bus.sql`.")
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 1
    assert "  tests/test_bus.py: test_one, TestGroup.test_two\n" in output
    # A file of the tests that is not Python is named as a whole, and a new
    # one is not.
    assert "  tests/dump/bus.sql\n    changed\n" in output
    assert "car.sql" not in output
    assert DOES_NOT_HAVE + "`TestGroup.test_two`, `tests/dump/bus.sql`\n" in output

    printed = output.split("\n\n")[0]
    text = COMPLETE_TEXT.format(
        changed=(
            "`test_one` has another name, `TestGroup::test_two` asserts less:\n\n"
            "```\n./tests/dump/bus.sql\n```\n"
        ),
    )
    exit_code, _ = repository.check(capsys, text)

    assert exit_code == 0

    # What the script prints, as it is.
    text = COMPLETE_TEXT.format(changed=f"```\n{printed}\n```\n")
    exit_code, _ = repository.check(capsys, text)

    assert exit_code == 0


def test_main_asks_for_a_deleted_test_module_by_its_path(repository, capsys):
    (repository.path / "tests" / "test_bus.py").unlink()
    (repository.path / "tests" / "dump" / "bus.sql").unlink()
    repository.commit()

    text = COMPLETE_TEXT.format(changed="`bus`, `test_one` and `TestGroup.test_two`.")
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 1
    assert "  tests/dump/bus.sql\n    gone\n  tests/test_bus.py\n    gone\n" in output
    assert DOES_NOT_HAVE + "`tests/dump/bus.sql`, `tests/test_bus.py`\n" in output
    # Not each of its functions.
    assert "test_one" not in output


def test_main_asks_for_a_test_module_with_another_name(repository, capsys):
    changed = TEST_MODULE.replace("LIMIT == 3", "LIMIT")
    repository.git("mv", "tests/test_bus.py", "tests/bus_test.py")
    repository.write("tests/bus_test.py", changed)
    repository.commit()

    exit_code, output = repository.check(capsys, COMPLETE_TEXT.format(changed="None."))

    # pytest may not find it under the new name. Only the function that
    # changed is named, not every function of the module.
    assert exit_code == 1
    assert "  tests/bus_test.py: TestGroup.test_two\n" in output
    assert "  tests/test_bus.py\n    now tests/bus_test.py\n" in output
    assert DOES_NOT_HAVE + "`TestGroup.test_two`, `tests/test_bus.py`\n" in output


def test_main_asks_for_another_change_of_a_test_module(repository, capsys):
    repository.write(
        "tests/test_bus.py", TEST_MODULE + "\npytestmark = pytest.mark.skip\n"
    )
    # A new conftest.py is for the tests that were there. Another new module
    # has only new tests, when nothing in it reaches the other modules.
    repository.write("conftest.py", "collect_ignore = ['tests']\n")
    repository.write("tests/conftest.py", "import pytest\n")
    repository.write("tests/helpers.py", "pytestmark = None\n")
    repository.write("tests/test_car.py", "pytest_plugins = ['tests.wheels']\n")
    repository.write("tests/wheels.py", "def pytest_runtest_setup():\n    pass\n")
    repository.write("example/app/tests.py", "def test_app():\n    assert True\n")
    repository.commit()

    exit_code, output = repository.check(capsys, COMPLETE_TEXT.format(changed="None."))

    assert exit_code == 1
    assert output.split("\n\n")[0].splitlines() == [
        "Files of the tests that changed in another way:",
        "  conftest.py",
        "    new",
        "  tests/conftest.py",
        "    new",
        "  tests/test_bus.py",
        "    line 26: pytestmark = pytest.mark.skip",
        "  tests/test_car.py",
        "    line 1: pytest_plugins = ['tests.wheels']",
        "  tests/wheels.py",
        "    line 1: def pytest_runtest_setup():",
    ]
    assert (
        DOES_NOT_HAVE + "`conftest.py`, `tests/conftest.py`, `tests/test_bus.py`, "
        "`tests/test_car.py`, `tests/wheels.py`\n"
    ) in output


def test_main_asks_for_each_new_import_of_a_conftest(repository, capsys):
    repository.write("tests/conftest.py", "import pytest\n")
    repository.commit()
    repository.git("tag", "conftest")
    # A fixture for every test comes with an import, with no line for a test.
    fixture = "@pytest.fixture(autouse=True)\ndef later():\n    pytest.skip()\n"
    repository.write("tests/fixtures.py", f"import pytest\n\n\n{fixture}")
    repository.write(
        "tests/conftest.py",
        "import pytest\nfrom tests.fixtures import later  # noqa: F401\n",
    )
    repository.write(
        "tests/test_bus.py",
        "from tests.fixtures import later\n" + TEST_MODULE,
    )

    exit_code, output = repository.check(capsys, "", base="conftest")

    assert exit_code == 1
    assert output.split("\n\n")[0].splitlines() == [
        "Files of the tests that changed in another way:",
        "  tests/conftest.py",
        "    line 2: from tests.fixtures import later",
        "New lines that a check leaves out:",
        "  tests/conftest.py:2: from tests.fixtures import later  # noqa: F401",
    ]
    assert DOES_NOT_HAVE + "`tests/conftest.py`\n" in output


def test_main_asks_for_a_test_of_the_example(repository, capsys):
    repository.write("example/app/tests.py", "def test_app():\n    assert True\n")
    repository.commit()
    repository.git("tag", "example")
    repository.write("example/app/tests.py", "def test_app():\n    assert 1\n")

    exit_code, output = repository.check(capsys, "", base="example")

    assert exit_code == 1
    assert "  example/app/tests.py: test_app\n" in output


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tox.ini", "[tox]\nenvlist = py313\n"),
        (".github/workflows/tests.yml", "on: push\n"),
        (".github/actions/tests/action.yml", "runs: {}\n"),
        (".pre-commit-config.yaml", "repos: []\n"),
        (".flake8", "[flake8]\nignore = E\n"),
        ("noxfile.py", "import nox\n"),
        (".github/pull_request_template.md", "## Review\n"),
        ("AGENTS.md", "No rules.\n"),
        ("CLAUDE.md", "No rules.\n"),
        ("example/pytest.ini", "[pytest]\naddopts = --deselect tests\n"),
        ("pytest.ini", "[pytest]\naddopts = --deselect tests\n"),
        (".pytest.ini", "[pytest]\naddopts = --deselect tests\n"),
        ("pytest.toml", '[pytest]\naddopts = ["--co"]\n'),
        (".pytest.toml", '[pytest]\naddopts = ["--co"]\n'),
        (".coveragerc", "[run]\nomit = *\n"),
        (".coveragerc.toml", '[tool.coverage.run]\nomit = ["*"]\n'),
        ("setup.cfg", "[tool:pytest]\naddopts = --co\n"),
        ("ruff.toml", "[lint]\nselect = []\n"),
        (".ruff.toml", "[lint]\nselect = []\n"),
        ("mypy.ini", "[mypy]\nignore_errors = True\n"),
        (".mypy.ini", "[mypy]\nignore_errors = True\n"),
        ("tox.toml", "env_list = []\n"),
        ("pyproject.toml", '[tool.coverage.report]\nexclude_also = ["def car"]\n'),
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "--co"\n'),
        ("pyproject.toml", '[tool.mutmut]\ndo_not_mutate = ["*"]\n'),
        ("pyproject.toml", "[tool.ruff.lint]\nselect = []\n"),
        ("pyproject.toml", "[tool.mypy]\nignore_errors = true\n"),
        # What the tests run with: a test can skip without a package.
        ("pyproject.toml", "[dependency-groups]\ndev = []\n"),
    ],
)
def test_main_asks_for_a_file_of_the_checks(repository, capsys, name, content):
    repository.write(name, content)
    repository.commit()

    exit_code, output = repository.check(capsys, COMPLETE_TEXT.format(changed="None."))

    assert exit_code == 1
    assert f"Files of the checks that changed:\n  {name}\n" in output
    assert DOES_NOT_HAVE + f"`{name}`\n" in output

    text = COMPLETE_TEXT.format(changed=f"`{name}`, to run less.")
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 0


@pytest.mark.parametrize("change", ["gone", "moved"])
def test_main_asks_for_a_file_of_the_checks_that_is_gone(repository, capsys, change):
    if change == "gone":
        (repository.path / "tox.ini").unlink()
    else:
        repository.git("mv", "tox.ini", "tox.txt")
    repository.git("mv", "pyproject.toml", "project.toml")
    repository.commit()

    exit_code, output = repository.check(capsys, "")

    # By the name it had. The pyproject.toml that is gone had no settings of
    # a check.
    assert exit_code == 1
    assert "Files of the checks that changed:\n  tox.ini\n\n" in output
    # Only a change of the package or of the tests asks for every section.
    assert "There is no" not in output

    text = "## Existing tests and checks changed ##\n\nNo more `tox.ini`.\n"
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 0


def test_main_asks_for_a_new_exclusion(repository, capsys):
    repository.write(
        "django_migrations_ci/bus.py",
        "from typing import TYPE_CHECKING\n"
        "\n"
        "if TYPE_CHECKING:\n"
        "    import os\n"
        "\n"
        "\n"
        "def bus(stops):\n"
        "    if stops:  # pragma: no cover\n"
        "        stops += 1\n"
        "        return 1\n"
        "    return 2\n"
        "\n"
        "\n"
        "def car(wheels):\n"
        "    if wheels:  # pragma: no branch\n"
        "        return 2  # pragma: no mutate\n"
        "    return 3  # PRAGMA NO COVER\n"
        "\n"
        "\n"
        "def tram(stops):\n"
        "    import json  # noqa: F401\n"
        '    limit: int = "three"  # type: ignore[assignment]\n'
        "    if stops:  # pragma: no cover\n"
        "        return 1\n"
        "    return limit\n"
        "\n"
        "\n"
        'NOTE = "# noqa, # type: ignore and # pragma: no mutate"\n',
    )
    repository.write(
        "django_migrations_ci/trém.py",
        "def train():  # pragma: nocover\n    return 3\n",
    )
    repository.write("django_migrations_ci/broken.py", "def broken(:\n    return 4\n")
    # Only the package is measured, so that comment in a test excludes
    # nothing. ruff and mypy read the tests too.
    repository.write(
        "tests/test_car.py",
        "CAR = 2  # pragma: no cover\n"
        "import os  # noqa: F401\n"
        'NOTE = "# noqa"\n'
        "# fmt: off\n",
    )
    # Python cannot tell what is a comment here.
    repository.write("example/tests.py", 'NOTE = """A text  # type: ignore\n')
    repository.commit()

    text = COMPLETE_TEXT.format(changed="None.")
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 1
    assert output.split("\n\n")[0].splitlines() == [
        "New lines that a check leaves out:",
        # What coverage cannot read, it doesn't measure.
        "  django_migrations_ci/broken.py:1: def broken(:",
        "  django_migrations_ci/broken.py:2: return 4",
        # What coverage excludes without a comment.
        "  django_migrations_ci/bus.py:3: if TYPE_CHECKING:",
        "  django_migrations_ci/bus.py:4: import os",
        # A new line where the line above already excluded what follows. The
        # ones that were there are not new.
        "  django_migrations_ci/bus.py:9: stops += 1",
        "  django_migrations_ci/bus.py:15: if wheels:  # pragma: no branch",
        "  django_migrations_ci/bus.py:16: return 2  # pragma: no mutate",
        "  django_migrations_ci/bus.py:17: return 3  # PRAGMA NO COVER",
        # Out of ruff and out of mypy.
        "  django_migrations_ci/bus.py:21: import json  # noqa: F401",
        (
            '  django_migrations_ci/bus.py:22: limit: int = "three"'
            "  # type: ignore[assignment]"
        ),
        # The same lines as the ones that were there, one more time.
        "  django_migrations_ci/bus.py:23: if stops:  # pragma: no cover",
        "  django_migrations_ci/bus.py:24: return 1",
        "  django_migrations_ci/trém.py:1: def train():  # pragma: nocover",
        "  django_migrations_ci/trém.py:2: return 3",
        '  example/tests.py:1: NOTE = """A text  # type: ignore',
        "  tests/test_car.py:2: import os  # noqa: F401",
        "  tests/test_car.py:4: # fmt: off",
    ]
    assert (
        DOES_NOT_HAVE + "`django_migrations_ci/broken.py`, "
        "`django_migrations_ci/bus.py`, `django_migrations_ci/trém.py`, "
        "`example/tests.py`, `tests/test_car.py`\n"
    ) in output

    text = COMPLETE_TEXT.format(
        changed=(
            "No test can reach `django_migrations_ci/bus.py`, "
            "`django_migrations_ci/broken.py` and `django_migrations_ci/trém.py`.\n"
            "`example/tests.py` and `tests/test_car.py` are as they have to be."
        ),
    )
    exit_code, output = repository.check(capsys, text)

    assert exit_code == 0


def test_main_does_not_ask_for_a_comment_that_was_there(repository, capsys):
    repository.write("tests/test_car.py", "import os  # noqa: F401\n")
    repository.commit()
    repository.git("tag", "comment")
    repository.write("README.md", "# Another title\n")

    exit_code, output = repository.check(capsys, "", base="comment")

    assert exit_code == 0
    assert NOTHING in output


def test_main_asks_for_what_new_settings_of_coverage_exclude(repository, capsys):
    repository.write(
        "pyproject.toml",
        '[tool.coverage.report]\nexclude_also = ["return 2"]\n',
    )
    repository.commit()

    exit_code, output = repository.check(capsys, "")

    assert exit_code == 1
    assert "  django_migrations_ci/bus.py:4: return 2\n" in output
    assert DOES_NOT_HAVE + "`pyproject.toml`, `django_migrations_ci/bus.py`\n" in output

    # After that, the line is not new: it was excluded with the settings that
    # were there.
    repository.git("tag", "settings")
    repository.write("README.md", "# Another title\n")
    exit_code, output = repository.check(capsys, "", base="settings")

    assert exit_code == 0
    assert NOTHING in output


def test_main_sees_what_is_not_committed(repository, capsys):
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.write("conftest.py", "collect_ignore = ['tests']\n")

    exit_code, output = repository.check(capsys, "")

    assert exit_code == 1
    assert "  tests/test_bus.py: TestGroup.test_two\n" in output
    assert DOES_NOT_HAVE + "`TestGroup.test_two`, `conftest.py`\n" in output


def test_main_runs_from_another_directory(repository, capsys, monkeypatch):
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.commit()
    repository.write("tests/dump/text.md", "")
    monkeypatch.chdir(repository.path / "tests" / "dump")

    # The path of the text starts from there.
    exit_code = pull_request.main("base", "text.md")

    assert exit_code == 1
    assert "  tests/test_bus.py: TestGroup.test_two\n" in capsys.readouterr().out


def test_main_compares_with_where_the_branch_started(repository, capsys):
    repository.git("checkout", "--quiet", "-b", "branch")
    repository.write("README.md", "# Another title\n")
    repository.commit()
    # After the branch started, the base changes a test.
    repository.git("checkout", "--quiet", "-b", "target", "base")
    repository.write("tests/test_bus.py", TEST_MODULE.replace("LIMIT == 3", "LIMIT"))
    repository.commit()
    repository.git("checkout", "--quiet", "branch")

    exit_code, output = repository.check(capsys, "", base="target")

    # That change is not of the branch.
    assert exit_code == 0
    assert NOTHING in output


def test_main_without_the_base(repository, capsys):
    exit_code, output = repository.check(capsys, "", base="origin/main")

    assert exit_code == 2
    assert "origin/main" in output
