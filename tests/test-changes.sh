#!/usr/bin/env bash
# tests/test-changes.sh - local test of the path matching in changes.yml and test.yml (docs-only scope).
# Runs the real `run:` blocks of those workflow steps against a throwaway git repo with a PR-like merge commit,
# with GITHUB_* files faked in a temp dir. Needs bash, git, jq and python3 with PyYAML. No CI here yet: run it
# before a PR that touches either workflow (`bash tests/test-changes.sh`).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
fails=0

# step_script WORKFLOW STEP_ID - print the run: block of the step with that id.
step_script() {
  python3 - "$ROOT/$1" "$2" <<'EOF'
import sys, yaml
wf = yaml.safe_load(open(sys.argv[1]))
for job in wf["jobs"].values():
    for step in job.get("steps", []):
        if step.get("id") == sys.argv[2]:
            print(step["run"]); sys.exit(0)
sys.exit("step not found: " + sys.argv[2])
EOF
}
step_script .github/workflows/changes.yml match > "$TMP/match.sh"
step_script .github/workflows/test.yml scope > "$TMP/scope.sh"

# repo FILE... - a fresh repo: main gets a base commit and moves on (other.txt), the PR branch changes FILE...,
# HEAD is the merge commit of the PR into main (what actions/checkout gives on pull_request).
repo() {
  rm -rf "$TMP/repo"; mkdir -p "$TMP/repo"; cd "$TMP/repo"
  git init -q -b main; git config user.email t@t; git config user.name t
  mkdir -p docs src web; echo a > README.md; echo a > src/app.py; echo a > docs/old.md
  git add -A; git commit -qm base
  git checkout -qb pr
  for f in "$@"; do mkdir -p "$(dirname "$f")"; echo change >> "$f"; done
  if [ $# -gt 0 ]; then git add -A; git commit -qm pr; else git commit -q --allow-empty -m empty; fi
  git checkout -q main; echo b > other.txt; git add -A; git commit -qm main-moved
  git merge -q --no-ff --allow-unrelated-histories -m merge pr
}

# run_step SCRIPT EVENT - run a step script like the runner does (bash -e -o pipefail), outputs in $TMP/out.
run_step() {
  : > "$TMP/out"; : > "$TMP/summary"; echo "checkout 1000" > "$TMP/step-times"
  GITHUB_EVENT_NAME=$2 GITHUB_OUTPUT="$TMP/out" GITHUB_STEP_SUMMARY="$TMP/summary" RUNNER_TEMP="$TMP" \
    bash --noprofile --norc -eo pipefail "$TMP/$1" > "$TMP/log" 2>&1
}
out() { sed -n "s/^$1=//p" "$TMP/out"; }
check() { # check NAME EXPECTED ACTUAL
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2], got [$3]"; cat "$TMP/log"; fails=$((fails + 1)); fi
}

FILTERS='# comment line
backend: src/ pyproject.toml
frontend: web/ *.css
docs: *.md docs/'
export FILTERS

repo src/app.py docs/new.md
run_step match.sh pull_request
check "pr: sets" '{"backend":true,"frontend":false,"docs":true}' "$(out sets)"
check "pr: files exclude the moved target branch" '["docs/new.md","src/app.py"]' "$(out files)"
check "pr: all" false "$(out all)"
check "pr: merge commit (fixture sanity)" 3 "$(git rev-list --parents -n 1 HEAD | wc -w)"

repo web/deep/site.css
run_step match.sh pull_request
check "pr: * crosses /" '{"backend":false,"frontend":true,"docs":false}' "$(out sets)"

# a rename on the PR branch counts as delete + add
repo
git checkout -q pr; git mv src/app.py src/main.py; git commit -qm rename
git checkout -q main; git merge -q --no-ff -m merge2 pr
run_step match.sh pull_request
check "rename counts both paths" '["src/app.py","src/main.py"]' "$(out files)"

repo src/app.py
run_step match.sh push
check "push: everything" '{"backend":true,"frontend":true,"docs":true}' "$(out sets)"
check "push: all" true "$(out all)"

rc=0; FILTERS='bad line' run_step match.sh pull_request || rc=$?; check "bad filters line fails" 1 "$rc"
rc=0; FILTERS=$'a: x\na: y' run_step match.sh pull_request || rc=$?; check "duplicate set fails" 1 "$rc"
FILTERS='' run_step match.sh pull_request; check "no filters: empty sets" '{}' "$(out sets)"

repo
run_step match.sh pull_request
check "empty diff: everything" '{"backend":true,"frontend":true,"docs":true}' "$(out sets)"

repo src/app.py
mkdir -p "$TMP/shim"
# shellcheck disable=SC2016 # $1 and $@ belong to the shim
printf '#!/bin/sh\n[ "$1" = diff ] && exit 128\nexec %s "$@"\n' "$(command -v git)" > "$TMP/shim/git"
chmod +x "$TMP/shim/git"
PATH="$TMP/shim:$PATH" run_step match.sh pull_request
check "failed diff: everything" true "$(out all)"
PATH="$TMP/shim:$PATH" DOCS_PATHS='*' run_step scope.sh pull_request
check "failed diff: tests run" false "$(out docs-only)"

# test.yml scope: documentation only?
export DOCS_PATHS=$'*.md\ndocs/ LICENSE' # a multi-line input: every line counts
repo docs/new.md README.md LICENSE
run_step scope.sh pull_request
check "docs-only pr" true "$(out docs-only)"
check "docs-only summary" 1 "$(grep -c 'skipped - documentation only (3 files' "$TMP/summary")"
check "checkout time recorded" 1 "$(awk '$1 == "checkout" && NF == 4 { n++ } END { print n + 0 }' "$TMP/step-times")"

repo docs/new.md src/app.py
run_step scope.sh pull_request
check "docs + code pr" false "$(out docs-only)"

repo docs/new.md
run_step scope.sh push
check "push never skips" false "$(out docs-only)"

repo docs/new.md
DOCS_PATHS='' run_step scope.sh pull_request
check "no docs-paths: never skips" false "$(out docs-only)"

repo
check "empty pr: merge commit (fixture sanity)" 3 "$(git rev-list --parents -n 1 HEAD | wc -w)"
run_step scope.sh pull_request
check "empty diff: tests run" false "$(out docs-only)"

repo docs/new.md
touch "$TMP/repo/docs/zz.md" # set -f: a pattern must not expand against the work tree
DOCS_PATHS='docs/*.md' run_step scope.sh pull_request
check "glob not expanded against files" true "$(out docs-only)"

if [ "$fails" -ne 0 ]; then echo "$fails failed"; exit 1; fi
echo "all passed"
