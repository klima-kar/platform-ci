#!/usr/bin/env python3
"""Tests of actions/guards/docs_check.py on synthetic repositories (no network).

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "guards" / "docs_check.py"
sys.path.insert(0, str(SCRIPT.parent))
import docs_check  # noqa: E402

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
BIG = "x" * 15_001


class ConfigTest(unittest.TestCase):
    def test_scope(self):
        config = docs_check.Config()
        for path, expected in (
            ("README.md", True),
            ("docs/a.MD", True),
            ("a.txt", False),
            ("CHANGELOG.md", True),
            ("pkg/CHANGELOG.md", True),
            ("content/s1.md", False),
            ("tests/golden/a.md", False),
            ("game/rules/srd-5/a.md", False),
            ("app/posnet/docs/x.md", False),
            ("node_modules/x/README.md", False),
            ("contents.md", True),
            ("wiki/templates/NPC.md", False),
            (".github/ISSUE_TEMPLATE/bug-report.md", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(config.in_scope(path), expected)

    def test_forbidden_names(self):
        config = docs_check.Config()
        for path, expected in (
            ("SPEC.md", "SPEC.md"),
            ("docs/spec.md", "SPEC.md"),
            ("task.md", "task.md"),
            ("TODO.md", "TODO.md"),
            ("PLAN.md", "PLAN.md"),
            ("MIGRATION_PLAN.md", "*_PLAN.md"),
            ("x/audit_report.md", "*_REPORT.md"),
            ("RECON.md", "RECON.md"),
            ("STATE.md", "STATE.md"),
            ("HISTORY.md", "HISTORY.md"),
            ("deploy/unraid.md", "**/deploy/**/*.md"),
            ("app/deploy/x/y.md", "**/deploy/**/*.md"),
            ("README.md", None),
            ("PLANS.md", None),
            ("docs/planning.md", None),
            ("deployment.md", None),
            ("CHANGELOG.md", "CHANGELOG.md"),
            ("pkg/changes.md", "CHANGES.md"),
            ("STATUS.md", "STATUS.md"),
            ("docs/wdrozenie.md", "WDROZENIE.md"),
            ("x/migration-plan.md", "*-plan.md"),
            ("PLAN-v2.md", "PLAN-*.md"),
            ("audit-report.md", "*-report.md"),
            ("sync-log.md", "*-log.md"),
            ("changes-2026.md", "changes-*.md"),
            ("db-state.md", "*-state.md"),
            ("release-notes-v2.md", "*-notes-*.md"),
            ("docs/archive/old.md", "**/archive/**"),
            ("ops-log/x.md", "**/ops-log/**"),
            ("research/a/b.md", "**/research/**"),
            ("docs/blog.md", None),
            ("changelogs.md", None),
            ("notes-index.md", None),
            ("statement.md", None),
            ("Historia Thylei.md", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(config.forbidden_pattern(path), expected)
        allowed = docs_check.Config({"allow_names": ["HISTORY.md"], "extra_forbidden_patterns": ["NOTES.md"]})
        self.assertIsNone(allowed.forbidden_pattern("HISTORY.md"))
        self.assertEqual(allowed.forbidden_pattern("NOTES.md"), "NOTES.md")
        catch_all = docs_check.Config(
            {"extra_forbidden_patterns": ["*.md"], "allow_names": ["README.md", "/AGENTS.md", "keep/"]}
        )
        for path, expected in (
            ("README.md", None),
            ("docs/README.md", None),
            ("AGENTS.md", None),
            ("keep/x.md", None),
            ("docs/README.md/x.md", "*.md"),
            ("AGENTS.md/x.md", "*.md"),
            ("docs/AGENTS.md", "*.md"),
        ):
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

    def git(self, *args: str) -> Repo:
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)
        return self

    def write(self, rel: str, text: str = "# x\n") -> Repo:
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def commit(self) -> Repo:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self

    def baseline(self) -> dict:
        return json.loads((self.root / ".docs-baseline.json").read_text(encoding="utf-8"))

    def check(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root), *args],
            env=env or ENV,
            capture_output=True,
            text=True,
            check=False,
        )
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
        self.repo.write(
            ".github/docs-budget.json",
            json.dumps(
                {"allow_names": ["HISTORY.md", "CHANGELOG.md"], "extra_exclude": ["CHANGELOG.md"], "max_bytes": 100}
            ),
        )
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

    def test_excluded_dir_does_not_hide_forbidden_names(self):
        self.repo.write(".github/docs-budget.json", json.dumps({"extra_exclude": ["campaign/"]}))
        self.pr().write("build/STATE.md").write("campaign/x-notes.md").write("content/archive/a.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        for rel in ("build/STATE.md", "campaign/x-notes.md", "content/archive/a.md"):
            self.assertIn(f"{rel}: ephemeral doc name", out)

    def test_ignored_dirs_and_allow_names(self):
        self.repo.write(".github/docs-budget.json", json.dumps({"allow_names": ["content/", "/CHANGELOG.md"]}))
        self.pr().write("node_modules/x/CHANGELOG.md").write("vendor/TODO.md")
        self.repo.write(".github/ISSUE_TEMPLATE/bug-report.md")
        self.repo.write("content/s1-notes.md").write("CHANGELOG.md").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.repo.write("pkg/CHANGELOG.md").commit()
        self.assertIn("pkg/CHANGELOG.md: ephemeral doc name (CHANGELOG.md)", self.repo.check("--base", "main")[1])

    def test_non_markdown_under_forbidden_dirs_is_ignored(self):
        self.pr().write("reports/views.py", "x = 1\n").write("archive/data.json", "{}").commit()
        self.assertEqual(self.repo.check("--base", "main", "--mode", "enforce")[0], 0)


class TotalBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self.tmp.name) / "r")
        self.repo.write(".github/docs-budget.json", json.dumps({"max_total_bytes": 100}))
        self.repo.write("a.md", "x" * 50).write("content/big.md", BIG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_split_files_exceed_the_total(self):
        self.repo.commit().git("switch", "-q", "-c", "pr")
        self.repo.write("b.md", "x" * 30).write("c.md", "x" * 30).commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("all in-scope .md files: 110 B > max_total_bytes 100 B (3 files)", out)
        self.assertIn("(3 files, 110 B / 100 B;", out)

    def test_total_is_a_notice_when_no_doc_is_touched(self):
        self.repo.write("b.md", "x" * 60).commit().git("switch", "-q", "-c", "pr")
        self.repo.write("src.py", "x = 1\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("notice: all in-scope .md files: 110 B", out)
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 1)

    def test_within_total(self):
        self.repo.commit()
        code, out = self.repo.check("--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("docs-budget: ok (1 files, 50 B / 100 B;", out)


class ProseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self.tmp.name) / "r")

    def tearDown(self):
        self.tmp.cleanup()

    def found(self, text: str, config: dict | None = None) -> str:
        if config is not None:
            self.repo.write(".github/docs-budget.json", json.dumps(config))
        self.repo.write("docs/a.md", text)
        code, out = self.repo.check("--mode", "enforce")
        self.assertIn(code, (0, 1), out)
        return out if code == 1 else ""

    def test_catches(self):
        for text in (
            "## Status\n",
            "### Project status: draft\n",
            "# Changelog\n",
            "## Change log\n",
            "## Known gaps\n",
            "## Pending (2026-01-02)\n",
            "## Migration steps\n",
            "## Already applied\n",
            "## History\n",
            "## Status as of 2026-01-02\n",
            "## Status (2026-10-14)\n",
            "## Status 2026-10-14\n",
            "## Status ##\n",
            "## History: v1\n",
            "## Status as of last week\n",
            "Stan na 2026-10-18: ok\n",
            "Status as of 2026-01-02 all green\n",
            "Changed by the owner 2026-03-04\n",
            "Learned driving Flow from 2026-11-13 to 2026-11-24\n",
            "The exporter is not built yet.\n",
            "See SPEC §4.\n",
            "RECON§12 says\n",
            "Run git show abc1234:docs/DECISIONS.md\n",
        ):
            with self.subTest(text=text):
                self.assertIn("docs/a.md:1: history/status prose", self.found(text))

    def test_legitimate_docs_pass(self):
        for text in (
            "## History supplies what the blacklist needs\n",
            "## Status codes\n",
            "## Pending jobs queue\n",
            "Status: `GET /status`\n",
            "Stan naprawy 2026-01-02\n",
            "History of Thylea\n",
            "`not built yet` is a phrase the guard rejects\n",
            "Specs §4 of the standard\n",
            "```md\n## Status\nnot built yet\n```\n",
            "~~~~\n## History\n~~~\nstill code\n~~~~\n",
            "> ```\n> ## Status\n> ```\n",
            "#Status\n",
            "## Status 404\n",
            "## Status-line\n",
            "## Status (HTTP)\n",
            "## History & credits\n",
            "## Status 2026\n",
            "## Pending-jobs\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), "")

    def test_config(self):
        self.assertEqual(self.found("## Status\n", {"prose_check": False}), "")
        self.assertEqual(self.found("## Status\n", {"prose_exclude": ["docs/"]}), "")
        self.assertIn(
            'history/status prose "As we did last week"',
            self.found("As we did last week\n", {"extra_prose_patterns": [r"\bas we did last \w+"]}),
        )
        self.repo.write(".github/docs-budget.json", '{"extra_prose_patterns": ["("]}')
        self.assertEqual(self.repo.check()[0], 2)
        self.repo.write(".github/docs-budget.json", '{"prose_check": "no"}')
        self.assertEqual(self.repo.check()[0], 2)

    def test_excluded_paths_are_not_read(self):
        self.repo.write("content/s1.md", "## History\n").write("node_modules/x/README.md", "## Status\n")
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 0)

    def test_base_mode_checks_added_lines_only(self):
        self.repo.write("docs/a.md", "# A\n\n## History\n\n```\n").commit().git("switch", "-q", "-c", "pr")
        self.repo.write("docs/a.md", "# A\n\n## History\n\n```\n## Status\n```\n\nnew line\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.repo.write("docs/a.md", "# A\n\n## History\n\n```\n## Status\n```\n\n## Known gaps\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("docs/a.md:9: history/status prose", out)
        self.assertNotIn("docs/a.md:3:", out)
        self.assertNotIn("docs/a.md:6:", out)

    def test_base_mode_untracked_file_counts_every_line(self):
        self.repo.write("README.md").commit().git("switch", "-q", "-c", "pr")
        self.repo.write("docs/new.md", "# N\n\n## Status\n")
        self.assertIn("docs/new.md:3: history/status prose", self.repo.check("--base", "main")[1])

    def test_non_utf8_markdown_in_the_diff(self):
        (self.repo.root / "docs").mkdir()
        (self.repo.root / "docs/latin.md").write_bytes(b"# Caf\xe9\n")
        self.repo.commit().git("switch", "-q", "-c", "pr")
        (self.repo.root / "docs/latin.md").write_bytes(b"# Caf\xe9\n\n## Status\n\nza\xbf\xf3\xb3\xe6\n")
        self.repo.commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("docs/latin.md:3: history/status prose", out)

    def test_git_calls_do_not_grow_with_the_change(self):
        self.repo.commit().git("switch", "-q", "-c", "pr")
        calls = []
        for count in (1, 5):
            for i in range(count):
                self.repo.write(f"docs/{i}.md", "## Status\n")
            self.repo.commit()
            trace = Path(self.tmp.name) / f"trace{count}"
            out = self.repo.check("--base", "main", env={**ENV, "GIT_TRACE2_EVENT": str(trace)})[1]
            self.assertEqual(out.count("history/status prose"), count, out)
            calls.append(trace.read_text(encoding="utf-8").count('"event":"start"'))
        self.assertGreater(calls[0], 0)
        self.assertEqual(calls[0], calls[1])

    def test_only_added_lines_count_in_tricky_patches(self):
        root = self.repo.root
        old, new = "## Changelog\n\nx\n", "## Changelog\n\nx\n## Status\n"
        names = ("a b.md", 'q"\\\t\n\x01ż.md', "[z].MD", "crlf.md", "eof.md", "mode.md", 'mode".md')
        for name in names:
            self.repo.write(name, old)
        self.repo.write("fake.md", "x\n-- a/eof.md\n").write("bin.md", "\0\n")
        (root / "link.md").symlink_to("eof.md")
        self.repo.commit().git("switch", "-q", "-c", "pr")
        for name in names[:3]:
            self.repo.write(name, new)
        (root / "crlf.md").write_bytes(new.replace("\n", "\r\n").encode())
        self.repo.write("eof.md", new.rstrip("\n")).write("bin.md", "\0\n## Status\n")
        for name in ("mode.md", 'mode".md'):
            (root / name).chmod(0o755)
        fake = "diff --git a/eof.md b/eof.md\n++ b/eof.md\n@@ -0,0 +1 @@\nx\rdiff --git a/eof.md b/eof.md\n"
        # WHY: a lone CR ends a line for the checker, not for git: the numbers after it differ by one.
        self.repo.write("fake.md", fake + "## Status\n" * 2)
        (root / "link.md").unlink()
        self.repo.write("link.md", new).commit()
        expected = [*(f"{name}:4" for name in (*names[:3], "eof.md")), "crlf.md:1", "crlf.md:4", "fake.md:6"]
        expected += ["link.md:1", "link.md:4"]
        for config in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("diff.external", "false")):
            self.repo.git("config", *config)
            with self.subTest(config=config):
                out = self.repo.check("--base", "main")[1]
                found = re.findall(r"^warning: (.+?:\d+): history/status prose", out, re.M | re.S)
                self.assertEqual(sorted(found), sorted(expected), out)
            self.repo.git("config", "--unset", config[0])

    def test_github_annotation_has_the_line(self):
        self.repo.write("docs/a.md", "# A\n## Status\n")
        code, out = self.repo.check("--github", "--mode", "enforce")
        self.assertEqual(code, 1)
        self.assertIn("::error file=docs/a.md,line=2,title=docs-budget::docs/a.md:2: history/status prose", out)


class LinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self.tmp.name) / "r")
        self.repo.write(
            "docs/b.md",
            "# Zażółć gęślą jaźń\n\n## Setup & run (v2)\n\n## Setup & run (v2)\n\n"
            "Title\n=====\n\n## `code` and [link](x.md)\n\n```\n## Fenced\n```\n\n"
            '<a id="custom"></a>\n',
        )
        self.repo.write("docs/quoted.md", "> ## Quoted\n\n- ## Listed\n\n1. ## Numbered\n\n> - ## Both\n")
        self.repo.write("docs/a_b.md")
        self.repo.write("src/app.py", "x = 1\n").write("img/logo.png", "png").write("docs/x.md")

    def tearDown(self):
        self.tmp.cleanup()

    def broken(self, text: str, config: dict | None = None) -> str:
        if config is not None:
            self.repo.write(".github/docs-budget.json", json.dumps(config))
        self.repo.write("docs/a.md", text)
        code, out = self.repo.check("--mode", "enforce")
        self.assertIn(code, (0, 1), out)
        return out if code == 1 else ""

    def test_valid_links(self):
        for text in (
            "[b](b.md)",
            "[b](./b.md)",
            "[src](../src/)",
            "[src](../src)",
            "[app](/src/app.py)",
            "[app](../src/app.py#L3-L5)",
            "![logo](../img/logo.png)",
            '[b](b.md "Title")',
            "[b](<b.md>)",
            "[b](b.md?plain=1)",
            "[b](b.md#zażółć-gęślą-jaźń)",
            "[b](b.md#za%C5%BC%C3%B3%C5%82%C4%87-g%C4%99%C5%9Bl%C4%85-ja%C5%BA%C5%84)",
            "[b](b.md#setup--run-v2)",
            "[b](b.md#setup--run-v2-1)",
            "[b](b.md#title)",
            "[b](b.md#code-and-link)",
            "[b](b.md#custom)",
            "[b](b.md#Setup--Run-v2)",
            "[top](#top)",
            "# Here\n[self](#here)",
            "[root](/)",
            "[w](https://example.com/x.md)",
            "[m](mailto:a@b.c)",
            "[t](tel:123)",
            "[t3](t3-thread://abc)",
            "[c](conversation://x)",
            "![d](data:image/png;base64,AAAA)",
            "[n](<Name>.md)",
            "[n]({slug}.md)",
            "[up](../../other/x.md)",
            "`[x](missing.md)`",
            "```\n[x](missing.md)\n```",
            "[x][ref]",
            "[]()",
            "[q](quoted.md#quoted)",
            "[l](quoted.md#listed)",
            "[n](quoted.md#numbered)",
            "[b](quoted.md#both)",
            "[e](a\\_b.md)",
            "[e](a\\_b.md#top)",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.broken(text + "\n"), "")

    def test_broken_links(self):
        for text, fragment in (
            ("[x](missing.md)", "broken link missing.md: docs/missing.md does not exist"),
            ("[x](/missing/)", "broken link /missing/: missing does not exist"),
            ("![x](../img/none.png)", "broken link ../img/none.png: img/none.png"),
            ("[x](b.md#fenced)", "broken anchor b.md#fenced: no heading #fenced in docs/b.md"),
            ("[x](b.md#setup--run-v2-2)", "no heading #setup--run-v2-2"),
            ("# A\n[x](#b)", "docs/a.md:2: broken anchor #b: no heading #b in docs/a.md"),
            ("[x](B.md)", "docs/B.md does not exist"),
            ("[x](a\\b.md)", "docs/a\\b.md does not exist"),
            ("[x](a\\_c.md)", "docs/a_c.md does not exist"),
            ("[x](quoted.md#nothing)", "no heading #nothing in docs/quoted.md"),
        ):
            with self.subTest(text=text):
                self.assertIn(fragment, self.broken(text + "\n"))

    def test_config(self):
        self.assertEqual(self.broken("[x](missing.md)\n", {"link_check": False}), "")
        self.assertEqual(self.broken("[x](missing.md)\n", {"link_exclude": ["docs/a.md"]}), "")
        self.assertEqual(self.broken("[x](missing.md)\n", {"extra_exclude": ["docs/"]}), "")

    def test_base_mode_checks_touched_files_only(self):
        self.repo.write("docs/old.md", "[x](missing.md)\n").commit().git("switch", "-q", "-c", "pr")
        self.repo.write("docs/new.md", "[x](old.md)\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.repo.write("docs/old.md", "[x](missing.md)\n\nmore\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("docs/old.md:1: broken link missing.md", out)

    def test_self_test(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--self-test"], env=ENV, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("docs-budget self-test: OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
