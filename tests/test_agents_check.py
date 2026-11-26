#!/usr/bin/env python3
"""Tests of actions/agents/agents_check.py on synthetic repositories in a temporary directory (no network).

Layout cases mirror devbox/platform/test-agents-check.sh in infra (the checker is a port of agents-check).
Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).resolve().parent.parent / "actions" / "agents" / "agents_check.py"
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
ENV.pop("GITHUB_STEP_SUMMARY", None)


class Repo:
    def __init__(self, root: Path, git: bool = True):
        self.root = root
        root.mkdir(parents=True)
        if git:
            self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)

    def write(self, rel: str, text: str = "x\n") -> "Repo":
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def link(self, rel: str, target: str) -> "Repo":
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, self.root / rel)
        return self

    def commit(self, message: str = "c") -> "Repo":
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self

    def check(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        result = subprocess.run([sys.executable, str(CHECKER), str(self.root), *args], env=env or ENV,
                                capture_output=True, text=True, check=False)
        return result.returncode, result.stdout + result.stderr


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def repo(self, git: bool = True) -> Repo:
        self.n += 1
        return Repo(Path(self.tmp.name) / str(self.n), git)

    def assert_report(self, repo: Repo, notices: int, *fragments: str) -> str:
        code, out = repo.check()
        self.assertEqual(code, 0, out)  # without --base: report only
        self.assertEqual(out.count("notice: "), notices, out)
        for fragment in fragments:
            self.assertIn(fragment, out)
        return out

    def test_compliant(self):
        r = self.repo().write("AGENTS.md", "# x\n").write(".agents/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n")
        r.link(".claude/skills", "../.agents/skills").write(".claude/settings.json", "{}").write(".agents/hooks.json", "{}")
        r.write("sub/AGENTS.md", "# s\n").write(".gemini/settings.json", "{}")
        self.assert_report(r, 0, "agents: ok")

    def test_empty_project(self):
        self.assert_report(self.repo().write("README.md"), 0, "no agent files")

    def test_only_claude_md(self):
        self.assert_report(self.repo().write("CLAUDE.md", "# i\n"), 2, "no AGENTS.md in the root",
                           "CLAUDE.md - move the content")

    def test_adapters(self):
        r = self.repo().write("AGENTS.md").write("CLAUDE.md", "@AGENTS.md\n").write("pkg/AGENTS.md").write(
            "pkg/CLAUDE.md", "@AGENTS.md\n")
        self.assert_report(r, 2, "CLAUDE.md is only an @AGENTS.md adapter", "pkg/CLAUDE.md is only an @AGENTS.md adapter")

    def test_claude_skills_directory(self):
        r = self.repo().write("AGENTS.md").write(".claude/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n")
        self.assert_report(r, 1, ".claude/skills/ is a directory")

    def test_agents_skills_without_link(self):
        r = self.repo().write("AGENTS.md").write(".agents/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n")
        self.assert_report(r, 1, "no symlink .claude/skills")

    def test_legacy_agent_dir(self):
        r = self.repo().write("AGENTS.md").write("CLAUDE.md", "@AGENTS.md\n")
        r.write(".agent/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n").link(".claude/skills", "../.agent/skills")
        r.write(".claude/commands/c.md")
        self.assert_report(r, 4, "points to ../.agent/skills", "legacy directory .agent/", ".claude/commands/")

    def test_other_files(self):
        r = self.repo().write("AGENTS.md").write("GEMINI.md").write(".claude/CLAUDE.md").write(".agents/rules/r.md")
        self.assert_report(r, 3, "GEMINI.md - move the content", ".claude/CLAUDE.md - move the content", ".agents/rules/")

    def test_ignored_files(self):
        r = self.repo().write("AGENTS.md").write(".gitignore", "node_modules/\n").write("node_modules/p/CLAUDE.md")
        self.assert_report(r, 0, "agents: ok")

    def test_without_git(self):
        r = self.repo(git=False).write("AGENTS.md").write(".claude/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n")
        r.write("node_modules/p/CLAUDE.md")
        self.assert_report(r, 1, ".claude/skills/ is a directory")

    def test_non_ascii_paths(self):
        polish = "campaigns/Zażółć gęślą"
        r = self.repo().write("AGENTS.md").write(f"{polish}/CLAUDE.md").write("my dir/CLAUDE.md", "@AGENTS.md\n")
        r.git("add", "-A")
        self.assert_report(r, 2, f"{polish}/CLAUDE.md - move the content", "my dir/CLAUDE.md is only an @AGENTS.md adapter")

    def test_monorepo(self):
        skill = "---\nname: s\ndescription: d\n---\n"
        r = self.repo().write("AGENTS.md").write("pkg/a/.claude/skills/s/SKILL.md", skill)
        r.write("pkg/b/.agent/skills/s/SKILL.md", skill).write("pkg/c/.agents/skills/s/SKILL.md", skill)
        self.assert_report(r, 3, "pkg/a/.claude/skills/ is a directory",
                           "legacy directory pkg/b/.agent/ - rename to pkg/b/.agents/", "no symlink pkg/c/.claude/skills")

    def test_dangling_link_and_symlinked_claude_md(self):
        r = self.repo().write("AGENTS.md").link(".claude/skills", "../.agents/skills").link("CLAUDE.md", "AGENTS.md")
        self.assert_report(r, 2, "dangling symlink", "CLAUDE.md - a symlink")

    def test_missing_directory(self):
        result = subprocess.run([sys.executable, str(CHECKER), str(Path(self.tmp.name) / "missing")], env=ENV,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)


class BudgetTest(unittest.TestCase):
    """Budget and "who touches, fixes" (--base)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = Repo(Path(self.tmp.name) / "r")
        self.r.write("AGENTS.md", "x" * 10_001).write(".agents/skills/a/SKILL.md", "---\nname: a\ndescription: d\n---\n")
        self.r.link(".claude/skills", "../.agents/skills").commit("base")
        self.r.git("switch", "-q", "-c", "pr")

    def tearDown(self):
        self.tmp.cleanup()

    def test_untouched_violation_is_a_notice_even_in_enforce(self):
        self.r.write("README.md").commit()
        code, out = self.r.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("notice: AGENTS.md: 10001 B > 10000 B budget", out)

    def test_touched_violation_fails_in_enforce(self):
        self.r.write("AGENTS.md", "y" * 10_500).commit()
        code, out = self.r.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: AGENTS.md: 10500 B", out)

    def test_touched_violation_only_warns_in_observe(self):
        self.r.write("AGENTS.md", "y" * 10_500).commit()
        code, out = self.r.check("--base", "main")
        self.assertEqual(code, 0, out)
        self.assertIn("would fail in enforce mode", out)

    def test_uncommitted_changes_count(self):
        self.r.write(".agents/skills/a/SKILL.md", "---\nname: a\ndescription: '" + "it''s " * 41 + "'\n---\n")
        code, out = self.r.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("description has 205 characters", out)

    def test_new_skill_without_link_is_touched(self):
        self.r.git("rm", "-q", ".claude/skills")
        self.r.write(".agents/skills/b/SKILL.md", "---\nname: b\ndescription: d\n---\n").commit()
        code, out = self.r.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: no symlink .claude/skills", out)

    def test_description_forms(self):
        o = "o" * 194  # each form below parses to exactly 201 characters
        cases = {
            "plain multi-line": f"description: {o}\n  two ab\n",
            "folded block": f"description: >\n  {o}\n  two ab\n",
            "literal block": f"description: |\n  {o}\n  two ab\n",
            "double quoted": f'description: "{o} \\"abcd\\""\n',
            "single quoted": f"description: '{o} it''sab'\n",
        }
        for name, front in cases.items():
            with self.subTest(name):
                self.r.write(".agents/skills/a/SKILL.md", f"---\nname: a\n{front}---\n")
                code, out = self.r.check("--base", "main", "--mode", "enforce")
                self.assertEqual(code, 1, out)
                self.assertIn("SKILL.md: description has 201 characters", out)

    def test_github_annotations_and_summary(self):
        self.r.write("AGENTS.md", "y" * 10_500).write("CLAUDE.md", "# c\n").commit()
        summary = Path(self.tmp.name) / "summary.md"
        code, out = self.r.check("--base", "main", "--mode", "enforce", "--github",
                                 env={**ENV, "GITHUB_STEP_SUMMARY": str(summary)})
        self.assertEqual(code, 1, out)
        self.assertIn("::error file=AGENTS.md,title=agents::AGENTS.md: 10500 B", out)
        self.assertIn("::error file=CLAUDE.md,title=agents::", out)
        self.assertIn("Pliki agentów", summary.read_text(encoding="utf-8"))

    def test_base_not_fetched(self):
        code, out = self.r.check("--base", "0" * 40)
        self.assertEqual(code, 2)
        self.assertIn("fetch-depth: 0", out)

    def test_self_test(self):
        result = subprocess.run([sys.executable, str(CHECKER), "--self-test"], env=ENV, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("agents self-test: OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
