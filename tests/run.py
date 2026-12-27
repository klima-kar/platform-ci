#!/usr/bin/env python3
"""Every test of this directory on all the cores: the next free process takes the next test, so no file waits for a slow
one. `python3 -m unittest discover -s tests` runs the same tests one after another."""

from __future__ import annotations

import faulthandler
import io
import multiprocessing
import os
import sys
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def tests(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    return [test for item in suite for test in (tests(item) if isinstance(item, unittest.TestSuite) else [item])]


TESTS = tests(unittest.defaultTestLoader.discover(str(Path(__file__).parent)))


def run(number: int) -> str:
    """The report of a failed test, empty when it passed."""
    out = io.StringIO()
    # WHY: the reports come at the end, so a test that hangs must end itself and show where, before CI stops the job.
    faulthandler.dump_traceback_later(300, exit=True)
    result = unittest.TextTestRunner(out).run(unittest.TestSuite([TESTS[number]]))
    faulthandler.cancel_dump_traceback_later()
    return "" if result.wasSuccessful() and result.testsRun == 1 else out.getvalue() or "did not run"


if __name__ == "__main__":
    # WHY: a forked process has the tests already loaded.
    with ProcessPoolExecutor(len(os.sched_getaffinity(0)), multiprocessing.get_context("fork")) as pool:
        failed = list(filter(None, pool.map(run, range(len(TESTS)))))
    print(*failed, f"Ran {len(TESTS)} tests, {len(failed)} failed", sep="\n")
    sys.exit(bool(failed) or not TESTS)
