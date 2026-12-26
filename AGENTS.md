# platform-ci

Reusable GitHub Actions workflows and PR guards of the klima-kar projects. They call `@main`, so a merge here is live in every project at once, and a revert is the way back. `README.md` is the reference of inputs and rules.

- The repository is public: no names, addresses or secrets of the projects.
- `actions/guards` runs on every runner without setup: bash, git and the Python 3.9 standard library only (`actions/route` also needs `gh` and `jq`). `pyproject.toml` is for checking this repo.
- A new or renamed input, output or permission is changed together with its callers.
- A guard that no longer trips is worse than none: a new rule gets a case in `--self-test` and a test in `tests/`.
- Work on a branch `agent/<topic>` from `origin/main`. `bin/verify` is the proof; CI adds the guards of the base branch and the online audits of `zizmor` (`bin/verify format` applies the fixes ruff can make). The owner merges the PR.
- No comments in code, except tool directives, `TODO(#N)` and `WHY: <reason>` for a trap the code cannot show. The test of a fix fails on the old code.
