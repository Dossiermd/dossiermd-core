"""The Android lane's unit tests run split across parallel jobs (android.yml, app/build.gradle.kts).

A shard count that differs between the matrix and the Gradle property would skip or repeat a
slice of the suite and still pass, so the two are pinned together here.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "android.yml").read_text())


def _step(job: str, name: str) -> dict:
    return next(s for s in WORKFLOW["jobs"][job]["steps"] if s.get("name") == name)


def test_every_shard_runs_and_the_count_matches_the_matrix() -> None:
    shards = WORKFLOW["jobs"]["test"]["strategy"]["matrix"]["shard"]
    run = _step("test", "Unit test + screenshot verify (debug)")["run"]
    (count,) = re.findall(r"-Pdm\.testShard=\$SHARD/(\d+)", run)
    assert shards == list(range(1, int(count) + 1))
    assert WORKFLOW["jobs"]["test"]["strategy"]["fail-fast"] is False


def test_the_shard_filter_exists_in_the_app_build() -> None:
    build = (ROOT / "android" / "app" / "build.gradle.kts").read_text()
    assert 'providers.gradleProperty("dm.testShard")' in build


def test_the_coverage_report_merges_every_shard_without_rerunning_tests() -> None:
    upload = _step("test", "Upload coverage data")
    assert upload["with"]["name"] == "android-coverage-data-${{ matrix.shard }}"
    assert "if" not in upload
    coverage = WORKFLOW["jobs"]["coverage"]
    assert coverage["needs"] == "test"
    patterns = [
        s["with"].get("pattern")
        for s in coverage["steps"]
        if "download-artifact" in s.get("uses", "")
    ]
    assert "android-coverage-data-*" in patterns
    report = _step("coverage", "Coverage report (debug)")["run"]
    assert (
        "-x :app:testDebugUnitTest -x :wear:testDebugUnitTest -x :operator:testDebugUnitTest"
        in report
    )


def test_every_gradle_run_but_the_tests_uses_the_build_cache() -> None:
    runs = [
        line.strip()
        for job in WORKFLOW["jobs"].values()
        for step in job["steps"]
        for line in step.get("run", "").splitlines()
        if line.strip().startswith("./gradlew")
    ]
    assert len(runs) == 6
    # A test reads files its task does not declare (the web twins, fonts), so a cached pass could
    # survive a change to the file it checks: the test run never reads or writes the build cache.
    test_runs = [run for run in runs if "-Pdm.testShard=" in run]
    assert len(test_runs) == 1 and "--build-cache" not in test_runs[0]
    assert all("--build-cache" in run for run in runs if run not in test_runs), runs


def test_the_cache_warmer_resolves_what_the_tests_and_the_report_need() -> None:
    """Pull request jobs never save the Gradle cache, so what the warmer leaves out every shard
    downloads again, until Maven Central answers 429 (it did, for the JaCoCo agent)."""
    warm = yaml.safe_load((ROOT / ".github" / "workflows" / "cache-warm.yml").read_text())
    resolved = {
        task
        for step in warm["jobs"]["android"]["steps"]
        for line in step.get("run", "").splitlines()
        if "gradlew" in line and "--dry-run" in line
        for task in line.split()
    }
    needed = {"verifyRoborazziDebug": "test", "createDebugUnitTestCoverageReport": "coverage"}
    for task, job in needed.items():
        runs = "\n".join(step.get("run", "") for step in WORKFLOW["jobs"][job]["steps"])
        assert task in runs, f"android.yml's {job} job no longer runs {task}"
        assert task in resolved, f"cache-warm.yml does not resolve {task}"


def test_every_gradle_job_takes_the_extension_tree() -> None:
    """The operator app compiles the tree's pages, so a change here that breaks them fails the lane."""
    for name, job in WORKFLOW["jobs"].items():
        runs = [step.get("run", "") for step in job["steps"]]
        gradle = [index for index, run in enumerate(runs) if "./gradlew" in run]
        if gradle:
            load = runs.index("python3 scripts/load_extension_env.py")
            assert load < gradle[0], name
