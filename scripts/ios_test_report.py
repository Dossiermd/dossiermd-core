"""Summarise an iOS XCTest run against the checked-in list of known failures.

Usage: ios_test_report.py SUMMARY_JSON TESTS_JSON KNOWN_FAILURES_TXT BUNDLE_TESTS_JSON \\
           [SECOND_SUMMARY_JSON SECOND_TESTS_JSON]
       ios_test_report.py --run-again TESTS_JSON BUNDLE_TESTS_JSON
       ios_test_report.py --unexplained-stops TESTS_JSON BUNDLE_TESTS_JSON RUN_LOG

SUMMARY_JSON is `xcresulttool get test-results summary`, TESTS_JSON is `xcresulttool get
test-results tests` (every test that ran, with its result), BUNDLE_TESTS_JSON is `xcodebuild
-enumerate-tests -test-enumeration-style flat` (every test there is). The known-failures list holds
one test id per line ("Class/testName()"); `#` starts a comment.

It prints a Markdown report that says how many known failures remain, which failures are NEW (not
on the list), which listed tests now pass and must come off the list, and which tests never ran.
The exit status is non-zero whenever any test failed, none ran, one was left out, or a listed test
passed: the list explains failures, it never turns them green.

`--run-again` prints the tests that get a second run, one per line as `-only-testing` takes them:
those with no result, and those stopped only by the time limit, because the simulator itself can
stall for minutes. More than MAX_TIMED_OUT of the latter points to a hang, so none is run again. The
SECOND files hold that run's results. A timed-out test that passes there is named in the report and
does not fail it; any other failure stands.

`--unexplained-stops` prints where the app stopped in the first run without a time limit to explain
it. RUN_LOG is what xcodebuild wrote: it names the app process of every test, and a stopped app gets
a new process. A test class that was cut off midway shows a stop too. Xcode can also drop whole
classes after a time limit, so a missing class proves nothing.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def read_known(path: Path) -> list[str]:
    known = []
    for line in path.read_text().splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            known.append(entry)
    return known


TARGET = "DossierMDTests/"

# A test whose process died can be in the tree without one of these: it has no result.
VERDICTS = {"Passed", "Failed", "Skipped", "Expected Failure"}


def test_results(tree: dict) -> dict[str, str]:
    """Every test case in the tree that has a result, as "Suite/name()" -> result."""
    results: dict[str, str] = {}

    def walk(node: dict, suite: str | None) -> None:
        kind = node.get("nodeType")
        if kind == "Test Suite":
            suite = node.get("name")
        if kind == "Test Case" and suite:
            if node.get("result") in VERDICTS:
                results[f"{suite}/{node.get('name')}"] = node["result"]
            return
        for child in node.get("children") or []:
            walk(child, suite)

    for node in tree.get("testNodes") or []:
        walk(node, None)
    return results


MAX_TIMED_OUT = 2
TIME_LIMIT = "Test exceeded execution time allowance"


def timed_out(tree: dict) -> list[str]:
    """The tests whose only failure is the time limit, as "Suite/name()"; none if there are many."""
    found: list[str] = []

    def messages(node: dict) -> list[str]:
        own = [str(node.get("name"))] if node.get("nodeType") == "Failure Message" else []
        return own + [text for child in node.get("children") or [] for text in messages(child)]

    def walk(node: dict, suite: str | None) -> None:
        kind = node.get("nodeType")
        if kind == "Test Suite":
            suite = node.get("name")
        if kind == "Test Case" and suite:
            texts = messages(node)
            if (
                node.get("result") == "Failed"
                and texts
                and all(t.startswith(TIME_LIMIT) for t in texts)
            ):
                found.append(f"{suite}/{node.get('name')}")
            return
        for child in node.get("children") or []:
            walk(child, suite)

    for node in tree.get("testNodes") or []:
        walk(node, None)
    return sorted(found) if len(found) <= MAX_TIMED_OUT else []


def bundle_tests(path: Path) -> list[str]:
    """Every unit test there is, as "Target/Suite/name()"; none if they couldn't be listed."""
    enumeration = json.loads(path.read_text()) if path.is_file() else {"errors": ["no list"]}
    if enumeration.get("errors"):
        return []
    # Xcode 16.4 applies -only-testing to a listing unreliably (the UI tests stay in, whole classes
    # come out as disabled), so take every test and pick the target here.
    return sorted(
        f"{test['identifier'].removesuffix('()')}()"
        for value in enumeration["values"]
        for test in value["enabledTests"] + value["disabledTests"]
        if test["identifier"].startswith(TARGET)
    )


def left_out(tree: dict, bundle: list[str]) -> list[str]:
    """The bundle's tests with no result, as "Target/Suite/name()"."""
    ran = test_results(tree)
    return [test for test in bundle if test.split("/", 1)[1] not in ran]


LOGGED_TEST = re.compile(
    r"Test case '(?P<suite>\w+)\.(?P<test>\w+\(\))' \w+ on '(?P<device>.+?) - \w+ \((?P<pid>\d+)\)'"
)


def unexplained_stops(tree: dict, bundle: list[str], log: str) -> list[str]:
    """Where the app stopped although its last test did not run out of time, one line each."""
    limits = timed_out(tree)
    last: dict[str, tuple[str, str]] = {}  # device -> its current process and that one's last test
    seen, stops = set(), []
    for match in LOGGED_TEST.finditer(log):
        name = f"{match['suite']}/{match['test']}"
        seen.add(name)
        pid, before = last.get(match["device"], (match["pid"], name))
        if pid != match["pid"] and before not in limits:
            stops.append(f"The app stopped after `{before}` (process {pid}).")
        last[match["device"]] = (match["pid"], name)
    # A log this can't read must not pass for one without a crash.
    stops.extend(f"The log doesn't show `{name}`." for name in limits if name not in seen)
    begun = {name.split("/")[0] for name in test_results(tree)}
    excused = {name.split("/")[0] for name in limits}
    cut_off = {test.split("/")[1] for test in left_out(tree, bundle)} & (begun - excused)
    stops.extend(f"The app stopped partway through `{suite}`." for suite in sorted(cut_off))
    return stops


def report(
    summary: dict,
    tree: dict,
    known: list[str],
    bundle: list[str],
    second: tuple[dict, dict] | None = None,
) -> tuple[list[str], bool]:
    runs = [(summary, tree), *([second] if second else [])]
    counts = [
        [s[key] for key in ("passedTests", "failedTests", "skippedTests", "totalTestCount")]
        for s, _ in runs
    ]
    if not all(type(value) is int and value >= 0 for run in counts for value in run):
        raise SystemExit("Invalid XCTest result counts")
    passed, failed, skipped, total = (sum(column) for column in zip(*counts, strict=True))
    ran = test_results(tree)
    again = test_results(second[1]) if second else {}
    # A timed-out test that ran again is in both runs: its second result counts.
    retried = [name for name in timed_out(tree) if name in again]
    recovered = [name for name in retried if again[name] == "Passed"]
    failed, total = failed - len(retried), total - len(retried)
    ran.update(again)
    duplicates = sorted({entry for entry in known if known.count(entry) > 1})
    known_set = set(known)
    failures: dict[str, str] = {}
    for item in [item for s, _ in runs for item in s.get("testFailures") or []]:
        name = str(item.get("testIdentifierString") or item.get("testName") or "?")
        if name not in recovered:
            failures.setdefault(name, str(item.get("failureText") or ""))
    new = sorted(name for name in failures if name not in known_set)
    remaining = sorted(name for name in failures if name in known_set)
    # Only a listed test that RAN and passed is stale: a subset run says nothing of the rest.
    now_pass = sorted(
        name for name in known_set if ran.get(name) == "Passed" and name not in failures
    )
    not_run = [name for test in bundle if (name := test.split("/", 1)[1]) not in ran]

    lines = [
        "### iOS unit tests",
        f"{passed} passed, {failed} failed, {skipped} skipped; {total} total",
        "",
        f"- **New failures (not on the known list): {len(new)}**",
        f"- Known failures still failing: {len(remaining)} of {len(known_set)} listed",
        "- Listed tests that now pass (remove them from `ios/known-test-failures.txt`): "
        f"{len(now_pass)}",
        f"- **Tests that never ran: {len(not_run)}** of {len(bundle)}"
        if bundle
        else "- **The tests in the bundle couldn't be listed, so some may not have run**",
    ]
    if duplicates:
        lines.append(f"- Listed twice: {', '.join(duplicates)}")
    lines.extend(f"- `{name}` timed out once, passed on re-run" for name in recovered)

    def table(title: str, names: list[str]) -> None:
        if not names:
            return
        lines.extend(["", f"#### {title}", "", "| Test | Failure |", "| --- | --- |"])
        for name in names[:100]:
            text = failures.get(name, "").replace("|", "\\|").replace("\n", " ")[:300]
            lines.append(f"| `{name}` | {text} |")
        if len(names) > 100:
            lines.append(f"| … {len(names) - 100} more | |")

    if not_run:
        lines.extend(["", "#### Never ran", ""])
        lines.extend(f"- `{name}`" for name in not_run)
    table("New failures", new)
    if now_pass:
        lines.extend(["", "#### Now passing: take these off the list", ""])
        lines.extend(f"- `{name}`" for name in now_pass)
    table("Known failures", remaining)

    ok = (
        passed > 0
        and failed == 0
        and total > skipped
        and bundle != []
        and not not_run
        and not now_pass
        and not duplicates
    )
    return lines, ok


def main(argv: list[str]) -> int:
    if argv[0] == "--run-again":
        tests_path, bundle_path = (Path(arg) for arg in argv[1:])
        tree = json.loads(tests_path.read_text())
        stalled = [TARGET + name for name in timed_out(tree)]
        for test in left_out(tree, bundle_tests(bundle_path)) + stalled:
            print(test.removesuffix("()"))
        return 0
    if argv[0] == "--unexplained-stops":
        tests_path, bundle_path, log_path = (Path(arg) for arg in argv[1:])
        tree, log = json.loads(tests_path.read_text()), log_path.read_text(errors="replace")
        for stop in unexplained_stops(tree, bundle_tests(bundle_path), log):
            print(stop)
        return 0
    summary_path, tests_path, known_path, bundle_path, *second_paths = (Path(arg) for arg in argv)
    second = None
    if second_paths:
        second_summary, second_tests = (json.loads(path.read_text()) for path in second_paths)
        second = (second_summary, second_tests)
    lines, ok = report(
        json.loads(summary_path.read_text()),
        json.loads(tests_path.read_text()),
        read_known(known_path),
        bundle_tests(bundle_path),
        second,
    )
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
