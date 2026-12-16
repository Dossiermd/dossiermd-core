"""The Android gate must fit a GitHub-hosted runner's memory.

One Gradle run held Gradle (4 GB), the Kotlin compile daemon (4 GB) and a 4 GB test JVM at once,
and hosted runners were shut down mid-test. GitHub-hosted Linux runners have 16 GB on a public
repository and 8 GB on a private one. The step runs its phases one after another, and the test JVM is capped at 3 GB.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _gradle_runs() -> list[str]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "android.yml").read_text())
    step = next(
        s
        for s in workflow["jobs"]["android"]["steps"]
        if s.get("name", "").startswith("Lint, unit test")
    )
    return [
        line.strip() for line in step["run"].splitlines() if line.strip().startswith("./gradlew")
    ]


def test_the_android_step_runs_compile_and_tests_as_separate_gradle_runs() -> None:
    runs = _gradle_runs()
    assert all("--no-daemon" in run for run in runs)
    test_run = next(run for run in runs if "createDebugUnitTestCoverageReport" in run)
    # Nothing that compiles or lints shares the test run's memory.
    for task in ("lintDebug", "assembleDebug", "compileDebugUnitTestKotlin"):
        assert task not in test_run
        assert any(task in run for run in runs if run != test_run)
    assert runs.index(test_run) == len(runs) - 1


def test_every_unit_test_jvm_is_capped_at_three_gigabytes() -> None:
    build = (ROOT / "android" / "app" / "build.gradle.kts").read_text()
    assert re.findall(r"it\.maxHeapSize = (.+)", build) == ['"3g"']
