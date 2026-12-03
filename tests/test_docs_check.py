#!/usr/bin/env python3
"""Tests of actions/guards/docs_check.py on synthetic repositories (no network).

Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "guards" / "docs_check.py"
sys.path.insert(0, str(SCRIPT.parent))
import docs_check  # noqa: E402

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
ENV.pop("GITHUB_STEP_SUMMARY", None)
BIG = "x" * 15_001


class ConfigTest(unittest.TestCase):
    def test_scope(self):
        config = docs_check.Config()
        for path, expected in (("README.md", True), ("docs/a.MD", True), ("a.txt", False), ("CHANGELOG.md", False),
                               ("pkg/CHANGELOG.md", False), ("content/s1.md", False), ("tests/golden/a.md", False),
                               ("game/rules/srd-5/a.md", False), ("app/posnet/docs/x.md", False),
                               ("node_modules/x/README.md", False), ("contents.md", True)):
            with self.subTest(path=path):
                self.assertEqual(config.in_scope(path), expected)

    def test_forbidden_names(self):
        config = docs_check.Config()
        for path, expected in (("SPEC.md", "SPEC.md"), ("docs/spec.md", "SPEC.md"), ("task.md", "task.md"),
                               ("TODO.md", "TODO.md"), ("PLAN.md", "PLAN.md"), ("MIGRATION_PLAN.md", "*_PLAN.md"),
                               ("x/audit_report.md", "*_REPORT.md"), ("RECON.md", "RECON.md"), ("STATE.md", "STATE.md"),
                               ("HISTORY.md", "HISTORY.md"), ("deploy/unraid.md", "**/deploy/**/*.md"),
                               ("app/deploy/x/y.md", "**/deploy/**/*.md"), ("README.md", None), ("PLANS.md", None),
                               ("docs/planning.md", None), ("deployment.md", None)):
            with self.subTest(path=path):
                self.assertEqual(config.forbidden_pattern(path), expected)
        allowed = docs_check.Config({"allow_names": ["HISTORY.md"], "extra_forbidden_patterns": ["NOTES.md"]})
        self.assertIsNone(allowed.forbidden_pattern("HISTORY.md"))
        self.assertEqual(allowed.forbidden_pattern("NOTES.md"), "NOTES.md")
        catch_all = docs_check.Config({"extra_forbidden_patterns": ["*.md"],
                                       "allow_names": ["README.md", "/AGENTS.md", "keep/"]})
        for path, expected in (("README.md", None), ("docs/README.md", None), ("AGENTS.md", None),
                               ("keep/x.md", None), ("docs/README.md/notes.md", "*.md"),
                               ("AGENTS.md/x.md", "*.md"), ("docs/AGENTS.md", "*.md")):
            with self.subTest(path=path):
                self.assertEqual(catch_all.forbidden_pattern(path), expected)
        replaced = docs_check.Config({"forbidden_patterns": ["X.md"], "exclude": [], "extra_exclude": ["gen/"]})
        self.assertIsNone(replaced.forbidden_pattern("SPEC.md"))
        self.assertTrue(replaced.in_scope("CHANGELOG.md"))
        self.assertFalse(replaced.in_scope("gen/a.md"))
        self.assertTrue(docs_check.Config().in_scope("CHANGELOG.md/notes.md"))


class Repo:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> "Repo":
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)
        return self

    def write(self, rel: str, text: str = "# x\n") -> "Repo":
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def commit(self) -> "Repo":
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self

    def baseline(self) -> dict:
        return json.loads((self.root / ".docs-baseline.json").read_text(encoding="utf-8"))

    def check(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.root), *args], env=env or ENV,
                                capture_output=True, text=True, check=False)
        return result.returncode, result.stdout + result.stderr


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self.tmp.name) / "r")

    def tearDown(self):
        self.tmp.cleanup()

    def pr(self) -> Repo:
        self.repo.commit().git("switch", "-q", "-c", "pr")
        return self.repo

    def test_oversized_added_file(self):
        self.pr().write("docs/a.md", BIG).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: docs/a.md: 15001 B > 15000 B", out)
        code, out = self.repo.check("--base", "main")
        self.assertEqual(code, 0)
        self.assertIn("warning: docs/a.md", out)

    def test_baseline_may_shrink_never_grow(self):
        self.repo.write("docs/old.md", "y" * 20_000)
        self.assertEqual(self.repo.check("--init")[0], 0)
        self.assertEqual(self.repo.baseline(), {})
        self.repo.commit().check("--init")
        self.assertEqual(self.repo.baseline(), {"docs/old.md": 20_000})
        self.pr().write("docs/old.md", "y" * 19_000).commit()
        self.assertEqual(self.repo.check("--base", "main", "--mode", "enforce")[0], 0)
        self.repo.write("docs/old.md", "y" * 20_001).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1)
        self.assertIn("20001 B > 20000 B (frozen at 20000 B in .docs-baseline.json", out)

    def test_untouched_oversized_is_a_notice(self):
        self.repo.write("docs/b.md", BIG)
        self.pr().write("README.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("notice: docs/b.md: 15001 B", out)
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 1)

    def test_forbidden_names_only_when_added(self):
        self.repo.write("TODO.md")
        self.pr().write("TODO.md", "# changed\n").write("docs/STATE.md").write("deploy/unraid.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1)
        self.assertIn("docs/STATE.md: ephemeral doc name (STATE.md)", out)
        self.assertIn("deploy/unraid.md: ephemeral doc name", out)
        self.assertIn("GitHub Issues", out)
        self.assertNotIn("TODO.md", out)
        self.assertIn("TODO.md: ephemeral", self.repo.check()[1])

    def test_rename_to_forbidden_name_counts_as_added(self):
        self.repo.write("docs/notes.md")
        self.pr().git("mv", "docs/notes.md", "docs/PLAN.md").commit()
        self.assertIn("docs/PLAN.md: ephemeral", self.repo.check("--base", "main")[1])

    def test_untracked_files_count_as_added(self):
        self.pr().write("SPEC.md")
        self.assertEqual(self.repo.check("--base", "main", "--mode", "enforce")[0], 1)

    def test_excluded_and_allowed(self):
        self.repo.write(".github/docs-budget.json", json.dumps({"allow_names": ["HISTORY.md"], "max_bytes": 100}))
        self.pr().write("CHANGELOG.md", BIG).write("HISTORY.md").write("content/session.md", BIG).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.repo.write("docs/a.md", "x" * 101).commit()
        self.assertIn("docs/a.md: 101 B > 100 B", self.repo.check("--base", "main")[1])

    def test_prune(self):
        self.repo.write("a.md", "y" * 20_000).write("b.md", "y" * 16_000).write("c.md", "y" * 16_000).commit()
        self.repo.check("--init")
        self.repo.write("a.md", "y" * 18_000).write("b.md", "y" * 100).git("rm", "-q", "c.md").commit()
        self.repo.check("--prune")
        self.assertEqual(self.repo.baseline(), {"a.md": 18_000})

    def test_stale_entry_for_a_missing_file_fails_in_enforce(self):
        self.repo.write("docs/old.md", "y" * 20_000).commit().check("--init")
        self.pr().git("rm", "-q", "docs/old.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: .docs-baseline.json: stale entry docs/old.md (the file is gone or out of scope)", out)
        code, out = self.repo.check("--base", "main")
        self.assertEqual(code, 0, out)
        self.assertIn("warning: .docs-baseline.json: stale entry docs/old.md", out)

    def test_stale_entry_for_a_file_within_the_budget_fails_in_enforce(self):
        self.repo.write("docs/old.md", "y" * 20_000).commit().check("--init")
        self.pr().write("docs/old.md", "y" * 15_000).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("stale entry docs/old.md (15000 B <= 15000 B)", out)
        self.assertEqual(self.repo.check("--prune")[0], 0)
        self.assertEqual(self.repo.baseline(), {})
        self.assertEqual(self.repo.check("--base", "main", "--mode", "enforce")[0], 0)

    def test_stale_entry_counts_even_when_the_change_does_not_touch_it(self):
        self.repo.write(".docs-baseline.json", json.dumps({"docs/gone.md": 20_000}))
        self.pr().write("README.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("stale entry docs/gone.md", out)

    def test_entry_still_above_the_budget_is_not_stale(self):
        self.repo.write("docs/old.md", "y" * 20_000).commit().check("--init")
        self.pr().write("docs/old.md", "y" * 15_001).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertNotIn("stale", out)

    def test_bad_config(self):
        self.repo.write(".github/docs-budget.json", '{"max_bytes": "many"}').commit()
        code, out = self.repo.check()
        self.assertEqual(code, 2)
        self.assertIn("docs-budget.json", out)

    def test_github_annotations_and_summary(self):
        self.pr().write("docs/a,b.md", BIG).commit()
        summary = Path(self.tmp.name) / "summary.md"
        code, out = self.repo.check("--base", "main", "--github", env={**ENV, "GITHUB_STEP_SUMMARY": str(summary)})
        self.assertEqual(code, 0)
        self.assertIn("::warning file=docs/a%2Cb.md,title=docs-budget::docs/a,b.md: 15001 B", out)
        text = summary.read_text(encoding="utf-8")
        self.assertIn("Budżet dokumentacji", text)
        self.assertIn("| :warning: | docs/a,b.md: 15001 B", text)

    def test_base_not_fetched(self):
        self.repo.write("a.md", BIG).commit()
        code, out = self.repo.check("--base", "0" * 40)
        self.assertEqual(code, 0)
        self.assertIn("fetch-depth: 0", out)
        self.assertEqual(self.repo.check("--base", "0" * 40, "--mode", "enforce")[0], 2)

    def test_self_test(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--self-test"], env=ENV, capture_output=True, text=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("docs-budget self-test: OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
