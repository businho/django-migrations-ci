"""Check that a pull request says what it has to say.

A pull request can turn a failing check green by changing a test, or by taking
a line out of a check. That can be right, and then its text says so. This
script finds those changes and fails when the text doesn't name them:

    python tests/pull_request.py [BASE]

BASE is what the pull request is compared with, origin/main when not given.
The text comes from the PULL_REQUEST_BODY environment variable. Without it the
script only prints what the text has to name. The rules are in AGENTS.md.
"""

import ast
import os
import re
import subprocess
import sys
from collections import Counter

PACKAGE = "django_migrations_ci/"
TESTS = "tests/"
# A comment that takes a line out of coverage or out of the mutation tests.
EXCLUSION = re.compile(r"#\s*pragma:\s*no\s+(cover|branch|mutate)")
# The sections of .github/pull_request_template.md that have to say something
# when the package or the tests change.
SECTIONS = (
    "Tests that fail without this change",
    "Existing tests changed",
    "Review",
)


def git(*args):
    command = ["git", *args]
    return subprocess.run(
        command,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def definitions(source):
    """Return the functions of a module by name, and its other statements.

    Each one as the text of its syntax tree, which is the same after a change
    of formatting or of a comment.
    """
    functions = {}
    others = set()

    def read(body, prefix):
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                functions.setdefault(prefix + node.name, []).append(ast.dump(node))
            elif isinstance(node, ast.ClassDef):
                read(node.body, f"{prefix}{node.name}.")
                # What is left is its name, its bases and its decorators.
                node.body = []
                others.add(ast.dump(node))
            elif not isinstance(node, ast.Import | ast.ImportFrom):
                others.add(ast.dump(node))

    read(ast.parse(source).body, "")
    return functions, others


def changed(base, head):
    """Return what a new version of a module does to what the old one had.

    The names of the functions that changed or are gone, and whether another
    statement is. What the new version adds doesn't count. `head` is None for
    a module that was deleted.
    """
    try:
        base_functions, base_others = definitions(base)
        head_functions, head_others = definitions(head or "")
    except SyntaxError:
        return [], True
    names = [
        name
        for name, trees in base_functions.items()
        if head_functions.get(name) != trees
    ]
    return names, not base_others <= head_others


def exclusions(source):
    """Return the lines with a comment that takes them out of a check."""
    return [
        (number, line.strip())
        for number, line in enumerate(source.splitlines(), start=1)
        if EXCLUSION.search(line)
    ]


def new_exclusions(base, head):
    """Return the lines of `exclusions` that the old version didn't have."""
    left = Counter(line for _, line in exclusions(base))
    new = []
    for number, line in exclusions(head):
        if left[line]:
            left[line] -= 1
        else:
            new.append((number, line))
    return new


def findings(base):
    """Return what the commits since `base` do that the text has to name.

    The functions of each test module that changed or are gone, the other
    files of the tests that changed, and the new exclusions of each module of
    the package. Then whether the package or the tests changed at all.
    """
    base = git("merge-base", base, "HEAD").strip()

    def files(path):
        diff = git("diff", "--name-status", "--no-renames", base, "HEAD", "--", path)
        return [line.split("\t") for line in diff.splitlines()]

    tests = {}
    other_files = []
    for status, path in files(TESTS):
        if status == "A":
            continue
        if not path.endswith(".py"):
            other_files.append(path)
            continue
        head = None if status == "D" else git("show", f"HEAD:{path}")
        names, other = changed(git("show", f"{base}:{path}"), head)
        if names:
            tests[path] = names
        if other:
            other_files.append(path)

    excluded = {}
    package = files(PACKAGE)
    for status, path in package:
        if status == "D" or not path.endswith(".py"):
            continue
        old = "" if status == "A" else git("show", f"{base}:{path}")
        lines = new_exclusions(old, git("show", f"HEAD:{path}"))
        if lines:
            excluded[path] = lines

    return tests, other_files, excluded, bool(package or files(TESTS))


def visible(body):
    """Return the text of a pull request without its comments, which nobody reads."""
    return re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)


def sections(body):
    """Return the text of each section of a pull request, by its title."""
    texts = {}
    title = None
    for line in body.splitlines():
        if line.startswith("## "):
            title = line[3:].strip()
            texts[title] = []
        elif title is not None:
            texts[title].append(line)
    return {title: "\n".join(lines).strip() for title, lines in texts.items()}


def unnamed(body, names):
    """Return the names that the text doesn't have as a whole word."""
    return [
        name
        for name in names
        if not re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", body)
    ]


def main(base="origin/main"):
    tests, other_files, excluded, code_changed = findings(base)

    if tests:
        print("Existing tests that changed or are gone:")
        for path, names in tests.items():
            print(f"  {path}: {', '.join(names)}")
    if other_files:
        print("Existing files of the tests that changed outside of a function:")
        for path in other_files:
            print(f"  {path}")
    if excluded:
        print("New lines out of coverage or out of the mutation tests:")
        for path, lines in excluded.items():
            for number, line in lines:
                print(f"  {path}:{number}: {line}")
    names = [name for names in tests.values() for name in names]
    names += [*other_files, *excluded]
    if not names:
        print("No existing test changed and no line was taken out of a check.")

    body = os.environ.get("PULL_REQUEST_BODY")
    if body is None:
        print("No PULL_REQUEST_BODY: the text of the pull request was not checked.")
        return 0

    body = visible(body)
    problems = []
    missing = unnamed(body, names)
    if missing:
        problems.append(f"It doesn't name: {', '.join(missing)}.")
    if code_changed:
        texts = sections(body)
        problems += [
            f'It has no "## {title}" section, or the section is empty.'
            for title in SECTIONS
            if not texts.get(title)
        ]
    if problems:
        print("\nThe text of the pull request is not complete, see AGENTS.md:")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print("The text of the pull request names all of that.")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
