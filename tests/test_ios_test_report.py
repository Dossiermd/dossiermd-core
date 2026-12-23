"""scripts/ios_test_report.py: the iOS run is read against the known-failures list, never turned green by it."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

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


def test_left_out_prints_what_only_testing_takes(tmp_path, capsys) -> None:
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
    assert ios_test_report.main(["--left-out", str(results), str(bundle)]) == 0
    assert capsys.readouterr().out == "DossierMDTests/A/testPin\n"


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
