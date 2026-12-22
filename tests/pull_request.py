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
# The files that say what the checks do, and these rules.
CHECKS = (
    ".coveragerc",
    ".github/pull_request_template.md",
    ".github/workflows/*",
    "AGENTS.md",
    "CLAUDE.md",
    "pytest.ini",
    "*/pytest.ini",
    "setup.cfg",
    "tox.ini",
)
PYPROJECT = "pyproject.toml"
# The tables of its [tool] that say what the checks do.
TABLES = ("coverage", "mutmut", "mypy", "pytest", "ruff")
# Names that pytest reads in a module or in a class.
MAGIC = {
    "__test__",
    "collect_ignore",
    "collect_ignore_glob",
    "pytest_plugins",
    "pytestmark",
}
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


def git(*args):
    """Return what a git command prints, as bytes: a file has any encoding."""
    command = ["git", *args]
    return subprocess.run(command, check=True, capture_output=True).stdout


def differences(base):
    """Return the files of the work tree that differ from a commit.

    Each one with a letter for what happened to it, as git gives it, and with
    the path it had in the commit, which is another for a renamed file.
    """
    fields = git("diff", "--name-status", "-z", "--find-renames", base).decode()
    fields = fields.split("\0")
    files = []
    while fields[0]:
        status = fields.pop(0)[0]
        old = fields.pop(0)
        new = fields.pop(0) if status in "CR" else old
        files.append((status, new, old))
    untracked = git("ls-files", "--others", "--exclude-standard", "-z").decode()
    files += [("A", path, path) for path in untracked.split("\0") if path]
    return files


def is_test_module(path):
    """Tell whether pytest can run code of a file in the tests it has."""
    in_tests = path.startswith(TESTS) or Path(path).name == "conftest.py"
    return in_tests and path.endswith(".py")


def is_check(path):
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in CHECKS)


def _scope(body):
    """Return what a module or a class has: functions, classes, imports, the rest."""
    functions = {}
    classes = {}
    imports = set()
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
                imports.add((bound, alias.name, *source))
        else:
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


def _is_for_pytest(name, nodes):
    """Tell whether pytest uses a function without a test that asks for it by name.

    A hook, or a fixture: one can be for every test, or take the place of
    another with the same name.
    """
    decorators = [ast.unparse(d) for node in nodes for d in node.decorator_list]
    return name.startswith("pytest_") or any("fixture" in d for d in decorators)


def _compare(old_body, new_body, prefix, names):
    """Compare two versions of a module or of a class.

    The functions that have to be named go to `names`. Return whether there
    is another change that can reach the tests that were there.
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

    other = False

    for name, nodes in old_functions.items():
        if _trees(new_functions.get(name, [])) != _trees(nodes):
            names.append(prefix + name)
    for name, nodes in new_functions.items():
        if name not in old_functions:
            if _is_for_pytest(name, nodes):
                names.append(prefix + name)
            other = other or reaches_the_old_tests(name)

    for name, old_nodes in old_classes.items():
        new_nodes = new_classes.get(name, [])
        other = other or len(new_nodes) != len(old_nodes)
        for index, old_node in enumerate(old_nodes):
            inner = f"{prefix}{name}."
            if index >= len(new_nodes):
                _compare(old_node.body, [], inner, names)
                continue
            new_node = new_nodes[index]
            other = other or _header(old_node) != _header(new_node)
            other = _compare(old_node.body, new_node.body, inner, names) or other
    # A class with a new name has only new tests.
    other = other or any(
        reaches_the_old_tests(name) for name in new_classes if name not in old_classes
    )

    # An import that is gone fails where its name is used. A new one counts
    # when it gives another value to a name.
    other = other or any(
        bound == "*" or reaches_the_old_tests(bound)
        for bound, *_ in new_imports - old_imports
    )

    old_trees = Counter(_trees(old_others))
    new_trees = Counter(_trees(new_others))
    other = other or bool(old_trees - new_trees)
    added = new_trees - old_trees
    for node in new_others:
        tree = ast.dump(node)
        if not added[tree]:
            continue
        added[tree] -= 1
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            # A docstring, or a value that nothing reads.
            continue
        # Only a value for new names changes nothing for what was there, when
        # no call makes it: `pytest.importorskip` skips the module.
        assigned = _assigned(node)
        calls = any(
            isinstance(part, ast.Call | ast.NamedExpr) for part in ast.walk(node)
        )
        other = other or assigned is None or calls
        other = other or any(reaches_the_old_tests(name) for name in assigned or ())

    return other


def changed(old, new):
    """Return what a new version of a test module does to the tests it had.

    The names of the functions that changed or are gone, and of the new
    fixtures and hooks of pytest. Then whether another statement can reach
    the tests that were there. New tests don't count, and neither does what
    only they use: a helper, a class, a constant, an import.
    Functions are compared by their syntax tree, which is the same after a
    change of formatting or of a comment.
    """
    try:
        old_body = ast.parse(old).body
        new_body = ast.parse(new).body
    except (SyntaxError, ValueError):
        return [], True
    names = []
    other = _compare(old_body, new_body, "", names)
    return names, other


def settings(text):
    """Return what a pyproject.toml says to the checks."""
    try:
        tool = tomllib.loads(text).get("tool", {})
    except tomllib.TOMLDecodeError:
        return text
    return {name: tool.get(name) for name in TABLES}


def exclusions(root):
    """Return the lines of the package in a directory that a check leaves out.

    By file: the lines that coverage excludes with the settings it finds in
    the directory, the ones it doesn't ask both branches of, and the ones
    that mutmut doesn't change.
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
        configuration = {PYPROJECT, ".coveragerc", "setup.cfg", "tox.ini"}
        names = git("ls-tree", "-r", "--name-only", "-z", base).decode().split("\0")
        for name in names:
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

    The functions of each test module, the other files of the tests, the
    files of the checks and the lines of the package that a check leaves
    out. Then whether the package or the tests changed at all.
    """
    functions = {}
    tests = []
    checks = []
    code_changed = False
    for status, path, old_path in differences(base):
        code = (PACKAGE, *TESTS)
        code_changed = (
            code_changed or path.startswith(code) or old_path.startswith(code)
        )
        if is_check(path) or is_check(old_path):
            checks.append(path if is_check(path) else old_path)
        elif PYPROJECT in (path, old_path):
            old = git("show", f"{base}:{old_path}").decode() if status != "A" else ""
            new = Path(path).read_text(encoding="utf-8") if status != "D" else ""
            if settings(old) != settings(new):
                checks.append(PYPROJECT)
        elif status != "A" and is_test_module(old_path):
            if path != old_path or status == "D":
                # Gone, or with a name under which pytest may not find it.
                tests.append(old_path)
            if status != "D":
                old = git("show", f"{base}:{old_path}")
                names, other = changed(old, Path(path).read_bytes())
                if names:
                    functions[path] = names
                if other and path == old_path:
                    tests.append(path)
        elif is_test_module(path):
            # A new module has only new tests, but a new conftest.py is for
            # the tests around it.
            if Path(path).name == "conftest.py":
                tests.append(path)
        elif status != "A" and old_path.startswith("tests/"):
            # A file that the tests read.
            tests.append(old_path)
    return functions, tests, checks, new_exclusions(base), code_changed


def visible(body):
    """Return the text of a pull request without its comments, which nobody reads.

    A comment that never ends hides everything after it.
    """
    return re.sub(r"<!--.*?(-->|\Z)", "", body, flags=re.DOTALL)


def sections(body):
    """Return the text of each section of a pull request, by its title in lower case."""
    texts = {}
    title = None
    for line in body.splitlines():
        if line.startswith("## "):
            title = line[3:].strip().rstrip(":").strip().lower()
            texts[title] = []
        elif title is not None:
            texts[title].append(line)
    return {title: "\n".join(lines).strip() for title, lines in texts.items()}


def unnamed(text, functions, paths):
    """Return the functions and the paths that a text doesn't name as code.

    As code is between backticks or in a block between two lines of them,
    where a name is not a word of a sentence. `TestCase.test_one` is also
    named as `TestCase::test_one`, as pytest writes it.
    """
    # Every other piece is a block.
    pieces = re.split(r"^\s*```.*$", text, flags=re.MULTILINE)
    code = pieces[1::2]
    for piece in pieces[::2]:
        code += re.findall(r"`([^`\n]+)`", piece)
    code = "\n".join(code)
    missing = []
    for name in functions:
        parts = r"(?:\.|::)".join(re.escape(part) for part in name.split("."))
        if not re.search(rf"(?<![\w.]){parts}(?!\w)", code):
            missing.append(name)
    missing += [
        path
        for path in paths
        if not re.search(rf"(?<![\w/.-]){re.escape(path)}(?![\w/-]|\.\w)", code)
    ]
    return missing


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
        for path in tests:
            print(f"  {path}")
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

    texts = sections(visible(Path(text_file).read_text(encoding="utf-8")))
    problems = []
    missing = unnamed(texts.get(NAMED_IN, ""), names, paths)
    if missing:
        problems.append(
            f'The section "{NAMED_IN.capitalize()}" doesn\'t have, between backticks: '
            + ", ".join(f"`{name}`" for name in missing),
        )
    if code_changed:
        problems += [
            f'There is no "## {title.capitalize()}" section, or it is empty.'
            for title in SECTIONS
            if not texts.get(title)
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
        os.chdir(git("rev-parse", "--show-toplevel").decode().strip())
        base = git("merge-base", base, "HEAD").decode().strip()
        return check(base, text_file)
    except subprocess.CalledProcessError as error:
        print(error.stderr.decode(errors="replace").strip())
        return 2


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
