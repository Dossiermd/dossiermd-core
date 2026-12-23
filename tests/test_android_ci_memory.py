"""The Android gate must fit a GitHub-hosted runner's memory.

One Gradle run held Gradle (4 GB), the Kotlin compile daemon (4 GB) and a 4 GB test JVM at once,
and hosted runners were shut down mid-test. GitHub-hosted Linux runners have 16 GB on a public
repository and 8 GB on a private one. Lint and assemble have jobs of their own, each test shard
compiles and tests in separate Gradle runs, and the test JVM is capped at 3 GB.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _gradle_runs(job: str, step_name: str) -> list[str]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "android.yml").read_text())
    step = next(s for s in workflow["jobs"][job]["steps"] if s.get("name", "") == step_name)
    return [
        line.strip() for line in step["run"].splitlines() if line.strip().startswith("./gradlew")
    ]


def test_the_test_shards_compile_and_test_in_separate_gradle_runs() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "android.yml").read_text())
    step = next(
        s
        for s in workflow["jobs"]["test"]["steps"]
        if s.get("name") == "Unit test + screenshot verify (debug)"
    )
    runs = _gradle_runs("test", "Unit test + screenshot verify (debug)")
    assert all("--no-daemon" in run for run in runs)
    compile_run, test_run = runs
    assert compile_run.endswith(" $compile") and test_run.endswith(" $tasks")
    assigned = {"compile": "", "tasks": ""}
    for line in step["run"].splitlines():
        name, _, value = line.strip().partition("=")
        if name in assigned:
            assigned[name] += value
    assert "compileDebugUnitTestKotlin" in assigned["compile"]
    assert "verifyRoborazziDebug" in assigned["tasks"]
    # Nothing that compiles or lints shares the test run's memory.
    for task in ("lintDebug", "assembleDebug", "compileDebugUnitTestKotlin"):
        assert task not in test_run + assigned["tasks"]


def test_lint_and_assemble_run_in_their_own_jobs() -> None:
    assert _gradle_runs("lint", "Lint (debug)") == ["./gradlew --no-daemon --build-cache lintDebug"]
    assert _gradle_runs("assemble", "Assemble (debug and release)") == [
        "./gradlew --no-daemon --build-cache assembleDebug",
        "./gradlew --no-daemon --build-cache assembleRelease",
    ]


def test_every_unit_test_jvm_is_capped_at_three_gigabytes() -> None:
    build = (ROOT / "android" / "app" / "build.gradle.kts").read_text()
    assert re.findall(r"it\.maxHeapSize = (.+)", build) == ['"3g"']
