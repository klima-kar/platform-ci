#!/usr/bin/env python3
"""Tests of the `run:` blocks of .github/workflows/build.yml: job `route` (step r), the image name (step name), the
digest artifact (step artifact) and the GHCR retention (step prune).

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

FAKE_GH = r'''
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
'''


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
            for body in lines[i + 1:]:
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
        return {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_GH_ROUTES": str(self.tmp / "routes.json"),
                "FAKE_GH_CALLS": str(self.tmp / "calls")}

    def calls(self) -> list[str]:
        return (self.tmp / "calls").read_text(encoding="utf-8").splitlines()


def run_step(step_id: str, tmp: Path, routes: dict, env: dict,
             workflow: Path = WORKFLOW) -> tuple[subprocess.CompletedProcess, FakeGh]:
    gh = FakeGh(tmp, routes)
    script = tmp / f"{step_id}.sh"
    script.write_text(step_script(step_id, workflow), encoding="utf-8")
    (tmp / "runner-temp").mkdir(exist_ok=True)
    full = {"HOME": str(tmp), "GITHUB_OUTPUT": str(tmp / "output"), "GITHUB_STEP_SUMMARY": str(tmp / "summary"),
            "GITHUB_REPOSITORY": "klima-kar/app", "GITHUB_SHA": SHA, "RUNNER_TEMP": str(tmp / "runner-temp"),
            **gh.env(), **env}
    # the runner's default shell for `run:` without `shell:` is `bash -e {0}`
    result = subprocess.run(["bash", "--noprofile", "--norc", "-e", str(script)], env=full, cwd=tmp,
                            capture_output=True, text=True, check=False)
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

    def routes(self, versions: list | None = None, *, owner_type: str = "Organization", visibility: str = "private",
               pages: list | None = None) -> dict:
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
        result, gh = run_step("prune", self.tmp, routes, {
            "GH_TOKEN": "fake", "IMAGE": "ghcr.io/klima-kar/app", "DIGEST": digest(current), "KEEP": keep,
            "PRUNE_NOW": str(NOW)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, gh

    @staticmethod
    def deleted(gh: FakeGh) -> list[int]:
        return sorted(int(c.rsplit("/", 1)[1]) for c in gh.calls() if c.startswith("DELETE "))

    def test_keeps_newest_tagged_deletes_older_tagged_and_old_untagged(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2"), version(3, 50, "sha-3"), version(4, 70, "sha-4"),
                    version(5, 90, "sha-5"), version(6, 2), version(7, 25), version(8, 100)]
        result, gh = self.prune(self.routes(versions), keep="3")
        # tagged 1-3 newest kept, 4-5 deleted; untagged 6 (2 h) kept, 7 (25 h) and 8 (100 h) deleted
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
        # current = 5, outside the newest 2 on purpose (e.g. a re-run of an older build)
        result, gh = self.prune(self.routes(versions), keep="2", current=5)
        self.assertEqual(self.deleted(gh), [3, 4, 6, 7, 8])
        self.assertIn("kept the newest 2 tagged and the current digest", result.stdout)
        # the retired deploy/production.yml and deploy/* lookups (release-pr.yml) are gone
        self.assertFalse(any("deploy" in c for c in gh.calls()))

    def test_release_versions_are_never_deleted(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2", "1.4.0"), version(3, 50, "sha-3"),
                    version(4, 70, "sha-4", "1.3.10"), version(5, 90, "sha-5", "1.3.0-rc1"), version(6, 100, "latest")]
        _, gh = self.prune(self.routes(versions), keep="1")
        # 2 and 4 carry X.Y.Z (version.yml); "1.3.0-rc1" and "latest" are not releases
        self.assertEqual(self.deleted(gh), [3, 5, 6])

    def test_untagged_current_digest_is_kept(self):
        versions = [version(1, 30), version(2, 30)]
        _, gh = self.prune(self.routes(versions), keep="1", current=1)
        self.assertEqual(self.deleted(gh), [2])

    def test_missing_current_digest_deletes_nothing(self):
        result, gh = run_step("prune", self.tmp, self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")]), {
            "GH_TOKEN": "fake", "IMAGE": "ghcr.io/klima-kar/app", "DIGEST": "", "KEEP": "1", "PRUNE_NOW": str(NOW)})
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
                self.tearDown(); self.setUp()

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
        routes[f"DELETE {PKG}/versions/2"] = {"status": 404}  # pruned meanwhile by a concurrent build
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
                self.tearDown(); self.setUp()

    def test_invalid_keep_is_a_warning(self):
        result, gh = self.prune(self.routes([version(1, 1, "sha-1")]), keep="ten")
        self.assertEqual(gh.calls(), [])
        self.assertIn("prune-keep must be a whole number", result.stdout)

    def test_user_owner_uses_users_endpoints(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2")]
        _, gh = self.prune(self.routes(versions, owner_type="User"), keep="1")
        self.assertIn("DELETE users/klima-kar/packages/container/app/versions/2", gh.calls())

    def test_nested_package_name_is_url_encoded(self):
        routes = {k.replace("/container/app", "/container/app%2Fworker"): v
                  for k, v in self.routes([version(1, 1, "sha-1"), version(2, 30, "sha-2")]).items()}
        result, gh = run_step("prune", self.tmp, routes, {
            "GH_TOKEN": "fake", "IMAGE": "ghcr.io/klima-kar/app/worker", "DIGEST": digest(1), "KEEP": "1",
            "PRUNE_NOW": str(NOW)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"DELETE {PKG}%2Fworker/versions/2", gh.calls())

    def test_not_ghcr_image_is_skipped(self):
        result, gh = run_step("prune", self.tmp, {}, {"GH_TOKEN": "fake", "IMAGE": "docker.io/x/app", "DIGEST": "",
                                                       "KEEP": "10"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(gh.calls(), [])
        self.assertIn("not a ghcr.io image", result.stdout)


class RouteTest(unittest.TestCase):
    MERGED = [{"merged_at": "2026-11-26T10:00:00Z", "merge_commit_sha": SHA, "base": {"ref": "main"}}]

    def route(self, *, environment: str = "self-hosted", buildkit: str = "", actor: str = "karpiq24",
              triggering: str | None = None, ref: str = "refs/heads/main", event: str = "push",
              pulls: list | None = None, runs_on: str = '["self-hosted","ci-runner"]',
              push: str = "true") -> tuple[dict, str, list[str]]:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            routes = {f"GET repos/klima-kar/app/commits/{SHA}/pulls": {"body": pulls or []}}
            result, gh = run_step("r", tmp, routes, {
                "GH_TOKEN": "fake", "RUNS_ON": runs_on, "BUILDKIT": buildkit, "PUSH": push, "DEFAULT": "main",
                "OWNER": "karpiq24", "RUNNER_ENVIRONMENT": environment, "GITHUB_REF": ref, "GITHUB_ACTOR": actor,
                "TRIGGERING": triggering or actor, "GITHUB_EVENT_NAME": event})
            self.assertEqual(result.returncode, 0, result.stderr)
            return outputs(tmp), result.stdout, gh.calls()

    LOCAL = {"runs-on": '["self-hosted","ci-runner"]', "buildkit": "", "mode": "local", "trusted": "true"}
    FALLBACK = {"runs-on": '"ubuntu-latest"', "buildkit": "", "mode": "hosted", "trusted": "false"}

    def test_owner_push_on_self_hosted_without_buildkit_builds_locally(self):
        out, log, _ = self.route()
        self.assertEqual(out, self.LOCAL)
        self.assertIn("::notice::", log)

    def test_owner_push_with_buildkit_builds_remotely(self):
        out, _, _ = self.route(buildkit="tcp://buildkitd:1234")
        self.assertEqual(out, {**self.LOCAL, "mode": "remote", "buildkit": "tcp://buildkitd:1234"})

    def test_merged_pr_by_bot_builds_locally(self):
        out, _, calls = self.route(actor="devbox-bot[bot]", pulls=self.MERGED)
        self.assertEqual(out, self.LOCAL)
        self.assertEqual(calls, [f"GET repos/klima-kar/app/commits/{SHA}/pulls"])

    def test_direct_bot_push_falls_back_to_ubuntu_latest(self):
        unmerged = [{"merged_at": None, "merge_commit_sha": SHA, "base": {"ref": "main"}}]
        other_base = [{"merged_at": "2026-11-26T10:00:00Z", "merge_commit_sha": SHA, "base": {"ref": "dev"}}]
        for pulls in ([], unmerged, other_base):
            with self.subTest(pulls=pulls):
                out, log, _ = self.route(actor="devbox-bot[bot]", pulls=pulls)
                self.assertEqual(out, self.FALLBACK)
                self.assertIn("::warning::build on ubuntu-latest: push by devbox-bot[bot] without a PR merge", log)

    def test_other_ref_falls_back_even_for_the_owner(self):
        out, _, calls = self.route(ref="refs/heads/feature", buildkit="tcp://buildkitd:1234")
        self.assertEqual(out, self.FALLBACK)
        self.assertEqual(calls, [])

    def test_unknown_runner_environment_is_gated_like_self_hosted(self):
        out, _, _ = self.route(environment="", actor="devbox-bot[bot]")
        self.assertEqual(out, self.FALLBACK)

    def test_github_hosted_runner_needs_no_gate_but_reports_trust(self):
        out, _, calls = self.route(environment="github-hosted", actor="devbox-bot[bot]", runs_on='"ubuntu-24.04"',
                                   ref="refs/heads/feature")
        self.assertEqual(out, {"runs-on": '"ubuntu-24.04"', "buildkit": "", "mode": "hosted", "trusted": "false"})
        self.assertEqual(calls, [])
        out, _, _ = self.route(environment="github-hosted", runs_on='"ubuntu-24.04"')
        self.assertEqual(out["trusted"], "true")
        out, _, _ = self.route(environment="github-hosted", actor="devbox-bot[bot]", pulls=self.MERGED)
        self.assertEqual(out["trusted"], "true")

    def test_rerun_by_someone_else_is_not_trusted(self):
        for actor, pulls in (("karpiq24", []), ("devbox-bot[bot]", self.MERGED)):
            with self.subTest(actor=actor):
                out, log, calls = self.route(actor=actor, triggering="intruder", pulls=pulls)
                self.assertEqual(out, self.FALLBACK)
                self.assertIn(f"re-run by intruder of a run by {actor}", log)
                self.assertEqual(calls, [])

    def test_rerun_by_the_original_actor_or_the_owner_is_trusted(self):
        out, _, _ = self.route(actor="devbox-bot[bot]", triggering="devbox-bot[bot]", pulls=self.MERGED)
        self.assertEqual(out, self.LOCAL)
        out, _, _ = self.route(actor="devbox-bot[bot]", triggering="karpiq24", pulls=self.MERGED)
        self.assertEqual(out, self.LOCAL)
        # the owner re-running a direct bot push does not make that push trusted
        out, _, _ = self.route(actor="devbox-bot[bot]", triggering="karpiq24")
        self.assertEqual(out, self.FALLBACK)

    def test_owner_workflow_dispatch_on_the_default_branch_is_trusted(self):
        out, _, calls = self.route(event="workflow_dispatch")
        self.assertEqual(out, self.LOCAL)
        self.assertEqual(calls, [])

    def test_build_only_runs_where_asked_without_buildkit(self):
        # push: false (a PR) holds no credentials: no gate, never the remote BuildKit, never trusted
        out, log, calls = self.route(push="false", ref="refs/pull/7/merge", event="pull_request",
                                     actor="devbox-bot[bot]", buildkit="tcp://buildkitd:1234")
        self.assertEqual(out, {**self.LOCAL, "trusted": "false"})
        self.assertIn("build only (push: false)", log)
        self.assertEqual(calls, [])
        out, _, _ = self.route(push="false", environment="github-hosted", runs_on='"ubuntu-latest"',
                               ref="refs/pull/7/merge", event="pull_request")
        self.assertEqual(out, {**self.FALLBACK})


class RerunTest(unittest.TestCase):
    """Step rerun: "Re-run failed jobs" keeps route's outputs, the build job checks the triggering actor again."""

    def rerun(self, actor: str, triggering: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as name:
            result, _ = run_step("rerun", Path(name), {}, {"OWNER": "karpiq24", "GITHUB_ACTOR": actor,
                                                          "TRIGGERING": triggering})
            return result

    def test_owner_or_original_actor_passes(self):
        for actor, triggering in (("karpiq24", "karpiq24"), ("devbox-bot[bot]", "devbox-bot[bot]"),
                                  ("devbox-bot[bot]", "karpiq24")):
            with self.subTest(actor=actor, triggering=triggering):
                self.assertEqual(self.rerun(actor, triggering).returncode, 0)

    def test_foreign_partial_rerun_fails_before_credentials(self):
        result = self.rerun("karpiq24", "devbox-bot[bot]")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("job re-run by devbox-bot[bot] of a run by karpiq24", result.stdout)
        lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
        at = {marker: next(n for n, line in enumerate(lines) if marker in line)
              for marker in ("- id: rerun", "docker/login-action@", "- id: remote", "- id: push")}
        self.assertLess(at["- id: rerun"], min(at["docker/login-action@"], at["- id: remote"], at["- id: push"]))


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
        self.assertEqual(harvest, {"image": "ghcr.io/klima-kar/klimakar-kb-harvest", "name": "klimakar-kb-harvest",
                                   "scope": "klima-kar-klimakar-kb-harvest"})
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
        # never the former per-project name that deploy verify matched as ^image-digest-sha256-<hex>$
        self.assertNotRegex(out["name"], r"^image-digest-sha256-[0-9a-f]{64}$")
        self.assertEqual(Path(out["path"]).read_text(encoding="utf-8"),
                         f"ghcr.io/klima-kar/klimakar-kb-harvest@{digest(7)}\n")
        self.assertIn(f"ghcr.io/klima-kar/klimakar-kb-harvest@{digest(7)}", (tmp / "summary").read_text(encoding="utf-8"))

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

    def test_inputs_and_outputs(self):
        for key in ("context:", "dockerfile:", "target:", "image:", "push:", "cache-scope:", "runs-on:", "buildkit:",
                    "prune-keep:", "trusted:", "digest:"):
            self.assertIn(f"\n      {key}", self.text)
        self.assertIn("value: ${{ jobs.route.outputs.trusted }}", self.text)
        self.assertIn("value: ${{ jobs.route.outputs.runs-on }}", self.text)

    def test_publishing_steps_only_with_push(self):
        lines = self.text.splitlines()
        for marker in ("docker/login-action@", "actions/upload-artifact@", "- id: artifact", "- id: prune"):
            i = next(n for n, line in enumerate(lines) if marker in line)
            window = "\n".join(lines[i - 1:i + 4])
            self.assertIn("inputs.push", window, marker)

    def test_actions_pinned_by_sha(self):
        for path in sorted(WORKFLOW.parent.glob("*.yml")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if "uses:" in line and "@" in line and "$/" not in line and "klima-kar/" not in line:
                    with self.subTest(file=path.name, line=line.strip()):
                        self.assertRegex(line, r"@[0-9a-f]{40}\b")


if __name__ == "__main__":
    unittest.main()
