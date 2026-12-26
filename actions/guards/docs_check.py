#!/usr/bin/env python3
"""Docs budget: Markdown stays small, durable and current, so agents do not grow documentation on every commit
(klima-kar/infra#681).

1. Size: every .md file in scope <= max_bytes (default 15 000 B). Files already larger are frozen in
   .docs-baseline.json ({"path": max_allowed_bytes}): they may shrink, never grow past their entry. Optional
   max_total_bytes caps the sum of all in-scope .md files, so splitting a file does not dodge the limit.
2. Ephemeral names: a new SPEC.md, TODO.md, PLAN.md, STATE.md, CHANGELOG.md, NOTES.md, *_PLAN.md, *-report.md,
   *-notes.md, deploy/*.md, archive/, reports/ ... (DEFAULT_FORBIDDEN, case-insensitive) is rejected - plans, reports,
   status and history belong in GitHub Issues and git history, deployment details in klima-kar/infra.
3. Prose: added lines must not carry history or status (`## Status`, `## Changelog`, `Stan na 2026-01-02`,
   `not built yet`, `SPEC §3` ...); fenced code blocks and inline code are skipped.
4. Links: local Markdown links and images must point at an existing file or directory; a `#anchor` on a .md target
   (or the same file) must match one of its headings (GitHub slugs) or an HTML id/name.

Scope: DEFAULT_IGNORE (vendored, generated and fixture trees) is never read. exclude (content/, input/, build/,
templates/ and the repository's own) skips size, total, prose and links, never ephemeral names - only allow_names
exempts a path there.
Config (optional) .github/docs-budget.json: max_bytes, max_total_bytes, exclude / extra_exclude, forbidden_patterns /
extra_forbidden_patterns (exclude and forbidden_patterns replace the defaults, extra_* add to them), allow_names
(paths or globs that may use a forbidden name), prose_check (default true), prose_exclude, extra_prose_patterns
(regular expressions, case-insensitive), link_check (default true), link_exclude, baseline_file (default
.docs-baseline.json). Globs as in gate_files.py: `*` and `?` within a path segment, `**` across segments; a pattern
without `/` matches a name at any depth; a pattern also matches everything below a directory it names, except one
ending in .md (no trailing /), which names a file and matches only that path.

"Who touches, fixes": with --base, sizes and links count only for files the change touches, prose only for the lines
it adds, names only for files it adds, the total only when it touches an in-scope .md file; the rest are notices.
Without --base the whole tree counts (local runs, pre-commit, push).
Modes: observe (default; findings are warnings, exit 0) and enforce (findings fail, exit 1).
Baseline helpers: --init (freezes every oversized file at its size), --prune (drops entries of files that are gone or
fit the budget and lowers the others to their current size; never adds). A stale entry (a file that is gone or fits
the budget) is a finding wherever it is, so the baseline only shrinks.
--self-test runs the sensitivity test on synthetic repositories (exit 2 when the check no longer trips).

Standalone on purpose (Python 3.9+ stdlib, git), like agents_check.py; actions/guards/guards runs it. Read only (apart
from the baseline helpers); runs nothing from the repository.
Exit: 0 = ok or observe mode, 1 = findings in enforce mode, 2 = usage error or failed self-test.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

CONFIG_FILE = ".github/docs-budget.json"
DEFAULT_BASELINE = ".docs-baseline.json"
DEFAULT_MAX_BYTES = 15_000
DEFAULT_IGNORE = [
    "node_modules/",
    "vendor/",
    ".venv/",
    "dist/",
    "tests/golden/",
    "**/rules/srd-*/",
    "**/posnet/docs/",
    ".github/ISSUE_TEMPLATE/",
]
DEFAULT_EXCLUDE = ["content/", "input/", "build/", "**/templates/"]
DEFAULT_FORBIDDEN = [
    "SPEC.md",
    "task.md",
    "TODO.md",
    "PLAN.md",
    "RECON.md",
    "STATE.md",
    "STATUS.md",
    "HISTORY.md",
    "DECISIONS.md",
    "CHANGES.md",
    "CHANGELOG.md",
    "RELEASE_NOTES.md",
    "NOTES.md",
    "JOURNAL.md",
    "LOG.md",
    "PROGRESS.md",
    "ROADMAP.md",
    "WIP.md",
    "CHECKLIST.md",
    "WDROZENIE.md",
    "*_PLAN.md",
    "*-plan.md",
    "PLAN-*.md",
    "*_REPORT.md",
    "*-report.md",
    "*_HISTORY.md",
    "*-history.md",
    "*_LOG.md",
    "*-log.md",
    "changes-*.md",
    "*-changes.md",
    "*-status.md",
    "*_status.md",
    "*-state.md",
    "*_state.md",
    "*-notes.md",
    "*-notes-*.md",
    "*_notes.md",
    "**/deploy/**/*.md",
    "**/archive/**",
    "**/ops-log/**",
    "**/findings/**",
    "**/reports/**",
    "**/research/**",
]
DEFAULT_PROSE = [
    (
        r"^#{1,6}\s+(?:Project\s+)?(?:Status|Changelog|Change\s*log|Known\s+gaps|Pending|Migration\s+(?:status|steps)"
        r"|Already\s+applied|History)\b(?:(?:\s+#+)?\s*$|\s*:|\s*\(?\d{4}-\d{2}-\d{2}\b|\s+as\s+of\b)"
    ),
    (
        r"\b(?:Stan\s+na|Status\s+as\s+of|Changed\s+by\s+the\s+owner|Learned\s+driving\b[^.\n]*)\s*[:(]?\s*"
        r"\d{4}-\d{2}-\d{2}\b"
    ),
    r"\bnot\s+built\s+yet\b",
    r"\b(?:SPEC|RECON)\s*§\s*\d+",
    r"\bgit\s+show\s+[0-9a-f]{7,}:docs/(?:DECISIONS|SPEC|STATE|RECON)\.md\b",
]
SUFFIXES = (".md",)

FENCE = re.compile(r"^[ \t>]*(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)")
LINK = re.compile(
    r"!?\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(\s*(<[^<>\n]*>|[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
CONTAINER_MARKER = re.compile(r"^[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])[ \t]+)")
ATX = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
HTML_ID = re.compile(r"""\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.I)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)
LINE_ANCHOR = re.compile(r"^L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?$")


def glob_to_regex(pattern: str, ignore_case: bool = False) -> re.Pattern[str]:
    pattern = pattern.strip()
    file_only = pattern.lower().endswith(SUFFIXES)
    pattern = pattern.rstrip("/")
    anchored = "/" in pattern
    pattern = pattern.lstrip("/")
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    below = "" if file_only else "(?:/.*)?"
    return re.compile(("^" if anchored else "^(?:.*/)?") + out + below + "$", re.I if ignore_case else 0)


def strings(data: dict, key: str, default: list[str] | None = None) -> list[str]:
    value = data.get(key, default or [])
    if not isinstance(value, list):
        raise ValueError(f"{key}: expected a list")
    return [str(p) for p in value]


def flag(data: dict, key: str) -> bool:
    value = data.get(key, True)
    if not isinstance(value, bool):
        raise ValueError(f"{key}: expected true or false")
    return value


class Config:
    def __init__(self, data: dict | None = None):
        data = data or {}
        self.max_bytes = int(data.get("max_bytes", DEFAULT_MAX_BYTES))
        total = data.get("max_total_bytes")
        self.max_total_bytes = None if total is None else int(total)
        self.exclude = strings(data, "exclude", DEFAULT_EXCLUDE) + strings(data, "extra_exclude")
        self.forbidden = strings(data, "forbidden_patterns", DEFAULT_FORBIDDEN) + strings(
            data, "extra_forbidden_patterns"
        )
        self.allow_names = strings(data, "allow_names")
        self.baseline_file = str(data.get("baseline_file", DEFAULT_BASELINE))
        self.prose_check = flag(data, "prose_check")
        self.link_check = flag(data, "link_check")
        self.prose = [re.compile(p, re.I) for p in DEFAULT_PROSE + strings(data, "extra_prose_patterns")]
        self._ignore = [glob_to_regex(p) for p in DEFAULT_IGNORE]
        self._exclude = [glob_to_regex(p) for p in self.exclude]
        self._forbidden = [(p, glob_to_regex(p, ignore_case=True)) for p in self.forbidden]
        self._allow = [glob_to_regex(p) for p in self.allow_names]
        self._prose_exclude = [glob_to_regex(p) for p in strings(data, "prose_exclude")]
        self._link_exclude = [glob_to_regex(p) for p in strings(data, "link_exclude")]

    def is_doc(self, path: str) -> bool:
        return path.lower().endswith(SUFFIXES) and not any(r.match(path) for r in self._ignore)

    def in_scope(self, path: str) -> bool:
        return self.is_doc(path) and not any(r.match(path) for r in self._exclude)

    def prose_scope(self, path: str) -> bool:
        return self.prose_check and self.in_scope(path) and not any(r.match(path) for r in self._prose_exclude)

    def link_scope(self, path: str) -> bool:
        return self.link_check and self.in_scope(path) and not any(r.match(path) for r in self._link_exclude)

    def forbidden_pattern(self, path: str) -> str | None:
        if any(r.match(path) for r in self._allow):
            return None
        return next((p for p, r in self._forbidden if r.match(path)), None)


@dataclass
class Finding:
    path: str | None
    message: str
    counts: bool
    line: int | None = None


@dataclass
class Change:
    merge_base: str
    changed: set[str]
    added: set[str]
    untracked: set[str]


def load_config(repo: Path) -> Config:
    path = repo / CONFIG_FILE
    if not path.is_file():
        return Config()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return Config(data)
    except (ValueError, TypeError, re.error) as exc:
        raise RuntimeError(f"{CONFIG_FILE}: {exc}") from exc


def git_bytes(repo: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def git(repo: Path, *args: str) -> str:
    return io.TextIOWrapper(io.BytesIO(git_bytes(repo, *args)), "utf-8", "replace").read()


def git_paths(repo: Path, untracked: bool = True) -> list[str]:
    args = ["ls-files", "-z", "--cached"] + (["--others", "--exclude-standard"] if untracked else [])
    return [f for f in git(repo, *args).split("\0") if f]


def list_files(repo: Path, paths: list[str]) -> list[str]:
    return sorted({f for f in paths if (repo / f).is_file() and not (repo / f).is_symlink()})


def changed_files(repo: Path, base: str) -> Change:
    """Files changed and added since the merge-base of BASE and HEAD, working tree and untracked files included."""
    if (
        subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{base}^{{commit}}"], capture_output=True, check=False
        ).returncode
        != 0
    ):
        raise RuntimeError(f"base {base!r} is not a commit here - check out with fetch-depth: 0")
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    untracked = {f for f in git(repo, "ls-files", "-z", "--others", "--exclude-standard").split("\0") if f}
    changed = {f for f in git(repo, "diff", "--name-only", "--no-renames", "-z", merge_base).split("\0") if f}
    added = {
        f
        for f in git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", "-z", merge_base).split("\0")
        if f
    }
    return Change(merge_base, changed | untracked, added | untracked, untracked)


def read_git(repo: Path, base: str | None) -> tuple[list[str], Change | None]:
    return git_paths(repo), changed_files(repo, base) if base else None


def added_lines(repo: Path, merge_base: str) -> dict[str, set[int]]:
    """New-side line numbers added since MERGE_BASE per tracked .md file; a file without added text may be absent."""
    options = ["-U0", "--no-renames", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
    out = git_bytes(repo, "diff", *options, merge_base, "--", *(f":(icase)*{suffix}" for suffix in SUFFIXES))
    lines: dict[str, set[int]] = {}
    # WHY: decoded here, not by git(): its newline translation would let text after a lone CR pass for a patch header.
    for patch in ("\n" + out.decode("utf-8", "replace")).split("\ndiff --git ")[1:]:
        header, start, hunks = patch.partition("\n@@ ")
        if not hunks:
            continue
        name = header.rpartition("\n+++ ")[2].rstrip("\t")
        if name.startswith('"'):
            name = ast.literal_eval(name)
        lines[name[2:]] = {
            number
            for m in HUNK.finditer(start + hunks)
            for number in range(int(m.group(1)), int(m.group(1)) + int(m.group(2) or 1))
        }
    return lines


def load_baseline(repo: Path, config: Config) -> dict[str, int]:
    path = repo / config.baseline_file
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return {str(k): int(v) for k, v in data.items()}
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f'{config.baseline_file}: expected {{"path": max_bytes}} ({exc})') from exc


def save_baseline(repo: Path, config: Config, baseline: dict[str, int]) -> None:
    text = json.dumps(dict(sorted(baseline.items())), ensure_ascii=False, indent=2) + "\n"
    (repo / config.baseline_file).write_text(text, encoding="utf-8")


def sizes(repo: Path, config: Config, files: list[str]) -> dict[str, int]:
    return {rel: (repo / rel).stat().st_size for rel in files if config.in_scope(rel)}


def init(repo: Path, config: Config) -> int:
    baseline = {
        rel: size
        for rel, size in sizes(repo, config, list_files(repo, git_paths(repo, untracked=False))).items()
        if size > config.max_bytes
    }
    save_baseline(repo, config, baseline)
    print(f"docs-budget: {config.baseline_file} written - {len(baseline)} oversized file(s) frozen")
    return 0


def prune(repo: Path, config: Config) -> int:
    baseline = load_baseline(repo, config)
    current = sizes(repo, config, list_files(repo, git_paths(repo, untracked=False)))
    pruned = {
        rel: min(cap, current[rel])
        for rel, cap in baseline.items()
        if rel in current and current[rel] > config.max_bytes
    }
    save_baseline(repo, config, pruned)
    lowered = sum(1 for rel, cap in pruned.items() if cap < baseline[rel])
    print(
        f"docs-budget: pruned {len(baseline) - len(pruned)} entr{'y' if len(baseline) - len(pruned) == 1 else 'ies'}"
        f", lowered {lowered}"
    )
    return 0


def read_lines(repo: Path, rel: str) -> list[str]:
    return (repo / rel).read_text(encoding="utf-8", errors="replace").split("\n")


def prose_mask(lines: list[str]) -> list[bool]:
    """True for each line outside fenced code blocks (fence lines themselves are code)."""
    mask, fence = [], ""
    for line in lines:
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line[m.end() :].strip():
                fence = ""
            mask.append(False)
        elif m and not (m.group(1)[0] == "`" and "`" in line[m.end() :]):
            fence = m.group(1)
            mask.append(False)
        else:
            mask.append(True)
    return mask


def strip_container_prefix(line: str) -> str:
    while match := CONTAINER_MARKER.match(line):
        line = line[match.end() :]
    return line


def slug(text: str) -> str:
    return "".join(
        "-" if ch == " " else ch for ch in text.strip().lower() if ch in " -_" or unicodedata.category(ch)[0] in "LNM"
    )


def anchors(lines: list[str]) -> set[str]:
    """GitHub heading slugs (deduplicated with -1, -2 ...) and HTML id/name values of a Markdown file."""
    found, seen = {"top"}, {}
    mask = prose_mask(lines)
    previous = ""
    for line, prose in zip(lines, mask):
        if not prose:
            previous = ""
            continue
        found.update(v.lower() for v in HTML_ID.findall(line))
        atx = ATX.match(strip_container_prefix(line))
        text = (atx.group(1) or "") if atx else None
        if text is None and previous.strip() and SETEXT.match(line) and not ATX.match(strip_container_prefix(previous)):
            text = previous.strip()
        previous = line
        if text is None:
            continue
        plain = re.sub(r"<[^>]+>", "", re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text))
        variants = {
            slug(text),
            slug(plain),
            slug(re.sub(r"(?<!\w)_+|_+(?!\w)", "", plain)),
            slug(re.sub(r":[a-z0-9_+-]+:", "", plain)),
        }
        primary = slug(plain)
        key = primary
        while key in seen:
            seen[primary] += 1
            key = f"{primary}-{seen[primary]}"
        seen[key] = 0
        found.add(key)
        suffix = key[len(primary) :]
        found.update(v + suffix for v in variants)
        found.update(variants)
    return found


def link_findings(repo: Path, rel: str, lines: list[str], known: set[str], cache: dict) -> list[tuple[int, str]]:
    out = []
    for number, (line, prose) in enumerate(zip(lines, prose_mask(lines)), 1):
        if not prose or "](" not in line:
            continue
        for m in LINK.finditer(INLINE_CODE.sub("", line)):
            raw = m.group(1)
            if raw.startswith("<") and raw.endswith(">"):
                raw = raw[1:-1].strip()
            if not raw or SCHEME.match(raw) or raw.startswith("//") or any(c in raw for c in "<>{}"):
                continue
            path, _, anchor = raw.partition("#")
            path = unquote(ESCAPED.sub(r"\1", path.split("?", 1)[0]))
            if path.startswith("/"):
                target = posixpath.normpath(path.lstrip("/") or ".")
            elif path:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), path))
            else:
                target = rel
            if target == ".." or target.startswith("../"):
                continue
            if target != "." and target not in known:
                out.append((number, f"broken link {m.group(1)}: {target} does not exist"))
                continue
            anchor = unquote(ESCAPED.sub(r"\1", anchor))
            if (
                not anchor
                or LINE_ANCHOR.match(anchor)
                or not target.lower().endswith(SUFFIXES)
                or not (repo / target).is_file()
            ):
                continue
            if target not in cache:
                cache[target] = anchors(read_lines(repo, target))
            if anchor.lower() not in cache[target]:
                out.append((number, f"broken anchor {m.group(1)}: no heading #{anchor} in {target}"))
    return out


def escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


def check(repo: Path, base: str | None, config: Config, read=read_git) -> tuple[list[Finding], int, int]:
    """(findings, in-scope .md files, their total bytes)."""
    baseline = load_baseline(repo, config)
    paths, change = read(repo, base)
    files = list_files(repo, paths)
    findings = []
    current = sizes(repo, config, files)
    total = sum(current.values())
    for rel in sorted(baseline):
        if rel not in current:
            reason = "the file is gone or out of scope"
        elif current[rel] <= config.max_bytes:
            reason = f"{current[rel]} B <= {config.max_bytes} B"
        else:
            continue
        findings.append(
            Finding(
                config.baseline_file,
                f"{config.baseline_file}: stale entry {rel} ({reason}) - remove it (--prune)",
                True,
            )
        )
    if config.max_total_bytes is not None and total > config.max_total_bytes:
        touched = change is None or any(config.in_scope(rel) for rel in change.changed)
        findings.append(
            Finding(
                None,
                f"all in-scope .md files: {total} B > max_total_bytes {config.max_total_bytes} B "
                f"({len(current)} files) - trim or merge docs, splitting a file does not help",
                touched,
            )
        )
    for rel, size in current.items():
        cap = max(config.max_bytes, baseline.get(rel, 0))
        if size > cap:
            frozen = (
                f" (frozen at {baseline[rel]} B in {config.baseline_file} - it may only shrink)"
                if rel in baseline
                else ""
            )
            findings.append(
                Finding(
                    rel,
                    f"{rel}: {size} B > {cap} B{frozen} - keep docs short: move status and plans "
                    "to GitHub Issues, split or trim the file",
                    change is None or rel in change.changed,
                )
            )
    for rel in files:
        if not config.is_doc(rel) or (change is not None and rel not in change.added):
            continue
        pattern = config.forbidden_pattern(rel)
        if pattern:
            findings.append(
                Finding(
                    rel,
                    f"{rel}: ephemeral doc name ({pattern}) - plans, reports, status and history "
                    "belong in GitHub Issues, deployment details in klima-kar/infra; allow it in "
                    f"{CONFIG_FILE} (allow_names) only if the repository really needs it",
                    True,
                )
            )
    known: set[str] = set()
    for path in paths:
        while path and path not in known:
            known.add(path)
            path = posixpath.dirname(path)
    cache: dict[str, set[str]] = {}
    added: dict[str, set[int]] | None = None
    for rel in current:
        if change is not None and rel not in change.changed:
            continue
        lines = None
        if config.prose_scope(rel):
            lines = read_lines(repo, rel)
            wanted = None
            if change is not None and rel not in change.untracked:
                if added is None:
                    added = added_lines(repo, change.merge_base)
                wanted = added.get(rel, set())
            for number, (line, prose) in enumerate(zip(lines, prose_mask(lines)), 1):
                if not prose or (wanted is not None and number not in wanted):
                    continue
                text = INLINE_CODE.sub("", line)
                m = next((m for m in (r.search(text) for r in config.prose) if m), None)
                if m:
                    findings.append(
                        Finding(
                            rel,
                            f'{rel}:{number}: history/status prose "{m.group(0).strip()}" - '
                            "docs describe the current state; status and plans belong in GitHub "
                            "Issues, history in git",
                            True,
                            number,
                        )
                    )
        if config.link_scope(rel):
            lines = lines if lines is not None else read_lines(repo, rel)
            for number, message in link_findings(repo, rel, lines, known, cache):
                findings.append(Finding(rel, f"{rel}:{number}: {message}", True, number))
    return findings, len(current), total


def run(repo: Path, base: str | None, mode: str, github: bool, out=sys.stdout, read=read_git) -> int:
    config = load_config(repo)
    if base:
        try:
            findings, count, total = check(repo, base, config, read)
        except RuntimeError as exc:
            if mode == "enforce" or "fetch-depth" not in str(exc):
                raise
            text = f"{exc} - whole tree, report only (observe mode)"
            print(f"::warning title=docs-budget::{escape(text)}" if github else f"warning: {text}", file=out)
            base = None
            findings, count, total = check(repo, None, config, read)
    else:
        findings, count, total = check(repo, None, config, read)
    counted = [f for f in findings if f.counts]
    notices = [f for f in findings if not f.counts]
    level = "error" if mode == "enforce" else "warning"

    def annotate(kind: str, f: Finding, message: str) -> None:
        if not github:
            print(f"{kind}: {message}", file=out)
            return
        props = [f"file={escape(f.path, True)}"] if f.path else []
        props += [f"line={f.line}"] if f.line else []
        print(f"::{kind} {','.join(props + ['title=docs-budget'])}::{escape(message)}", file=out)

    for f in counted:
        suffix = "" if mode == "enforce" else " (observe mode - would fail in enforce mode)"
        annotate(level, f, f.message + suffix)
    for f in notices:
        annotate("notice", f, f.message + " (not touched by this change - fix when you edit it)")
    scope = f"base {base}" if base else "whole tree"
    status = "ok" if not findings else f"{len(counted)} in this change, {len(notices)} other"
    limit = f" / {config.max_total_bytes} B" if config.max_total_bytes is not None else ""
    print(
        f"docs-budget: {status} ({count} files, {total} B{limit}; mode {mode}, {scope}, max {config.max_bytes} B per "
        "file)",
        file=out,
    )

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if github and summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### Budżet dokumentacji (.md)\n\n")  # i18n-pl
            fh.write(f"{count} plików `.md` w zakresie, razem {total} B{limit}.\n\n")  # i18n-pl
            if not findings:
                fh.write("Bez uwag.\n\n")  # i18n-pl
            else:
                fh.write(
                    f"Tryb `{mode}`, limit {config.max_bytes} B na plik. Plany, raporty i stan prac idą do "  # i18n-pl
                    "GitHub Issues, historia do gita, szczegóły wdrożeń do `klima-kar/infra`.\n\n"  # i18n-pl
                    "| | Problem |\n|---|---|\n"
                )
                for f in counted + notices:
                    icon = (":x:" if mode == "enforce" else ":warning:") if f.counts else ":information_source:"
                    shown = f.message.replace("|", "/").replace("\r", " ").replace("\n", " ")
                    fh.write(f"| {icon} | {shown} |\n")
                fh.write("\n")
    return 1 if counted and mode == "enforce" else 0


def self_test() -> int:
    """Sensitivity test: each case must give the expected exit code and output fragment."""
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def sh(repo: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)

    def write(repo: Path, files: dict[str, str]) -> None:
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8")

    big = "x" * (DEFAULT_MAX_BYTES + 1)
    frozen = {"docs/old.md": "y" * 20_000, DEFAULT_BASELINE: json.dumps({"docs/old.md": 20_000})}
    readme = {"README.md": "# r\n"}
    git_case = "changed, added and untouched files and lines in git"
    cases = [
        (
            git_case,
            {"docs/a.md": "## History\n", "docs/b.md": big, "TODO.md": "# t\n"},
            {"docs/a.md": "## History\n\n## Status\n\n## Changelog\n", "SPEC.md": "# s\n", "TODO.md": "# u\n"},
            1,
            "docs-budget: 3 in this change, 1 other",
        ),
        ("oversized .md added", readme, {"docs/a.md": big}, 1, "docs/a.md: 15001 B"),
        (".md at the limit", readme, {"docs/a.md": "x" * DEFAULT_MAX_BYTES}, 0, "docs-budget: ok"),
        ("baseline file shrunk", frozen, {"docs/old.md": "y" * 19_000}, 0, "docs-budget: ok"),
        ("baseline file grown", frozen, {"docs/old.md": "y" * 20_001}, 1, "frozen at 20000 B"),
        ("oversized file not touched", {"docs/b.md": big}, {"README.md": "x"}, 0, "notice: docs/b.md"),
        ("new SPEC.md", readme, {"SPEC.md": "# s\n"}, 1, "ephemeral doc name"),
        ("new deploy/unraid.md", readme, {"deploy/unraid.md": "# d\n"}, 1, "deploy/unraid.md"),
        ("new lower-case plan", readme, {"docs/x_plan.md": "# p\n"}, 1, "*_PLAN.md"),
        ("new CHANGELOG.md", readme, {"CHANGELOG.md": "# c\n"}, 1, "CHANGELOG.md: ephemeral doc name"),
        ("new docs/archive/a.md", readme, {"docs/archive/a.md": "# a\n"}, 1, "docs/archive/a.md: ephemeral"),
        ("excluded build/ hides no name", readme, {"build/STATE.md": "# s\n"}, 1, "build/STATE.md: ephemeral"),
        ("excluded content/ size", readme, {"content/session.md": big}, 0, "docs-budget: ok"),
        ("stale entry, file under the budget", frozen, {"docs/old.md": "y" * 100}, 1, "stale entry docs/old.md"),
        (
            "stale entry, file gone",
            {DEFAULT_BASELINE: json.dumps({"docs/gone.md": 20_000})},
            {"README.md": "x"},
            1,
            "stale entry docs/gone.md (the file is gone",
        ),
        (
            "allow_names file under a directory of its name",
            {CONFIG_FILE: json.dumps({"extra_forbidden_patterns": ["*.md"], "allow_names": ["README.md"]})},
            {"docs/README.md/notes.md": "# n\n"},
            1,
            "docs/README.md/notes.md: ephemeral doc name",
        ),
        (
            "total budget split over files",
            {CONFIG_FILE: json.dumps({"max_total_bytes": 100})},
            {"a.md": "x" * 60, "b.md": "x" * 60},
            1,
            "120 B > max_total_bytes 100 B",
        ),
        ("status heading added", readme, {"docs/a.md": "# a\n\n## Status\n"}, 1, "docs/a.md:3: history/status prose"),
        ("dated status", readme, {"docs/a.md": "Stan na 2026-01-02: ok\n"}, 1, "docs/a.md:1: history/status prose"),
        ("unbuilt feature", readme, {"docs/a.md": "Not built yet.\n"}, 1, "docs/a.md:1: history/status prose"),
        ("section of a former spec", readme, {"docs/a.md": "See SPEC §4.\n"}, 1, "docs/a.md:1: history/status prose"),
        (
            "document in git history",
            readme,
            {"docs/a.md": "git show 0123abc:docs/SPEC.md\n"},
            1,
            "docs/a.md:1: history/status prose",
        ),
        ("status heading in a fence", readme, {"docs/a.md": "# a\n\n```md\n## Status\n```\n"}, 0, "docs-budget: ok"),
        ("broken link", readme, {"docs/a.md": "[x](missing.md)\n"}, 1, "docs/a.md:1: broken link missing.md"),
        (
            "Polish anchor",
            {"docs/b.md": "# Zażółć gęślą\n"},
            {"docs/a.md": "[x](b.md#zażółć-gęślą)\n"},
            0,
            "docs-budget: ok",
        ),
        ("missing anchor", {"docs/b.md": "# B\n"}, {"docs/a.md": "[x](b.md#c)\n"}, 1, "no heading #c in docs/b.md"),
    ]

    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        for n, (name, base_state, change, expected, fragment) in enumerate(cases):
            repo = Path(tmp) / str(n)
            buf = io.StringIO()
            write(repo, base_state)
            # WHY: git takes most of the time and every case asks it the same, so one case proves git, the rest the rules.
            if name == git_case:
                sh(repo, "init", "-q", "--template=")
                sh(repo, "add", "-A", "-f")
                sh(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
                write(repo, change)
                sh(repo, "add", "-A", "-f")
                code = run(repo, "HEAD", "enforce", False, buf)
            else:
                write(repo, change)
                known = Change("", set(change), set(change) - set(base_state), untracked=set(change))
                tree = [*base_state, *change], known
                code = run(repo, "HEAD", "enforce", False, buf, lambda *_, tree=tree: tree)
            output = buf.getvalue()
            if code != expected or fragment not in output:
                failures += 1
                print(f"FAIL {name}: exit {code} (expected {expected}), fragment {fragment!r}\n{output}")
            else:
                print(f"ok   {name}")
    if failures:
        print(f"docs-budget self-test: {failures} case(s) FAILED - the check is not sensitive, do not trust its result")
        return 2
    print("docs-budget self-test: OK")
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
    parser.add_argument("--mode", choices=("observe", "enforce"), default="observe")
    parser.add_argument("--github", action="store_true", help="GitHub annotations and $GITHUB_STEP_SUMMARY")
    parser.add_argument("--self-test", action="store_true", help="sensitivity test on synthetic repositories")
    helpers = parser.add_mutually_exclusive_group()
    helpers.add_argument("--init", action="store_true", help="freeze every oversized tracked file in the baseline")
    helpers.add_argument("--prune", action="store_true", help="drop or lower baseline entries (never adds)")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    repo = Path(args.repo)
    if not repo.is_dir():
        parser.error(f"not a directory: {repo}")
    try:
        config = load_config(repo)
        if args.init:
            return init(repo, config)
        if args.prune:
            return prune(repo, config)
        return run(repo, args.base or None, args.mode, args.github)
    except RuntimeError as exc:
        print(f"docs-budget: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
