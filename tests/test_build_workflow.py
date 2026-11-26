#!/usr/bin/env python3
"""Tests of the `run:` blocks of .github/workflows/build.yml: job `route` (step r) and the GHCR retention (step prune).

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
method, jq, paginate, path, i = "GET", None, False, None, 1
while i < len(args):
    a = args[i]
    if a == "-X": method = args[i + 1]; i += 2
    elif a == "--jq": jq = args[i + 1]; i += 2
    elif a == "-H": i += 2
    elif a == "--paginate": paginate = True; i += 1
    else: path = a; i += 1
key = f"{method} {path}"
with open(os.environ["FAKE_GH_CALLS"], "a") as log:
    log.write(key + "\n")
routes = json.load(open(os.environ["FAKE_GH_ROUTES"]))
route = routes.get(key, {"status": 404})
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


def step_script(step_id: str) -> str:
    """The `run: |` block of the step with this id (no YAML parser needed for this workflow's layout)."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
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
        (tmp / "bin").mkdir()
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


def run_step(step_id: str, tmp: Path, routes: dict, env: dict) -> tuple[subprocess.CompletedProcess, FakeGh]:
    gh = FakeGh(tmp, routes)
    script = tmp / f"{step_id}.sh"
    script.write_text(step_script(step_id), encoding="utf-8")
    full = {"HOME": str(tmp), "GITHUB_OUTPUT": str(tmp / "output"), "GITHUB_STEP_SUMMARY": str(tmp / "summary"),
            "GITHUB_REPOSITORY": "klima-kar/app", "GITHUB_SHA": SHA, **gh.env(), **env}
    # the runner's default shell for `run:` without `shell:` is `bash -e {0}`
    result = subprocess.run(["bash", "--noprofile", "--norc", "-e", str(script)], env=full, cwd=tmp,
                            capture_output=True, text=True, check=False)
    return result, gh


class PruneTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def routes(self, versions: list | None = None, *, owner_type: str = "Organization", visibility: str = "private",
               commits: list | None = None, deploy_refs: list | None = None, files: dict | None = None,
               pages: list | None = None) -> dict:
        base = PKG if owner_type == "Organization" else PKG.replace("orgs/", "users/", 1)
        routes = {
            "GET users/klima-kar": {"body": {"type": owner_type}},
            f"GET {base}": {"body": {"visibility": visibility}},
            f"GET {base}/versions?per_page=100": {"pages": pages if pages is not None else [versions or []]},
            f"GET repos/klima-kar/app/commits?sha={SHA}&path=deploy/production.yml&per_page=5":
                {"body": [{"sha": s} for s in (commits or [])]},
            "GET repos/klima-kar/app/git/matching-refs/heads/deploy/":
                {"body": [{"object": {"sha": s}} for s in (deploy_refs or [])]},
        }
        for ref, text in (files or {}).items():
            routes[f"GET repos/klima-kar/app/contents/deploy/production.yml?ref={ref}"] = {"raw": text}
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

    def test_protects_current_and_production_digests(self):
        versions = [version(i, i * 10, f"sha-{i}") for i in range(1, 9)]
        prod, rollback, pending = "b" * 40, "c" * 40, "d" * 40
        routes = self.routes(versions, commits=[prod, rollback], deploy_refs=[pending], files={
            prod: f"# x\nimage: ghcr.io/klima-kar/app\ndigest: {digest(6)}\nrevision: {prod}\n",
            rollback: f"digest: {digest(7)}\n",
            pending: f"digest: {digest(8)}\n",
        })
        # current = 5, outside the newest 2 on purpose; 6 (production), 7 (previous production), 8 (open deploy PR) kept
        _, gh = self.prune(routes, keep="2", current=5)
        self.assertEqual(self.deleted(gh), [3, 4])

    def test_deleted_production_file_in_history_is_skipped(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2")]
        routes = self.routes(versions, commits=["e" * 40])  # no contents route -> 404
        _, gh = self.prune(routes, keep="1")
        self.assertEqual(self.deleted(gh), [2])

    def test_production_lookup_failure_deletes_nothing(self):
        versions = [version(1, 1, "sha-1"), version(2, 30, "sha-2")]
        routes = self.routes(versions, commits=["e" * 40])
        routes[f"GET repos/klima-kar/app/contents/deploy/production.yml?ref={'e' * 40}"] = {"status": 403}
        result, gh = self.prune(routes, keep="1")
        self.assertEqual(self.deleted(gh), [])
        self.assertIn("::warning title=GHCR prune::deploy/production.yml@eeeeeee: HTTP 403", result.stdout)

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
    def route(self, *, environment: str = "self-hosted", buildkit: str = "", actor: str = "karpiq24",
              ref: str = "refs/heads/main", event: str = "push", pulls: list | None = None,
              runs_on: str = '["self-hosted","ci-runner"]') -> tuple[dict, str, list[str]]:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            routes = {f"GET repos/klima-kar/app/commits/{SHA}/pulls": {"body": pulls or []}}
            result, gh = run_step("r", tmp, routes, {
                "GH_TOKEN": "fake", "RUNS_ON": runs_on, "BUILDKIT": buildkit, "DEFAULT": "main",
                "RUNNER_ENVIRONMENT": environment, "GITHUB_REF": ref, "GITHUB_ACTOR": actor,
                "GITHUB_EVENT_NAME": event})
            self.assertEqual(result.returncode, 0, result.stderr)
            out = dict(line.split("=", 1) for line in (tmp / "output").read_text(encoding="utf-8").splitlines())
            return out, result.stdout, gh.calls()

    def test_owner_push_on_self_hosted_without_buildkit_builds_locally(self):
        out, log, _ = self.route()
        self.assertEqual(out, {"runs-on": '["self-hosted","ci-runner"]', "buildkit": "", "mode": "local"})
        self.assertIn("::notice::", log)

    def test_owner_push_with_buildkit_builds_remotely(self):
        out, _, _ = self.route(buildkit="tcp://buildkitd:1234")
        self.assertEqual(out["mode"], "remote")
        self.assertEqual(out["buildkit"], "tcp://buildkitd:1234")
        self.assertEqual(out["runs-on"], '["self-hosted","ci-runner"]')

    def test_merged_pr_by_bot_builds_locally(self):
        pulls = [{"merged_at": "2026-11-26T10:00:00Z", "merge_commit_sha": SHA, "base": {"ref": "main"}}]
        out, _, calls = self.route(actor="devbox-bot[bot]", pulls=pulls)
        self.assertEqual(out["mode"], "local")
        self.assertEqual(calls, [f"GET repos/klima-kar/app/commits/{SHA}/pulls"])

    def test_direct_bot_push_falls_back_to_ubuntu_latest(self):
        unmerged = [{"merged_at": None, "merge_commit_sha": SHA, "base": {"ref": "main"}}]
        for pulls in ([], unmerged):
            with self.subTest(pulls=pulls):
                out, log, _ = self.route(actor="devbox-bot[bot]", pulls=pulls)
                self.assertEqual(out, {"runs-on": '"ubuntu-latest"', "buildkit": "", "mode": "hosted"})
                self.assertIn("::warning::build on ubuntu-latest", log)

    def test_other_ref_falls_back_even_for_the_owner(self):
        out, _, calls = self.route(ref="refs/heads/feature", buildkit="tcp://buildkitd:1234")
        self.assertEqual(out, {"runs-on": '"ubuntu-latest"', "buildkit": "", "mode": "hosted"})
        self.assertEqual(calls, [])

    def test_unknown_runner_environment_is_gated_like_self_hosted(self):
        out, _, _ = self.route(environment="", actor="devbox-bot[bot]")
        self.assertEqual(out["runs-on"], '"ubuntu-latest"')

    def test_github_hosted_runner_needs_no_gate(self):
        out, _, calls = self.route(environment="github-hosted", actor="devbox-bot[bot]", runs_on='"ubuntu-24.04"',
                                   ref="refs/heads/feature")
        self.assertEqual(out, {"runs-on": '"ubuntu-24.04"', "buildkit": "", "mode": "hosted"})
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
