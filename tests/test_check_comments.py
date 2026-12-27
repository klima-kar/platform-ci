#!/usr/bin/env python3
"""Tests of actions/guards/check_comments.py on synthetic files and repositories (no network).

The policy cases mirror tests/bin/test_check_comments.py in the ERP (the checker is a port of bin/check-comments).
Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "guards" / "check_comments.py"
sys.path.insert(0, str(SCRIPT.parent))
import check_comments  # noqa: E402
from support import run_main  # noqa: E402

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
            (
                "web/a.tsx",
                "export const A = () => (\n  <p>{/* hidden */}</p>\n);\n// render\n",
                [(2, "hidden"), (4, "render")],
            ),
            ("web/a.cjs", "/*\n * multi\n * line\n */\nf();\n", [(1, "multi line")]),
            ("tools/run", "#!/usr/bin/env python3\nx = 1  # explain\n", [(2, "explain")]),
            ("tools/run", "#!/usr/bin/env node\n// explain\n", [(2, "explain")]),
            ("broken.py", "def f(:\n# narration\n", [(2, "narration")]),
            ("README", "# heading\n", []),
            (
                "src/a.astro",
                "---\nconst a = 1; // frontmatter note\n---\n<!-- html note -->\n<p>{/* jsx note */}</p>\n"
                "<script>\n// script note\nrun();\n</script>\n<p>http://example.com it's // text</p>\n",
                [(2, "frontmatter note"), (4, "html note"), (5, "jsx note"), (7, "script note")],
            ),
        ]
        for path, source, expected in cases:
            with self.subTest(path=path, source=source):
                self.assertEqual(check_comments.disallowed_comments(path, source, ERP_POLICY), expected)

    def test_extra_directives_and_jsdoc_dirs_from_config(self):
        policy = check_comments.Policy({"extra_directives": [r"@generated\b"], "jsdoc_export_dirs": ["lib/"]})
        self.assertEqual(check_comments.disallowed_comments("a.py", "# @generated by protoc\n", policy), [])
        self.assertEqual(
            check_comments.disallowed_comments("lib/a.ts", "/** Doc. */\nexport const a = 1;\n", policy), []
        )
        self.assertEqual(
            check_comments.disallowed_comments("app/a.ts", "/** Doc. */\nexport const a = 1;\n", policy), [(1, "Doc.")]
        )
        self.assertEqual(
            check_comments.disallowed_comments("lib/a.ts", "/** Doc. */\nconst a = 1;\n", policy), [(1, "Doc.")]
        )

    def test_scope(self):
        policy = check_comments.Policy()
        for path, expected in (
            ("app/a.py", True),
            ("app/migrations/0001.py", False),
            ("node_modules/x/a.js", False),
            ("web/dist/a.js", False),
            ("web/a.min.js", False),
            ("static/a.js", False),
            ("vendor/x.sh", False),
            ("app/staticfiles.py", True),
            ("mybuild/a.py", True),
        ):
            with self.subTest(path=path):
                self.assertEqual(policy.in_scope(path), expected)
        custom = check_comments.Policy({"include": ["src/", r"^bin/"], "exclude": [r"_pb2\.py$"]})
        self.assertTrue(custom.in_scope("src/a.py"))
        self.assertTrue(custom.in_scope("bin/run"))
        self.assertFalse(custom.in_scope("tests/a.py"))
        self.assertFalse(custom.in_scope("src/a_pb2.py"))
        self.assertTrue(custom.in_scope("src/migrations/1.py"))


def lines(path: str, text: str, policy: check_comments.Policy | None = None) -> list[int]:
    return [line for line, _ in check_comments.disallowed_comments(path, text, policy)]


class LanguageTest(unittest.TestCase):
    def test_js_scanner(self):
        text = "\n".join(
            [
                "#!/usr/bin/env node",
                "// prose line",
                "//",
                "const url = 'https://example.com//not-a-comment';",
                "const re = /^https?:\\/\\/[^/]+\\//;",
                "const tpl = `prefix ${a / 2} // still template`;",
                "// WHY: external API returns 200 on soft errors.",
                "// Continuation stays allowed.",
                "const ok = 1; // TODO(#42) remove after migration",
                "const msg = 'cześć'; // i18n-pl",
                "/* global fetch */",
                "const multi = 'a\\\nb';",
                "/* block prose */",
                "const nested = `a ${`b ${c}`} // x`; // inline prose",
                "x = a / b; // ratio",
                "if (/#/.test(s)) f(); /* globals x */",
                "// global prose in a line comment",
                "/*! preserved license */",
            ]
        )
        self.assertEqual(lines("scripts/app.mjs", text), [2, 3, 14, 15, 16, 18])

    def test_js_directive_scope(self):
        self.assertEqual(lines("a.js", "// eslint-disable-next-line\n// shellcheck disable=SC1\n// noqa\n"), [2, 3])
        self.assertEqual(lines("a.ts", "// @ts-expect-error\n// syntax=docker/dockerfile:1\n"), [2])

    def test_empty_and_bare_why(self):
        self.assertEqual(lines("scripts/empty-why.mjs", "// WHY:\n// WHY:   \nconst x = 1;\n"), [1, 2])
        self.assertEqual(check_comments.disallowed_comments("a.py", "#\nx = 1\n"), [(1, "(empty comment)")])
        self.assertEqual(lines("a.py", "# WHY: reason\n#\n# more\n"), [2, 3])
        self.assertEqual(lines("a.py", "# WHY:\n# continuation\n"), [1, 2])
        self.assertEqual(lines("a.sh", "x=1 #\n"), [1])
        self.assertEqual(lines("a.yml", "a: 1 # WHY:\n"), [1])

    def test_shell_scanner(self):
        text = "\n".join(
            [
                "#!/usr/bin/env bash",
                "# ci-inputs: scripts/tool.sh",
                "# shellcheck disable=SC2034",
                "#clearLog=true",
                "#description=Sync runner network",
                "# gitleaks:allow",
                "arr=(a b)",
                'echo "${#arr[@]}" $# foo#bar',
                "if [ ${#arr[@]} -eq 0 ]; then echo ok; fi",
                'grep -q ok <<<"$var"',
                "mask=$(( 1 << 4 ))",
                "(( mask << 1 ))",
                'x="$(printf "%s # %s" a b)"',
                "# global settings prose",
                "# check=not-dockerfile",
                "cat <<'EOF'",
                "# inside heredoc is data, not a comment",
                "EOF",
                "# prose comment",
                "x=1 # inline prose",
                "tok='fake-token' # gitleaks:allow",
                "# WHY: Unraid mounts /boot as FAT32 without symlinks.",
                "# Keep files flat.",
                "echo 'błąd' # i18n-pl",
                "printf $'a\\'# b' x",
                "y=${v#prefix} z=${v##*/}",
                "cat <<-END",
                "\t# tab-indented heredoc data",
                "\tEND",
                "f() { :; } # after a function",
                "s='multi",
                "# inside a multi-line string",
                "end'",
                "a=1;# after a semicolon",
                "cmd | tee x #after a pipe",
            ]
        )
        self.assertEqual(lines("scripts/tool.sh", text), [14, 15, 19, 20, 30, 34, 35])

    def test_shell_shebang_and_directive_scope(self):
        self.assertEqual(lines("bin/tool", "#!/bin/bash\nx=1 # set x\n# noqa\n"), [2, 3])
        self.assertEqual(lines("a.bash", "# shellcheck source=/dev/null\n. ./x\n"), [])
        self.assertEqual(lines("bin/tool", "#!/usr/bin/env zsh\n# prose\n"), [2])

    def test_yaml_scanner(self):
        pin = "@11bd71901bbe5b1630ceea73d27597364c9af683"
        text = "\n".join(
            [
                "# workflow prose",
                "name: ci",
                "steps:",
                f"  - uses: actions/checkout{pin} # v4.2.2",
                "  - uses: actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020 # setup node prose",
                "  - name: run",
                "    run: |",
                "      # shellcheck disable=SC2086",
                "      echo '# literal'",
                "  - run: |2-",
                "      # prose inside an indented run block",
                "    env:",
                "      URL: 'https://example.com/#frag'",
                "      A: 1 # WHY: runner lacks cgroup memory stats",
                "      B: 2 # trailing prose",
                '      C: "a # b" # quoted then prose',
                "      D: >-",
                "        # folded text",
                "",
                "        # still folded",
                "      E: it's # plain scalar with an apostrophe",
                "  - uses: actions/cache@v4 # v4.0.0",
                "    with: {key: 'x#y'} # yamllint disable-line",
                "# yaml-language-server: $schema=x.json",
                "# zizmor: ignore[artipacked]",
                "#",
            ]
        )
        self.assertEqual(lines(".github/workflows/ci.yml", text), [1, 5, 11, 15, 16, 21, 22, 26])

    def test_yaml_block_scalar_end(self):
        text = "jobs:\n  a:\n    text: |\n      # data\n    # prose at the key indent\n  - x\n"
        self.assertEqual(lines("a.yaml", text), [5])
        self.assertEqual(lines("a.yaml", "- |\n  # data\n# prose\n"), [3])

    def test_yaml_embedded_run_and_github_script_blocks(self):
        text = "\n".join(
            [
                "steps:",
                "  - run: |",
                "      # install prose",
                "      echo '# literal' # inline prose",
                "      # shellcheck disable=SC2086",
                "  - shell: python",
                "    run: |",
                "      x = 1  # noqa: E501",
                "      # python prose",
                "  - shell: pwsh",
                "    run: |",
                "      # other shells are not scanned",
                "  - uses: actions/github-script@60a0d83039c74a4aee543508d2ffcb1c3799cdea # v7.0.1",
                "    with:",
                "      script: |",
                "        const re = /^https?:\\/\\//;",
                "        // js prose",
                "        // eslint-disable-next-line no-console",
                "        # shell directive is no JS comment",
                "  - with:",
                "      script: |",
                "        // uses after with",
                "    uses: actions/github-script@v7",
                "  - uses: appleboy/ssh-action@v1",
                "    with:",
                "      script: |",
                "        # remote shell script of another action",
                "  - run: |",
                "      x=1",
                "    # yaml prose after the block",
            ]
        )
        self.assertEqual(
            check_comments.disallowed_comments("ci.yml", text),
            [
                (3, "install prose"),
                (4, "inline prose"),
                (9, "python prose"),
                (17, "js prose"),
                (22, "uses after with"),
                (30, "yaml prose after the block"),
            ],
        )
        self.assertEqual(lines("ci.yml", "steps:\n  - run: |\n      # WHY: runner lacks cgroup v2.\n"), [])

    def test_yaml_embedded_blocks_only_in_actions_steps(self):
        workflow = "\n".join(
            [
                "defaults:",
                "  run:",
                "    shell: pwsh",
                "jobs:",
                "  a:",
                "    steps:",
                "    - run: |",
                "        # pwsh from the workflow defaults is not scanned",
                "  b:",
                "    defaults:",
                "      run:",
                "        shell: bash",
                "    steps:",
                "    - run: |",
                "        # compact sequence, bash from the job defaults",
                "    - uses: actions/github-script@v7",
                "      with:",
                "        script: |",
                "          // compact sequence script",
                "config:",
                "  run: |",
                "    # a run key outside steps is data",
                "  script: |",
                "    // a script key outside with is data",
            ]
        )
        self.assertEqual(lines(".github/workflows/ci.yml", workflow), [15, 19])

    def test_shell_case_inside_command_substitution(self):
        text = "\n".join(
            [
                'x="$(case $y in a) printf "%s #x" a;; esac)"',
                'x="$(case $y in (a) printf "%s #x" a;; b|c) echo "#";;& esac)" # prose after',
                'x="$(echo case in a)" # prose after a non-keyword case',
                'x="$(if true; then case $y in *) echo "#";; esac; fi)"',
                'x="$(case $a in x) case $b in y) echo "a #b";; esac;; esac)"',
            ]
        )
        self.assertEqual(
            check_comments.disallowed_comments("a.sh", text),
            [(2, "prose after"), (3, "prose after a non-keyword case")],
        )

    def test_html_script_and_style_blocks(self):
        text = "\n".join(
            [
                "<!-- page prose -->",
                "<script>",
                "  // script prose",
                "  const s = '<!-- not a comment -->';",
                "  // eslint-disable-next-line no-console",
                "  const re = /^https?:\\/\\//;",
                "</script>",
                '<script type="text/x-template"><p>http://example.com</p></script>',
                '<script type="module">f(); /* module prose */</script>',
                "<style>",
                "  a { color: red; } /* style prose */",
                "</style>",
                "<script>{# django note #}</script>",
                "<p>http://example.com // text</p>",
                '<script data-type="x">/* data-type is no type */</script>',
                "<script>const half = {{ total // 2 }}; const s = '{% url \"a\" %}';</script>",
                "<!-- TODO(#1) restore the <script> tag -->",
                "<p>see http://example.com it's</p>",
                "<script>",
                "  // last script",
                "</script>",
                "{# TODO(#2) bring back <script> #}",
                "<p>http://example.com it's</p>",
                '<style lang="scss">a { b: c; } // scss in html</style>',
            ]
        )
        self.assertEqual(
            check_comments.disallowed_comments("t/a.html", text),
            [
                (1, "page prose"),
                (3, "script prose"),
                (9, "module prose"),
                (11, "style prose"),
                (13, "django note"),
                (15, "data-type is no type"),
                (20, "last script"),
                (24, "scss in html"),
            ],
        )

    def test_astro_expressions(self):
        text = "\n".join(
            [
                "---",
                "const items = [1];",
                "---",
                "<ul>{items.map((i) => (",
                "  // expression prose",
                "  <li class=\"a//b\" data-x={i > 1 ? 'x//y' : `//`}>it's http://example.com {i}<br>{i /* inner */}</li>",
                "))}</ul>",
                "<p>{a < b && <><b>bold</b> // jsx text</>}</p>",
                "<Comp onClick={() => go(/\\/\\//)} /> // markup text",
                "{ok ? <A/> : null} // markup text again",
                "<style>",
                "  a { color: red; } /* style prose */",
                "</style>",
                "{",
                "  // WHY: Astro renders this on the server.",
                "  render()",
                "}",
                "<p>{/* jsx comment */}</p>",
            ]
        )
        self.assertEqual(
            check_comments.disallowed_comments("src/a.astro", text),
            [(5, "expression prose"), (6, "inner"), (12, "style prose"), (18, "jsx comment")],
        )

    def test_astro_script_and_style_elements(self):
        text = "\n".join(
            [
                '<script type="application/ld+json" set:html={JSON.stringify(ld)} />',
                "<!-- after a self-closing script -->",
                "{show && <script>if (a) {",
                "  // script inside an expression",
                "}</script>}",
                "{show && <style>a { /* stylelint-disable-line */ b: c }</style>}",
                "<!-- TODO(#1) restore the <script> tag -->",
                "<p>see http://example.com it's</p>",
                "<pre><code is:raw>function f() {",
                "  return 1; // shown to readers",
                "}</code></pre>",
                "<script>",
                "  // root script",
                "</script>",
                '<style lang="scss">',
                "  // scss style prose",
                "</style>",
                "<div is:raw><div>{x}</div>{y /* raw text */}</div>",
                '<div data-x="a is:raw">{/* quoted is:raw is no attribute */}</div>',
                "<Script>",
                "  // a Script component's children are markup",
                "</Script>",
            ]
        )
        self.assertEqual(lines("src/a.astro", text), [2, 4, 13, 16, 19])

    def test_unclosed_tag_with_quotes(self):
        self.assertEqual(lines("src/a.astro", "<script>\n// prose\n</script 'a\">\n<p>{/* after */}</p>\n"), [2, 4])
        self.assertEqual(lines("src/a.astro", "<script>\n</script 'a>\n// prose ' b"), [])

    def test_unclosed_template_blocks_are_text(self):
        text = (
            '<!-- {# a #}\n{% comment "{% comment %}b{% endcomment %}" %}\n<script> {{ <style>/* c */</style>\n<script'
        )
        self.assertEqual(check_comments.disallowed_comments("a.html", text), [(1, "a"), (2, "b"), (3, "c")])

    def test_scan_time_is_linear(self):
        # WHY: the margin is wide on purpose: a linear scan takes well under a second, the old ones timed out on all cases.
        cases = {
            "unclosed quoted tag": ("a.astro", "<script><script" + ' "a"' * 5000),
            "many comments": ("a.html", "{# TODO(#1) a #}\n" * 100_000),
            **{
                f"unclosed {opener}": ("a.html", opener * (1_000_000 // len(opener)))
                for opener in ("<!--", "{#", "{% comment %}", "<script>", "<style>", "<script", "<style")
            },
            "openers that share one end": ("a.html", "<script" * 140_000 + "</script>"),
            "unclosed tags in a script": ("a.html", "<script>" + "{# {{ {% " * 100_000 + "</script>"),
        }
        code = "import sys, check_comments as c; c.disallowed_comments(sys.argv[1], sys.stdin.read(), c.Policy())"
        for name, (path, text) in cases.items():
            with self.subTest(name):
                subprocess.run(
                    [sys.executable, "-c", code, path],
                    cwd=SCRIPT.parent,
                    input=text,
                    text=True,
                    timeout=20,
                    check=True,
                )

    def test_htaccess_full_line_comments(self):
        text = "# rewrite prose\nRewriteEngine On\nRewriteRule ^old$ /new [R=301,L] # inline is not a comment\n"
        self.assertEqual(lines("public/.htaccess", text), [1])
        self.assertEqual(lines(".htaccess", "# WHY: the host ignores ErrorDocument.\nOptions -Indexes\n"), [])

    def test_python_scanner(self):
        text = "\n".join(
            [
                "#!/usr/bin/env python3",
                '"""Module docstring',
                "# not a comment",
                '"""',
                's = "value # not a comment"',
                "x = 1  # noqa: E501",
                "y = 2  # prose inline",
                "# prose standalone",
                "# eslint-disable-line",
                "z = 3  # type: ignore[attr]",
                "# gitleaks:allow",
            ]
        )
        self.assertEqual(lines("scripts/tool.py", text), [7, 8, 9])

    def test_dockerfile(self):
        text = "\n".join(
            [
                "# syntax=docker/dockerfile:1",
                "# build stage prose",
                "FROM alpine:3.21",
                "# WHY: upstream image lacks ca-certificates",
                "RUN apk add --no-cache ca-certificates",
                "# hadolint ignore=DL3018",
                "# check=skip=JSONArgsRecommended",
                "# shellcheck disable=SC1",
            ]
        )
        self.assertEqual(lines("devbox/template/demo/Dockerfile", text), [2, 8])
        self.assertEqual(lines("x/Containerfile.dev", "# prose\n"), [1])
        self.assertEqual(lines("x/app.dockerfile", "# prose\n"), [1])
        self.assertEqual(lines("a.py", "# syntax=docker/dockerfile:1\n"), [1])

    def test_language_detection(self):
        detect = check_comments.language
        for path, text, expected in (
            ("docs/readme.md", "# heading", None),
            ("docs/Dockerfile.md", "# heading", None),
            ("Dockerfile.txt", "", None),
            ("Dockerfile", "", "dockerfile"),
            ("Dockerfile.dev", "", "dockerfile"),
            ("Containerfile", "", "dockerfile"),
            ("x.Dockerfile", "", "dockerfile"),
            ("scripts/tool", "#!/bin/bash\necho 1\n", "sh"),
            ("scripts/tool", "#!/usr/bin/env python3\n", "python"),
            ("scripts/tool", "#!/usr/bin/env perl\n", "perl"),
            ("scripts/tool", "#!/usr/bin/env node\n", "js"),
            ("scripts/tool", "no shebang", None),
            ("a.yml", "", "yaml"),
            ("a.yaml", "", "yaml"),
            ("a.css", "", "css"),
            ("a.scss", "", "scss"),
            ("a.sass", "", "scss"),
            ("a.less", "", "scss"),
            ("a.php", "", "php"),
            ("a.pl", "", "perl"),
            ("a.pm", "", "perl"),
            ("a.bash", "", "sh"),
            ("a.toml", "", None),
            ("public/.htaccess", "", "apache"),
            (".htaccess", "", "apache"),
            ("a.htaccess.bak", "", None),
        ):
            with self.subTest(path=path, text=text):
                self.assertEqual(detect(path, text), expected)

    def test_perl(self):
        text = "#!/usr/bin/env perl\n# prose header\n# WHY: redact bearer headers.\ns/a/b/g;\n## no critic (Foo)\n"
        self.assertEqual(lines("scripts/redact", text), [2])
        self.assertEqual(lines("lib/X.pm", "# prose\nmy $x = 1; # inline is not scanned\n"), [1])

    def test_php(self):
        text = "\n".join(
            [
                "<?php",
                "#[AllowDynamicProperties]",
                "// php prose",
                "$u = 'http://example.com//x';",
                "/* block */",
                "$a = 1; # hash prose",
                "// phpcs:ignore",
                '$s = "a # b // c";',
            ]
        )
        self.assertEqual(lines("stacks/web/index.php", text), [3, 5, 6])

    def test_css(self):
        text = "/* css prose */\nbody { color: #fff; }\na::before { content: '/* not */'; }\n/* stylelint-disable */\n"
        self.assertEqual(lines("web/a.css", text), [1])
        self.assertEqual(lines("web/a.css", "/*\n * multi\n */\n/*! keep */\n"), [1])

    def test_scss_less_and_sass(self):
        text = "\n".join(
            [
                "// scss prose",
                "$x: 1; // inline prose",
                "a { background: url(http://example.com/a.png); }",
                "b { background: url( //cdn.example.com/b.png ); }",
                "c { content: '// not a comment'; }",
                "d { background: url('http://x/y') } // after a quoted url",
                "/* block prose */",
                "// stylelint-disable-next-line color-no-hex",
                "// WHY: Safari ignores gap on flex.",
                "// Continuation stays allowed.",
                "e { width: calc(100% / 2); }",
                "/*! keep */",
                "// noqa",
                "f { background: URL(http://example.com/f.png); }",
            ]
        )
        for path in ("web/a.scss", "web/a.less"):
            with self.subTest(path=path):
                self.assertEqual(lines(path, text), [1, 2, 6, 7, 13])
        self.assertEqual(lines("web/a.css", "a { b: url(http://x//y); } // css has no line comments\n"), [])
        sass = "\n".join(
            [
                "a",
                "  /* sass block",
                "    continues",
                "b",
                "  color: red",
                "// sass line",
                "c",
                "  /* closed */",
                "  color: blue",
                "// WHY: the vendor sheet",
                "   overrides this, see https://example.com/x",
                "d",
                "  color: green",
            ]
        )
        self.assertEqual(
            check_comments.disallowed_comments("web/a.sass", sass),
            [(2, "sass block continues"), (6, "sass line"), (8, "closed")],
        )

    def test_unsupported_files_are_skipped(self):
        for path in ("README.md", "a.txt", "a.json", "docs/Dockerfile.md"):
            with self.subTest(path=path):
                self.assertEqual(lines(path, "# prose\n// prose\n"), [])

    def test_extra_directives_apply_to_every_language(self):
        policy = check_comments.Policy({"extra_directives": [r"generated\b"]})
        for path in ("a.py", "a.sh", "a.yml", "Dockerfile", "a.pl"):
            with self.subTest(path=path):
                self.assertEqual(lines(path, "# generated by tool\n", policy), [])


class Repo:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> Repo:
        subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True)
        return self

    def write(self, rel: str, text: str = "x = 1\n") -> Repo:
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return self

    def commit(self) -> Repo:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self

    def baseline(self) -> dict:
        return json.loads((self.root / ".comment-baseline.json").read_text(encoding="utf-8"))

    def check(self, *args: str, env: dict | None = None) -> tuple[int, str]:
        return run_main(check_comments, str(self.root), *args, env=env or ENV)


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
        self.assertNotIn("app/old.py", out)
        self.assertIn("comments: 1 new (mode enforce, base main", out)

    def test_untouched_only_passes_enforce(self):
        self.repo.write("app/old.py", "# legacy\nx = 1\n").commit()
        self.repo.git("switch", "-q", "-c", "pr")
        self.repo.write("README.md", "# r\n").commit()
        code, out = self.repo.check("--base", "main", "--mode", "enforce")
        self.assertEqual(code, 0, out)
        self.assertIn("comments: ok", out)

    def test_base_reads_only_changed_files(self):
        self.repo.write(".gitignore", "gen/\n").write("app/old.py", "# legacy\n").write("app/gone.py").write("app/b.py")
        self.repo.write("gen/a.py", "# generated\n").git("add", "-f", "gen/a.py").commit()
        self.repo.git("switch", "-q", "-c", "pr").git("rm", "-q", "--cached", "gen/a.py")
        self.repo.write("app/b.py", "# narration\n").write("app/zażółć *.py", "# odd\n")
        (self.repo.root / "app/gone.py").unlink()
        (self.repo.root / "app/link.py").symlink_to("old.py")
        self.repo.commit().write("app/new.py", "# untracked\n")
        out = io.StringIO()
        with mock.patch.object(check_comments, "read_text", wraps=check_comments.read_text) as read:
            code = check_comments.run(self.repo.root, "main", "enforce", False, out)
        self.assertEqual(code, 1, out.getvalue())
        self.assertEqual(
            [call.args[0].relative_to(self.repo.root).as_posix() for call in read.call_args_list],
            ["app/b.py", "app/new.py", "app/zażółć *.py"],
        )
        self.assertIn("comments: 3 new", out.getvalue())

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
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--self-test"], env=ENV, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("comments self-test: OK", result.stdout)

    def test_counter_helpers_keep_erp_format(self):
        policy = check_comments.Policy()
        check_comments.save_baseline(self.repo.root, policy, {"b.py": Counter(["z", "a"]), "a.py": Counter()})
        self.assertEqual(
            (self.repo.root / ".comment-baseline.json").read_text(encoding="utf-8"),
            '{\n  "b.py": [\n    "a",\n    "z"\n  ]\n}\n',
        )


if __name__ == "__main__":
    unittest.main()
