#!/usr/bin/env python3
"""Tests of actions/comments/check_comments.py on synthetic files and repositories (no network).

The policy cases mirror tests/bin/test_check_comments.py in the ERP (the checker is a port of bin/check-comments).
Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "comments" / "check_comments.py"
sys.path.insert(0, str(SCRIPT.parent))
import check_comments  # noqa: E402

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
ENV.pop("GITHUB_STEP_SUMMARY", None)
ERP_POLICY = check_comments.Policy({"jsdoc_export_dirs": ["webpack/src/js/core/", "webpack/src/js/ui/"]})


class PolicyTest(unittest.TestCase):
    def test_allowed_comments(self):
        cases = [
            ("klimakar/x.py", "x = 1  # noqa: E501\n"),
            ("klimakar/x.py", "# WHY: KSeF rejects 7E+1, so no normalize().\n# It wants fixed-point.\nx = 1\n"),
            ("klimakar/x.py", "x = 1  # TODO(#1416) map the other VAT rates\n"),
            ("klimakar/x.py", 'def f():\n    """Docstrings are not comments."""\n'),
            ("klimakar/x.py", "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\nx = 1  # type: ignore[attr]\n"),
            ("klimakar/x.py", 'MSG = "Zapisano"  # i18n-pl\n'),
            ("webpack/src/js/core/a.js", "/** Formats money. */\nexport function f() {}\n"),
            ("webpack/src/js/a.js", "const url = 'http://example.com'; // eslint-disable-line no-console\n"),
            ("klimakar/templates/a.html", "{# djlint:off #}\n"),
            ("webpack/src/js/a.js", "// WHY: KSeF wants it.\n// Second line of the reason.\nf();\n"),
            ("webpack/src/js/a.js", "/* global $ */\n"),
            ("web/a.ts", "// @ts-expect-error untyped lib\nimport x from 'x';\n"),
            ("web/a.tsx", "const a = `// not a comment ${b}`;\n"),
            ("bin/run", "#!/usr/bin/env bash\n# WHY: the worktree's .git points elsewhere.\nset -eu\n"),
            ("bin/run", "#!/bin/bash\n# shellcheck disable=SC2086\necho $x\n"),
            ("compose/x/Dockerfile", "# syntax=docker/dockerfile:1\nFROM python:3.14-slim\n"),
            ("klimakar/templates/mail.html", "<!--[if !mso]><!-->x<!--<![endif]-->\n"),
            ("src/pages/a.astro", "---\n// WHY: Astro needs it.\nconst a = 1;\n---\n<p>{a}</p>\n"),
            (".github/scripts/a.mjs", "#!/usr/bin/env node\n// TODO(#5) drop\nexport {};\n"),
            ("x.py", "# SPDX-License-Identifier: MIT\n"),
        ]
        for path, source in cases:
            with self.subTest(path=path, source=source):
                self.assertEqual(check_comments.disallowed_comments(path, source, ERP_POLICY), [])

    def test_disallowed_comments(self):
        cases = [
            ("klimakar/x.py", "# Save the invoice\ninvoice.save()\n", [(1, "Save the invoice")]),
            ("klimakar/x.py", "x = 1\n# WHY: reason\n\n# unrelated narration\n", [(4, "unrelated narration")]),
            ("klimakar/x.py", "x = 1  # TODO fix later\n", [(1, "TODO fix later")]),
            ("webpack/src/js/pages/a.js", "/** Helper. */\nexport function f() {}\n", [(1, "Helper.")]),
            ("webpack/src/js/a.js", "// loop over rows\nfor (const r of rows) {}\n", [(1, "loop over rows")]),
            ("klimakar/templates/a.html", "{# show the total #}\n", [(1, "show the total")]),
            ("klimakar/templates/a.html", '{% comment "x" %}old block{% endcomment %}\n', [(1, "old block")]),
            ("webpack/src/js/a.js", "a(); // WHY: reason\nb(); // narration\n", [(2, "narration")]),
            ("bin/run", "#!/bin/sh\n# install packages\nnpm ci\n", [(2, "install packages")]),
            ("compose/x/Dockerfile", "FROM node:24\n# copy the app\nCOPY . /app\n", [(2, "copy the app")]),
            ("compose/x/Dockerfile.dev", "FROM node:24\n# dev image\n", [(2, "dev image")]),
            ("misc/x.sh", "echo hi\n", []),
            ("web/a.tsx", "export const A = () => (\n  <p>{/* hidden */}</p>\n);\n// render\n",
             [(2, "hidden"), (4, "render")]),
            ("web/a.cjs", "/*\n * multi\n * line\n */\nf();\n", [(1, "multi line")]),
            ("tools/run", "#!/usr/bin/env python3\nx = 1  # explain\n", [(2, "explain")]),
            ("tools/run", "#!/usr/bin/env node\n// explain\n", [(2, "explain")]),
            ("broken.py", "def f(:\n# narration\n", [(2, "narration")]),
            ("README", "# heading\n", []),
            ("src/a.astro",
             "---\nconst a = 1; // frontmatter note\n---\n<!-- html note -->\n<p>{/* jsx note */}</p>\n"
             "<script>\n// script note\nrun();\n</script>\n<p>http://example.com it's // text</p>\n",
             [(2, "frontmatter note"), (4, "html note"), (5, "jsx note"), (7, "script note")]),
        ]
        for path, source, expected in cases:
            with self.subTest(path=path, source=source):
                self.assertEqual(check_comments.disallowed_comments(path, source, ERP_POLICY), expected)

    def test_extra_directives_and_jsdoc_dirs_from_config(self):
        policy = check_comments.Policy({"extra_directives": [r"@generated\b"], "jsdoc_export_dirs": ["lib/"]})
        self.assertEqual(check_comments.disallowed_comments("a.py", "# @generated by protoc\n", policy), [])
        self.assertEqual(check_comments.disallowed_comments("lib/a.ts", "/** Doc. */\nexport const a = 1;\n", policy), [])
        self.assertEqual(check_comments.disallowed_comments("app/a.ts", "/** Doc. */\nexport const a = 1;\n", policy),
                         [(1, "Doc.")])
        self.assertEqual(check_comments.disallowed_comments("lib/a.ts", "/** Doc. */\nconst a = 1;\n", policy),
                         [(1, "Doc.")])

    def test_scope(self):
        policy = check_comments.Policy()
        for path, expected in (("app/a.py", True), ("app/migrations/0001.py", False), ("node_modules/x/a.js", False),
                               ("web/dist/a.js", False), ("web/a.min.js", False), ("static/a.js", False),
                               ("vendor/x.sh", False), ("app/staticfiles.py", True), ("mybuild/a.py", True)):
            with self.subTest(path=path):
                self.assertEqual(policy.in_scope(path), expected)
        custom = check_comments.Policy({"include": ["src/", r"^bin/"], "exclude": [r"_pb2\.py$"]})
        self.assertTrue(custom.in_scope("src/a.py"))
        self.assertTrue(custom.in_scope("bin/run"))
        self.assertFalse(custom.in_scope("tests/a.py"))
        self.assertFalse(custom.in_scope("src/a_pb2.py"))
        self.assertTrue(custom.in_scope("src/migrations/1.py"))  # exclude replaces the defaults


class Repo:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> "Repo":
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)
        return self

    def write(self, rel: str, text: str = "x = 1\n") -> "Repo":
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def commit(self) -> "Repo":
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self

    def baseline(self) -> dict:
        return json.loads((self.root / ".comment-baseline.json").read_text(encoding="utf-8"))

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

    def test_baseline_ratchet(self):
        self.repo.write("app/x.py", "# old note\nx = 1\n").commit()
        self.assertEqual(self.repo.check("--init")[0], 0)
        self.assertEqual(self.repo.baseline(), {"app/x.py": ["old note"]})
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 0)
        self.repo.write("app/x.py", "# old note\n# new note\nx = 1\n")
        code, out = self.repo.check("--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: app/x.py:2: new comment: new note", out)
        code, out = self.repo.check("--mode", "observe")
        self.assertEqual(code, 0)
        self.assertIn("warning: app/x.py:2", out)

    def test_baseline_counts_duplicates(self):
        self.repo.write("app/x.py", "# same\n# same\nx = 1\n").commit()
        self.repo.check("--init")
        self.assertEqual(self.repo.baseline(), {"app/x.py": ["same", "same"]})
        self.repo.write("app/x.py", "# same\n# same\n# same\nx = 1\n")
        self.assertIn("app/x.py:3", self.repo.check("--mode", "enforce")[1])

    def test_who_touches_fixes(self):
        self.repo.write("app/old.py", "# legacy\nx = 1\n").write("app/b.py").commit()
        self.repo.git("switch", "-q", "-c", "pr")
        self.repo.write("app/b.py", "# narration\nx = 2\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("error: app/b.py:1", out)
        self.assertIn("notice: app/old.py: 1 comment(s) outside .comment-baseline.json", out)
        self.assertIn("1 new, 1 in untouched files", out)

    def test_untouched_only_passes_enforce(self):
        self.repo.write("app/old.py", "# legacy\nx = 1\n").commit()
        self.repo.git("switch", "-q", "-c", "pr")
        self.repo.write("README.md", "# r\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("notice: app/old.py", out)

    def test_auto_and_off(self):
        self.repo.write("app/x.py", "# narration\nx = 1\n").commit()
        code, out = self.repo.check("--mode", "auto")
        self.assertEqual(code, 0)
        self.assertIn("comments: skipped - no .comment-baseline.json", out)
        code, out = self.repo.check("--mode", "off")
        self.assertEqual((code, "skipped (mode off)" in out), (0, True))
        self.repo.write(".github/comment-policy.json", "{}")
        code, out = self.repo.check("--mode", "auto")
        self.assertEqual(code, 0)
        self.assertIn("warning: app/x.py:1", out)
        self.assertIn("mode observe", out)
        self.repo.write(".github/comment-policy.json", '{"enabled": false}')
        self.assertIn("enabled: false", self.repo.check("--mode", "enforce")[1])

    def test_policy_baseline_file_and_bad_config(self):
        self.repo.write(".github/comment-policy.json", '{"baseline_file": "lint/comments.json"}')
        self.repo.write("lint/keep").write("app/x.py", "# old\n").commit()
        self.repo.check("--init")
        self.assertTrue((self.repo.root / "lint/comments.json").is_file())
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 0)
        self.repo.write(".github/comment-policy.json", "[1]")
        code, out = self.repo.check()
        self.assertEqual(code, 2)
        self.assertIn("comment-policy.json", out)

    def test_prune_and_move(self):
        self.repo.write("a/x.py", "# one\n# two\n").write("b/y.py", "# three\n").commit()
        self.repo.check("--init")
        self.repo.write("a/x.py", "# one\n").write("b/y.py", "y = 1\n").commit()
        self.repo.check("--prune", "a")
        self.assertEqual(self.repo.baseline(), {"a/x.py": ["one"], "b/y.py": ["three"]})
        self.repo.check("--prune")
        self.assertEqual(self.repo.baseline(), {"a/x.py": ["one"]})
        self.repo.git("mv", "a/x.py", "a/z.py").commit()
        self.repo.check("--move", "a/x.py", "a/z.py")
        self.assertEqual(self.repo.baseline(), {"a/z.py": ["one"]})
        self.assertEqual(self.repo.check("--mode", "enforce")[0], 0)

    def test_prune_never_adds(self):
        self.repo.write("a/x.py", "# one\n").commit()
        self.repo.write(".comment-baseline.json", "{}").commit()
        self.repo.check("--prune")
        self.assertEqual(self.repo.baseline(), {})

    def test_github_annotations_and_summary(self):
        self.repo.write("app/x.py", "x = 1\n# narration, with: comma\n").commit()
        summary = Path(self.tmp.name) / "summary.md"
        code, out = self.repo.check("--mode", "enforce", "--github", env={**ENV, "GITHUB_STEP_SUMMARY": str(summary)})
        self.assertEqual(code, 1)
        self.assertIn("::error file=app/x.py,line=2,title=comments::new comment: narration, with: comma", out)
        text = summary.read_text(encoding="utf-8")
        self.assertIn("Komentarze w kodzie", text)
        self.assertIn("| :x: | `app/x.py:2` |", text)

    def test_base_not_fetched(self):
        self.repo.write("app/x.py", "# narration\n").commit()
        code, out = self.repo.check("--base", "0" * 40, "--mode", "observe")
        self.assertEqual(code, 0)
        self.assertIn("fetch-depth: 0", out)
        self.assertEqual(self.repo.check("--base", "0" * 40, "--mode", "enforce")[0], 2)

    def test_untracked_and_ignored_files(self):
        self.repo.write(".gitignore", "gen/\n").commit()
        self.repo.write("gen/a.py", "# ignored\n").write("new.py", "# untracked\n")
        out = self.repo.check()[1]
        self.assertIn("new.py:1", out)
        self.assertNotIn("gen/a.py", out)

    def test_self_test(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--self-test"], env=ENV, capture_output=True, text=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("comments self-test: OK", result.stdout)

    def test_counter_helpers_keep_erp_format(self):
        policy = check_comments.Policy()
        check_comments.save_baseline(self.repo.root, policy, {"b.py": Counter(["z", "a"]), "a.py": Counter()})
        self.assertEqual((self.repo.root / ".comment-baseline.json").read_text(encoding="utf-8"),
                         '{\n  "b.py": [\n    "a",\n    "z"\n  ]\n}\n')


if __name__ == "__main__":
    unittest.main()
