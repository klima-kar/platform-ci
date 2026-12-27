#!/usr/bin/env python3
"""Rules of this repository that hold for every file, checked instead of written down for people and agents.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import ast
import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARDS = ROOT / "actions" / "guards"
sys.path.insert(0, str(GUARDS))
import agents_check  # noqa: E402
import check_comments  # noqa: E402
import docs_check  # noqa: E402

INTERFACE = {
    ".github/workflows/build.yml": {
        "inputs": {
            "context": ".",
            "dockerfile": "Dockerfile",
            "target": '""',
            "image": '""',
            "paths": '""',
            "every-push": "true",
            "cache-scope": '""',
            "runs-on": '""',
            "prune-keep": '"10"',
        },
        "outputs": ["image", "digest", "trusted", "runs-on"],
        "permissions": {"contents: read", "packages: write", "pull-requests: read"},
    },
    ".github/workflows/test.yml": {
        "inputs": {"compose-file": "compose.dev.yml", "runs-on": '""', "docs-paths": '""'},
        "outputs": [],
        "permissions": {"contents: read"},
    },
    "actions/guards/action.yml": {
        "inputs": {"agents-mode": "enforce", "comments-mode": "enforce", "docs-mode": "enforce"},
        "outputs": [],
        "permissions": set(),
    },
    "actions/route/action.yml": {
        "inputs": {"owner": "karpiq24"},
        "outputs": ["trusted", "why"],
        "permissions": set(),
    },
}
PUBLIC_REPOSITORIES = {"platform-ci", "infra", "app", "packages", "sha256", "klimakar-kb", "klimakar-kb-harvest"}
STANDALONE_TOOLS = ("bash", "git", "mktemp", "rm", "cat", "dirname")


def fields(text: str, section: str) -> dict[str, dict[str, str]]:
    """`inputs:` or `outputs:` of a workflow_call or an action: name -> its one-line fields."""
    match = re.search(rf"(?m)^( *){section}:\n((?:\1 +.*\n|\n)+)", re.split(r"(?m)^(?:jobs|runs):$", text)[0])
    found: dict[str, dict[str, str]] = {}
    if not match:
        return found
    indent = len(match[1]) + 2
    for line in match[2].splitlines():
        if name := re.match(rf" {{{indent}}}([\w-]+):$", line):
            found[name[1]] = {}
        elif field := re.match(rf" {{{indent + 2}}}([\w-]+): *(.*)$", line):
            found[list(found)[-1]][field[1]] = field[2]
    return found


def permissions(text: str) -> set[str]:
    blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .*\n)+)", text)
    return {line.strip() for _, block in blocks for line in block.splitlines()}


class InterfaceTest(unittest.TestCase):
    """The projects call `@main`: a changed input, output or permission reaches all of them at the merge."""

    def test_interface_is_the_one_the_callers_use(self):
        for path, expected in INTERFACE.items():
            text = (ROOT / path).read_text(encoding="utf-8")
            actual = {
                "inputs": {name: field.get("default") for name, field in fields(text, "inputs").items()},
                "outputs": list(fields(text, "outputs")),
                "permissions": permissions(text),
            }
            with self.subTest(path):
                self.assertEqual(
                    actual,
                    expected,
                    "\nThe projects call this at @main, so the merge changes all of them at once: keep old callers "
                    "working or change them in the same round, name them in the PR, then update INTERFACE.",
                )

    def test_every_input_and_output_describes_itself(self):
        for path in INTERFACE:
            text = (ROOT / path).read_text(encoding="utf-8")
            for section in ("inputs", "outputs"):
                for name, field in fields(text, section).items():
                    with self.subTest(path, section=section, name=name):
                        self.assertTrue(field.get("description"), "the description is the only reference of the inputs")


class PathPatternsTest(unittest.TestCase):
    def test_both_workflows_match_paths_the_same_way(self):
        matchers = [
            re.findall(r"(?ms)^ *path_matches\(\) \{\n.*?^ *\}\n", (ROOT / path).read_text(encoding="utf-8"))
            for path in (".github/workflows/build.yml", ".github/workflows/test.yml")
        ]
        self.assertEqual([len(found) for found in matchers], [1, 1])
        self.assertEqual(*matchers, "path_matches is a copy in each workflow: change both")


class SensitivityTest(unittest.TestCase):
    """A rule without a --self-test case can stop tripping in every project and nobody sees it."""

    def raised(self, module, kind: str) -> tuple[set[int], str]:
        original, lines = getattr(module, kind), set()

        def record(*args, **kwargs):
            lines.add(sys._getframe(1).f_lineno)
            return original(*args, **kwargs)

        setattr(module, kind, record)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(module.self_test(), 0, out.getvalue())
        finally:
            setattr(module, kind, original)
        return lines, out.getvalue()

    def test_every_finding_has_a_self_test_case(self):
        for module, kind in ((agents_check, "Problem"), (docs_check, "Finding")):
            source = Path(module.__file__).read_text(encoding="utf-8")
            calls = [
                node
                for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == kind
            ]
            lines, _ = self.raised(module, kind)
            for call in calls:
                with self.subTest(f"{Path(module.__file__).name}:{call.lineno}"):
                    self.assertTrue(
                        lines & set(range(call.lineno, call.end_lineno + 1)),
                        f"no case of self_test() raises this {kind} - add one that trips it",
                    )

    def test_every_prose_pattern_has_a_self_test_case(self):
        for pattern in docs_check.DEFAULT_PROSE:
            with (
                self.subTest(pattern),
                unittest.mock.patch.object(
                    docs_check, "DEFAULT_PROSE", [p for p in docs_check.DEFAULT_PROSE if p != pattern]
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(docs_check.self_test(), 2, "self_test() passes without this pattern - add a case")

    def test_every_comment_language_has_a_self_test_case(self):
        scanned = set()
        original = check_comments.language

        def record(*args, **kwargs):
            scanned.add(original(*args, **kwargs))
            return original(*args, **kwargs)

        with unittest.mock.patch.object(check_comments, "language", record), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check_comments.self_test(), 0)
        self.assertEqual(set(check_comments.LANG_DIRECTIVES) - scanned, set())


class StandaloneTest(unittest.TestCase):
    """The guards run on the callers' runners without any setup."""

    def test_guards_need_only_bash_git_and_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            for tool in STANDALONE_TOOLS:
                os.symlink(shutil.which(tool), Path(tmp) / tool)
            python = os.environ.get("GUARDS_PYTHON", sys.executable)
            result = subprocess.run(
                [str(GUARDS / "guards"), str(ROOT)],
                env={"PATH": tmp, "PYTHON": python, "PYTHONNOUSERSITE": "1", "HOME": tmp},
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotIn("command not found", result.stderr)
        self.assertEqual(result.stdout.count("sensitivity self-test ok"), 3, result.stdout + result.stderr)

    def test_guards_import_the_standard_library_only(self):
        for path in sorted(GUARDS.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                for name in names:
                    with self.subTest(path.name, module=name):
                        self.assertIn(name.split(".")[0], sys.stdlib_module_names)


class PublicRepositoryTest(unittest.TestCase):
    PRIVATE = {
        "e-mail address": r"[\w.%+-]+@(?!example\.|[\w.-]*\.invalid\b)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b",
        "IP address": r"(?<![\w.])(?!127\.|0\.0\.0\.0)(?:\d{1,3}\.){3}\d{1,3}(?![\w.])",
        "secret": r"-----BEGIN [A-Z ]*PRIVATE KEY|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\bAKIA[0-9A-Z]{16}\b",
    }

    def test_no_addresses_secrets_or_new_project_names(self):
        listed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for rel in filter(None, listed.split("\0")):
            if rel == "uv.lock" or not (ROOT / rel).is_file():
                continue
            text = (ROOT / rel).read_text(encoding="utf-8")
            matches = [(kind, m) for kind, pattern in self.PRIVATE.items() for m in re.finditer(pattern, text)]
            matches += [
                ("project name", m)
                for m in re.finditer(r"(?i)\bklima-kar/([\w-]+)", text)
                if m[1].lower() not in PUBLIC_REPOSITORIES
            ]
            # WHY: the CI log is public too, so a finding names the place and never the value.
            found = [f"{kind}: {rel}:{text.count(chr(10), 0, m.start()) + 1}" for kind, m in matches]
            with self.subTest(rel):
                self.assertEqual(found, [], "this repository is public")

    def test_a_finding_names_the_place_and_never_the_value(self):
        # WHY: made up, and split so that the scan of this file does not find them.
        values = {
            "e-mail address": ("", "nobody@" + "made-up.zz"),
            "IP address": ("", "10.20." + "30.40"),
            "secret": ("", "ghp_" + "madeup" * 5),
            "project name": ("klima-kar/", "made-up-thing"),
        }
        text = "# notes\n" + "".join(f"{public}{private}\n" for public, private in values.values())
        result = unittest.TestResult()
        with (
            tempfile.TemporaryDirectory() as tmp,
            unittest.mock.patch.dict(globals(), ROOT=Path(tmp)),
            unittest.mock.patch.object(subprocess, "run", return_value=unittest.mock.Mock(stdout="notes.md\0")),
        ):
            (Path(tmp) / "notes.md").write_text(text, encoding="utf-8")
            PublicRepositoryTest("test_no_addresses_secrets_or_new_project_names").run(result)
        self.assertEqual((len(result.failures), result.errors), (1, []))
        report = result.failures[0][1]
        for line, (kind, (_, private)) in enumerate(values.items(), start=2):
            with self.subTest(kind):
                self.assertIn(f"{kind}: notes.md:{line}", report)
                parts = {private[i : i + 4] for i in range(len(private) - 3)}
                self.assertEqual({part for part in parts if part in report}, set())


if __name__ == "__main__":
    unittest.main()
