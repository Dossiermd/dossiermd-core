"""scripts/ios_test_report.py: the iOS run is read against the known-failures list, never turned green by it."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "ios_test_report", ROOT / "scripts" / "ios_test_report.py"
)
assert _spec and _spec.loader
ios_test_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ios_test_report)


def _tree(results: dict[str, str]) -> dict:
    suites: dict[str, list[dict]] = {}
    for name, result in results.items():
        suite, case = name.split("/", 1)
        suites.setdefault(suite, []).append(
            {"nodeType": "Test Case", "name": case, "result": result}
        )
    return {
        "testNodes": [
            {
                "nodeType": "Test Plan",
                "children": [
                    {
                        "nodeType": "Unit test bundle",
                        "children": [
                            {"nodeType": "Test Suite", "name": suite, "children": cases}
                            for suite, cases in suites.items()
                        ],
                    }
                ],
            }
        ]
    }


def _summary(results: dict[str, str]) -> dict:
    failed = [name for name, result in results.items() if result == "Failed"]
    return {
        "passedTests": sum(result == "Passed" for result in results.values()),
        "failedTests": len(failed),
        "skippedTests": 0,
        "totalTestCount": len(results),
        "testFailures": [{"testIdentifierString": name, "failureText": "boom"} for name in failed],
    }


def _run(
    results: dict[str, str], known: list[str], left_out: tuple[str, ...] = ()
) -> tuple[str, bool]:
    bundle = [f"DossierMDTests/{name}" for name in (*results, *left_out)]
    lines, ok = ios_test_report.report(_summary(results), _tree(results), known, bundle)
    return "\n".join(lines), ok


def test_a_new_failure_is_named_apart_from_the_known_ones() -> None:
    text, ok = _run(
        {"A/testOld()": "Failed", "A/testNew()": "Failed", "B/testFine()": "Passed"},
        ["A/testOld()"],
    )
    assert not ok
    assert "New failures (not on the known list): 1**" in text
    assert "Known failures still failing: 1 of 1 listed" in text
    assert text.index("`A/testNew()`") < text.index("#### Known failures")


def test_known_failures_alone_still_fail_the_job() -> None:
    text, ok = _run({"A/testOld()": "Failed", "B/testFine()": "Passed"}, ["A/testOld()"])
    assert not ok
    assert "New failures (not on the known list): 0**" in text


def test_a_listed_test_that_passes_must_come_off_the_list() -> None:
    text, ok = _run({"A/testOld()": "Passed"}, ["A/testOld()"])
    assert not ok
    assert "now pass (remove them from `ios/known-test-failures.txt`): 1" in text


def test_a_test_that_never_ran_fails_the_job_and_is_named() -> None:
    text, ok = _run(
        {"B/testFine()": "Passed"}, ["A/testOld()"], left_out=("A/testOld()", "Unlock/testPin()")
    )
    assert not ok
    assert "now pass" in text and ": 0" in text.split("now pass")[1].splitlines()[0]
    assert "Tests that never ran: 2** of 3" in text
    assert "- `A/testOld()`" in text and "- `Unlock/testPin()`" in text


def _enumeration(enabled: list[str], disabled: list[str]) -> dict:
    return {
        "errors": [],
        "values": [
            {
                "enabledTests": [{"identifier": name} for name in enabled],
                "disabledTests": [{"identifier": name} for name in disabled],
            }
        ],
    }


def test_run_again_prints_what_only_testing_takes(tmp_path, capsys) -> None:
    results, bundle = tmp_path / "results.json", tmp_path / "bundle.json"
    results.write_text(json.dumps(_tree({"B/testFine()": "Passed", "B/testBad()": "Failed"})))
    bundle.write_text(
        json.dumps(
            _enumeration(
                ["DossierMDTests/B/testFine", "DossierMDUITests/U/testTap()"],
                ["DossierMDTests/B/testBad()", "DossierMDTests/A/testPin()"],
            )
        )
    )
    assert ios_test_report.main(["--run-again", str(results), str(bundle)]) == 0
    assert capsys.readouterr().out == "DossierMDTests/A/testPin\n"


TIME_LIMIT = "Test exceeded execution time allowance of 3 minutes"


def _with_messages(results: dict[str, str], messages: dict[str, list[str]]) -> dict:
    tree = _tree(results)
    for suite in tree["testNodes"][0]["children"][0]["children"]:
        for case in suite["children"]:
            case["children"] = [
                {"nodeType": "Failure Message", "name": text}
                for text in messages.get(f"{suite['name']}/{case['name']}", [])
            ]
    return tree


def _run_twice(second: dict[str, str], messages: list[str]) -> tuple[str, bool]:
    first = {"A/testSlow()": "Failed", "B/testFine()": "Passed"}
    lines, ok = ios_test_report.report(
        _summary(first),
        _with_messages(first, {"A/testSlow()": messages}),
        [],
        [f"DossierMDTests/{name}" for name in first],
        (_summary(second), _tree(second)),
    )
    return "\n".join(lines), ok


def test_a_test_that_only_timed_out_and_then_passes_is_named_and_does_not_fail() -> None:
    text, ok = _run_twice({"A/testSlow()": "Passed"}, [TIME_LIMIT])
    assert ok
    assert "2 passed, 0 failed, 0 skipped; 2 total" in text
    assert "- `A/testSlow()` timed out once, passed on re-run" in text


def test_a_second_failure_or_another_kind_of_failure_stands() -> None:
    text, ok = _run_twice({"A/testSlow()": "Failed"}, [TIME_LIMIT])
    assert not ok
    assert "1 passed, 1 failed, 0 skipped; 2 total" in text and "timed out once" not in text
    assert not _run_twice({"A/testSlow()": "Passed"}, [TIME_LIMIT, "XCTAssertEqual failed"])[1]
    assert not _run_twice({"C/testOther()": "Passed"}, [TIME_LIMIT])[1]


def test_a_left_out_test_counts_with_its_second_run() -> None:
    first, second = {"B/testFine()": "Passed"}, {"A/testLost()": "Passed"}
    bundle = ["DossierMDTests/A/testLost()", "DossierMDTests/B/testFine()"]
    lines, ok = ios_test_report.report(
        _summary(first), _tree(first), [], bundle, (_summary(second), _tree(second))
    )
    assert ok and "2 passed, 0 failed, 0 skipped; 2 total" in lines
    second = {"A/testLost()": "Failed"}
    assert not ios_test_report.report(
        _summary(first), _tree(first), [], bundle, (_summary(second), _tree(second))
    )[1]


def test_only_one_or_two_timed_out_tests_run_again() -> None:
    names = ["A/testOne()", "A/testTwo()", "B/testThree()"]

    def stalled(count: int) -> list[str]:
        chosen = names[:count]
        return ios_test_report.timed_out(
            _with_messages(dict.fromkeys(chosen, "Failed"), dict.fromkeys(chosen, [TIME_LIMIT]))
        )

    assert stalled(2) == names[:2]
    assert stalled(3) == []


def _log(*tests: tuple[str, str, int]) -> str:
    return "".join(
        f"Test case '{name.replace('/', '.')}' {result} on "
        f"'Clone 1 of iPhone 16 Pro - DossierMD ({pid})' (1.000 seconds)\n"
        for name, result, pid in tests
    )


def test_an_app_that_stopped_without_a_time_limit_is_named() -> None:
    results = {"A/testSlow()": "Failed", "B/testFine()": "Passed", "C/testNext()": "Passed"}
    tree = _with_messages(results, {"A/testSlow()": [TIME_LIMIT]})
    slow, fine, after = ("A/testSlow()", "failed"), ("B/testFine()", "passed"), "C/testNext()"

    stops = ios_test_report.unexplained_stops
    assert stops(tree, [], _log((*fine, 1), (*slow, 1), (after, "passed", 2))) == []
    assert stops(tree, [], _log((*slow, 1), (*fine, 2), (after, "passed", 3))) == [
        "The app stopped after `B/testFine()` (process 2)."
    ]
    # Two simulators at once: each has its own process.
    other = _log((*fine, 7)).replace("Clone 1", "Clone 2")
    assert stops(tree, [], _log((*slow, 1)) + other + _log((after, "passed", 2))) == []
    assert stops(tree, [], "a log in another format") == ["The log doesn't show `A/testSlow()`."]


def test_a_class_cut_off_midway_is_a_stop() -> None:
    # The app that stopped may leave no trace in the log: no test ran on that simulator after it, or
    # the one it stopped in was the first of a new process.
    results = {"A/testSlow()": "Failed", "B/testFine()": "Passed"}
    tree = _with_messages(results, {"A/testSlow()": [TIME_LIMIT]})
    log = _log(("A/testSlow()", "failed", 1), ("B/testFine()", "passed", 3))
    ran = [f"DossierMDTests/{name}" for name in results]

    def stops(*lost: str) -> list[str]:
        bundle = [*ran, *(f"DossierMDTests/{name}" for name in lost)]
        return ios_test_report.unexplained_stops(tree, bundle, log)

    assert stops("B/testLost()", "B/testLater()") == ["The app stopped partway through `B`."]
    # The rest of the timed-out class, and classes Xcode never started, are the time limit's doing.
    assert stops("A/testAfter()", "C/testNeverStarted()") == []


def test_a_test_without_a_verdict_never_ran() -> None:
    text, ok = _run({"B/testFine()": "Passed", "A/testLost()": "unknown"}, [])
    assert not ok
    assert "- `A/testLost()`" in text


def test_a_bundle_that_cannot_be_listed_fails_the_job(tmp_path) -> None:
    broken = tmp_path / "bundle.json"
    broken.write_text(json.dumps({"errors": ["no simulator"], "values": []}))
    assert ios_test_report.bundle_tests(broken) == []
    assert ios_test_report.bundle_tests(tmp_path / "missing.json") == []
    results = {"B/testFine()": "Passed"}
    lines, ok = ios_test_report.report(_summary(results), _tree(results), [], [])
    assert not ok
    assert "couldn't be listed" in "\n".join(lines)


def test_a_clean_run_with_an_empty_list_passes_and_an_empty_run_does_not() -> None:
    assert _run({"B/testFine()": "Passed"}, [])[1]
    assert not _run({}, [])[1]


def test_the_list_reads_comments_and_refuses_duplicates(tmp_path) -> None:
    listed = tmp_path / "known.txt"
    listed.write_text("# header\nA/testOld()  # flaky keychain\n\nA/testOld()\n")
    known = ios_test_report.read_known(listed)
    assert known == ["A/testOld()", "A/testOld()"]
    text, ok = _run({"A/testOld()": "Failed"}, known)
    assert not ok and "Listed twice: A/testOld()" in text


def test_the_ios_lane_reports_through_the_script_and_the_list_exists() -> None:
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ios-tests.yml").read_text())["jobs"]
    step = next(
        s
        for s in jobs["unit-tests"]["steps"]
        if s.get("name") == "Check the test counts and summarise"
    )
    assert "scripts/ios_test_report.py" in step["run"] and "known-test-failures.txt" in step["run"]
    assert "bundle-tests.json" in step["run"]
    assert (ROOT / "ios" / "known-test-failures.txt").is_file()


@pytest.mark.parametrize(
    ("first_run", "recovered", "crashed", "report", "passes"),
    [
        (0, False, False, 0, True),
        # One stalled test that passed on its second run: the report clears it, so the job is green.
        (65, True, False, 0, True),
        (65, True, False, 1, False),
        (65, False, False, 1, False),
        # A crash whose cut-off tests passed in the second run, or a failure no test result shows.
        (65, False, True, 0, False),
        (65, False, False, 0, False),
        # The same crash beside a stalled test.
        (65, True, True, 0, False),
    ],
)
def test_the_summary_step_decides_the_ios_lane(
    tmp_path, first_run, recovered, crashed, report, passes
) -> None:
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ios-tests.yml").read_text())["jobs"]
    steps = {s.get("name"): s for s in jobs["unit-tests"]["steps"]}
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "xcodebuild": f"cat {tmp_path}/run.log; exit {first_run}",
        "xcrun": f"cat {tmp_path}/tree.json",
        # The report's own verdict is stubbed; the look at the log is the real one.
        "python3": f"""case "$3" in
          --unexplained-stops) exec {sys.executable} -I {ROOT}/scripts/ios_test_report.py "$3" "$4" "$5" "$6" ;;
        esac
        cat {tmp_path}/report.md; exit {report}""",
        "pgrep": "exit 1",
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    (tmp_path / "UnitTests.xcresult").mkdir()
    first = {"A/testStalled()": "Failed", "B/testFine()": "Passed"}
    again = {"A/testStalled()": "Passed"}
    tree = _with_messages(first, {"A/testStalled()": [TIME_LIMIT if recovered else "crashed"]})
    (tmp_path / "tree.json").write_text(json.dumps(tree))
    (tmp_path / "run.log").write_text(
        _log(
            ("A/testStalled()", "failed", 1),
            ("B/testFine()", "passed", 2),
            ("B/testLast()", "passed", 3 if crashed else 2),
        )
    )
    lines, _ = ios_test_report.report(
        _summary(first),
        tree,
        [],
        [f"DossierMDTests/{name}" for name in first],
        (_summary(again), _tree(again)),
    )
    (tmp_path / "report.md").write_text("\n".join(lines))
    (tmp_path / "left-out.txt").write_text("DossierMDTests/A/testStalled\n")
    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "RUNNER_TEMP": str(tmp_path),
        "SIMULATOR_UDID": "test",
    }

    def run(step: str) -> int:
        script = ["bash", "-e", "-c", steps[step]["run"]]
        return subprocess.run(  # noqa: S603 — the workflow's own step, with stubbed tools
            script, cwd=tmp_path, env=env, check=False, stdout=subprocess.DEVNULL
        ).returncode

    # A failure here would fail the job whatever the second run says.
    assert run("Unit tests + coverage") == 0
    assert (run("Check the test counts and summarise") == 0) is passes
