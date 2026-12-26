#!/usr/bin/env python3
"""Gate files notice: a change that edits the files of its own gate says so (jakosc-projektow.md C in klima-kar/infra).

Gate files = what decides whether a change passes: ratchet baselines, exception/allow lists, hooks, the
verification command, CI workflows. A PR touching them gets a warning annotation and a section in
$GITHUB_STEP_SUMMARY, so the reviewer sees that the change also moves its own goalposts. Never fails (exit 0) - it is a
notice, not a gate (a base that is not fetched is a warning too); exit 2 only on usage errors.

Patterns: DEFAULT_PATTERNS plus the repository's own list `.github/gate-files` (one glob per line, `#` comments) read
from the BASE commit - a PR cannot take its own files off the list. Globs: `*` and `?` within a path segment, `**`
across segments; a pattern without `/` matches a file or directory name at any depth; a pattern also matches
everything below a directory it names (`scripts/ci` = `scripts/ci/**`). No `[...]` classes and no `!` negation.
Standalone (Python 3.9+ stdlib, git), like agents_check.py; actions/guards/guards runs it.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_LIST = ".github/gate-files"
DEFAULT_PATTERNS: dict[str, list[str]] = {
    "ratchet baseline": ["*baseline*", "*ratchet*", ".comment-baseline.json", ".docs-baseline.json"],
    "exceptions": [
        "*allowlist*",
        "*exceptions*.txt",
        "*exceptions*.json",
        "*exceptions*.toml",
        "*exceptions*.yml",
        "*exceptions*.yaml",
        ".gitleaks.toml",
        ".gitleaksignore",
        "zizmor.yml",
        ".zizmor.yml",
        ".github/actionlint.yaml",
        ".github/actionlint.yml",
        ".github/comment-policy.json",
        ".github/docs-budget.json",
    ],
    "hooks": [
        ".agents/hooks/**",
        ".claude/hooks/**",
        ".claude/settings.json",
        ".agents/hooks.json",
        ".codex/**",
        ".pre-commit-config.yaml",
        ".githooks/**",
        ".husky/**",
    ],
    "verification command": ["bin/verify*", "**/skills/verify/**"],
    "CI": [
        ".github/workflows/**",
        ".github/actions/**",
        ".github/CODEOWNERS",
        "CODEOWNERS",
        REPO_LIST,
        "agents_check.py",
        "gate_files.py",
        "check_comments.py",
        "docs_check.py",
    ],
}


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    pattern = pattern.strip().rstrip("/")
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
    return re.compile(("^" if anchored else "^(?:.*/)?") + out + "(?:/.*)?$")


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def repo_patterns(repo: Path, base: str) -> list[str] | None:
    """None when the base has the list but its content is not readable (a blobless checkout without credentials)."""
    result = git(repo, "show", f"{base}:{REPO_LIST}", check=False)
    if result.returncode != 0:
        listed = git(repo, "ls-tree", "--name-only", base, "--", REPO_LIST, check=False).stdout.strip()
        return None if listed else []
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().strip("/") and not line.lstrip().startswith("#")
    ]


def changed_files(repo: Path, base: str) -> list[str]:
    if git(repo, "cat-file", "-e", f"{base}^{{commit}}", check=False).returncode != 0:
        raise RuntimeError(f"base {base!r} is not a commit here - check out with fetch-depth: 0")
    merge_base = git(repo, "merge-base", base, "HEAD").stdout.strip()
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", merge_base).stdout
    out += git(repo, "ls-files", "-z", "--others", "--exclude-standard").stdout
    return sorted({f for f in out.split("\0") if f})


def match(changed: list[str], patterns: dict[str, list[str]]) -> list[tuple[str, str]]:
    compiled = [(category, glob_to_regex(p)) for category, items in patterns.items() for p in items]
    hits = []
    for path in changed:
        categories = sorted({category for category, regex in compiled if regex.match(path)})
        if categories:
            hits.append((path, ", ".join(categories)))
    return hits


def escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


def drop_git_hook_env() -> None:
    # WHY: a git hook exports GIT_DIR and GIT_INDEX_FILE; inherited, every git call here, also the self-tests'
    # `git init` in a temporary directory, would act on the repository that runs the hook.
    names = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True).stdout.split()
    for name in names:
        os.environ.pop(name, None)


def main(argv: list[str] | None = None) -> int:
    drop_git_hook_env()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repo", nargs="?", default=".")
    parser.add_argument("--base", required=True, help="base commit/branch of the change (PR base)")
    parser.add_argument("--github", action="store_true", help="GitHub annotations and $GITHUB_STEP_SUMMARY")
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    if not repo.is_dir():
        parser.error(f"not a directory: {repo}")

    def warn(text: str) -> None:
        print(f"::warning title=gate files::{escape(text)}" if args.github else f"warning: {text}")

    try:
        own = repo_patterns(repo, args.base)
        if own is None:
            warn(f"gate-files: {REPO_LIST} of the base is not readable here - only the default patterns apply")
        patterns = {**DEFAULT_PATTERNS, f"this repository ({REPO_LIST})": own or []}
        hits = match(changed_files(repo, args.base), patterns)
    except RuntimeError as exc:
        warn(f"gate-files: {exc} - skipped")
        return 0
    for path, category in hits:
        message = f"this change edits a gate file ({category}) - say so in the PR description; the reviewer checks it"
        if args.github:
            print(f"::warning file={escape(path, True)},title=gate file::{escape(message)}")
        else:
            print(f"warning: {path}: {message}")
    print(f"gate-files: {len(hits)} gate file(s) changed (base {args.base})")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if args.github and summary and hits:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(
                "### :warning: PR zmienia pliki własnej bramki\n\n"  # i18n-pl
                "Zmiana nie ocenia samej siebie: opisz w PR, dlaczego te pliki się zmieniają. "  # i18n-pl
                "Kontrole czytają je z gałęzi bazowej.\n\n| Plik | Rodzaj |\n|---|---|\n"
            )  # i18n-pl
            for path, category in hits:
                shown = path.replace("|", "/").replace("`", "'").replace("\r", " ").replace("\n", " ")
                fh.write(f"| `{shown}` | {category} |\n")
            fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
