"""Report the tests a JUnit run retried: flaky (failed, then passed) and failed twice.

The Android build reruns a failed test once on CI (org.gradle.test-retry, see
android/app/build.gradle.kts). The plugin writes each execution as its own <testcase>, so a
test that passed on retry shows a failed AND a passing entry. This script finds them and writes
a GitHub warning annotation per flaky test plus a job-summary section, so a retry is reported,
never hidden. It only reports; the build's own result decides pass or fail.

Usage: python3 scripts/report_junit_flakes.py <results dir>...   (stdlib only)
"""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET  # noqa: S405 — our own build's test reports
from collections import defaultdict
from pathlib import Path


def outcomes(directories: list[Path]) -> dict[str, list[bool]]:
    """test id -> one entry per execution, True when it passed."""
    runs: dict[str, list[bool]] = defaultdict(list)
    for directory in directories:
        for report in sorted(directory.glob("**/*.xml")):
            try:
                # nosemgrep: use-defused-xml-parse -- parses this build's own test reports
                root = ET.parse(report).getroot()  # noqa: S314 — our own build's test reports
            except ET.ParseError:
                continue
            for case in root.iter("testcase"):
                if case.find("skipped") is not None:
                    continue
                failed = case.find("failure") is not None or case.find("error") is not None
                runs[f"{case.get('classname')} > {case.get('name')}"].append(not failed)
    return runs


def classify(runs: dict[str, list[bool]]) -> tuple[list[str], list[str]]:
    flaky = sorted(test for test, passes in runs.items() if True in passes and False in passes)
    twice = sorted(test for test, passes in runs.items() if passes.count(False) > 1)
    return flaky, twice


def main(argv: list[str]) -> int:
    flaky, twice = classify(outcomes([Path(arg) for arg in argv]))
    for test in flaky:
        print(f"::warning title=Flaky test::{test} failed, then passed on retry")
    print(f"{len(flaky)} flaky test(s), {len(twice)} failed twice.")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and (flaky or twice):
        lines = []
        if flaky:
            lines += ["### Flaky tests (failed, then passed on retry)", ""]
            lines += [f"- `{test}`" for test in flaky] + [""]
        if twice:
            lines += ["### Failed twice", ""] + [f"- `{test}`" for test in twice] + [""]
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
