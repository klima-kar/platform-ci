#!/usr/bin/env python3
"""Tests of the `run:` blocks of .github/workflows/build.yml: the runner of job `route` (step r), the image name (step
name), the `paths` decision (step paths), the digest artifact (step artifact) and the GHCR retention (step prune).

The real step scripts are extracted from the workflow and run like the runner does (bash -e) against a fake `gh` on
PATH that answers from a route table and records every call - no network, no GitHub token.
Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "build.yml"
SHA = "a" * 40
NOW = int(dt.datetime(2026, 11, 26, 12, 0, tzinfo=dt.timezone.utc).timestamp())
PKG = "orgs/klima-kar/packages/container/app"

FAKE_GH = r"""
import json, os, subprocess, sys
args = sys.argv[1:]
assert args and args[0] == "api", args
method, jq, paginate, path, fields, i = "GET", None, False, None, [], 1
while i < len(args):
    a = args[i]
    if a == "-X": method = args[i + 1]; i += 2
    elif a == "--jq": jq = args[i + 1]; i += 2
    elif a in ("-f", "-F", "--field", "--raw-field"): fields.append(args[i + 1]); i += 2
    elif a == "-H": i += 2
    elif a == "--paginate": paginate = True; i += 1
    else: path = a; i += 1
key = f"{method} {path}"
with open(os.environ["FAKE_GH_CALLS"], "a") as log:
    log.write(" ".join([key, *fields]) + "\n")
routes = json.load(open(os.environ["FAKE_GH_ROUTES"]))
route = routes.get(key, {"status": 404})
if "seq" in route:  # successive answers for the same call (the last one repeats)
    seen = sum(1 for line in open(os.environ["FAKE_GH_CALLS"]) if line.rstrip("\n").split(" ")[:2] == key.split(" ")) - 1
    route = route["seq"][min(seen, len(route["seq"]) - 1)]
if "error" in route:
    sys.stderr.write(route["error"] + "\n"); sys.exit(1)
status = route.get("status", 200)
if status >= 400:
    text = {401: "Unauthorized", 403: "Forbidden", 404: "Not Found"}.get(status, "Error")
    sys.stderr.write(f"gh: {text} (HTTP {status})\n"); sys.exit(1)
if "raw" in route:
    sys.stdout.write(route["raw"]); sys.exit(0)
pages = route["pages"] if paginate and "pages" in route else ([route["body"]] if "body" in route else [])
for page in pages:
    data = json.dumps(page)
    if jq:
        sys.stdout.write(subprocess.run(["jq", "-r", jq], input=data, text=True, capture_output=True, check=True).stdout)
    else:
        sys.stdout.write(data + "\n")
"""


def step_script(step_id: str, workflow: Path = WORKFLOW) -> str:
    """The `run: |` block of the step with this id (no YAML parser needed for these workflows' layout)."""
    lines = workflow.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() in (f"- id: {step_id}", f"id: {step_id}"))
    step_indent = len(lines[start]) - len(lines[start].lstrip())
    for i in range(start + 1, len(lines)):
        line = lines[i]
        indent = len(line) - len(line.lstrip())
        if line.strip() and indent <= step_indent:
            break
        if line.strip() == "run: |":
            block = []
            for body in lines[i + 1 :]:
                if body.strip() and len(body) - len(body.lstrip()) <= indent:
                    break
                block.append(body)
            return textwrap.dedent("\n".join(block)) + "\n"
    raise AssertionError(f"step {step_id}: no run block")


def version(vid: int, hours_ago: float, *tags: str) -> dict:
    created = dt.datetime.fromtimestamp(NOW - hours_ago * 3600, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": vid, "name": digest(vid), "created_at": created, "metadata": {"container": {"tags": list(tags)}}}


def digest(vid: int) -> str:
    return f"sha256:{vid:064x}"


class FakeGh:
    def __init__(self, tmp: Path, routes: dict):
        self.tmp = tmp
        (tmp / "bin").mkdir(exist_ok=True)
        gh = tmp / "bin" / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
        gh.chmod(0o755)
        (tmp / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
        (tmp / "calls").write_text("", encoding="utf-8")

    def env(self) -> dict:
        return {
            "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
            "FAKE_GH_ROUTES": str(self.tmp / "routes.json"),
            "FAKE_GH_CALLS": str(self.tmp / "calls"),
        }

    def calls(self) -> list[str]:
        return (self.tmp / "calls").read_text(encoding="utf-8").splitlines()


def run_step(
    step_id: str, tmp: Path, routes: dict, env: dict, workflow: Path = WORKFLOW
) -> tuple[subprocess.CompletedProcess, FakeGh]:
    gh = FakeGh(tmp, routes)
    script = tmp / f"{step_id}.sh"
    script.write_text(step_script(step_id, workflow), encoding="utf-8")
    (tmp / "runner-temp").mkdir(exist_ok=True)
    full = {
        "HOME": str(tmp),
        "GITHUB_OUTPUT": str(tmp / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp / "summary"),
        "GITHUB_REPOSITORY": "klima-kar/app",
        "GITHUB_SHA": SHA,
        "RUNNER_TEMP": str(tmp / "runner-temp"),
        **gh.env(),
        **env,
    }
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", str(script)],
        env=full,
        cwd=tmp,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, gh


def outputs(tmp: Path) -> dict:
    path = tmp / "output"
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines()) if path.exists() else {}


class PruneTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def routes(
        self,
        versions: list | None = None,
        *,
        owner_type: str = "Organization",
        visibility: str = "private",
        pages: list | None = None,
    ) -> dict:
        base = PKG if owner_type == "Organization" else PKG.replace("orgs/", "users/", 1)
        routes = {
            "GET users/klima-kar": {"body": {"type": owner_type}},
            f"GET {base}": {"body": {"visibility": visibility}},
            f"GET {base}/versions?per_page=100": {"pages": pages if pages is not None else [versions or []]},
        }
        for v in versions or []:
            routes[f"DELETE {base}/versions/{v['id']}"] = {"status": 204}
        return routes

    def prune(self, routes: dict, keep: str = "3", current: int = 1) -> tuple[subprocess.CompletedProcess, FakeGh]:
        result, gh = run_step(
            "prune",
            self.tmp,
            routes,
            {
                "GH_TOKEN": "fake",
                "IMAGE": "ghcr.io/klima-kar/app",
                "DIGEST": digest(current),
                "KEEP": keep,
                "PRUNE_NOW": str(NOW),
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, gh

    @staticmethod
    def deleted(gh: FakeGh) -> list[int]:
        return sorted(int(c.rsplit("/", 1)[1]) for c in gh.calls() if c.startswith("DELETE "))

    def test_keeps_newest_tagged_deletes_older_tagged_and_old_untagged(self):
        versions = [
            version(1, 1, "sha-1"),
            version(2, 30, "sha-2"),
            version(3, 50, "sha-3"),
            version(4, 70, "sha-4"),
            version(5, 90, "sha-5"),
            version(6, 2),
            version(7, 25),
            version(8, 100),
        ]
        result, gh = self.prune(self.routes(versions), keep="3")
        self.assertEqual(self.deleted(gh), [4, 5, 7, 8])
        self.assertIn("deleted 4 version(s)", result.stdout)
        self.assertIn("deleted 4 old version(s)", (self.tmp / "summary").read_text(encoding="utf-8"))

    def test_sorts_by_created_at_not_by_list_order(self):
        versions = [version(5, 90, "sha-5"), version(1, 1, "sha-1"), version(4, 70, "sha-4"), version(2, 30, "sha-2")]
        _, gh = self.prune(self.routes(versions), keep="2")
        self.assertEqual(self.deleted(gh), [4, 5])

    def test_paginated_versions_are_merged(self):
        page1 = [version(1, 1, "sha-1"), version(2, 30, "sha-2")]
        page2 = [version(3, 50, "sha-3"), version(4, 70, "sha-4")]
        _, gh = self.prune(self.routes(page1 + page2, pages=[page1, page2]), keep="1")
        self.assertEqual(self.deleted(gh), [2, 3, 4])

    def test_protects_the_current_digest(self):
        versions = [version(i, i * 10, f"sha-{i}") for i in range(1, 9)]
        result, gh = self.prune(self.routes(versions), keep="2", current=5)
        self.assertEqual(self.deleted(gh), [3, 4, 6, 7, 8])
        self.assertIn("kept the newest 2 tagged and the current digest", result.stdout)
        self.assertFalse(any("deploy" in c for c in gh.calls()))

    def test_release_versions_are_never_deleted(self):
        versions = [
            version(1, 1, "sha-1"),
            version(2, 30, "sha-2", "1.4.0"),
            version(3, 50, "sha-3"),
            version(4, 70, "sha-4", "1.3.10"),
            version(5, 90, "sha-5", "1.3.0-rc1"),
            version(6, 100, "latest"),
        ]
        _, gh = self.prune(self.routes(versions), keep="1")
        self.assertEqual(self.deleted(gh), [3, 5, 6])

    def test_untagged_current_digest_is_kept(self):
        versions = [version(1, 30), version(2, 30)]
        _, gh = self.prune(self.routes(versions), keep="1", current=1)
        self.assertEqual(self.deleted(gh), [2])

    def test_missing_current_digest_deletes_nothing(self):
        result, gh = run_step(
            "prune",
            self.tmp,
            self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")]),
            {"GH_TOKEN": "fake", "IMAGE": "ghcr.io/klima-kar/app", "DIGEST": "", "KEEP": "1", "PRUNE_NOW": str(NOW)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(gh.calls(), [])
        self.assertIn("no digest of the image just pushed", result.stdout)

    def test_public_package_is_skipped(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2"), version(3, 50)]
        result, gh = self.prune(self.routes(versions, visibility="public"), keep="1")
        self.assertEqual(self.deleted(gh), [])
        self.assertFalse(any("/versions" in c for c in gh.calls()))
        self.assertIn("is public - versions kept", result.stdout)

    def test_forbidden_or_missing_package_is_a_warning(self):
        for status in (403, 404):
            with self.subTest(status=status):
                routes = self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")])
                routes[f"GET {PKG}"] = {"status": status}
                result, gh = self.prune(routes, keep="1")
                self.assertEqual(self.deleted(gh), [])
                self.assertIn(f"::warning title=GHCR prune::package klima-kar/app: HTTP {status}", result.stdout)
                self.tearDown()
                self.setUp()

    def test_forbidden_delete_stops_without_failing(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2"), version(3, 50, "sha-3")]
        routes = self.routes(versions)
        routes[f"DELETE {PKG}/versions/2"] = {"status": 403}
        result, gh = self.prune(routes, keep="1")
        self.assertEqual([c for c in gh.calls() if c.startswith("DELETE")], [f"DELETE {PKG}/versions/2"])
        self.assertIn("::warning title=GHCR prune::delete sha256:", result.stdout)

    def test_missing_version_on_delete_continues(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2"), version(3, 50, "sha-3")]
        routes = self.routes(versions)
        routes[f"DELETE {PKG}/versions/2"] = {"status": 404}
        result, gh = self.prune(routes, keep="1")
        self.assertEqual(self.deleted(gh), [2, 3])
        self.assertIn("deleted 1 version(s)", result.stdout)

    def test_versions_listing_failure_is_a_warning(self):
        routes = self.routes([version(1, 1, "sha-1")])
        routes[f"GET {PKG}/versions?per_page=100"] = {"status": 403}
        result, gh = self.prune(routes, keep="1")
        self.assertEqual(self.deleted(gh), [])
        self.assertIn("versions of klima-kar/app: HTTP 403", result.stdout)

    def test_network_error_is_a_warning(self):
        routes = self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")])
        routes["GET users/klima-kar"] = {"error": "dial tcp: lookup api.github.com: no such host"}
        result, gh = self.prune(routes, keep="1")
        self.assertEqual(self.deleted(gh), [])
        self.assertIn("::warning title=GHCR prune::owner klima-kar: dial tcp: lookup api.github.com", result.stdout)

    def test_keep_zero_disables_without_api_calls(self):
        for keep in ("0", "00"):
            with self.subTest(keep=keep):
                result, gh = self.prune(self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")]), keep=keep)
                self.assertEqual(gh.calls(), [])
                self.assertIn("pruning disabled", result.stdout)
                self.tearDown()
                self.setUp()

    def test_invalid_keep_is_a_warning(self):
        result, gh = self.prune(self.routes([version(1, 1, "sha-1")]), keep="ten")
        self.assertEqual(gh.calls(), [])
        self.assertIn("prune-keep must be a whole number", result.stdout)

    def test_user_owner_uses_users_endpoints(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2")]
        _, gh = self.prune(self.routes(versions, owner_type="User"), keep="1")
        self.assertIn("DELETE users/klima-kar/packages/container/app/versions/2", gh.calls())

    def test_nested_package_name_is_url_encoded(self):
        routes = {
            k.replace("/container/app", "/container/app%2Fworker"): v
            for k, v in self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")]).items()
        }
        result, gh = run_step(
            "prune",
            self.tmp,
            routes,
            {
                "GH_TOKEN": "fake",
                "IMAGE": "ghcr.io/klima-kar/app/worker",
                "DIGEST": digest(1),
                "KEEP": "1",
                "PRUNE_NOW": str(NOW),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"DELETE {PKG}%2Fworker/versions/2", gh.calls())

    def test_not_ghcr_image_is_skipped(self):
        result, gh = run_step(
            "prune", self.tmp, {}, {"GH_TOKEN": "fake", "IMAGE": "docker.io/x/app", "DIGEST": "", "KEEP": "10"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(gh.calls(), [])
        self.assertIn("not a ghcr.io image", result.stdout)


class RunnerTest(unittest.TestCase):
    """Job route, step r: trusted pushes keep the runner, untrusted ones on a self-hosted runner go to ubuntu-latest."""

    SELF_HOSTED = '["self-hosted","ci-runner"]'

    def runner(self, trusted: str, environment: str = "self-hosted", runs_on: str = SELF_HOSTED) -> tuple[dict, str]:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            result, gh = run_step(
                "r",
                tmp,
                {},
                {"RUNS_ON": runs_on, "TRUSTED": trusted, "WHY": "because", "RUNNER_ENVIRONMENT": environment},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(gh.calls(), [])
            return outputs(tmp), result.stdout

    def test_trusted_push_keeps_the_self_hosted_runner(self):
        out, log = self.runner("true")
        self.assertEqual(out, {"runs-on": self.SELF_HOSTED})
        self.assertIn("::notice::build: ", log)

    def test_untrusted_push_on_self_hosted_goes_to_ubuntu_latest(self):
        for environment in ("self-hosted", ""):
            with self.subTest(environment=environment):
                out, log = self.runner("false", environment)
                self.assertEqual(out, {"runs-on": '"ubuntu-latest"'})
                self.assertIn("::warning::build on ubuntu-latest: because", log)

    def test_github_hosted_runner_needs_no_gate(self):
        out, _ = self.runner("false", "github-hosted", '"ubuntu-24.04"')
        self.assertEqual(out, {"runs-on": '"ubuntu-24.04"'})


class PathsTest(unittest.TestCase):
    """Step paths: whether this call builds the image - PR files and pushed ranges against the `paths` patterns."""

    BEFORE = "b" * 40
    PR_FILES = "GET repos/klima-kar/app/pulls/7/files?per_page=100"
    COMPARE = f"GET repos/klima-kar/app/compare/{'b' * 40}...{SHA}"

    @staticmethod
    def pr_files(*names: str, renamed: dict | None = None) -> list[dict]:
        files = [{"filename": n} for n in names]
        files += [{"filename": new, "previous_filename": old} for old, new in (renamed or {}).items()]
        return files

    def paths(
        self,
        patterns: str,
        event: str = "pull_request",
        routes: dict | None = None,
        every_push: str = "true",
        before: str = BEFORE,
    ) -> tuple[str, str, list[str], Path]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "docs").mkdir()
        (tmp / "docs" / "zz.md").write_text("x\n", encoding="utf-8")
        result, gh = run_step(
            "paths",
            tmp,
            routes or {},
            {
                "GH_TOKEN": "fake",
                "PATHS": patterns,
                "EVERY_PUSH": every_push,
                "PR": "7" if event == "pull_request" else "",
                "BEFORE": before,
                "GITHUB_EVENT_NAME": event,
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return outputs(tmp)["build"], result.stdout, gh.calls(), tmp

    def pr(self, patterns: str, pages: list[list[dict]]) -> tuple[str, str, list[str], Path]:
        return self.paths(patterns, routes={self.PR_FILES: {"pages": pages}})

    def test_pr_touching_no_pattern_skips_the_build(self):
        build, log, calls, tmp = self.pr("Dockerfile src/ *.toml", [self.pr_files("README.md", "docs/a.md")])
        self.assertEqual(build, "false")
        self.assertEqual(calls, [self.PR_FILES])
        self.assertIn("::notice title=build::skipped - none of 2 changed paths matches Dockerfile src/ *.toml", log)
        self.assertIn("### build: skipped", (tmp / "summary").read_text(encoding="utf-8"))

    def test_pr_touching_a_pattern_builds(self):
        cases = {
            "file": (["Dockerfile"], "Dockerfile"),
            "directory": (["src/deep/app.py"], "src/"),
            "* crosses /": (["web/deep/site.css"], "*.css"),
            "glob in a directory": (["docker/Dockerfile"], "docker/Docker*"),
        }
        for name, (files, patterns) in cases.items():
            with self.subTest(name):
                build, log, _, _ = self.pr(patterns, [self.pr_files("README.md", *files)])
                self.assertEqual(build, "true", log)
                self.assertIn(f"build: true ({files[0]} matches paths)", log)

    def test_directory_pattern_is_a_prefix_not_a_name(self):
        build, _, _, _ = self.pr("src/", [self.pr_files("lib/src/app.py", "srcx/a.py")])
        self.assertEqual(build, "false")

    def test_patterns_on_several_lines_and_no_glob_against_the_tree(self):
        build, _, _, _ = self.pr("README.md\n  docs/*.md", [self.pr_files("docs/new.md")])
        self.assertEqual(build, "true")
        build, log, _, _ = self.pr("src/\nDockerfile", [self.pr_files("README.md")])
        self.assertEqual(build, "false")
        self.assertIn("::notice title=build::skipped - none of 1 changed paths matches src/ Dockerfile\n", log)
        build, _, _, _ = self.pr("docs/*.md", [self.pr_files("docs/other.txt")])
        self.assertEqual(build, "false")

    def test_rename_counts_the_old_path(self):
        build, _, _, _ = self.pr("src/", [self.pr_files(renamed={"src/app.py": "lib/app.py"})])
        self.assertEqual(build, "true")

    def test_paginated_pr_files(self):
        build, _, _, _ = self.pr("src/", [self.pr_files("README.md"), self.pr_files("src/app.py")])
        self.assertEqual(build, "true")

    def test_pr_fails_open(self):
        build, log, _, _ = self.paths("src/", routes={self.PR_FILES: {"status": 403}})
        self.assertEqual(build, "true")
        self.assertIn("PR files unavailable", log)
        build, log, _, _ = self.pr("src/", [self.pr_files(*[f"docs/{i}.md" for i in range(3000)])])
        self.assertEqual(build, "true")
        self.assertIn("3000 paths, the list may be truncated", log)
        build, log, _, _ = self.pr("src/", [[]])
        self.assertEqual(build, "true")
        self.assertIn("no changed files", log)

    def test_no_paths_always_builds_without_api_calls(self):
        for event in ("pull_request", "push", "workflow_dispatch"):
            with self.subTest(event=event):
                build, _, calls, _ = self.paths("", event=event, every_push="false")
                self.assertEqual((build, calls), ("true", []))

    def test_push_builds_every_time_by_default(self):
        build, log, calls, _ = self.paths("src/", event="push")
        self.assertEqual((build, calls), ("true", []))
        self.assertIn("every push builds", log)
        build, _, calls, _ = self.paths("src/", event="workflow_dispatch", every_push="false")
        self.assertEqual((build, calls), ("true", []))

    def compare(self, status: str, files: list[dict]) -> dict:
        return {self.COMPARE: {"body": {"status": status, "files": files}}}

    def test_push_with_every_push_false_applies_paths_to_the_range(self):
        build, _, calls, _ = self.paths(
            "src/", event="push", every_push="false", routes=self.compare("ahead", self.pr_files("README.md"))
        )
        self.assertEqual((build, calls), ("false", [self.COMPARE]))
        build, _, _, _ = self.paths(
            "src/",
            event="push",
            every_push="false",
            routes=self.compare("ahead", self.pr_files("README.md", "src/a.py")),
        )
        self.assertEqual(build, "true")

    def test_push_with_every_push_false_fails_open(self):
        cases = {
            "new branch": ({}, "0" * 40, "no previous commit"),
            "no before": ({}, "", "no previous commit"),
            "failed comparison": ({self.COMPARE: {"status": 404}}, self.BEFORE, "comparison failed"),
            "force push": (self.compare("diverged", self.pr_files("README.md")), self.BEFORE, "not a fast-forward"),
            "truncated": (
                self.compare("ahead", self.pr_files(*[f"d/{i}" for i in range(300)])),
                self.BEFORE,
                "300 paths, the list may be truncated",
            ),
        }
        for name, (routes, before, why) in cases.items():
            with self.subTest(name):
                build, log, _, _ = self.paths("src/", event="push", every_push="false", routes=routes, before=before)
                self.assertEqual(build, "true", log)
                self.assertIn(why, log)


class RerunTest(unittest.TestCase):
    """Step rerun: "Re-run failed jobs" keeps route's outputs, the build job checks the triggering actor again."""

    def rerun(self, actor: str, triggering: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as name:
            result, _ = run_step(
                "rerun", Path(name), {}, {"OWNER": "karpiq24", "GITHUB_ACTOR": actor, "TRIGGERING": triggering}
            )
            return result

    def test_owner_or_original_actor_passes(self):
        for actor, triggering in (
            ("karpiq24", "karpiq24"),
            ("devbox-bot[bot]", "devbox-bot[bot]"),
            ("devbox-bot[bot]", "karpiq24"),
        ):
            with self.subTest(actor=actor, triggering=triggering):
                self.assertEqual(self.rerun(actor, triggering).returncode, 0)

    def test_foreign_partial_rerun_fails_before_credentials(self):
        result = self.rerun("karpiq24", "devbox-bot[bot]")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("job re-run by devbox-bot[bot] of a run by karpiq24", result.stdout)
        lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
        at = {
            marker: next(n for n, line in enumerate(lines) if marker in line)
            for marker in ("- id: rerun", "docker/login-action@", "- id: push")
        }
        self.assertLess(at["- id: rerun"], min(at["docker/login-action@"], at["- id: push"]))


class NameTest(unittest.TestCase):
    def name(self, image: str = "", scope: str = "") -> tuple[subprocess.CompletedProcess, dict]:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            result, _ = run_step("name", tmp, {}, {"IMG": image, "REPO": "klima-kar/App", "SCOPE": scope})
            return result, outputs(tmp)

    def test_default_image_from_the_repository(self):
        result, out = self.name()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(out, {"image": "ghcr.io/klima-kar/app", "name": "app", "scope": "klima-kar-app"})

    def test_two_images_get_their_own_name_and_cache_scope(self):
        _, kb = self.name("ghcr.io/klima-kar/klimakar-kb")
        _, harvest = self.name("ghcr.io/Klima-Kar/klimakar-kb-harvest")
        self.assertEqual(kb["name"], "klimakar-kb")
        self.assertEqual(
            harvest,
            {
                "image": "ghcr.io/klima-kar/klimakar-kb-harvest",
                "name": "klimakar-kb-harvest",
                "scope": "klima-kar-klimakar-kb-harvest",
            },
        )
        self.assertNotEqual(kb["scope"], harvest["scope"])

    def test_nested_image_and_explicit_scope(self):
        _, out = self.name("ghcr.io/klima-kar/app/worker", scope="worker/v2")
        self.assertEqual(out, {"image": "ghcr.io/klima-kar/app/worker", "name": "worker", "scope": "worker-v2"})

    def test_invalid_image_fails(self):
        for image in ("ghcr.io/klima-kar/app:latest", "ghcr.io/klima-kar/app@sha256:00", "ghcr.io/x/a b", "app"):
            with self.subTest(image=image):
                result, out = self.name(image)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("invalid image name", result.stdout)
                self.assertEqual(out, {})


class ArtifactTest(unittest.TestCase):
    def artifact(self, image: str, name: str, value: str) -> tuple[subprocess.CompletedProcess, dict, Path]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result, _ = run_step("artifact", tmp, {}, {"IMAGE": image, "NAME": name, "DIGEST": value})
        return result, outputs(tmp), tmp

    def test_name_and_content(self):
        result, out, tmp = self.artifact("ghcr.io/klima-kar/klimakar-kb-harvest", "klimakar-kb-harvest", digest(7))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(out["name"], f"image-digest-klimakar-kb-harvest-sha256-{7:064x}")
        self.assertRegex(out["name"], r"^image-digest-[a-z0-9._-]+-sha256-[0-9a-f]{64}$")
        self.assertNotRegex(out["name"], r"^image-digest-sha256-[0-9a-f]{64}$")
        self.assertEqual(out["digest"], digest(7))
        self.assertEqual(
            Path(out["path"]).read_text(encoding="utf-8"), f"ghcr.io/klima-kar/klimakar-kb-harvest@{digest(7)}\n"
        )
        self.assertIn(
            f"ghcr.io/klima-kar/klimakar-kb-harvest@{digest(7)}", (tmp / "summary").read_text(encoding="utf-8")
        )

    def test_image_named_sha256_does_not_collide_with_the_former_name(self):
        _, out, _ = self.artifact("ghcr.io/klima-kar/sha256", "sha256", digest(1))
        self.assertNotRegex(out["name"], r"^image-digest-sha256-[0-9a-f]{64}$")

    def test_unexpected_digest_fails(self):
        for value in ("", "sha256:abc", f"sha512:{'0' * 64}"):
            with self.subTest(value=value):
                result, out, _ = self.artifact("ghcr.io/klima-kar/app", "app", value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("unexpected digest", result.stdout)


class WorkflowShapeTest(unittest.TestCase):
    """Interface contract other repositories pin to (ADR-0006): inputs, outputs, step guards."""

    text = WORKFLOW.read_text(encoding="utf-8")

    def test_no_build_record_is_exported_after_the_build(self):
        step = self.text.split("- id: push\n", 1)[1].split("\n      - ", 1)[0]
        self.assertIn('        env:\n          DOCKER_BUILD_SUMMARY: "false"\n', step)

    def test_inputs_and_outputs(self):
        for key in (
            "context:",
            "dockerfile:",
            "target:",
            "image:",
            "paths:",
            "every-push:",
            "cache-scope:",
            "runs-on:",
            "prune-keep:",
            "trusted:",
            "digest:",
        ):
            self.assertIn(f"\n      {key}", self.text)
        for gone in ("push:", "buildkit:"):
            self.assertNotIn(f"\n      {gone}", self.text)
        self.assertIn("value: ${{ jobs.route.outputs.trusted || 'false' }}", self.text)
        self.assertIn("value: ${{ jobs.build.outputs.runs-on }}", self.text)

    def test_runner_defaults_to_the_callers_variable(self):
        default = "inputs.runs-on || vars.CI_RUNS_ON || '\"ubuntu-latest\"'"
        self.assertEqual(self.text.count(default), 4)
        self.assertIn(f"runs-on: ${{{{ fromJSON({default}) }}}}", self.text)
        self.assertIn(f"runs-on: ${{{{ fromJSON(needs.route.outputs.runs-on || {default}) }}}}", self.text)

    def test_route_only_on_a_push_to_the_default_branch(self):
        on_default = "github.event_name == 'push' && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
        self.assertIn(f"  route:\n    if: {on_default}\n", self.text)
        self.assertIn(f"      PUBLISH: ${{{{ {on_default} }}}}\n", self.text)
        self.assertIn(
            "    if: ${{ !cancelled() && github.event_name != 'schedule' && "
            "(needs.route.result == 'success' || needs.route.result == 'skipped') }}",
            self.text,
        )
        self.assertIn("uses: $/actions/route", self.text)

    def test_publishing_steps_only_on_publish(self):
        lines = self.text.splitlines()
        for marker in ("docker/login-action@", "actions/upload-artifact@", "- id: artifact", "- id: prune"):
            i = next(n for n, line in enumerate(lines) if marker in line)
            window = "\n".join(lines[i - 1 : i + 4])
            self.assertIn("steps.paths.outputs.build == 'true' && env.PUBLISH == 'true'", window, marker)
        self.assertIn("push: ${{ env.PUBLISH == 'true' }}", self.text)
        self.assertIn("digest: ${{ steps.artifact.outputs.digest }}", self.text)

    def test_skipped_build_runs_no_build_step(self):
        lines = self.text.splitlines()
        start = next(n for n, line in enumerate(lines) if line.strip() == "- id: paths")
        for n, line in enumerate(lines[start + 1 :], start + 1):
            if line.startswith("      - ") and "id: rerun" not in line and "remove GHCR credentials" not in line:
                step = "\n".join(lines[n : n + 3])
                self.assertIn("steps.paths.outputs.build == 'true'", step, step)

    def test_actions_pinned_by_sha(self):
        for path in sorted(WORKFLOW.parent.glob("*.yml")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if "uses:" in line and "@" in line and "$/" not in line and "klima-kar/" not in line:
                    with self.subTest(file=path.name, line=line.strip()):
                        self.assertRegex(line, r"@[0-9a-f]{40}\b")


if __name__ == "__main__":
    unittest.main()
