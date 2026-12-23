"""scripts/report_junit_flakes.py and the Android retry wiring: retries are reported, never hidden."""

from __future__ import annotations

from pathlib import Path

import yaml

from scripts.report_junit_flakes import classify, main, outcomes

ROOT = Path(__file__).resolve().parent.parent

REPORT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.dossiermd.ui.CalendarAdaptiveTest" tests="5">
  <testcase name="selectedDay" classname="com.dossiermd.ui.CalendarAdaptiveTest">
    <failure message="ComposeTimeoutException">trace</failure>
  </testcase>
  <testcase name="selectedDay" classname="com.dossiermd.ui.CalendarAdaptiveTest"/>
  <testcase name="broken" classname="com.dossiermd.ui.CalendarAdaptiveTest">
    <failure message="AssertionError">trace</failure>
  </testcase>
  <testcase name="broken" classname="com.dossiermd.ui.CalendarAdaptiveTest">
    <error message="AssertionError">trace</error>
  </testcase>
  <testcase name="steady" classname="com.dossiermd.ui.CalendarAdaptiveTest"/>
  <testcase name="ignored" classname="com.dossiermd.ui.CalendarAdaptiveTest"><skipped/></testcase>
</testsuite>
"""


def test_a_retried_pass_is_flaky_and_a_double_failure_is_not(tmp_path):
    (tmp_path / "debug").mkdir()
    (tmp_path / "debug" / "TEST-x.xml").write_text(REPORT)
    (tmp_path / "debug" / "broken.xml").write_text("<testsuite><testcase")
    flaky, twice = classify(outcomes([tmp_path]))
    assert flaky == ["com.dossiermd.ui.CalendarAdaptiveTest > selectedDay"]
    assert twice == ["com.dossiermd.ui.CalendarAdaptiveTest > broken"]


def test_the_report_is_an_annotation_and_a_summary(tmp_path, monkeypatch, capsys):
    (tmp_path / "TEST-x.xml").write_text(REPORT)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "::warning title=Flaky test::com.dossiermd.ui.CalendarAdaptiveTest > selectedDay" in out
    assert "Flaky tests" in summary.read_text() and "Failed twice" in summary.read_text()


def test_android_retries_once_on_ci_only_and_the_job_reports_them():
    for module in ("app", "wear", "operator"):
        build = (ROOT / "android" / module / "build.gradle.kts").read_text()
        assert "alias(libs.plugins.test.retry)" in build
        assert 'if (System.getenv("CI") != null)' in build
        assert "maxRetries.set(1)" in build and "maxFailures.set(25)" in build
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "android.yml").read_text())
    steps = workflow["jobs"]["test"]["steps"]
    gradle = next(s for s in steps if s.get("name", "").startswith("Unit test"))
    report = next(s for s in steps if s.get("name", "").startswith("Report flaky"))
    assert steps.index(report) == steps.index(gradle) + 1
    assert report["if"] == "always()"
    assert "python3 scripts/report_junit_flakes.py" in report["run"]
    assert "android/app/build/test-results" in report["run"]
    assert "android/wear/build/test-results" in report["run"]
    assert "android/operator/build/test-results" in report["run"]
