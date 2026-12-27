#!/usr/bin/env python3
"""Tests of actions/guards: the local entry point `guards` and the action's step on the checkouts callers use.

Fixtures are real git repositories in a temporary directory: an origin with a PR merge ref like GitHub's
refs/pull/N/merge, fetched the way actions/checkout does (fetch-depth 2, optionally `filter: blob:none`) - no network.
Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_agents_check import ENV
from test_build_workflow import step_script

GUARDS_DIR = Path(__file__).resolve().parent.parent / "actions" / "guards"
GUARDS = GUARDS_DIR / "guards"
ACTION = GUARDS_DIR / "action.yml"
BIG = "x" * 10_001
BIG_MD = "x" * 15_001
CHECKERS = ("agents", "gate files", "comments", "docs budget")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


def write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")


def results(log: str) -> dict[str, str]:
    """The final `guards: <checker> <state>` table of a run."""
    found = {}
    for line in log.splitlines():
        for name in CHECKERS:
            prefix = f"guards: {name} "
            if line.startswith(prefix) and not line.startswith(f"guards: {name} self-test"):
                found[name] = line[len(prefix) :].strip()
    return found


class Origin:
    """An origin with main, a PR branch and the merge ref GitHub creates for the PR (main moved on meanwhile)."""

    def __init__(self, tmp: Path, base: dict[str, str], change: dict[str, str]):
        self.path = tmp / "origin"
        work = tmp / "work"
        work.mkdir()
        git(work, "init", "-q", "-b", "main")
        write(work, {"README.md": "# r\n", **base})
        git(work, "add", "-A")
        git(work, "commit", "-qm", "base")
        git(work, "checkout", "-qb", "pr")
        write(work, change)
        git(work, "add", "-A")
        git(work, "commit", "-qm", "pr")
        self.head = git(work, "rev-parse", "HEAD")
        git(work, "checkout", "-q", "main")
        write(work, {"other.txt": "moved\n"})
        git(work, "add", "-A")
        git(work, "commit", "-qm", "main moved")
        self.base = git(work, "rev-parse", "HEAD")
        git(work, "merge", "-q", "--no-ff", "-m", "merge", "pr")
        git(work, "update-ref", "refs/pull/1/merge", "HEAD")
        git(work, "reset", "-q", "--hard", "HEAD^1")
        subprocess.run(
            ["git", "clone", "-q", "--bare", str(work), str(self.path)], env=ENV, check=True, capture_output=True
        )
        git(self.path, "fetch", "-q", str(work), "refs/pull/1/merge:refs/pull/1/merge")
        git(self.path, "config", "uploadpack.allowFilter", "true")
        shutil.rmtree(work)

    def checkout(self, dest: Path, depth: int = 2, blobless: bool = False) -> Path:
        """Like actions/checkout on a pull_request: fetch the merge ref with a depth, check it out detached."""
        dest.mkdir()
        git(dest, "init", "-q")
        git(dest, "remote", "add", "origin", self.path.as_uri())
        extra = ["--filter=blob:none"] if blobless else []
        git(
            dest,
            "-c",
            "protocol.version=2",
            "fetch",
            "-q",
            "--no-tags",
            f"--depth={depth}",
            *extra,
            "origin",
            "+refs/pull/1/merge:refs/remotes/pull/1/merge",
        )
        git(dest, "checkout", "-q", "--detach", "refs/remotes/pull/1/merge")
        return dest


class EntryPointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def guards(self, repo: Path, *args: str, env: dict | None = None) -> tuple[int, str]:
        result = subprocess.run(
            [str(GUARDS), str(repo), *args], env={**ENV, **(env or {})}, capture_output=True, text=True, check=False
        )
        return result.returncode, result.stdout + result.stderr

    def repo(self, base: dict[str, str], change: dict[str, str]) -> Path:
        repo = self.tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        write(repo, {"README.md": "# r\n", **base})
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        git(repo, "checkout", "-qb", "pr")
        write(repo, change)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "pr")
        return repo

    def test_clean_change_passes(self):
        rc, log = self.guards(self.repo({}, {"app.py": "print(1)\n"}), "--base", "main")
        self.assertEqual(rc, 0, log)
        self.assertEqual(results(log), dict.fromkeys(CHECKERS, "ok"))
        self.assertIn("guards: all passed (base main; modes: agents enforce, comments enforce, docs enforce)", log)

    def test_every_checker_reports_after_an_earlier_failure(self):
        repo = self.repo(
            {},
            {
                "AGENTS.md": BIG,
                "app.py": "x = 1  # set x to one\n",
                "notes.md": BIG_MD,
                ".github/workflows/ci.yml": "on: push\n",
            },
        )
        rc, log = self.guards(repo, "--base", "main")
        self.assertEqual(rc, 1, log)
        self.assertEqual(
            results(log),
            {
                "agents": "FAILED (exit 1)",
                "gate files": "ok",
                "comments": "FAILED (exit 1)",
                "docs budget": "FAILED (exit 1)",
            },
        )
        self.assertIn(".github/workflows/ci.yml: this change edits a gate file", log)

    def test_who_touches_fixes(self):
        repo = self.repo({"old.py": "y = 2  # legacy narration\n", "big.md": BIG_MD}, {"app.py": "print(1)\n"})
        rc, log = self.guards(repo, "--base", "main")
        self.assertEqual(rc, 0, log)
        rc, log = self.guards(repo)
        self.assertEqual(rc, 1, log)
        self.assertEqual(results(log)["gate files"], "skipped")
        self.assertEqual(results(log)["comments"], "FAILED (exit 1)")

    def test_observe_and_off_modes(self):
        repo = self.repo({}, {"app.py": "x = 1  # set x to one\n", "notes.md": BIG_MD, "AGENTS.md": BIG})
        rc, log = self.guards(
            repo, "--base", "main", "--agents-mode", "observe", "--comments-mode", "observe", "--docs-mode", "observe"
        )
        self.assertEqual(rc, 0, log)
        rc, log = self.guards(
            repo, "--base", "main", "--agents-mode", "off", "--comments-mode", "off", "--docs-mode", "off"
        )
        self.assertEqual(rc, 0, log)
        self.assertEqual(results(log), {"agents": "off", "gate files": "ok", "comments": "off", "docs budget": "off"})
        rc, log = self.guards(
            repo, "--base", "main", "--comments-mode", "auto", "--agents-mode", "off", "--docs-mode", "off"
        )
        self.assertEqual((rc, results(log)["comments"]), (0, "ok"), log)

    def test_usage_errors(self):
        repo = self.repo({}, {"app.py": "print(1)\n"})
        for args in (["--docs-mode", "auto"], ["--agents-mode", "loud"], ["--bogus"], ["--base"], [str(repo)]):
            with self.subTest(args=args):
                rc, _ = self.guards(repo, *args)
                self.assertEqual(rc, 2)
        rc, _ = self.guards(self.tmp / "missing")
        self.assertEqual(rc, 2)

    def test_failed_self_test_fails_the_checker(self):
        fake = self.tmp / "fake-python"
        fake.write_text(
            '#!/bin/sh\nfor a in "$@"; do [ "$a" = --self-test ] && exit 2; done\nexec python3 "$@"\n', encoding="utf-8"
        )
        fake.chmod(0o755)
        rc, log = self.guards(self.repo({}, {"app.py": "print(1)\n"}), "--base", "main", env={"PYTHON": str(fake)})
        self.assertEqual(rc, 1, log)
        self.assertEqual(
            results(log),
            {
                "agents": "FAILED (exit 2)",
                "gate files": "ok",
                "comments": "FAILED (exit 2)",
                "docs budget": "FAILED (exit 2)",
            },
        )
        self.assertIn("self-test failed (exit 2)", log)

    def test_checkers_run_at_the_same_time_and_report_in_order(self):
        """Each checker waits until all four have started; one after another they would never meet."""
        fake = self.tmp / "fake-python"
        fake.write_text(
            f"""#!/bin/sh
touch "{self.tmp}/started-$(basename "$1")"
for _ in $(seq 200); do
  [ "$(ls "{self.tmp}" | grep -c ^started-)" -eq 4 ] && exec python3 "$@"
  sleep 0.1
done
exit 9
""",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        summary = self.tmp / "summary"
        rc, log = self.guards(
            self.repo({}, {"app.py": "print(1)\n"}),
            "--base",
            "main",
            "--github",
            env={"PYTHON": str(fake), "GITHUB_STEP_SUMMARY": str(summary)},
        )
        self.assertEqual(rc, 0, log)
        groups = [line for line in log.splitlines() if line.startswith("::group::")]
        self.assertEqual(groups, [f"::group::guards: {name}" for name in CHECKERS])
        text = summary.read_text(encoding="utf-8")
        self.assertEqual(text.count("### guards"), 1)
        self.assertTrue(text.rstrip().endswith("| docs budget | ok |"), text)

    def test_github_summary_and_annotation(self):
        summary = self.tmp / "summary"
        rc, log = self.guards(
            self.repo({}, {"notes.md": BIG_MD}), "--base", "main", "--github", env={"GITHUB_STEP_SUMMARY": str(summary)}
        )
        self.assertEqual(rc, 1, log)
        self.assertIn("::group::guards: docs budget", log)
        self.assertIn("::error title=guards::1 checker(s) failed", log)
        self.assertIn("| docs budget | FAILED (exit 1) |", summary.read_text(encoding="utf-8"))


class ActionStepTest(unittest.TestCase):
    """The action's step as GitHub runs it: base from the PR merge checkout, a notice on other events."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "step.sh").write_text(step_script("guards", ACTION), encoding="utf-8")

    def step(
        self, repo: Path, event: str = "pull_request", base: str = "", head: str = "", **modes: str
    ) -> tuple[int, str]:
        env = {
            **ENV,
            "GITHUB_ACTION_PATH": str(GUARDS_DIR),
            "EVENT": event,
            "PR_BASE": base,
            "PR_HEAD": head,
            "AGENTS_MODE": modes.get("agents", "enforce"),
            "COMMENTS_MODE": modes.get("comments", "enforce"),
            "DOCS_MODE": modes.get("docs", "enforce"),
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
        }
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", str(self.tmp / "step.sh")],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout + result.stderr

    def test_other_events_get_a_notice(self):
        origin = Origin(self.tmp, {}, {"notes.md": BIG_MD})
        repo = origin.checkout(self.tmp / "co")
        for event in ("push", "workflow_dispatch", "schedule", "merge_group"):
            with self.subTest(event=event):
                rc, log = self.step(repo, event=event)
                self.assertEqual(rc, 0, log)
                self.assertEqual(
                    log.strip(),
                    f"::notice title=guards::skipped on {event} - guards grade only the files a pull request changes",
                )

    def test_depth_2_merge_checkout_grades_only_the_pr(self):
        origin = Origin(
            self.tmp, {"legacy.py": "z = 3  # old narration\n"}, {"notes.md": BIG_MD, "ok.py": "print(1)\n"}
        )
        repo = origin.checkout(self.tmp / "co", depth=2)
        self.assertEqual(git(repo, "rev-parse", "--is-shallow-repository"), "true")
        rc, log = self.step(repo, base=origin.base, head=origin.head)
        self.assertEqual(rc, 1, log)
        self.assertEqual(
            results(log), {"agents": "ok", "gate files": "ok", "comments": "ok", "docs budget": "FAILED (exit 1)"}
        )
        self.assertIn("notes.md", log)
        self.assertNotIn("other.txt", log)

    def test_depth_2_blobless_checkout_without_the_remote(self):
        origin = Origin(
            self.tmp, {".github/gate-files": "deploy/\n"}, {"deploy/run.sh": "#!/bin/sh\necho hi  # say hi\n"}
        )
        repo = origin.checkout(self.tmp / "co", depth=2, blobless=True)
        self.assertEqual(git(repo, "config", "remote.origin.promisor"), "true")
        origin.path.rename(self.tmp / "gone")
        rc, log = self.step(repo, base=origin.base, head=origin.head)
        self.assertEqual(rc, 1, log)
        self.assertEqual(
            results(log), {"agents": "ok", "gate files": "ok", "comments": "FAILED (exit 1)", "docs budget": "ok"}
        )
        self.assertIn(
            "::warning file=deploy/run.sh,title=gate file::this change edits a gate file (this repository "
            "(.github/gate-files))",
            log,
        )

    def test_blobless_checkout_with_a_base_blob_missing(self):
        origin = Origin(
            self.tmp,
            {".github/gate-files": "deploy/\n"},
            {".github/gate-files": "deploy/\nbin/\n", "deploy/x.txt": "x\n"},
        )
        repo = origin.checkout(self.tmp / "co", depth=2, blobless=True)
        origin.path.rename(self.tmp / "gone")
        rc, log = self.step(repo, base=origin.base, head=origin.head)
        self.assertEqual(rc, 0, log)
        self.assertEqual(results(log), dict.fromkeys(CHECKERS, "ok"))
        self.assertIn("::warning file=.github/gate-files,title=gate file::", log)
        self.assertIn(
            "::warning title=gate files::gate-files: .github/gate-files of the base is not readable here", log
        )

    def test_depth_1_fails_with_a_hint(self):
        origin = Origin(self.tmp, {}, {"ok.py": "print(1)\n"})
        repo = origin.checkout(self.tmp / "co", depth=1)
        rc, log = self.step(repo, base=origin.base, head=origin.head)
        self.assertEqual(rc, 1, log)
        self.assertIn(
            f"::error title=guards::base {origin.base} is not in the checkout - use GitHub's PR merge "
            "checkout with fetch-depth: 2",
            log,
        )

    def test_merge_checkout_does_not_need_the_base_of_the_event(self):
        """GitHub rebuilds the merge ref when main moves; the event still names the older base."""
        origin = Origin(self.tmp, {}, {"ok.py": "print(1)\n"})
        repo = origin.checkout(self.tmp / "co", depth=2)
        rc, log = self.step(repo, base="0" * 40, head=origin.head)
        self.assertEqual(rc, 0, log)
        self.assertIn("base HEAD^1", log)

    def test_head_checkout_uses_the_pr_base(self):
        origin = Origin(self.tmp, {}, {"ok.py": "print(1)\n"})
        repo = self.tmp / "full"
        subprocess.run(
            ["git", "clone", "-q", origin.path.as_uri(), str(repo)], env=ENV, check=True, capture_output=True
        )
        git(repo, "checkout", "-q", origin.head)
        rc, log = self.step(repo, base=origin.base, head=origin.head)
        self.assertEqual(rc, 0, log)
        self.assertIn(f"base {origin.base}", log)

    def test_modes_reach_the_checkers(self):
        origin = Origin(self.tmp, {}, {"notes.md": BIG_MD})
        repo = origin.checkout(self.tmp / "co")
        rc, log = self.step(repo, base=origin.base, head=origin.head, docs="observe")
        self.assertEqual(rc, 0, log)
        self.assertIn("modes: agents enforce, comments enforce, docs observe", log)


class SelfTestGitTest(unittest.TestCase):
    """The self-tests run on every call: few git processes, yet a git that answers wrong still fails them."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def self_test(self, script: str, on_git: str = "", **env: str) -> tuple[int, str]:
        fake = self.tmp / "git"
        fake.write_text(
            f'#!/bin/sh\necho "$*" >> "{self.tmp}/calls"\n{on_git}\nexec {shutil.which("git")} "$@"\n',
            encoding="utf-8",
        )
        fake.chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(GUARDS_DIR / script), "--self-test"],
            env={**ENV, "PATH": f"{self.tmp}:{ENV['PATH']}", **env},
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout + result.stderr

    def test_git_processes_do_not_grow_with_the_cases(self):
        for script in ("agents_check.py", "check_comments.py", "docs_check.py"):
            with self.subTest(script=script):
                (self.tmp / "calls").unlink(missing_ok=True)
                rc, log = self.self_test(script)
                self.assertEqual(rc, 0, log)
                self.assertLessEqual(len((self.tmp / "calls").read_text(encoding="utf-8").splitlines()), 15)

    def test_wrong_answers_of_git_fail_the_self_test(self):
        for script, words in (
            ("agents_check.py", "ls-files"),
            ("agents_check.py", "diff"),
            ("check_comments.py", "ls-files"),
            ("docs_check.py", "ls-files"),
            ("docs_check.py", "diff --name-only"),
            ("docs_check.py", "--diff-filter=A"),
            ("docs_check.py", "diff -U0"),
        ):
            with self.subTest(script=script, words=words):
                rc, log = self.self_test(script, f'case "$*" in *"{words}"*) exit 0 ;; esac')
                self.assertEqual(rc, 2, log)

    def test_files_the_user_ignores_everywhere_do_not_matter(self):
        write(self.tmp, {"git-config/git/ignore": "*.md\n"})
        for script in ("agents_check.py", "docs_check.py"):
            with self.subTest(script=script):
                rc, log = self.self_test(script, XDG_CONFIG_HOME=str(self.tmp / "git-config"))
                self.assertEqual(rc, 0, log)


class HookEnvironmentTest(unittest.TestCase):
    """Run from a git hook, the checkers inherit GIT_DIR and GIT_INDEX_FILE of the repository being committed to."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.victim = Path(self.tmp.name) / "victim"
        self.victim.mkdir()
        git(self.victim, "init", "-q", "-b", "main")
        write(self.victim, {"a.txt": "a\n"})
        git(self.victim, "add", "-A")
        git(self.victim, "commit", "-q", "-m", "init")
        self.hook_env = {
            **ENV,
            "GIT_DIR": str(self.victim / ".git"),
            "GIT_WORK_TREE": str(self.victim),
            "GIT_INDEX_FILE": str(self.victim / ".git" / "index"),
        }

    def state(self) -> tuple[str, str, str, bytes]:
        return (
            git(self.victim, "rev-parse", "HEAD"),
            git(self.victim, "branch", "--list"),
            (self.victim / ".git" / "config").read_text(encoding="utf-8"),
            (self.victim / ".git" / "index").read_bytes(),
        )

    def test_self_tests_leave_the_hook_repository_alone(self):
        before = self.state()
        for script in ("agents_check.py", "check_comments.py", "docs_check.py"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, str(GUARDS_DIR / script), "--self-test"],
                    env=self.hook_env,
                    cwd=self.tmp.name,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.state(), before)

    def test_entry_point_leaves_the_hook_repository_alone(self):
        before = self.state()
        result = subprocess.run(
            [str(GUARDS), str(self.victim)], env=self.hook_env, cwd=self.tmp.name, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state(), before)


if __name__ == "__main__":
    unittest.main()
