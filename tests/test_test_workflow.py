#!/usr/bin/env python3
"""Tests of .github/workflows/test.yml: the documentation-only decision (step scope) on real PR merge commits and
the place of the guards step.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_agents_check import ENV
from test_build_workflow import outputs, step_script

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "test.yml"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], env=ENV, check=True, capture_output=True)


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "scope.sh").write_text(step_script("scope", WORKFLOW), encoding="utf-8")

    def merge(self, *changed: str) -> Path:
        """A PR merge commit like GitHub's checkout: HEAD^1 = base (moved on after the PR branched), HEAD^2 = PR."""
        repo = self.tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for rel in ("README.md", "src/app.py", "docs/old.md"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("a\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        git(repo, "checkout", "-qb", "pr")
        for rel in changed:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            with open(repo / rel, "a", encoding="utf-8") as fh:
                fh.write("change\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "--allow-empty", "-m", "pr")
        git(repo, "checkout", "-q", "main")
        (repo / "src" / "moved.py").write_text("b\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "main moved")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
        return repo

    def scope(
        self, repo: Path, docs_paths: str, event: str = "pull_request", path: str | None = None
    ) -> tuple[str, str]:
        (self.tmp / "step-times").write_text("checkout 1000\n", encoding="utf-8")
        (self.tmp / "output").unlink(missing_ok=True)
        env = {
            **ENV,
            "DOCS_PATHS": docs_paths,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": str(self.tmp / "output"),
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
            "RUNNER_TEMP": str(self.tmp),
        }
        if path:
            env["PATH"] = f"{path}:{os.environ['PATH']}"
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(self.tmp / "scope.sh")],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return outputs(self.tmp)["docs-only"], result.stdout

    def test_documentation_only_pr_skips_the_tests(self):
        docs_only, _ = self.scope(self.merge("docs/new.md", "README.md", "LICENSE"), "*.md\ndocs/ LICENSE")
        self.assertEqual(docs_only, "true")
        self.assertIn("skipped - documentation only (3 files", (self.tmp / "summary").read_text(encoding="utf-8"))
        times = (self.tmp / "step-times").read_text(encoding="utf-8").split()
        self.assertEqual((times[0], times[1], len(times)), ("checkout", "1000", 4))

    def test_code_in_the_pr_runs_the_tests(self):
        docs_only, log = self.scope(self.merge("docs/new.md", "src/app.py"), "*.md docs/")
        self.assertEqual(docs_only, "false")
        self.assertIn("needs tests: src/app.py", log)

    def test_base_branch_changes_do_not_count(self):
        docs_only, _ = self.scope(self.merge("docs/new.md"), "*.md docs/")
        self.assertEqual(docs_only, "true")

    def test_never_skips_without_a_pr_or_patterns_or_changes(self):
        repo = self.merge("docs/new.md")
        self.assertEqual(self.scope(repo, "*.md docs/", event="push")[0], "false")
        self.assertEqual(self.scope(repo, "")[0], "false")

    def test_empty_pr_runs_the_tests(self):
        self.assertEqual(self.scope(self.merge(), "*")[0], "false")

    def test_glob_is_not_expanded_against_the_tree(self):
        repo = self.merge("docs/new.md")
        (repo / "docs" / "zz.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.scope(repo, "docs/*.md")[0], "true")

    def test_failed_diff_runs_the_tests(self):
        shim = self.tmp / "shim"
        shim.mkdir()
        real = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True, check=True).stdout.strip()
        (shim / "git").write_text(f'#!/bin/sh\n[ "$1" = diff ] && exit 128\nexec {real} "$@"\n', encoding="utf-8")
        (shim / "git").chmod(0o755)
        self.assertEqual(self.scope(self.merge("docs/new.md"), "*", path=str(shim))[0], "false")


class GuardsStepTest(unittest.TestCase):
    text = WORKFLOW.read_text(encoding="utf-8")

    def test_guards_run_after_checkout_and_before_anything_writes_to_the_tree(self):
        order = [
            self.text.index(marker)
            for marker in (
                "actions/checkout@",
                "id: scope",
                "uses: $/actions/guards",
                "id: build",
                "Tests in containers",
            )
        ]
        self.assertEqual(order, sorted(order))
        guards = self.text[self.text.index("uses: $/actions/guards") - 80 : self.text.index("uses: $/actions/guards")]
        self.assertNotIn("if:", guards)

    def test_tests_still_run_when_guards_fail(self):
        self.assertIn(
            "if: ${{ !cancelled() && steps.scope.outcome == 'success' && steps.scope.outputs.docs-only != 'true' }}",
            self.text,
        )
        self.assertIn("if: ${{ !cancelled() && steps.build.outcome == 'success' }}", self.text)

    def test_checkout_depth_serves_the_guards(self):
        checkout = self.text[self.text.index("actions/checkout@") : self.text.index("id: scope")]
        self.assertIn("fetch-depth: 2", checkout)

    def test_runner_defaults_to_the_callers_variable(self):
        self.assertIn("runs-on: ${{ fromJSON(inputs.runs-on || vars.CI_RUNS_ON || '\"ubuntu-latest\"') }}", self.text)


class CheckoutTest(unittest.TestCase):
    def test_no_checkout_leaves_the_token_behind(self):
        """zizmor reports a missing `persist-credentials`, but accepts an explicit `true`."""
        for workflow in sorted(WORKFLOW.parent.glob("*.yml")):
            steps = workflow.read_text(encoding="utf-8").split("uses: actions/checkout@")[1:]
            with self.subTest(workflow.name):
                self.assertTrue(steps)
                for step in steps:
                    self.assertIn("persist-credentials: false", step.split("\n      - ")[0])


if __name__ == "__main__":
    unittest.main()
