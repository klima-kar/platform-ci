#!/usr/bin/env python3
"""Tests of .github/workflows/version.yml (step release): version validation, tag states, trust and publishing.

The real step script runs like on the runner (bash -e) against a fake `gh` (route table, shared with
test_build_workflow.py) and a fake `docker` that records `imagetools create` calls and whether the per-job
DOCKER_CONFIG holds credentials at that moment - no network, no registry.
Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from test_build_workflow import SHA, outputs, run_step

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "version.yml"
PARENT, OLD, TAG_OBJ = "b" * 40, "c" * 40, "d" * 40
D1, D2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
PYPROJECT = '[project]\nname = "app"\nversion = "1.2.3"\n'
PATTERN = r'^version\s*=\s*"([^"]+)"'

FAKE_DOCKER = r'''
import json, os, sys
config = os.path.join(os.environ.get("DOCKER_CONFIG", "/nonexistent"), "config.json")
with open(os.environ["FAKE_DOCKER_CALLS"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "config": os.path.exists(config),
                          "mode": oct(os.stat(os.path.dirname(config)).st_mode & 0o777) if os.path.exists(config) else None}) + "\n")
sys.exit(int(os.environ.get("FAKE_DOCKER_EXIT", "0")))
'''


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "dbin").mkdir()
        docker = self.tmp / "dbin" / "docker"
        docker.write_text(f"#!{sys.executable}\n{FAKE_DOCKER}", encoding="utf-8")
        docker.chmod(0o755)

    @staticmethod
    def routes(*, current: str | None = PYPROJECT, parent: str | None = PYPROJECT, tag: dict | None = None,
               status: str = "ahead") -> dict:
        routes = {
            f"GET repos/klima-kar/app/commits/{SHA}": {"body": {"sha": SHA, "parents": [{"sha": PARENT}]}},
            "POST repos/klima-kar/app/git/tags": {"body": {"sha": TAG_OBJ}},
            "POST repos/klima-kar/app/git/refs": {"body": {"ref": "refs/tags/v1.2.3"}},
        }
        if current is not None:
            routes[f"GET repos/klima-kar/app/contents/pyproject.toml?ref={SHA}"] = {"raw": current}
        if parent is not None:
            routes[f"GET repos/klima-kar/app/contents/pyproject.toml?ref={PARENT}"] = {"raw": parent}
        if tag is not None:
            routes["GET repos/klima-kar/app/git/ref/tags/v1.2.3"] = {"body": {"object": tag}}
            if tag.get("type") == "tag":
                routes[f"GET repos/klima-kar/app/git/tags/{tag['sha']}"] = {"body": {"object": {"type": "commit",
                                                                                               "sha": tag["target"]}}}
            target = tag.get("target", tag["sha"])
            routes[f"GET repos/klima-kar/app/compare/{target}...{SHA}"] = {"body": {"status": status}}
        return routes

    def run_release(self, routes: dict, *, trusted: str = "true", images: str = f"ghcr.io/klima-kar/app@{D1}",
                    pattern: str = PATTERN, version_file: str = "pyproject.toml", docker_exit: str = "0",
                    ref: str = "refs/heads/main", event: str = "push", actor: str = "karpiq24",
                    triggering: str | None = None):
        (self.tmp / "docker").unlink(missing_ok=True)
        (self.tmp / "output").unlink(missing_ok=True)
        result, gh = run_step("release", self.tmp, routes, {
            "GH_TOKEN": "fake-token", "GHCR_USER": "github-actions[bot]", "VERSION_FILE": version_file,
            "PATTERN": pattern, "IMAGES": images, "TRUSTED": trusted, "FAKE_DOCKER_CALLS": str(self.tmp / "docker"),
            "FAKE_DOCKER_EXIT": docker_exit, "DEFAULT": "main", "OWNER": "karpiq24", "GITHUB_REF": ref,
            "GITHUB_EVENT_NAME": event, "GITHUB_ACTOR": actor, "TRIGGERING": triggering or actor,
            "PATH": f"{self.tmp / 'bin'}:{self.tmp / 'dbin'}:{os.environ['PATH']}"}, WORKFLOW)
        docker = self.tmp / "docker"
        calls = [json.loads(line) for line in docker.read_text().splitlines()] if docker.exists() else []
        return result, gh, calls, outputs(self.tmp)

    @staticmethod
    def posts(gh) -> list[str]:
        return [c for c in gh.calls() if c.startswith("POST ")]

    def test_new_version_tags_every_image_then_the_commit(self):
        images = f"ghcr.io/klima-kar/klimakar-kb@{D1}\nghcr.io/klima-kar/klimakar-kb-harvest@{D2}"
        result, gh, docker, out = self.run_release(self.routes(parent='version = "1.2.2"\n'), images=images)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([c["args"] for c in docker], [
            ["buildx", "imagetools", "create", "-t", "ghcr.io/klima-kar/klimakar-kb:1.2.3", f"ghcr.io/klima-kar/klimakar-kb@{D1}"],
            ["buildx", "imagetools", "create", "-t", "ghcr.io/klima-kar/klimakar-kb-harvest:1.2.3",
             f"ghcr.io/klima-kar/klimakar-kb-harvest@{D2}"]])
        self.assertTrue(all(c["config"] and c["mode"] == "0o700" for c in docker))
        self.assertFalse((self.tmp / "runner-temp" / "docker-version").exists(), "credentials left behind")
        self.assertEqual(self.posts(gh), [
            f"POST repos/klima-kar/app/git/tags tag=v1.2.3 message=Release 1.2.3 object={SHA} type=commit",
            f"POST repos/klima-kar/app/git/refs ref=refs/tags/v1.2.3 sha={TAG_OBJ}"])
        self.assertEqual(out, {"version": "1.2.3", "tag": "v1.2.3", "released": "true"})
        summary = (self.tmp / "summary").read_text()
        self.assertIn(f"`ghcr.io/klima-kar/klimakar-kb-harvest:1.2.3` = `ghcr.io/klima-kar/klimakar-kb-harvest@{D2}`", summary)

    def test_untrusted_run_publishes_nothing(self):
        for trusted in ("false", "", "TRUE", "1"):
            with self.subTest(trusted=trusted):
                result, gh, docker, out = self.run_release(self.routes(), trusted=trusted)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(docker, [])
                self.assertEqual(self.posts(gh), [])
                self.assertEqual(out["released"], "false")
                self.assertIn("not trusted", result.stdout)

    def test_trusted_input_alone_is_not_enough(self):
        cases = {
            "pull request": (dict(ref="refs/pull/7/merge", event="pull_request"), "is not a push to main"),
            "other branch": (dict(ref="refs/heads/feature"), "is not a push to main"),
            "foreign partial re-run": (dict(actor="devbox-bot[bot]", triggering="intruder"),
                                       "re-run by intruder of a run by devbox-bot[bot]"),
        }
        for label, (kwargs, message) in cases.items():
            with self.subTest(label):
                result, gh, docker, out = self.run_release(self.routes(), **kwargs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((docker, self.posts(gh)), ([], []))
                self.assertIn(message, result.stdout)
                self.assertEqual(out["released"], "false")
        result, gh, docker, out = self.run_release(self.routes(), actor="devbox-bot[bot]", triggering="karpiq24")
        self.assertEqual(out["released"], "true", result.stdout + result.stderr)

    def test_tag_on_this_commit_does_nothing(self):
        for tag in ({"type": "commit", "sha": SHA}, {"type": "tag", "sha": TAG_OBJ, "target": SHA}):
            with self.subTest(tag=tag["type"]):
                result, gh, docker, out = self.run_release(self.routes(tag=tag))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((docker, self.posts(gh)), ([], []))
                self.assertIn("already points at this commit", result.stdout)
                self.assertEqual(out["released"], "false")

    def test_ordinary_commit_after_the_release_does_nothing(self):
        routes = self.routes(tag={"type": "tag", "sha": TAG_OBJ, "target": OLD}, status="ahead")
        result, gh, docker, out = self.run_release(routes)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((docker, self.posts(gh)), ([], []))
        self.assertIn("1.2.3 unchanged since v1.2.3 (ccccccc) - not a release", result.stdout)
        self.assertEqual(out["released"], "false")

    def test_tag_on_another_commit_fails(self):
        cases = {
            "version reused by this commit": (dict(parent='version = "1.2.2"\n', status="ahead"), "bump the version"),
            "first version file": (dict(parent=None, status="ahead"), "(was 'none')"),
            "tag outside this history": (dict(status="diverged"), "not an ancestor of this commit (diverged)"),
            "tag on a later commit": (dict(status="behind"), "not an ancestor of this commit (behind)"),
        }
        for label, (kwargs, message) in cases.items():
            with self.subTest(label):
                routes = self.routes(tag={"type": "commit", "sha": OLD}, **kwargs)
                result, gh, docker, _ = self.run_release(routes, trusted="false" if "later" in label else "true")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error title=version::", result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual((docker, self.posts(gh)), ([], []))

    def test_version_must_be_x_y_z(self):
        for text in ('version = "1.2"\n', 'version = "v1.2.3"\n', 'version = "1.2.3rc1"\n', 'version = "1.2.3 "\n',
                     'version = "01.2.3-x"\n'):
            with self.subTest(text=text):
                result, gh, docker, _ = self.run_release(self.routes(current=text))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("is not X.Y.Z", result.stderr)
                self.assertEqual((docker, self.posts(gh)), ([], []))

    def test_missing_file_or_match_fails(self):
        for current in (None, '[project]\nname = "app"\n'):
            with self.subTest(current=current):
                result, _, docker, _ = self.run_release(self.routes(current=current))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("no version in pyproject.toml", result.stderr)
                self.assertEqual(docker, [])

    def test_python_version_file(self):
        routes = self.routes()
        routes = {k.replace("pyproject.toml", "app/version.py"): v for k, v in routes.items()}
        routes[f"GET repos/klima-kar/app/contents/app/version.py?ref={SHA}"] = {"raw": '__version__ = "0.4.10"\n'}
        routes["GET repos/klima-kar/app/git/ref/tags/v0.4.10"] = {"status": 404}
        result, gh, docker, out = self.run_release(routes, version_file="app/version.py",
                                                   pattern=r'__version__\s*=\s*"([^"]+)"')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(out["tag"], "v0.4.10")
        self.assertEqual(docker[0]["args"][-2], "ghcr.io/klima-kar/app:0.4.10")

    def test_invalid_inputs_fail_before_any_call(self):
        cases = {
            "pattern without a group": dict(pattern=r"^version = .*$"),
            "pattern with two groups": dict(pattern=r'^(version)\s*=\s*"([^"]+)"'),
            "path traversal": dict(version_file="../secrets"),
            "absolute path": dict(version_file="/etc/passwd"),
            "query in path": dict(version_file="pyproject.toml?ref=main"),
            "no images": dict(images=" \n "),
            "image without digest": dict(images="ghcr.io/klima-kar/app:sha-1"),
            "image outside ghcr.io": dict(images=f"docker.io/klima-kar/app@{D1}"),
            "short digest": dict(images="ghcr.io/klima-kar/app@sha256:abc"),
            "no image name": dict(images="@"),
            "unpublished outside ghcr.io": dict(images="docker.io/klima-kar/app@"),
        }
        for label, kwargs in cases.items():
            with self.subTest(label):
                result, gh, docker, _ = self.run_release(self.routes(), **kwargs)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error title=version::", result.stderr)
                self.assertEqual((gh.calls(), docker), ([], []))

    def test_images_skipped_by_build_paths_release_nothing(self):
        for images in ("ghcr.io/klima-kar/app@", "ghcr.io/klima-kar/app@ ghcr.io/klima-kar/app-worker@"):
            with self.subTest(images=images):
                result, gh, docker, out = self.run_release(self.routes(), images=images)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("no image published in this run", result.stdout)
                self.assertEqual((gh.calls(), docker), ([], []))
                self.assertEqual(out, {"released": "false"})

    def test_release_needs_every_image(self):
        result, gh, docker, _ = self.run_release(self.routes(), images=f"ghcr.io/klima-kar/app@{D1} ghcr.io/klima-kar/w@")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error title=version::ghcr.io/klima-kar/w not published in this run", result.stderr)
        self.assertEqual((gh.calls(), docker), ([], []))

    def test_job_runs_only_on_push(self):
        self.assertIn("  version:\n    if: github.event_name == 'push'\n", WORKFLOW.read_text(encoding="utf-8"))

    def test_failed_image_name_creates_no_tag(self):
        result, gh, docker, _ = self.run_release(self.routes(), docker_exit="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(docker), 1)
        self.assertEqual(self.posts(gh), [])
        self.assertFalse((self.tmp / "runner-temp" / "docker-version").exists(), "credentials left behind")

    def test_concurrent_tag_creation(self):
        for second, ok in (({"body": {"object": {"type": "commit", "sha": SHA}}}, True),
                           ({"body": {"object": {"type": "commit", "sha": OLD}}}, False)):
            with self.subTest(ok=ok):
                routes = self.routes()
                routes["POST repos/klima-kar/app/git/refs"] = {"status": 422}
                routes["GET repos/klima-kar/app/git/ref/tags/v1.2.3"] = {"seq": [{"status": 404}, second]}
                result, _, _, out = self.run_release(routes)
                if ok:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(out["released"], "true")
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("tag v1.2.3: HTTP 422", result.stderr)

    def test_tag_lookup_error_fails(self):
        routes = self.routes()
        routes["GET repos/klima-kar/app/git/ref/tags/v1.2.3"] = {"status": 403}
        result, gh, docker, _ = self.run_release(routes)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tag v1.2.3: HTTP 403", result.stderr)
        self.assertEqual((docker, self.posts(gh)), ([], []))


if __name__ == "__main__":
    unittest.main()
