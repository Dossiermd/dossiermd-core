"""Summarise an iOS XCTest run against the checked-in list of known failures.

Usage: ios_test_report.py SUMMARY_JSON TESTS_JSON KNOWN_FAILURES_TXT

SUMMARY_JSON is `xcresulttool get test-results summary`, TESTS_JSON is `xcresulttool get
test-results tests` (every test that ran, with its result). The known-failures list holds one test
id per line ("Class/testName()"); `#` starts a comment.

It prints a Markdown report that says how many known failures remain, which failures are NEW (not
on the list), and which listed tests now pass and must come off the list. The exit status is
non-zero whenever any test failed, none ran, or a listed test passed: the list explains failures,
it never turns them green.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def read_known(path: Path) -> list[str]:
    known = []
    for line in path.read_text().splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            known.append(entry)
    return known


def test_results(tree: dict) -> dict[str, str]:
    """Every test case in the tree, as "Suite/name()" -> result."""
    results: dict[str, str] = {}

    def walk(node: dict, suite: str | None) -> None:
        kind = node.get("nodeType")
        if kind == "Test Suite":
            suite = node.get("name")
        if kind == "Test Case" and suite:
            results[f"{suite}/{node.get('name')}"] = str(node.get("result"))
            return
        for child in node.get("children") or []:
            walk(child, suite)

    for node in tree.get("testNodes") or []:
        walk(node, None)
    return results


def report(summary: dict, tree: dict, known: list[str]) -> tuple[list[str], bool]:
    passed, failed, skipped, total = (
        summary[key] for key in ("passedTests", "failedTests", "skippedTests", "totalTestCount")
    )
    if not all(type(value) is int and value >= 0 for value in (passed, failed, skipped, total)):
        raise SystemExit("Invalid XCTest result counts")
    duplicates = sorted({entry for entry in known if known.count(entry) > 1})
    known_set = set(known)
    failures: dict[str, str] = {}
    for item in summary.get("testFailures") or []:
        name = str(item.get("testIdentifierString") or item.get("testName") or "?")
        failures.setdefault(name, str(item.get("failureText") or ""))
    ran = test_results(tree)
    new = sorted(name for name in failures if name not in known_set)
    remaining = sorted(name for name in failures if name in known_set)
    # Only a listed test that RAN and passed is stale: a subset run says nothing of the rest.
    now_pass = sorted(
        name for name in known_set if ran.get(name) == "Passed" and name not in failures
    )
    not_run = sorted(name for name in known_set if name not in ran and name not in failures)

    lines = [
        "### iOS unit tests",
        f"{passed} passed, {failed} failed, {skipped} skipped; {total} total",
        "",
        f"- **New failures (not on the known list): {len(new)}**",
        f"- Known failures still failing: {len(remaining)} of {len(known_set)} listed",
        "- Listed tests that now pass (remove them from `ios/known-test-failures.txt`): "
        f"{len(now_pass)}",
    ]
    if not_run:
        lines.append(f"- Listed tests not run here: {len(not_run)}")
    if duplicates:
        lines.append(f"- Listed twice: {', '.join(duplicates)}")

    def table(title: str, names: list[str]) -> None:
        if not names:
            return
        lines.extend(["", f"#### {title}", "", "| Test | Failure |", "| --- | --- |"])
        for name in names[:100]:
            text = failures.get(name, "").replace("|", "\\|").replace("\n", " ")[:300]
            lines.append(f"| `{name}` | {text} |")
        if len(names) > 100:
            lines.append(f"| … {len(names) - 100} more | |")

    table("New failures", new)
    if now_pass:
        lines.extend(["", "#### Now passing: take these off the list", ""])
        lines.extend(f"- `{name}`" for name in now_pass)
    table("Known failures", remaining)

    ok = passed > 0 and failed == 0 and total > skipped and not now_pass and not duplicates
    return lines, ok


def main(argv: list[str]) -> int:
    summary_path, tests_path, known_path = (Path(arg) for arg in argv)
    lines, ok = report(
        json.loads(summary_path.read_text()),
        json.loads(tests_path.read_text()),
        read_known(known_path),
    )
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
