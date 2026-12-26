"""What the tests share: a checker's main() without a new interpreter, and pull request histories in one git process."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import unittest.mock
from pathlib import Path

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


def run_main(module, *args: str, env: dict | None = None) -> tuple[int, str]:
    """(exit code, stdout + stderr) of `python3 module.py ARGS` with exactly ENV as its environment."""
    out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True) for _ in range(2))
    with (
        unittest.mock.patch.dict(os.environ, env or ENV, clear=True),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            code = module.main(list(args))
        except SystemExit as exc:
            code = exc.code
    return code, (out.buffer.getvalue() + err.buffer.getvalue()).decode()


def pull_request(repo: Path, base: dict[str, str], change: dict[str, str], moved: dict[str, str]) -> None:
    """New repository REPO, nothing checked out: main = BASE, then MOVED; pr = BASE, then CHANGE; and the merge ref
    GitHub creates for the PR."""
    stream = io.BytesIO()

    def commit(ref: str, files: dict[str, str], *parents: str) -> None:
        stream.write(f"commit {ref}\ncommitter t <t@example.invalid> 0 +0000\ndata 0\n".encode())
        stream.write("".join(f"{line}\n" for line in parents).encode())
        for rel, text in files.items():
            stream.write(f"M 100644 inline {rel}\ndata {len(text.encode())}\n{text}\n".encode())

    commit("refs/heads/main", base)
    commit("refs/heads/pr", change, "from refs/heads/main")
    if moved:
        commit("refs/heads/main", moved)
    commit("refs/pull/1/merge", change, "from refs/heads/main", "merge refs/heads/pr")
    for args, stdin in ((["init", "-q", "-b", "main"], None), (["fast-import", "--quiet"], stream.getvalue())):
        subprocess.run(
            ["git", *args], cwd=repo, env=ENV, check=True, capture_output=True, **({"input": stdin} if stdin else {})
        )
