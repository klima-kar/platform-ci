#!/usr/bin/env python3
"""Tests of actions/route (step r): who may publish from the default branch.

The real step script runs like on the runner (bash -e) against the fake `gh` of test_build_workflow.py (route table,
successive answers for the GitHub lag) - no network, no GitHub token.
Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from test_build_workflow import SHA, outputs, run_step

ACTION = Path(__file__).resolve().parent.parent / "actions" / "route" / "action.yml"
PULLS = f"GET repos/klima-kar/app/commits/{SHA}/pulls"
MERGED = [
    {
        "number": 7,
        "merged_at": "2026-11-26T10:00:00Z",
        "merge_commit_sha": SHA,
        "base": {"ref": "main"},
        "head": {"sha": "b" * 40},
    }
]


class RouteActionTest(unittest.TestCase):
    def route(
        self,
        *,
        actor: str = "karpiq24",
        triggering: str | None = None,
        ref: str = "refs/heads/main",
        event: str = "push",
        pulls: dict | None = None,
        default: str = "main",
    ) -> tuple[int, dict, str, list]:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            routes = {PULLS: pulls if pulls is not None else {"body": []}}
            result, gh = run_step(
                "r",
                tmp,
                routes,
                {
                    "GH_TOKEN": "fake",
                    "OWNER": "karpiq24",
                    "DEFAULT": default,
                    "GITHUB_REF": ref,
                    "GITHUB_ACTOR": actor,
                    "TRIGGERING": triggering or actor,
                    "GITHUB_EVENT_NAME": event,
                    "ROUTE_RETRY_DELAY": "0",
                },
                ACTION,
            )
            return result.returncode, outputs(tmp), result.stdout + result.stderr, gh.calls()

    def assertRoute(self, got: tuple, trusted: str, why: str, calls: int) -> None:
        rc, out, log, gh_calls = got
        self.assertEqual(rc, 0, log)
        self.assertEqual(out, {"trusted": trusted, "why": why})
        self.assertEqual(len(gh_calls), calls, gh_calls)

    def test_owner_push_and_dispatch_are_trusted(self):
        self.assertRoute(self.route(), "true", "push by the owner", 0)
        self.assertRoute(self.route(event="workflow_dispatch"), "true", "workflow_dispatch by the owner", 0)

    def test_pr_merge_by_another_actor_is_trusted(self):
        self.assertRoute(
            self.route(actor="devbox-bot[bot]", pulls={"body": MERGED}),
            "true",
            "merge of PR #7 into main (devbox-bot[bot])",
            1,
        )

    def test_owner_rerun_of_a_merge_is_trusted(self):
        self.assertRoute(
            self.route(actor="devbox-bot[bot]", triggering="karpiq24", pulls={"body": MERGED}),
            "true",
            "merge of PR #7 into main (devbox-bot[bot])",
            1,
        )

    def test_merge_link_lag_is_retried(self):
        lagging = {"seq": [{"body": []}, {"body": []}, {"body": MERGED}]}
        self.assertRoute(
            self.route(actor="devbox-bot[bot]", pulls=lagging), "true", "merge of PR #7 into main (devbox-bot[bot])", 3
        )
        flaky = {"seq": [{"status": 502}, {"body": MERGED}]}
        self.assertRoute(
            self.route(actor="devbox-bot[bot]", pulls=flaky), "true", "merge of PR #7 into main (devbox-bot[bot])", 2
        )

    def test_direct_push_is_not_trusted(self):
        cases = {
            "no PR": [],
            "PR not merged": [{**MERGED[0], "merged_at": None}],
            "PR into another branch": [{**MERGED[0], "base": {"ref": "dev"}}],
            "other merge commit": [{**MERGED[0], "merge_commit_sha": "c" * 40}],
            "PR head pushed directly": [{**MERGED[0], "head": {"sha": SHA}}],
        }
        for name, pulls in cases.items():
            with self.subTest(name):
                self.assertRoute(
                    self.route(actor="devbox-bot[bot]", pulls={"body": pulls}),
                    "false",
                    "push by devbox-bot[bot] without a PR merge",
                    3,
                )

    def test_api_failure_fails_after_three_attempts(self):
        rc, out, log, calls = self.route(actor="devbox-bot[bot]", pulls={"status": 403})
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(calls), 3)
        self.assertIn("::error title=route::PRs of aaaaaaa: gh: Forbidden (HTTP 403)", log)
        self.assertNotIn("trusted", out)

    def test_rerun_by_someone_else_is_not_trusted(self):
        for actor in ("karpiq24", "devbox-bot[bot]"):
            with self.subTest(actor=actor):
                self.assertRoute(
                    self.route(actor=actor, triggering="intruder", pulls={"body": MERGED}),
                    "false",
                    f"re-run by intruder of a run by {actor}",
                    0,
                )

    def test_other_refs_and_events_are_not_trusted(self):
        self.assertRoute(
            self.route(ref="refs/heads/feature"), "false", "ref refs/heads/feature is not the default branch", 0
        )
        self.assertRoute(self.route(ref="refs/tags/main"), "false", "ref refs/tags/main is not the default branch", 0)
        self.assertRoute(self.route(default=""), "false", "ref refs/heads/main is not the default branch", 0)
        self.assertRoute(
            self.route(actor="devbox-bot[bot]", event="workflow_dispatch", pulls={"body": MERGED}),
            "false",
            "workflow_dispatch by devbox-bot[bot]",
            0,
        )


if __name__ == "__main__":
    unittest.main()
