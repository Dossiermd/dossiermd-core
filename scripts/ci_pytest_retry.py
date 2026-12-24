"""Run pytest once, then retry ONLY the failed tests once. Report what passed on retry.

CI's backend suite fails on a loaded shared runner for reasons the code under test does not
own (a wall-clock bound, a deadline). A whole-job rerun costs 40-50 minutes; this costs the
failed tests. The rules:

* A test that fails twice fails the step.
* A test that fails, then passes, is a FLAKE: the step passes, and every flake is written as a
  GitHub warning annotation and into the job summary, so it is reported, never hidden.
* No retry when pytest did not finish a normal run (exit code other than 1: collection error,
  usage error, interrupt) or when more than ``--max-failures`` tests failed. That many failures
  is a real break, and re-running it only doubles the wait.

The retry runs serially (``-n 0``) and appends coverage, so a retried test runs without the
xdist load that likely failed it and still counts towards the report.

``--allow-no-tests`` turns pytest's exit 5 (nothing selected) into success. ``--before-retry``
names a program to run first when there is something to retry, for tests that need clean state.

Usage: python scripts/ci_pytest_retry.py [--max-failures N] [--allow-no-tests]
           [--before-retry PROGRAM] -- <pytest arguments>
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_FAILURES = 25


def _pytest(args: list[str], cache_dir: Path) -> int:
    # The cache directory is ours, empty at the start, so "lastfailed" holds only this run.
    command = [sys.executable, "-m", "pytest", "-o", f"cache_dir={cache_dir}", *args]
    print("+", " ".join(command), flush=True)
    return subprocess.call(command)  # noqa: S603 — this interpreter running pytest


def _last_failed(cache_dir: Path) -> set[str]:
    path = cache_dir / "v" / "cache" / "lastfailed"
    if not path.is_file():
        return set()
    return set(json.loads(path.read_text()))


def retry_args(args: list[str]) -> list[str]:
    """The first run's arguments, narrowed to its failures, serial, and appending coverage."""
    extra = ["--last-failed", "--last-failed-no-failures", "none"]
    if any(arg == "-n" or arg.startswith(("-n=", "--numprocesses")) for arg in args):
        extra += ["-n", "0"]
    if any(arg.startswith("--cov") for arg in args):
        extra.append("--cov-append")
    return [*args, *extra]


def _report(flaky: list[str], failed: list[str]) -> None:
    for nodeid in flaky:
        print(f"::warning title=Flaky test::{nodeid} failed, then passed on retry")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary or not (flaky or failed):
        return
    lines = []
    if flaky:
        lines += ["### Flaky tests (failed, then passed on retry)", ""]
        lines += [f"- `{nodeid}`" for nodeid in flaky] + [""]
    if failed:
        lines += ["### Failed twice", ""]
        lines += [f"- `{nodeid}`" for nodeid in failed] + [""]
    with open(summary, "a", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-failures", type=int, default=MAX_FAILURES)
    parser.add_argument("--allow-no-tests", action="store_true")
    parser.add_argument("--before-retry", metavar="PROGRAM")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    args = options.pytest_args
    if args[:1] == ["--"]:
        args = args[1:]

    with tempfile.TemporaryDirectory(prefix="pytest-retry-") as tmp:
        cache_dir = Path(tmp)
        code = _pytest(args, cache_dir)
        if code == 5 and options.allow_no_tests:
            return 0
        if code != 1:
            return code
        first = _last_failed(cache_dir)
        if not first:
            # Exit 1 with nothing recorded (e.g. a coverage floor or a session-level failure):
            # nothing a retry could narrow to.
            return code
        if len(first) > options.max_failures:
            print(f"{len(first)} tests failed (more than {options.max_failures}): not retrying.")
            return code
        print(f"Retrying {len(first)} failed test(s) once, serially.", flush=True)
        if options.before_retry:
            subprocess.run([options.before_retry], check=True)  # noqa: S603 — named by the workflow
        retry = _pytest(retry_args(args), cache_dir)
        still = _last_failed(cache_dir) & first if retry != 0 else set()
        _report(sorted(first - still), sorted(still))
        if retry == 0 and not still:
            return 0
        return retry or 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
