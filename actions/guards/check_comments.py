#!/usr/bin/env python3
"""Comment policy: a comment must be a tool directive, a license header, TODO(#issue), a `WHY: <reason>` line (with
its continuation lines) or JSDoc on an export in the configured directories. Everything else is something the code
should say itself (names, types, tests), so a new comment fails. Port of bin/check-comments in the ERP and of
scripts/lib/check-comments.mjs in klima-kar/infra (klima-kar/infra#681).

Ratchet: comments that existed when the policy started are listed in .comment-baseline.json
({"path": ["sorted comment texts", ...]}, the ERP format) and may stay until their module is cleaned up.
Languages: .py, .js/.mjs/.cjs/.ts/.tsx/.jsx, .html (HTML and Django/Jinja comments, JS <script> and <style>), .astro
(HTML comments, JS/TS frontmatter, `{expressions}` with nested JSX, <script> and <style>), .sh/.bash, .yml/.yaml,
.css, .scss/.less/.sass (also `//` comments), .php, .pl/.pm, Dockerfile* (not Dockerfile.md), .htaccess and
extensionless scripts with a shebang (python, perl, node, sh/bash). Shell, YAML, Python, JS and PHP: standalone and
inline comments (strings, heredocs, `$#`, `${#a[@]}`, arithmetic and `case` patterns are not comments). YAML block
scalars are data, except in GitHub Actions steps: `run:` is shell (Python with `shell: python`, also from
`defaults.run.shell`; other shells skipped) and the `script:` input of actions/github-script is JS. Template tags in
an .html <script> are blanked; Astro `is:raw` is text.
Dockerfile, Perl and .htaccess: full-line `#` comments only.
Directives are scoped per language (e.g. `noqa` only in Python, `shellcheck` only in shell, `syntax=` only in a
Dockerfile, `global` only in a JS block comment); `# vX.Y.Z` after a 40-hex `uses:` SHA pin is allowed in YAML.
Empty comments and a bare `WHY:` fail.

Config (optional) .github/comment-policy.json: enabled (default true), include / exclude (lists; an entry ending in
`/` is a directory at any depth, anything else a regular expression searched in the path; include empty = all),
jsdoc_export_dirs (path prefixes), extra_directives (regular expressions matched at the start of the comment text,
all languages), baseline_file (default .comment-baseline.json). Default excludes: migrations/, node_modules/, dist/,
build/, .venv/, vendor/, static/ and minified *.min.js.

"Who touches, fixes": with --base only comments in files the change touches count, the rest are notices (one per
file). Without --base the whole tree counts (local runs, pre-commit, push).
Modes: observe (default; findings are warnings, exit 0), enforce (findings fail, exit 1), auto (observe when the
repository has the baseline or the config, otherwise skipped with a notice), off (skipped).
Baseline helpers: --init (all current comments of tracked files), --prune [PATH...] (drops entries that are gone,
never adds; only under PATH when given), --move OLD NEW (carries a renamed file's entries).
--self-test runs the sensitivity test on synthetic files (exit 2 when the check no longer trips).

Standalone on purpose (Python 3.9+ stdlib, git), like agents_check.py; actions/guards/guards runs it. Read only (apart from the baseline helpers); runs nothing from the repository.
Exit: 0 = ok, observe mode or skipped, 1 = findings in enforce mode, 2 = usage error or failed self-test.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

POLICY_FILE = ".github/comment-policy.json"
DEFAULT_BASELINE = ".comment-baseline.json"
DEFAULT_EXCLUDE = ["migrations/", "node_modules/", "dist/", "build/", ".venv/", "vendor/", "static/", r"\.min\.js$"]
MAX_FILE_BYTES = 2_000_000
ANNOTATION_LIMIT = 50

COMMON_DIRECTIVES = [
    r"SPDX-License-Identifier",
    r"Copyright\b",
    r"@license\b",
    r"-\*-",
    r"i18n-pl(?:-begin|-end)?\b",
    r"ci-inputs:",
    r"gitleaks:allow\b",
]
JS_DIRECTIVES = [
    r"eslint-",
    r"eslint\s",
    r"prettier-ignore",
    r"biome-ignore",
    r"@ts-",
    r"@jsx",
    r"istanbul ignore",
    r"c8 ignore",
    r"v8 ignore",
    r"@vitest-environment",
    r"@jest-environment",
    r"webpackChunkName",
    r"webpackIgnore",
    r"@vite-ignore",
    r"!",
]
TEMPLATE_DIRECTIVES = [r"djlint:", r"\[if\s", r"<!\[endif\]", r"prettier-ignore"]
LANG_DIRECTIVES = {
    "python": [
        r"noqa\b",
        r"type:\s*ignore",
        r"pragma:",
        r"fmt:\s*(?:on|off|skip)\b",
        r"isort:",
        r"ruff:",
        r"pylint:",
        r"pyright:",
        r"mypy:",
    ],
    "js": JS_DIRECTIVES,
    "template": TEMPLATE_DIRECTIVES,
    "astro": JS_DIRECTIVES + TEMPLATE_DIRECTIVES,
    "sh": [r"shellcheck\s", r"clearLog=", r"description=", r"argumentDescription=", r"argumentDefault="],
    "dockerfile": [r"hadolint\s", r"syntax=", r"escape=", r"check="],
    "yaml": [r"yamllint\s", r"yaml-language-server:", r"zizmor:"],
    "perl": [r"#*\s*(?:no|use)\s+critic\b"],
    "php": [r"phpcs:", r"@phpstan-", r"@psalm-"],
    "css": [r"stylelint-", r"prettier-ignore", r"!"],
    "scss": [r"stylelint-", r"prettier-ignore", r"!"],
    "apache": [],
}
JS_BLOCK_GLOBAL = re.compile(r"^(?:global|globals)\s")
TODO = re.compile(r"^TODO\(#\d+\)")
WHY = re.compile(r"^WHY:\s*\S")
GHA_PIN_VERSION = re.compile(r"^v\d+(?:\.\d+)*$")
GHA_PIN_LINE = re.compile(r"@[0-9a-f]{40}\b")

TEMPLATE_BLOCKS = {
    "note": (r"\{#", r"#\}"),
    "comment": (r"\{%\s*comment(?:\s+\"[^\"]*\")?\s*%\}", r"\{%\s*endcomment\s*%\}"),
}
HTML_BLOCKS = {
    **TEMPLATE_BLOCKS,
    "html": (r"<!--", r"-->"),
    "script": (r"<script\b[^>]*>?", r"</script\s*>"),
    "style": (r"<style\b[^>]*>?", r"</style\s*>"),
}
TEMPLATE_TAGS = {"value": (r"\{\{", r"\}\}"), "tag": (r"\{%", r"%\}"), "note": (r"\{#", r"#\}")}
STYLE_LANG = re.compile(r"""(?:^|\s)lang\s*=\s*["']?(scss|sass|less)\b""", re.I)
QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
CSS_URL = re.compile(r"(?<![\w-])url\(\s*(?=[^\s'\"])", re.I)
SCRIPT_TYPE = re.compile(r"""(?:^|\s)type\s*=\s*["']?([^"'\s>]+)""", re.I)
ASTRO_RAW_ATTRIBUTE = re.compile(r"\sis:raw\b")
JS_SCRIPT_TYPE = re.compile(r"(?:text|application)/(?:java|ecma)script|module", re.I)
MARKUP_TAG = re.compile(r"<(/?)([A-Za-z][\w.:-]*)?")
VOID_ELEMENTS = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]
)
RAW_TEXT_ELEMENTS = ("script", "style")
ASTRO_FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?\n)?---[ \t]*(?:\n|\Z)", re.S)
SUFFIX_LANGUAGE = {
    **dict.fromkeys((".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx"), "js"),
    ".py": "python",
    ".pyi": "python",
    ".html": "template",
    ".astro": "astro",
    ".sh": "sh",
    ".bash": "sh",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".css": "css",
    ".scss": "scss",
    ".sass": "scss",
    ".less": "scss",
    ".php": "php",
    ".pl": "perl",
    ".pm": "perl",
}
NOT_DOCKERFILE_SUFFIXES = {
    ".md",
    ".txt",
    ".rst",
    ".adoc",
    ".json",
    ".toml",
    ".ini",
    ".cfg",
    ".lock",
    ".orig",
    *SUFFIX_LANGUAGE,
}
DOCKERFILE_NAME = re.compile(r"^(?:Dockerfile|Containerfile)(?:[.-].*)?$")
SHELL_INTERPRETERS = re.compile(r"\b(?:ba|da|z|k)?sh\b")
PERL_INTERPRETER = re.compile(r"\bperl\b")
JS_INTERPRETERS = re.compile(r"\b(?:node|deno|bun|tsx|ts-node)\b")
REGEX_KEYWORDS = {
    "return",
    "case",
    "throw",
    "in",
    "of",
    "typeof",
    "void",
    "delete",
    "new",
    "await",
    "yield",
    "else",
    "do",
}
HEREDOC = re.compile(r"""^(-?)\s*(?:'([^']+)'|"([^"]+)"|\\([A-Za-z0-9_.-]+)|([A-Za-z0-9_.-]+))""")
YAML_BLOCK_SCALAR = re.compile(r"(?:^|\s|:\s*|-\s*)[|>](?:\d+[+-]?|[+-]?\d*)$")
YAML_SEQUENCE_KEY = re.compile(r"^([ ]*-\s+)[^:\s][^:]*:")
YAML_KEY = re.compile(r"^( *)(- +)?([A-Za-z_][\w.-]*)[ \t]*:(?:[ \t]+(.*))?$")
SHELL_CASE_WORD = re.compile(r"(case|in|esac)(?=[\s;&|()]|$)")
SHELL_COMMAND_START = re.compile(r"(?:^|[;&|(){!]|\b(?:then|do|else|elif|if|while|until))\s*$")


class Comment(NamedTuple):
    line: int
    body: str
    joins: bool = False
    standalone: bool = True
    raw: str = ""
    block: bool = False
    lang: str | None = None


class Policy:
    def __init__(self, data: dict | None = None):
        data = data or {}
        self.enabled = bool(data.get("enabled", True))
        self.include = [str(p) for p in data.get("include", [])]
        self.exclude = [str(p) for p in data.get("exclude", DEFAULT_EXCLUDE)]
        self.jsdoc_export_dirs = tuple(str(p) for p in data.get("jsdoc_export_dirs", []))
        self.baseline_file = str(data.get("baseline_file", DEFAULT_BASELINE))
        extra = [str(p) for p in data.get("extra_directives", [])]
        self.directives = {
            kind: re.compile("^(?:" + "|".join([*COMMON_DIRECTIVES, *own, *extra]) + ")")
            for kind, own in LANG_DIRECTIVES.items()
        }
        self._include = [path_matcher(p) for p in self.include]
        self._exclude = [path_matcher(p) for p in self.exclude]

    def in_scope(self, path: str) -> bool:
        if self._include and not any(m(path) for m in self._include):
            return False
        return not any(m(path) for m in self._exclude)

    def jsdoc_exports(self, path: str) -> bool:
        return bool(self.jsdoc_export_dirs) and path.startswith(self.jsdoc_export_dirs)


def path_matcher(entry: str):
    """`dir/` = a directory at any depth; anything else = a regular expression searched in the path."""
    if entry.endswith("/") and not any(ch in entry for ch in "^$*+?()[]{}|\\"):
        prefix = entry.lstrip("/")
        return lambda path: path.startswith(prefix) or f"/{prefix}" in path
    regex = re.compile(entry)
    return lambda path: bool(regex.search(path))


def load_policy(repo: Path) -> Policy:
    path = repo / POLICY_FILE
    if not path.is_file():
        return Policy()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return Policy(data)
    except (ValueError, re.error) as exc:
        raise RuntimeError(f"{POLICY_FILE}: {exc}") from exc


def block_body(raw: str) -> str:
    return " ".join(p for p in (part.strip().lstrip("*").strip() for part in raw.splitlines()) if p).strip()


def python_comments(text: str) -> list[Comment]:
    comments: list[Comment] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return hash_line_comments(text)
    previous_line = None
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        line = token.start[0]
        if line == 1 and token.start[1] == 0 and token.string.startswith("#!"):
            continue
        standalone = not token.line[: token.start[1]].strip()
        comments.append(Comment(line, token.string[1:].strip(), standalone and previous_line == line - 1, standalone))
        previous_line = line if standalone else None
    return comments


def _can_start_regex(kind: str, value: str) -> bool:
    if kind == "start":
        return True
    if kind == "keyword":
        return value in REGEX_KEYWORDS
    if kind == "punct":
        return value not in (")", "]", "++", "--")
    return False


def js_comments(
    text: str, jsdoc_exports: bool = False, line_offset: int = 0, markup: bool = False, lang: str | None = None
) -> list[Comment]:
    """`markup`: text is an Astro template - markup with `{expression}` holes whose JSX elements nest again."""
    comments: list[Comment] = []
    n, last_tag_end = len(text), text.rfind(">") + 1
    state = {"line": 1 + line_offset, "code": False, "kind": "start", "value": ""}
    previous_standalone = -1
    contexts: list[list] = []

    def open_expression(i: int, owner: dict | None) -> int:
        contexts.append([0, owner])
        state["kind"], state["value"] = "punct", "{"
        return i

    def template_tail(i: int) -> int:
        while i < n:
            ch = text[i]
            if ch == "\\":
                if text[i + 1 : i + 2] == "\n":
                    state["line"] += 1
                i += 2
                continue
            if ch == "$" and text[i + 1 : i + 2] == "{":
                return open_expression(i + 2, None)
            if ch == "`":
                state["kind"], state["value"] = "value", "`"
                return i + 1
            if ch == "\n":
                state["line"] += 1
            i += 1
        return i

    def skip_to(i: int, end: int) -> int:
        newlines = text.count("\n", i, end)
        if newlines:
            state["line"] += newlines
            state["code"] = False
        return end

    def markup_tail(i: int, element: dict) -> tuple[int, bool]:
        while i < n:
            ch = text[i]
            if ch == "\n":
                state["line"] += 1
                state["code"] = False
                i += 1
                continue
            if element["tag"]:
                if ch in "'\"`":
                    close = text.find(ch, i + 1)
                    i = skip_to(i, n if close < 0 else close + 1)
                    continue
                if ch == "{":
                    return open_expression(i + 1, element), False
                if ch == ">" or text.startswith("/>", i):
                    self_closing = ch == "/"
                    i += 2 if self_closing else 1
                    element["tag"] = False
                    name, opening = element["name"], not element["closing"] and not self_closing
                    literal = opening and bool(ASTRO_RAW_ATTRIBUTE.search(QUOTED.sub("", text[element["start"] : i])))
                    if opening and (literal or name in RAW_TEXT_ELEMENTS):
                        i = raw_element(element["start"], i, name, literal)
                    elif element["closing"]:
                        element["depth"] -= 1
                    elif opening and not element["void"]:
                        element["depth"] += 1
                    if element["depth"] <= 0 and not element["root"]:
                        return i, True
                    continue
                i += 1
                continue
            if ch == "{":
                return open_expression(i + 1, element), False
            if text.startswith("<!--", i):
                close = text.find("-->", i + 4)
                comments.append(
                    Comment(
                        state["line"],
                        text[i + 4 : n if close < 0 else close].strip(),
                        False,
                        not state["code"],
                        block=True,
                        lang=lang,
                    )
                )
                i = skip_to(i, n if close < 0 else close + 3)
                continue
            tag = MARKUP_TAG.match(text, i) if ch == "<" else None
            if tag and (tag.group(2) or text.startswith(">", tag.end())):
                name = tag.group(2) or ""
                element.update(
                    tag=True, closing=bool(tag.group(1)), void=name.lower() in VOID_ELEMENTS, name=name, start=i
                )
                state["code"] = True
                i = tag.end()
                continue
            if ch not in " \t\r":
                state["code"] = True
            i += 1
        return i, False

    def raw_element(tag_start: int, i: int, name: str, literal: bool) -> int:
        nested, close = 1, None
        tags = re.compile(rf"<(/?){re.escape(name)}(?=[\s/>])(?:\"[^\"]*\"|'[^']*'|[^>])*?(/?)>")
        # WHY: up to the last ">" every tag has an end, so the regex never retries its quotes (exponential without one).
        for close in tags.finditer(text, i, last_tag_end):
            nested += -1 if close.group(1) else 0 if close.group(2) or not literal else 1
            if nested == 0:
                break
        else:
            close = None
        end = close.start() if close else n
        if not literal and name == "script" and is_js_script(text[tag_start:i]):
            comments.extend(js_comments(text[i:end], jsdoc_exports, state["line"] - 1, lang=lang))
        elif not literal and name == "style":
            flavor = style_flavor(text[tag_start:i])
            comments.extend(
                css_comments(text[i:end], state["line"] - 1, lang="css" if flavor == "css" else "scss", flavor=flavor)
            )
        return skip_to(i, close.end() if close else n)

    def resume_markup(i: int, element: dict) -> int:
        i, done = markup_tail(i, element)
        if done:
            state["kind"], state["value"] = "value", ">"
        return i

    def new_element(root: bool) -> dict:
        return {"root": root, "depth": 0, "tag": False, "closing": False, "void": False, "name": "", "start": 0}

    i = resume_markup(0, new_element(True)) if markup else 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1 : i + 2]
        if ch == "\n":
            state["line"] += 1
            state["code"] = False
            i += 1
            continue
        if ch in " \t\r":
            i += 1
            continue
        if i == 0 and ch == "#" and nxt == "!":
            end = text.find("\n")
            i = n if end < 0 else end
            continue
        if ch == "/" and nxt == "/":
            end = text.find("\n", i + 2)
            end = n if end < 0 else end
            standalone = not state["code"]
            line = state["line"]
            comments.append(
                Comment(
                    line,
                    text[i + 2 : end].strip(),
                    standalone and previous_standalone == line - 1,
                    standalone,
                    lang=lang,
                )
            )
            previous_standalone = line if standalone else -1
            i = end
            continue
        if ch == "/" and nxt == "*":
            close = text.find("*/", i + 2)
            end = n if close < 0 else close + 2
            body = block_body(text[i + 2 : n if close < 0 else close])
            if jsdoc_exports and text.startswith("/**", i) and text[end:].lstrip().startswith("export "):
                body = "WHY: (exported JSDoc)"
            comments.append(Comment(state["line"], body, False, not state["code"], block=True, lang=lang))
            previous_standalone = -1
            i = skip_to(i, end)
            continue
        state["code"] = True
        previous_standalone = -1
        if ch in "'\"":
            i += 1
            while i < n and text[i] != ch and text[i] != "\n":
                if text[i] == "\\":
                    if text[i + 1 : i + 2] == "\n":
                        state["line"] += 1
                    i += 2
                else:
                    i += 1
            if i < n and text[i] == ch:
                i += 1
            state["kind"], state["value"] = "value", ch
            continue
        if ch == "`":
            i = template_tail(i + 1)
            continue
        if ch == "}" and contexts and contexts[-1][0] == 0:
            owner = contexts.pop()[1]
            i = template_tail(i + 1) if owner is None else resume_markup(i + 1, owner)
            continue
        if markup and ch == "<" and (nxt.isalpha() or nxt == ">") and _can_start_regex(state["kind"], state["value"]):
            i = resume_markup(i, new_element(False))
            continue
        if ch == "/" and _can_start_regex(state["kind"], state["value"]):
            i += 1
            in_class = False
            while i < n and text[i] != "\n":
                c = text[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and text[i].isalpha():
                        i += 1
                    break
                i += 1
            state["kind"], state["value"] = "value", "/"
            continue
        if ch == "{" and contexts:
            contexts[-1][0] += 1
        elif ch == "}" and contexts:
            contexts[-1][0] -= 1
        if ch.isalpha() or ch in "_$":
            start = i
            while i < n and (text[i].isalnum() or text[i] in "_$"):
                i += 1
            word = text[start:i]
            state["kind"], state["value"] = ("keyword" if word in REGEX_KEYWORDS else "ident"), word
            continue
        if ch.isdigit():
            while i < n and (text[i].isalnum() or text[i] in "._"):
                i += 1
            state["kind"], state["value"] = "value", "0"
            continue
        if ch in "+-" and nxt == ch:
            state["kind"], state["value"] = "punct", ch * 2
            i += 2
            continue
        state["kind"], state["value"] = "punct", ch
        i += 1
    return comments


def shell_comments(text: str) -> list[Comment]:
    comments: list[Comment] = []
    heredocs: list[tuple[str, bool]] = []
    previous_standalone = -1
    active_quote: str | None = None
    for number, raw in enumerate(text.split("\n"), start=1):
        if number == 1 and raw.startswith("#!"):
            continue
        if heredocs:
            delim, strip_tabs = heredocs[0]
            if (raw.lstrip("\t") if strip_tabs else raw) == delim:
                heredocs.pop(0)
            previous_standalone = -1
            continue
        stripped = raw.strip()
        if active_quote is None and stripped.startswith("#"):
            comments.append(Comment(number, stripped[1:].strip(), previous_standalone == number - 1, True, raw))
            previous_standalone = number
            continue
        previous_standalone = -1
        quotes: list[str | None] = [active_quote] if active_quote else []
        cases: list[str] = []
        command_subs = 0
        arithmetic = 0
        comment_start = -1
        i = 0
        while i < len(raw):
            ch = raw[i]
            top = quotes[-1] if quotes else None
            if top == "'":
                if ch == "'":
                    quotes.pop()
                i += 1
                continue
            if top == '"':
                if ch == "\\":
                    i += 2
                    continue
                if raw.startswith("$(", i) and not raw.startswith("$((", i):
                    command_subs += 1
                    quotes.append(None)
                    i += 2
                    continue
                if ch == '"':
                    quotes.pop()
                i += 1
                continue
            if ch == "\\":
                i += 2
                continue
            if raw.startswith("$'", i):
                i += 2
                while i < len(raw) and raw[i] != "'":
                    i += 2 if raw[i] == "\\" else 1
                i += 1
                continue
            if raw.startswith("$((", i) or raw.startswith("((", i):
                arithmetic += 1
                i += 3 if ch == "$" else 2
                continue
            if arithmetic and raw.startswith("))", i):
                arithmetic -= 1
                i += 2
                continue
            if cases and ch in "()" and cases[-1] == "pattern":
                if ch == ")":
                    cases[-1] = "body"
                i += 1
                continue
            if cases and cases[-1] == "body" and raw.startswith((";;", ";&"), i):
                cases[-1] = "pattern"
                i += 3 if raw.startswith(";;&", i) else 2
                continue
            word = SHELL_CASE_WORD.match(raw, i) if i == 0 or raw[i - 1] in " \t;&|()" else None
            if word:
                if word.group(1) == "case" and SHELL_COMMAND_START.search(raw, 0, i):
                    cases.append("subject")
                elif word.group(1) == "in" and cases and cases[-1] == "subject":
                    cases[-1] = "pattern"
                elif word.group(1) == "esac" and cases and cases[-1] != "subject":
                    cases.pop()
                i = word.end()
                continue
            if ch == ")" and command_subs and quotes and quotes[-1] is None:
                quotes.pop()
                command_subs -= 1
                i += 1
                continue
            if ch in "'\"":
                quotes.append(ch)
                i += 1
                continue
            if raw.startswith("<<<", i):
                i += 3
                continue
            if not arithmetic and raw.startswith("<<", i):
                match = HEREDOC.match(raw[i + 2 :])
                if match:
                    heredocs.append((next(g for g in match.groups()[1:] if g), match.group(1) == "-"))
                    i += 2 + len(match.group(0))
                    continue
            if ch == "#" and not command_subs and (i == 0 or raw[i - 1] in " \t;&|("):
                comment_start = i
                break
            i += 1
        top = quotes[-1] if quotes else None
        active_quote = top if top in ("'", '"') else None
        if comment_start >= 0:
            comments.append(Comment(number, raw[comment_start + 1 :].strip(), False, False, raw))
    return comments


def _yaml_key(raw: str) -> tuple[int, str, str, bool] | None:
    """(key column, key, value without a trailing comment, starts a sequence item) of a `key: value` line."""
    m = YAML_KEY.match(raw.rstrip())
    if not m:
        return None
    value = re.sub(r"(?:^|\s)#.*$", "", m.group(4) or "").strip().strip("'\"")
    return len(m.group(1)) + len(m.group(2) or ""), m.group(3), value, bool(m.group(2))


class _YamlMapping:
    def __init__(self, column: int, parent: int | None):
        self.column = column
        self.parent = parent
        self.keys: dict[str, tuple[str, int]] = {}
        self.last: int | None = None


class _YamlTree:
    """Block mappings of a YAML document by indentation: the mapping of each key line and of each parent key."""

    def __init__(self):
        self.stack: list[_YamlMapping] = []
        self.of_line: dict[int, _YamlMapping] = {}
        self.children: dict[int, _YamlMapping] = {}
        self.names: dict[int, str] = {}

    def add(self, index: int, raw: str) -> None:
        key = _yaml_key(raw)
        if key is None:
            return
        column, name, value, item = key
        anchor = len(raw) - len(raw.lstrip(" ")) if item else column
        while self.stack and (self.stack[-1].column > anchor or (item and self.stack[-1].column == column)):
            self.stack.pop()
        if not self.stack or self.stack[-1].column != column or item:
            mapping = _YamlMapping(column, self.stack[-1].last if self.stack else None)
            if mapping.parent is not None:
                self.children.setdefault(mapping.parent, mapping)
            self.stack.append(mapping)
        mapping = self.stack[-1]
        mapping.keys.setdefault(name, (value, index))
        mapping.last = index
        self.of_line[index] = mapping
        self.names[index] = name

    def child(self, index: int | None, *path: str) -> int | None:
        for name in path:
            mapping = self.children.get(index) if index is not None else None
            if mapping is None or name not in mapping.keys:
                return None
            index = mapping.keys[name][1]
        return index

    def step(self, index: int) -> _YamlMapping | None:
        mapping = self.of_line.get(index)
        return mapping if mapping and self.names.get(mapping.parent) == "steps" else None

    def default_shell(self, index: int | None) -> str:
        while index is not None:
            mapping = self.of_line[index]
            shell = self.child(mapping.keys.get("defaults", ("", None))[1], "run", "shell")
            if shell is not None:
                return self.of_line[shell].keys["shell"][0]
            index = mapping.parent
        return ""

    def embedded_language(self, index: int) -> str | None:
        """Language of a GitHub Actions block scalar: a step's `run:` (shell, Python with `shell: python`, other
        shells skipped) and the `script:` input of actions/github-script (JS)."""
        name = self.names.get(index)
        if name == "run":
            step = self.step(index)
            if step is None:
                return None
            shell = step.keys["shell"][0] if "shell" in step.keys else self.default_shell(step.parent)
            if shell.startswith("python"):
                return "python"
            return "sh" if shell in ("", "sh", "bash") or shell.startswith(("sh ", "bash ")) else None
        if name == "script":
            parent = self.of_line[index].parent
            step = self.step(parent) if parent is not None and self.names.get(parent) == "with" else None
            uses = step.keys.get("uses", ("", 0))[0] if step else ""
            return "js" if uses.startswith("actions/github-script@") else None
        return None


def _embedded_comments(lang: str, block: list[str], line_offset: int) -> list[Comment]:
    indent = min((len(b) - len(b.lstrip(" ")) for b in block if b.strip()), default=0)
    body = "\n".join(b[indent:] for b in block)
    if lang == "sh":
        found = [c._replace(line=c.line + line_offset) for c in shell_comments(body)]
    elif lang == "python":
        found = [c._replace(line=c.line + line_offset) for c in python_comments(body)]
    else:
        found = js_comments(body, line_offset=line_offset)
    return [c._replace(lang=lang) for c in found]


def yaml_comments(text: str) -> list[Comment]:
    comments: list[Comment] = []
    tree = _YamlTree()
    blocks: list[tuple[int, list[str]]] = []
    previous_standalone = -1
    block_indent: int | None = None
    for number, raw in enumerate(text.split("\n"), start=1):
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        if block_indent is not None:
            if not stripped or indent > block_indent:
                blocks[-1][1].append(raw)
                previous_standalone = -1
                continue
            block_indent = None
        if stripped.startswith("#"):
            comments.append(Comment(number, stripped[1:].strip(), previous_standalone == number - 1, True, raw))
            previous_standalone = number
            continue
        previous_standalone = -1
        quote: str | None = None
        comment_start = -1
        i = 0
        while i < len(raw):
            ch = raw[i]
            if quote == "'":
                if ch == "'":
                    if raw[i + 1 : i + 2] == "'":
                        i += 2
                        continue
                    quote = None
            elif quote == '"':
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    quote = None
            elif ch in "'\"" and raw[:i].rstrip()[-1:] in ("", ":", "-", "[", "{", ",", "?"):
                quote = ch
            elif ch == "#" and (i == 0 or raw[i - 1] in " \t"):
                comment_start = i
                break
            i += 1
        if stripped:
            tree.add(number - 1, raw)
        code = (raw[:comment_start] if comment_start >= 0 else raw).rstrip()
        if YAML_BLOCK_SCALAR.search(code):
            sequence_key = YAML_SEQUENCE_KEY.match(raw)
            block_indent = len(sequence_key.group(1)) if sequence_key else indent
            blocks.append((number, []))
        if comment_start >= 0:
            comments.append(Comment(number, raw[comment_start + 1 :].strip(), False, False, raw))
    for header, block in blocks:
        lang = tree.embedded_language(header - 1)
        if lang and block:
            comments.extend(_embedded_comments(lang, block, header))
    return sorted(comments, key=lambda c: c.line)


def php_comments(text: str) -> list[Comment]:
    comments: list[Comment] = []
    n = len(text)
    line, code, previous_standalone = 1, False, -1
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1 : i + 2]
        if ch == "\n":
            line, code = line + 1, False
            i += 1
            continue
        if ch in " \t\r":
            i += 1
            continue
        if (ch == "/" and nxt == "/") or (ch == "#" and nxt != "["):
            end = text.find("\n", i)
            end = n if end < 0 else end
            standalone = not code
            comments.append(
                Comment(
                    line,
                    text[i + (1 if ch == "#" else 2) : end].strip(),
                    standalone and previous_standalone == line - 1,
                    standalone,
                )
            )
            previous_standalone = line if standalone else -1
            i = end
            continue
        if ch == "/" and nxt == "*":
            close = text.find("*/", i + 2)
            end = n if close < 0 else close + 2
            comments.append(
                Comment(line, block_body(text[i + 2 : n if close < 0 else close]), False, not code, block=True)
            )
            previous_standalone = -1
            newlines = text.count("\n", i, end)
            if newlines:
                line, code = line + newlines, False
            i = end
            continue
        code = True
        previous_standalone = -1
        if ch in "'\"":
            i += 1
            while i < n and text[i] != ch:
                if text[i] == "\\":
                    line += text[i + 1 : i + 2] == "\n"
                    i += 2
                    continue
                line += text[i] == "\n"
                i += 1
            i += 1
            continue
        i += 1
    return comments


def css_comments(text: str, line_offset: int = 0, lang: str | None = None, flavor: str = "css") -> list[Comment]:
    """`flavor` scss/less adds `//` line comments (not inside strings or an unquoted url()); in sass a comment also
    takes the following lines indented deeper than its own (an unclosed `/*` ends at the next dedent)."""
    comments: list[Comment] = []
    n = len(text)
    pos = {"line": 1 + line_offset, "start": 0, "indent": 0, "code": False}
    previous_standalone = -1

    def advance(i: int, end: int) -> int:
        newlines = text.count("\n", i, end)
        if newlines:
            pos["line"] += newlines
            pos["start"] = text.rfind("\n", i, end) + 1
            pos["code"] = False
        return end

    def mark_code(i: int) -> None:
        if not pos["code"]:
            pos["code"], pos["indent"] = True, i - pos["start"]

    i = 0
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i = advance(i, i + 1)
            continue
        if ch in "'\"":
            mark_code(i)
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = advance(i, min(j + 1, n))
            continue
        url = CSS_URL.match(text, i) if flavor != "css" and ch in "uU" else None
        if url:
            mark_code(i)
            close = text.find(")", url.end())
            i = advance(i, n if close < 0 else close + 1)
            continue
        nxt = text[i + 1 : i + 2]
        if ch != "/" or not (nxt == "*" or (nxt == "/" and flavor != "css")):
            mark_code(i)
            i += 1
            continue
        standalone = not pos["code"]
        line = pos["line"]
        limit = n
        if flavor == "sass":
            indent = i - pos["start"] if standalone else pos["indent"]
            dedent = re.compile(rf"\n[ \t]{{0,{indent}}}(?=[^ \t\n])").search(text, i)
            limit = dedent.start() if dedent else n
        if nxt == "*":
            close = text.find("*/", i + 2, limit)
            body_end, end = (close, close + 2) if close >= 0 else (limit, limit)
            comments.append(Comment(line, block_body(text[i + 2 : body_end]), False, standalone, block=True, lang=lang))
            previous_standalone = -1
        else:
            newline = text.find("\n", i)
            end = limit if flavor == "sass" else (n if newline < 0 else newline)
            comments.append(
                Comment(
                    line,
                    " ".join(text[i + 2 : end].split()),
                    standalone and previous_standalone == line - 1,
                    standalone,
                    lang=lang,
                )
            )
        i = advance(i, end)
        if nxt == "/":
            previous_standalone = pos["line"] if standalone else -1
    return comments


def style_flavor(tag: str) -> str:
    flavor = STYLE_LANG.search(tag.split(">", 1)[0])
    return {"sass": "sass", None: "css"}.get(flavor and flavor.group(1).lower(), "scss")


def is_js_script(tag: str) -> bool:
    script_type = SCRIPT_TYPE.search(tag)
    return script_type is None or bool(JS_SCRIPT_TYPE.fullmatch(script_type.group(1)))


def closed_blocks(
    text: str, blocks: dict[str, tuple[str, str]], flags: int = 0
) -> Iterator[tuple[str, int, re.Match[str], re.Match[str]]]:
    """(kind, line, opener, closer) of each block, first opener first; an opener without a closer is plain text."""
    blocks = dict(blocks)
    at, seen, line = 0, 0, 1
    while blocks:
        # WHY: the empty group names the kind from the end; around the opener it would make the search 3 times slower.
        openers = "|".join(f"{opener}(?P<{kind}>)" for kind, (opener, _) in blocks.items())
        start = re.compile(openers, flags).search(text, at)
        if not start:
            return
        kind = str(start.lastgroup)
        closer = re.compile(blocks[kind][1], flags)
        end = closer.search(text, start.end())
        if end:
            line += text.count("\n", seen, start.start())
            seen = start.start()
            yield kind, line, start, end
            at = end.end()
            continue
        at = start.start() + 1
        # WHY: no later opener ends sooner, except inside the quoted note of {% comment "..." %}: it can hold a whole block.
        if kind != "comment" or not closer.search(text, at):
            del blocks[kind]


def blank_template_tags(text: str) -> str:
    parts, done = [], 0
    for _, _, start, end in closed_blocks(text, TEMPLATE_TAGS):
        parts += [text[done : start.start()], re.sub(r"[^\n]", " ", text[start.start() : end.end()])]
        done = end.end()
    return "".join(parts) + text[done:]


def template_comments(text: str) -> list[Comment]:
    """Django/Jinja and HTML comments, JavaScript <script> (template tags blanked) and <style> blocks in one pass."""
    comments: list[Comment] = []
    for kind, line, start, end in closed_blocks(text, HTML_BLOCKS, re.I):
        body = text[start.end() : end.start()]
        body_line = line - 1 + start.group().count("\n")
        if kind == "script":
            for _, inner_line, inner, inner_end in closed_blocks(body, TEMPLATE_BLOCKS):
                note = body[inner.end() : inner_end.start()].strip()
                comments.append(Comment(body_line + inner_line, note, block=True))
            if is_js_script(start.group()):
                comments += js_comments(blank_template_tags(body), line_offset=body_line, lang="js")
        elif kind == "style":
            comments += css_comments(body, line_offset=body_line, lang="css", flavor=style_flavor(start.group()))
        else:
            comments.append(Comment(line, body.strip(), block=True))
    return sorted(comments, key=lambda c: c.line)


def astro_comments(text: str, jsdoc_exports: bool) -> list[Comment]:
    comments: list[Comment] = []
    offset = 0
    front = ASTRO_FRONTMATTER.match(text)
    if front:
        comments += js_comments(front.group(1) or "", jsdoc_exports, line_offset=1)
        offset = front.end()
    comments += js_comments(text[offset:], jsdoc_exports, text.count("\n", 0, offset), markup=True)
    return sorted(comments, key=lambda c: c.line)


def hash_line_comments(text: str) -> list[Comment]:
    """Full-line # comments (Dockerfile, Perl, unreadable Python); a first-line shebang is not a comment."""
    comments: list[Comment] = []
    previous_line = None
    for line, content in enumerate(text.splitlines(), start=1):
        stripped = content.strip()
        if not stripped.startswith("#") or (line == 1 and stripped.startswith("#!")):
            continue
        comments.append(Comment(line, stripped[1:].strip(), previous_line == line - 1, True, content))
        previous_line = line
    return comments


def language(path: str, text: str | None = None) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if name == ".htaccess":
        return "apache"
    suffix = os.path.splitext(name)[1].lower()
    if suffix == ".dockerfile" or (DOCKERFILE_NAME.match(name) and suffix not in NOT_DOCKERFILE_SUFFIXES):
        return "dockerfile"
    if suffix:
        return SUFFIX_LANGUAGE.get(suffix)
    first_line = (text or "").split("\n", 1)[0]
    if not first_line.startswith("#!"):
        return None
    if "python" in first_line:
        return "python"
    if PERL_INTERPRETER.search(first_line):
        return "perl"
    if JS_INTERPRETERS.search(first_line):
        return "js"
    if SHELL_INTERPRETERS.search(first_line):
        return "sh"
    return None


def extract_comments(kind: str, path: str, text: str, policy: Policy) -> list[Comment]:
    if kind == "python":
        return python_comments(text)
    if kind == "js":
        return js_comments(text, policy.jsdoc_exports(path))
    if kind == "template":
        return template_comments(text)
    if kind == "astro":
        return astro_comments(text, policy.jsdoc_exports(path))
    if kind == "sh":
        return shell_comments(text)
    if kind == "yaml":
        return yaml_comments(text)
    if kind == "php":
        return php_comments(text)
    if kind == "css":
        return css_comments(text)
    if kind == "scss":
        return css_comments(text, flavor=os.path.splitext(path)[1].lower().lstrip(".").replace("less", "scss"))
    return hash_line_comments(text)


def disallowed_comments(path: str, text: str, policy: Policy | None = None) -> list[tuple[int, str]]:
    """[(line, normalized text)] of comments the policy does not allow."""
    policy = policy or Policy()
    kind = language(path, text)
    if kind is None:
        return []
    found = []
    in_why_block = False
    for comment in extract_comments(kind, path, text, policy):
        body = " ".join(comment.body.split())
        if WHY.match(body):
            in_why_block = True
            continue
        if comment.joins and in_why_block and body:
            continue
        in_why_block = False
        lang = comment.lang or kind
        if body and (policy.directives[lang].match(body) or TODO.match(body)):
            continue
        if lang in ("js", "astro") and comment.block and JS_BLOCK_GLOBAL.match(body):
            continue
        if (
            lang == "yaml"
            and not comment.standalone
            and GHA_PIN_VERSION.match(body)
            and GHA_PIN_LINE.search(comment.raw)
        ):
            continue
        found.append((comment.line, body or "(empty comment)"))
    return found


def git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def list_files(repo: Path, untracked: bool = True) -> list[str]:
    """Tracked (+ untracked non-ignored) files that still exist."""
    args = ["ls-files", "-z", "--cached"] + (["--others", "--exclude-standard"] if untracked else [])
    out = git(repo, *args)
    return sorted({f for f in out.split("\0") if f and (repo / f).is_file() and not (repo / f).is_symlink()})


def changed_files(repo: Path, base: str) -> set[str]:
    """Files changed since the merge-base of BASE and HEAD, working tree and untracked files included."""
    if (
        subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{base}^{{commit}}"], capture_output=True, check=False
        ).returncode
        != 0
    ):
        raise RuntimeError(f"base {base!r} is not a commit here - check out with fetch-depth: 0")
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", merge_base)
    out += git(repo, "ls-files", "-z", "--others", "--exclude-standard")
    return {f for f in out.split("\0") if f}


def read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def candidates(repo: Path, policy: Policy, files: list[str]) -> dict[str, str]:
    """{path: text} of the files in scope written in a supported language."""
    result = {}
    for rel in files:
        if not policy.in_scope(rel):
            continue
        name = rel.rsplit("/", 1)[-1]
        if "." in name.lstrip(".") and language(rel) is None:
            continue
        text = read_text(repo / rel)
        if text is not None and language(rel, text):
            result[rel] = text
    return result


def scan(repo: Path, policy: Policy, files: list[str]) -> dict[str, Counter]:
    found = {}
    for rel, text in candidates(repo, policy, files).items():
        texts = Counter(t for _, t in disallowed_comments(rel, text, policy))
        if texts:
            found[rel] = texts
    return found


def load_baseline(repo: Path, policy: Policy) -> dict[str, Counter]:
    path = repo / policy.baseline_file
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise RuntimeError(f"{policy.baseline_file}: {exc}") from exc
    if not isinstance(data, dict) or not all(isinstance(v, list) for v in data.values()):
        raise RuntimeError(f'{policy.baseline_file}: expected {{"path": ["comment", ...]}}')
    return {p: Counter(str(t) for t in texts) for p, texts in data.items()}


def save_baseline(repo: Path, policy: Policy, baseline: dict[str, Counter]) -> None:
    data = {p: sorted(texts.elements()) for p, texts in sorted(baseline.items()) if +texts}
    (repo / policy.baseline_file).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prune(repo: Path, policy: Policy, scopes: list[str]) -> int:
    baseline = load_baseline(repo, policy)
    current = scan(repo, policy, list_files(repo, untracked=False))
    prefixes = tuple(Path(s).as_posix().rstrip("/") for s in scopes)

    def selected(path: str) -> bool:
        return not prefixes or any(path == p or path.startswith(p + "/") for p in prefixes)

    pruned = {p: (texts & current.get(p, Counter())) if selected(p) else texts for p, texts in baseline.items()}
    dropped = sum(sum(t.values()) for t in baseline.values()) - sum(sum(t.values()) for t in pruned.values())
    save_baseline(repo, policy, pruned)
    print(f"comments: pruned {dropped} baseline entr{'y' if dropped == 1 else 'ies'}")
    return 0


def move(repo: Path, policy: Policy, old: str, new: str) -> int:
    baseline = load_baseline(repo, policy)
    old, new = Path(old).as_posix(), Path(new).as_posix()
    baseline[new] = baseline.get(new, Counter()) + baseline.pop(old, Counter())
    save_baseline(repo, policy, baseline)
    print(f"comments: moved baseline entries {old} -> {new}")
    return 0


def init(repo: Path, policy: Policy) -> int:
    found = scan(repo, policy, list_files(repo, untracked=False))
    save_baseline(repo, policy, found)
    total = sum(sum(t.values()) for t in found.values())
    print(f"comments: {policy.baseline_file} written - {total} comment(s) in {len(found)} file(s)")
    return 0


def escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


def run(repo: Path, base: str | None, mode: str, github: bool, out=sys.stdout) -> int:
    policy = load_policy(repo)
    has_baseline = (repo / policy.baseline_file).is_file()
    if mode == "off" or not policy.enabled:
        print(f"comments: skipped ({'mode off' if mode == 'off' else POLICY_FILE + ' enabled: false'})", file=out)
        return 0
    if mode == "auto":
        if not has_baseline and not (repo / POLICY_FILE).is_file():
            text = (
                f"comments: skipped - no {DEFAULT_BASELINE} or {POLICY_FILE}; opt in with "
                "`check_comments.py --init` (or comments-mode: observe)"
            )
            print(f"::notice title=comments::{escape(text)}" if github else text, file=out)
            return 0
        mode = "observe"
    baseline = load_baseline(repo, policy)
    changed: set[str] | None = None
    if base:
        try:
            changed = changed_files(repo, base)
        except RuntimeError as exc:
            if mode == "enforce":
                raise
            text = f"{exc} - whole tree, report only (observe mode)"
            print(f"::warning title=comments::{escape(text)}" if github else f"warning: {text}", file=out)
            base = None
    touched: list[tuple[str, int, str]] = []
    other: dict[str, int] = {}
    for rel, text in candidates(repo, policy, list_files(repo)).items():
        allowed = Counter(baseline.get(rel, Counter()))
        for line, comment in disallowed_comments(rel, text, policy):
            if allowed[comment] > 0:
                allowed[comment] -= 1
            elif changed is None or rel in changed:
                touched.append((rel, line, comment))
            else:
                other[rel] = other.get(rel, 0) + 1

    hint = "say it in code (names, types, tests) or write `WHY: <reason>` / `TODO(#issue)`"
    level = "error" if mode == "enforce" else "warning"
    for n, (rel, line, comment) in enumerate(touched):
        message = f"new comment: {comment[:120]} - {hint}"
        if mode == "observe":
            message += " (observe mode - would fail in enforce mode)"
        if github and n >= ANNOTATION_LIMIT:
            continue
        if github:
            print(f"::{level} file={escape(rel, True)},line={line},title=comments::{escape(message)}", file=out)
        else:
            print(f"{level}: {rel}:{line}: {message}", file=out)
    for n, (rel, count) in enumerate(sorted(other.items())):
        message = (
            f"{count} comment(s) outside {policy.baseline_file} (not touched by this change - fix when you "
            "edit it, or run --init/--prune)"
        )
        if github and n >= ANNOTATION_LIMIT:
            continue
        if github:
            print(f"::notice file={escape(rel, True)},title=comments::{escape(message)}", file=out)
        else:
            print(f"notice: {rel}: {message}", file=out)
    hidden = max(0, len(touched) - ANNOTATION_LIMIT) + max(0, len(other) - ANNOTATION_LIMIT)
    if github and hidden:
        print(f"comments: {hidden} more annotation(s) not shown - see the job summary", file=out)
    scope = f"base {base}" if base else "whole tree"
    status = "ok" if not touched and not other else f"{len(touched)} new, {sum(other.values())} in untouched files"
    baseline_note = "" if has_baseline else f", no {policy.baseline_file}"
    print(f"comments: {status} (mode {mode}, {scope}{baseline_note})", file=out)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if github and summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### Komentarze w kodzie (polityka komentarzy)\n\n")  # i18n-pl
            if not touched and not other:
                fh.write("Bez uwag.\n\n")  # i18n-pl
            else:
                fh.write(
                    f"Tryb `{mode}`. Dozwolone: dyrektywy narzędzi, licencje, `TODO(#issue)`, "  # i18n-pl
                    "`WHY: <powód>`. Stare komentarze: `.comment-baseline.json`.\n\n"
                )  # i18n-pl
                if touched:
                    fh.write("| | Plik | Komentarz |\n|---|---|---|\n")
                    icon = ":x:" if mode == "enforce" else ":warning:"
                    for rel, line, comment in touched[:200]:
                        shown = comment[:120].replace("|", "/").replace("`", "'")
                        fh.write(f"| {icon} | `{rel}:{line}` | {shown} |\n")
                    if len(touched) > 200:
                        fh.write(f"\n… i {len(touched) - 200} więcej.\n")  # i18n-pl
                    fh.write("\n")
                if other:
                    fh.write(
                        f":information_source: {sum(other.values())} komentarz(y) w {len(other)} "  # i18n-pl
                        "niezmienionych plikach (kto dotyka, ten naprawia).\n\n"
                    )  # i18n-pl
    return 1 if touched and mode == "enforce" else 0


def self_test() -> int:
    """Sensitivity test: each case must give the expected exit code and output fragment."""
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    baseline = json.dumps({"app/old.py": ["legacy note"]})
    pin = "actions/checkout@" + "a" * 40
    cases = [
        ("narration comment", {"app/a.py": "# save the invoice\nx = 1\n"}, 1, "app/a.py:1"),
        (
            "WHY with continuation",
            {"app/a.py": "# WHY: KSeF rejects 7E+1.\n# It wants fixed-point.\nx = 1\n"},
            0,
            "comments: ok",
        ),
        ("bare WHY", {"app/a.py": "# WHY:\nx = 1\n"}, 1, "new comment: WHY:"),
        ("empty comment", {"app/a.py": "#\nx = 1\n"}, 1, "(empty comment)"),
        ("TODO with issue", {"app/a.py": "x = 1  # TODO(#1) map rates\n"}, 0, "comments: ok"),
        ("TODO without issue", {"app/a.py": "x = 1  # TODO map rates\n"}, 1, "TODO map rates"),
        ("noqa directive", {"app/a.py": "import os  # noqa: F401\n"}, 0, "comments: ok"),
        ("directive of another language", {"app/a.py": "# shellcheck disable=SC2086\n"}, 1, "app/a.py:1"),
        (
            "baseline entry",
            {"app/old.py": "# legacy note\nx = 1\n", ".comment-baseline.json": baseline},
            0,
            "comments: ok",
        ),
        (
            "beyond the baseline",
            {"app/old.py": "# legacy note\n# legacy note\nx = 1\n", ".comment-baseline.json": baseline},
            1,
            "app/old.py:2",
        ),
        ("js line comment", {"web/a.ts": "// loop over rows\nfor (const r of rows) {}\n"}, 1, "loop over rows"),
        ("js regex literal", {"web/a.js": "const re = /^https?:\\/\\/[^/]+\\//;\n"}, 0, "comments: ok"),
        ("shell script", {"bin/run": "#!/bin/sh\n# install packages\nnpm ci\n"}, 1, "bin/run:2"),
        ("shell inline", {"a.sh": "x=1 # set x\n"}, 1, "a.sh:1"),
        (
            "shell strings and heredoc",
            {"a.sh": "echo \"${#a[@]}\" $# '# q'\ncat <<EOF\n# data\nEOF\n"},
            0,
            "comments: ok",
        ),
        ("yaml prose", {"ci.yml": "on: push # trigger\n"}, 1, "ci.yml:1"),
        (
            "yaml pin and block scalar",
            {"ci.yml": f"steps:\n  - uses: {pin} # v4.2.2\n  - run: |\n      echo '# x'\n"},
            0,
            "comments: ok",
        ),
        ("yaml run block", {"ci.yml": "steps:\n  - run: |\n      # install deps\n      npm ci\n"}, 1, "ci.yml:3"),
        (
            "github-script block",
            {
                "ci.yml": "steps:\n  - uses: actions/github-script@v7\n    with:\n      script: |\n"
                "        // list issues\n"
            },
            1,
            "ci.yml:5",
        ),
        (
            "shell case in command substitution",
            {"a.sh": 'x="$(case $y in a) printf "%s #x" a;; esac)"\n'},
            0,
            "comments: ok",
        ),
        ("dockerfile", {"Dockerfile": "# syntax=docker/dockerfile:1\n# base image\nFROM x\n"}, 1, "Dockerfile:2"),
        ("Dockerfile.md is docs", {"Dockerfile.md": "# Heading\n"}, 0, "comments: ok"),
        ("css", {"a.css": "a { color: red; } /* brand red */\n"}, 1, "brand red"),
        ("php", {"a.php": "<?php\n#[Attr]\n$u = 'http://x//y'; // set url\n"}, 1, "a.php:3"),
        ("perl", {"bin/x": "#!/usr/bin/env perl\n# strip tokens\nprint 1;\n"}, 1, "bin/x:2"),
        ("html comment", {"t/a.html": "{# show the total #}\n"}, 1, "show the total"),
        ("scss line comment", {"a.scss": "a { background: url(http://x/y.png); } // brand bg\n"}, 1, "brand bg"),
        ("html script", {"t/a.html": "<script>\n// load the chart\n</script>\n"}, 1, "t/a.html:2"),
        (
            "astro expression",
            {"a.astro": "<ul>{items.map((i) => (\n  // one row\n  <li>http://x {i}</li>\n))}</ul>\n"},
            1,
            "a.astro:2",
        ),
        ("htaccess", {"public/.htaccess": "# redirect old pages\nRewriteEngine On\n"}, 1, "public/.htaccess:1"),
    ]
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        template = Path(tmp) / "template"
        subprocess.run(
            ["git", "init", "-q", "--template=", "-b", "main", str(template)], env=env, check=True, capture_output=True
        )
        for n, (name, files, expected, fragment) in enumerate(cases):
            repo = Path(tmp) / str(n)
            shutil.copytree(template, repo)
            for rel, text in files.items():
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_text(text, encoding="utf-8")
            buf = io.StringIO()
            code = run(repo, None, "enforce", False, buf)
            output = buf.getvalue()
            if code != expected or fragment not in output:
                failures += 1
                print(f"FAIL {name}: exit {code} (expected {expected}), fragment {fragment!r}\n{output}")
            else:
                print(f"ok   {name}")
    if failures:
        print(f"comments self-test: {failures} case(s) FAILED - the check is not sensitive, do not trust its result")
        return 2
    print("comments self-test: OK")
    return 0


def drop_git_hook_env() -> None:
    # WHY: a git hook exports GIT_DIR and GIT_INDEX_FILE; inherited, every git call here, also the self-tests'
    # `git init` in a temporary directory, would act on the repository that runs the hook.
    names = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True).stdout.split()
    for name in names:
        os.environ.pop(name, None)


def main(argv: list[str] | None = None) -> int:
    drop_git_hook_env()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repo", nargs="?", default=".", help="repository directory (default: .)")
    parser.add_argument("--base", help="base commit/branch of the change (PR base); without it: the whole tree")
    parser.add_argument("--mode", choices=("auto", "off", "observe", "enforce"), default="observe")
    parser.add_argument("--github", action="store_true", help="GitHub annotations and $GITHUB_STEP_SUMMARY")
    parser.add_argument("--self-test", action="store_true", help="sensitivity test on synthetic files")
    helpers = parser.add_mutually_exclusive_group()
    helpers.add_argument("--init", action="store_true", help="write the baseline from all tracked files")
    helpers.add_argument("--prune", nargs="*", metavar="PATH", help="drop baseline entries that are gone")
    helpers.add_argument("--move", nargs=2, metavar=("OLD", "NEW"), help="carry a renamed file's baseline entries")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    repo = Path(args.repo)
    if not repo.is_dir():
        parser.error(f"not a directory: {repo}")
    try:
        policy = load_policy(repo)
        if args.init:
            return init(repo, policy)
        if args.prune is not None:
            return prune(repo, policy, args.prune)
        if args.move:
            return move(repo, policy, *args.move)
        return run(repo, args.base or None, args.mode, args.github)
    except RuntimeError as exc:
        print(f"comments: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
