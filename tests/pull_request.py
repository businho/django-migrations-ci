"""Check that a pull request says what it does to the tests and to the checks.

A pull request can turn a failing check green by changing a test, by taking a
line out of a check or by changing the check. That can be right, and then its
text says so. This script finds those changes and fails when the text doesn't
name them:

    python tests/pull_request.py [BASE [TEXT]]

BASE is the branch that the pull request goes to, origin/main when not given:
the work tree is compared with the commit where it left that branch. TEXT is a
file with the text of the pull request. Without it the script only prints what
the text has to name. The rules are in AGENTS.md.

It ends with 0 when the text names everything, with 1 when it doesn't, and
with 2 when it could not look.

It is a list for who reads the pull request, and it doesn't find every way to
make a test weaker: it is not a reason to leave the tests unread.
"""

import ast
import builtins
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path

import coverage

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

PACKAGE = "django_migrations_ci/"
# The tests, and the project that the example workflow tests.
TESTS = ("tests/", "example/")
# The files that say what a check does, in any directory.
SETTINGS = {
    ".coveragerc",
    ".coveragerc.toml",
    ".mypy.ini",
    ".pytest.ini",
    ".pytest.toml",
    ".ruff.toml",
    "mypy.ini",
    "pytest.ini",
    "pytest.toml",
    "ruff.toml",
    "setup.cfg",
    "tox.ini",
    "tox.toml",
}
# The workflows, and the rules.
CHECKS = (
    ".github/pull_request_template.md",
    ".github/workflows/*",
    "AGENTS.md",
    "CLAUDE.md",
)
PYPROJECT = "pyproject.toml"
# The tables of its [tool] that say what a check does.
TABLES = ("coverage", "mutmut", "mypy", "pytest", "ruff")
# Names that pytest reads in a module or in a class.
MAGIC = {
    "__test__",
    "__unittest_skip__",
    "collect_ignore",
    "collect_ignore_glob",
    "pytest_plugins",
    "pytestmark",
}
# The ones that reach the tests of other modules.
OUTWARD = {"collect_ignore", "collect_ignore_glob", "pytest_plugins"}
# Functions that pytest calls around the tests.
XUNIT = {
    "setUp",
    "setUpClass",
    "setUpModule",
    "setup_class",
    "setup_function",
    "setup_method",
    "setup_module",
    "tearDown",
    "tearDownClass",
    "tearDownModule",
    "teardown_class",
    "teardown_function",
    "teardown_method",
    "teardown_module",
}
# A comment that takes a line out of ruff or of mypy.
IGNORED = re.compile(r"#\s*(ruff:\s*)?noqa\b|#\s*type:\s*ignore\b|#\s*mypy:")
# The sections of .github/pull_request_template.md, in lower case.
SECTIONS = (
    "what changes",
    "tests that fail without this change",
    "existing tests and checks changed",
    "review",
    "checked and not checked",
)
# The one that names what this script finds.
NAMED_IN = "existing tests and checks changed"
# What a reader of a text doesn't see as text, whichever starts first: a block
# of code, a span of code, a comment, the definition of a link.
PIECE = re.compile(
    r"^ {0,3}(?P<fence>`{3,}(?=[^`\n]*\n)|~{3,})[^\n]*\n"
    r"(?P<block>.*?)(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)"
    r"|(?P<ticks>`+)(?P<span>(?:(?!\n[ \t]*\n).)+?)(?P=ticks)(?!`)"
    r"|<!--.*?(?:-->|\Z)"
    r"|^ {0,3}\[[^\]\n]+\]:[^\n]*$",
    re.DOTALL | re.MULTILINE,
)


def git(*args):
    """Return what a git command prints, as bytes: a file has any encoding."""
    command = ["git", *args]
    return subprocess.run(command, check=True, capture_output=True).stdout


def differences(base):
    """Return the files of the work tree that differ from a commit.

    Each one with a letter for what happened to it, as git gives it, and with
    the path it had in the commit, which is another for a renamed file.
    """
    fields = os.fsdecode(git("diff", "--name-status", "-z", "--find-renames", base))
    fields = fields.split("\0")
    files = []
    while fields[0]:
        status = fields.pop(0)[0]
        old = fields.pop(0)
        new = fields.pop(0) if status in "CR" else old
        files.append((status, new, old))
    untracked = os.fsdecode(git("ls-files", "--others", "--exclude-standard", "-z"))
    files += [("A", path, path) for path in untracked.split("\0") if path]
    return files


def is_test_module(path):
    """Tell whether pytest can run code of a file in the tests it has."""
    in_tests = path.startswith(TESTS) or Path(path).name == "conftest.py"
    return in_tests and path.endswith(".py")


def is_check(path):
    in_checks = any(fnmatch.fnmatchcase(path, pattern) for pattern in CHECKS)
    return in_checks or Path(path).name in SETTINGS


def _scope(body):
    """Return what a module or a class has: functions, classes, imports, the rest."""
    functions = {}
    classes = {}
    imports = {}
    others = []
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            functions.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.ClassDef):
            classes.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            source = (getattr(node, "level", None), getattr(node, "module", None))
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imports[(bound, alias.name, *source)] = node
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            # Not a docstring, or another value that nothing reads.
            others.append(node)
    return functions, classes, imports, others


def _assigned(node):
    """Return the names that a plain assignment binds, or None for another statement."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return None
    if not all(isinstance(target, ast.Name) for target in targets):
        return None
    return {target.id for target in targets}


def _header(node):
    """Return what a class is besides its body: bases, keywords and decorators."""
    return [
        ast.dump(part) for part in (*node.bases, *node.keywords, *node.decorator_list)
    ]


def _trees(nodes):
    return [ast.dump(node) for node in nodes]


def _line(node, *, gone=False):
    """Return a statement for a person to find: its line and how it starts."""
    start = ast.unparse(node).splitlines()[0]
    return f"{'no more ' if gone else ''}line {node.lineno}: {start}"


def _decorator(node):
    """Return the name of what decorates: fixture for `@pytest.fixture(scope=...)`."""
    if isinstance(node, ast.Call):
        node = node.func
    return getattr(node, "attr", getattr(node, "id", ""))


def _is_for_pytest(name, nodes):
    """Tell whether pytest uses a new function without a test that asks for it by name.

    A hook, a function that it calls around the tests, or a fixture: one can
    be for every test, or take the place of another with the same name. A
    function with a decorator that is not a test may be a fixture too, under
    another name.
    """
    decorators = [_decorator(d) for node in nodes for d in node.decorator_list]
    if name.startswith("pytest_") or name in XUNIT or "fixture" in decorators:
        return True
    return bool(decorators) and not name.startswith("test")


def _compare(old_body, new_body, prefix, names, others):
    """Compare two versions of a module or of a class.

    The functions that have to be named go to `names`, and the other
    statements that can reach the tests that were there go to `others`.
    """
    old_functions, old_classes, old_imports, old_others = _scope(old_body)
    new_functions, new_classes, new_imports, new_others = _scope(new_body)

    taken = {*old_functions, *old_classes, *(bound for bound, *_ in old_imports)}
    for node in old_others:
        taken |= _assigned(node) or set()

    def reaches_the_old_tests(name):
        # A new value for a name that they use, that pytest reads or that
        # Python has without an import.
        return name in taken or name in MAGIC or hasattr(builtins, name)

    for name, nodes in old_functions.items():
        if _trees(new_functions.get(name, [])) != _trees(nodes):
            names.append(prefix + name)
    for name, nodes in new_functions.items():
        if name not in old_functions:
            if _is_for_pytest(name, nodes):
                names.append(prefix + name)
            elif reaches_the_old_tests(name):
                others.append(_line(nodes[0]))

    for name, old_nodes in old_classes.items():
        new_nodes = new_classes.get(name, [])
        for index, old_node in enumerate(old_nodes):
            inner = f"{prefix}{name}."
            if index >= len(new_nodes):
                others.append(_line(old_node, gone=True))
                _compare(old_node.body, [], inner, names, [])
                continue
            new_node = new_nodes[index]
            if _header(old_node) != _header(new_node):
                others.append(_line(new_node))
            _compare(old_node.body, new_node.body, inner, names, others)
        others += [_line(node) for node in new_nodes[len(old_nodes) :]]
    # A class with a new name has only new tests.
    others += [
        _line(nodes[0])
        for name, nodes in new_classes.items()
        if name not in old_classes and reaches_the_old_tests(name)
    ]

    # An import that is gone can be of a fixture, which no line names. A new
    # one counts when it gives another value to a name.
    others += [
        _line(node, gone=True)
        for key, node in old_imports.items()
        if key not in new_imports
    ]
    others += [
        _line(node)
        for key, node in new_imports.items()
        if key not in old_imports and (key[0] == "*" or reaches_the_old_tests(key[0]))
    ]

    old_trees = Counter(_trees(old_others))
    new_trees = Counter(_trees(new_others))
    gone = old_trees - new_trees
    for node in old_others:
        tree = ast.dump(node)
        if gone[tree]:
            gone[tree] -= 1
            others.append(_line(node, gone=True))
    added = new_trees - old_trees
    for node in new_others:
        tree = ast.dump(node)
        if not added[tree]:
            continue
        added[tree] -= 1
        # Only a value for new names changes nothing for what was there, when
        # no call makes it: `pytest.importorskip` skips the module.
        assigned = _assigned(node)
        calls = any(
            isinstance(part, ast.Call | ast.NamedExpr) for part in ast.walk(node)
        )
        if (
            assigned is None
            or calls
            or any(reaches_the_old_tests(name) for name in assigned)
        ):
            others.append(_line(node))


def changed(old, new):
    """Return what a new version of a test module does to the tests it had.

    The names of the functions that changed or are gone, and of the new
    fixtures and hooks of pytest. Then the other statements that can reach
    the tests that were there, each as a line for a person to find. New
    tests don't count, and neither does what only they use: a helper, a
    class, a constant, an import.
    Functions are compared by their syntax tree, which is the same after a
    change of formatting or of a comment.
    """
    try:
        old_body = ast.parse(old).body
        new_body = ast.parse(new).body
    except (SyntaxError, ValueError):
        return [], ["Python cannot read it"]
    names = []
    others = []
    _compare(old_body, new_body, "", names, others)
    return names, list(dict.fromkeys(others))


def reaches_out(source):
    """Return the statements of a new test module that reach the other modules."""
    try:
        functions, _, _, others = _scope(ast.parse(source).body)
    except (SyntaxError, ValueError):
        return []
    hooks = [
        nodes[0] for name, nodes in functions.items() if name.startswith("pytest_")
    ]
    magic = [node for node in others if (_assigned(node) or set()) & OUTWARD]
    return [_line(node) for node in (*hooks, *magic)]


def settings(text):
    """Return what a pyproject.toml says to the checks, and what they run with."""
    try:
        project = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return text
    tool = project.get("tool", {})
    return {
        "dependency-groups": project.get("dependency-groups"),
        **{name: tool.get(name) for name in TABLES},
    }


def exclusions(root):
    """Return the lines of the package in a directory that a check leaves out.

    By file: the lines that coverage excludes with the settings it finds in
    the directory, the ones it doesn't ask both branches of, and the ones
    with a comment for mutmut, ruff or mypy to skip them.
    """
    cwd = Path.cwd()
    # The settings of the directory, not the ones of a coverage that runs now.
    rcfile = os.environ.pop("COVERAGE_RCFILE", None)
    os.chdir(root)
    try:
        cov = coverage.Coverage(data_file=None)
        partial = [
            re.compile(pattern) for pattern in cov.get_option("report:partial_branches")
        ]
        found = {}
        for path in sorted(Path(PACKAGE).rglob("*.py")):
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            try:
                excluded = set(cov.analysis2(str(path))[2])
            except coverage.CoverageException:
                # Not Python that coverage can read: nothing of it is measured.
                excluded = set(range(1, len(lines) + 1))
            left_out = [
                (number, line.strip())
                for number, line in enumerate(lines, start=1)
                if line.strip()
                and (
                    number in excluded
                    or any(pattern.search(line) for pattern in partial)
                    or ("# pragma:" in line and "no mutate" in line)
                    or IGNORED.search(line)
                )
            ]
            if left_out:
                found[path.as_posix()] = left_out
        return found
    finally:
        os.chdir(cwd)
        if rcfile is not None:
            os.environ["COVERAGE_RCFILE"] = rcfile


def new_exclusions(base):
    """Return the lines that `exclusions` finds now and didn't find in a commit."""
    with tempfile.TemporaryDirectory() as directory:
        # The package and the settings of coverage, as they were.
        configuration = {PYPROJECT, *SETTINGS}
        names = os.fsdecode(git("ls-tree", "-r", "--name-only", "-z", base))
        for name in names.split("\0"):
            in_package = name.startswith(PACKAGE) and name.endswith(".py")
            if in_package or name in configuration:
                path = Path(directory, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(git("show", f"{base}:{name}"))
        before = exclusions(directory)

    new = {}
    for path, lines in exclusions(".").items():
        left = Counter(line for _, line in before.get(path, []))
        for number, line in lines:
            if left[line]:
                left[line] -= 1
            else:
                new.setdefault(path, []).append((number, line))
    return new


def findings(base):
    """Return what the work tree does, since a commit, that the text has to name.

    The functions of each test module, the other changes of each file of the
    tests, the files of the checks and the lines of the package that a check
    leaves out. Then whether the package or the tests changed at all.
    """
    functions = {}
    tests = {}
    checks = []
    code_changed = False
    for status, path, old_path in differences(base):
        code = (PACKAGE, *TESTS)
        code_changed = (
            code_changed or path.startswith(code) or old_path.startswith(code)
        )
        if is_check(path) or is_check(old_path):
            checks.append(old_path if is_check(old_path) else path)
        elif PYPROJECT in (path, old_path):
            old = git("show", f"{base}:{old_path}").decode() if status != "A" else ""
            new = Path(path).read_text(encoding="utf-8") if status != "D" else ""
            if settings(old) != settings(new):
                checks.append(PYPROJECT)
        elif status != "A" and is_test_module(old_path):
            if status == "D":
                tests[old_path] = ["gone"]
                continue
            names, others = changed(
                git("show", f"{base}:{old_path}"),
                Path(path).read_bytes(),
            )
            if path != old_path:
                # pytest may not find it under the new name.
                others.insert(0, f"now {path}")
            if names:
                functions[path] = names
            if others:
                tests[old_path] = others
        elif is_test_module(path):
            # A new module has only new tests, but a new conftest.py is for
            # the tests around it.
            is_conftest = Path(path).name == "conftest.py"
            others = ["new"] if is_conftest else reaches_out(Path(path).read_bytes())
            if others:
                tests[path] = others
        elif status != "A" and old_path.startswith("tests/"):
            # A file that the tests read.
            tests[old_path] = ["gone" if status == "D" else "changed"]
    return functions, tests, checks, new_exclusions(base), code_changed


def sections(body):
    """Return what a reader sees in each section of a text, by its title in lower case.

    For each section its text, and then the code in it: the blocks between
    two lines of backticks or of tildes, and the spans between backticks. A
    comment and the definition of a link are not seen, and a comment that
    never ends hides everything after it. A title is a line that starts with
    two number signs.
    """
    codes = []

    def keep(match):
        code = match["block"] if match["fence"] else match["span"]
        if code is None:
            return ""
        codes.append(code)
        return f"\0{len(codes) - 1}\0"

    def code_of(match):
        return codes[int(match[1])]

    found = {}
    title = None
    # Code is put aside first, so that a title or a comment in it is not one.
    for line in PIECE.sub(keep, body.replace("\0", "")).splitlines():
        heading = re.fullmatch(r"## +(.*?)[ #]*", line)
        if heading:
            title = heading[1].rstrip(":").strip().lower()
            found[title] = ([], [])
        elif title is not None:
            text, code = found[title]
            text.append(re.sub(r"\0(\d+)\0", code_of, line))
            code += [codes[int(number)] for number in re.findall(r"\0(\d+)\0", line)]
    return {
        title: ("\n".join(text).strip(), code) for title, (text, code) in found.items()
    }


def unnamed(code, functions, paths):
    """Return the functions and the paths that the code of a text doesn't name.

    A name is a whole word of the code: `tests/dump/bus.sql` doesn't name
    `bus`. `tests/test_bus.py::TestCase::test_one`, as pytest writes it, names
    the path and `TestCase.test_one`.
    """
    words = set()
    for piece in code:
        for part in re.split(r"[\s,;]+", unicodedata.normalize("NFC", piece)):
            word = part.strip("()[]{}'\"").removeprefix("./")
            path, _, name = word.partition("::")
            words |= {path, name} if path.endswith(".py") else {word}
    return [
        name
        for name in (*functions, *paths)
        if not {
            unicodedata.normalize("NFC", name),
            name.replace(".", "::"),
        }
        & words
    ]


def check(base, text_file):
    functions, tests, checks, excluded, code_changed = findings(base)

    if functions:
        print(
            "Functions of the tests that changed or are gone, new fixtures and hooks:"
        )
        for path, names in functions.items():
            print(f"  {path}: {', '.join(names)}")
    if tests:
        print("Files of the tests that changed in another way:")
        for path, others in tests.items():
            print(f"  {path}")
            for other in others:
                print(f"    {other}")
    if checks:
        print("Files of the checks that changed:")
        for path in checks:
            print(f"  {path}")
    if excluded:
        print("New lines of the package that a check leaves out:")
        for path, lines in excluded.items():
            for number, line in lines:
                print(f"  {path}:{number}: {line}")
    names = [name for names in functions.values() for name in names]
    paths = [*tests, *checks, *excluded]
    if not names and not paths:
        print(
            "No existing test or check changed, and no line was taken out of a check."
        )

    if text_file is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print("\nNo file with the text of the pull request was given.")
            return 2
        print(
            "\nThe text of the pull request was not checked: no file with it was given."
        )
        return 0

    texts = sections(text_file.read_text(encoding="utf-8"))
    problems = []
    missing = unnamed(texts.get(NAMED_IN, ("", []))[1], names, paths)
    if missing:
        problems.append(
            f'The section "{NAMED_IN.capitalize()}" doesn\'t have, between backticks: '
            + ", ".join(f"`{name}`" for name in missing),
        )
    if code_changed:
        problems += [
            f'There is no "## {title.capitalize()}" section, or it is empty.'
            for title in SECTIONS
            if not texts.get(title, ("", []))[0]
        ]
    if problems:
        print("\nThe text of the pull request is not complete, see AGENTS.md:")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print("\nThe text of the pull request names all of that.")
    return 0


def main(base="origin/main", text_file=None):
    try:
        # Before the directory changes, which a path may start from.
        text_file = text_file and Path(text_file).resolve()
        os.chdir(os.fsdecode(git("rev-parse", "--show-toplevel")).strip())
        base = git("merge-base", base, "HEAD").decode().strip()
        return check(base, text_file)
    except subprocess.CalledProcessError as error:
        print(error.stderr.decode(errors="replace").strip())
    except (OSError, UnicodeDecodeError) as error:
        print(f"{type(error).__name__}: {error}")
    return 2


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
