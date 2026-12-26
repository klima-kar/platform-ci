#!/usr/bin/env python3
"""Tests of actions/guards/gate_files.py on synthetic repositories (no network).

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "guards" / "gate_files.py"
sys.path.insert(0, str(SCRIPT.parent))
import gate_files  # noqa: E402

ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}
ENV.pop("GITHUB_STEP_SUMMARY", None)


class GlobTest(unittest.TestCase):
    def test_globs(self):
        cases = [
            ("CODEOWNERS", "CODEOWNERS", True),
            ("CODEOWNERS", "pkg/CODEOWNERS", True),
            ("CODEOWNERS", "CODEOWNERS.bak", False),
            ("*baseline*", "mypy-baseline.txt", True),
            ("*baseline*", "deep/dir/.ruff_baseline.json", True),
            (".github/workflows/**", ".github/workflows/ci.yml", True),
            (".github/workflows/**", "x/.github/workflows/a", False),
            ("bin/verify*", "bin/verify", True),
            ("bin/verify*", "src/bin/verify", False),
            ("**/skills/verify/**", ".agents/skills/verify/SKILL.md", True),
            ("**/skills/verify/**", "skills/verify/a", True),
            (".claude/settings.json", ".claude/settings.local.json", False),
            ("src/*.py", "src/a/b.py", False),
            ("scripts/ci/", "scripts/ci/run.sh", True),
            ("scripts/ci", "scripts/ci/a/b.sh", True),
            ("docs", "x/docs/a.md", True),
            ("scripts/ci", "scripts/cid", False),
            ("/Makefile", "Makefile", True),
            ("/Makefile", "sub/Makefile", False),
            ("*exceptions*.yml", "lint/exceptions.yml", True),
            ("*exceptions*.yml", "src/exceptions.py", False),
        ]
        for pattern, path, expected in cases:
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(bool(gate_files.glob_to_regex(pattern).match(path)), expected)


class GateFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "r"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("README.md").write(".github/gate-files", "# project gate files\nlint/rules.toml\n").commit()
        self.git("switch", "-q", "-c", "pr")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)

    def write(self, rel: str, text: str = "x\n") -> GateFilesTest:
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def commit(self) -> GateFilesTest:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self

    def run_script(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root), "--base", "main", *args],
            env=env or ENV,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout + result.stderr

    def test_no_gate_files(self):
        self.write("src/app.py").commit()
        code, out = self.run_script()
        self.assertEqual(code, 0)
        self.assertIn("0 gate file(s) changed", out)

    def test_sensitivity_default_and_repo_patterns(self):
        """Each kind must be flagged - a check that never fires is worse than none."""
        for rel in (
            "mypy-baseline.txt",
            ".gitleaksignore",
            ".claude/settings.json",
            "bin/verify",
            ".github/workflows/ci.yml",
            "lint/rules.toml",
            "src/app.py",
        ):
            self.write(rel)
        self.commit()
        code, out = self.run_script("--github")
        self.assertEqual(code, 0, out)
        self.assertIn("6 gate file(s) changed", out)
        for rel, category in (
            ("mypy-baseline.txt", "ratchet baseline"),
            (".gitleaksignore", "exceptions"),
            (".claude/settings.json", "hooks"),
            ("bin/verify", "verification command"),
            (".github/workflows/ci.yml", "CI"),
            ("lint/rules.toml", "this repository"),
        ):
            self.assertIn(f"::warning file={rel},title=gate file::this change edits a gate file ({category}", out)
        self.assertNotIn("src/app.py", out)

    def test_comment_and_docs_policy_files(self):
        for rel in (
            ".comment-baseline.json",
            ".docs-baseline.json",
            ".github/comment-policy.json",
            ".github/docs-budget.json",
            ".github/scripts/check_comments.py",
        ):
            self.write(rel, "{}\n")
        self.commit()
        code, out = self.run_script()
        self.assertEqual(code, 0, out)
        self.assertIn("5 gate file(s) changed", out)
        self.assertIn("warning: .comment-baseline.json: this change edits a gate file (ratchet baseline)", out)
        self.assertIn("warning: .github/docs-budget.json: this change edits a gate file (exceptions)", out)

    def test_repo_list_is_read_from_base(self):
        """A PR that removes its file from .github/gate-files is still flagged (and the list edit itself too)."""
        self.write(".github/gate-files", "# emptied\n").write("lint/rules.toml").commit()
        code, out = self.run_script()
        self.assertIn("warning: lint/rules.toml", out)
        self.assertIn("warning: .github/gate-files", out)
        self.assertEqual(code, 0)

    def test_repo_list_added_in_the_pr_does_not_count_yet(self):
        self.write(".github/gate-files", "new/*.cfg\n").write("new/a.cfg").commit()
        code, out = self.run_script()
        self.assertNotIn("new/a.cfg", out)

    def test_local_run_sees_files_not_yet_added(self):
        self.write("bin/verify")
        _, out = self.run_script()
        self.assertIn("warning: bin/verify", out)

    def test_summary(self):
        self.write("mypy-baseline.txt").commit()
        summary = Path(self.tmp.name) / "summary.md"
        code, _ = self.run_script("--github", env={**ENV, "GITHUB_STEP_SUMMARY": str(summary)})
        self.assertEqual(code, 0)
        text = summary.read_text(encoding="utf-8")
        self.assertIn("PR zmienia pliki własnej bramki", text)
        self.assertIn("| `mypy-baseline.txt` | ratchet baseline |", text)

    def test_base_not_fetched(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root), "--base", "0" * 40],
            env=ENV,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("fetch-depth: 0", result.stdout)


if __name__ == "__main__":
    unittest.main()
