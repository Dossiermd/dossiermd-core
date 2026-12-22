"""The weekly scan of the container images docker-compose.yml pins.

image-scan.yml looks again every week at the images a self-hosted install pulls. These tests pin
the workflow's shape and run scripts/scan_images.py against a fake ``docker``.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github/workflows/image-scan.yml"
SCRIPT = REPO / "scripts/scan_images.py"

sys.path.insert(0, str(REPO / "scripts"))
import scan_images  # noqa: E402

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
OWN = scan_images.OWN_NAMESPACE
API = f"{OWN}dossiermd-api@{DIGEST_A}"
CLAMAV = f"docker.io/clamav/clamav@{DIGEST_B}"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def test_runs_weekly_and_by_hand_only() -> None:
    triggers = _workflow()[True]  # PyYAML reads `on:` as True
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert [entry["cron"] for entry in triggers["schedule"]] == ["30 5 * * 1"]


def test_token_scopes_are_the_least_each_job_needs() -> None:
    workflow = _workflow()
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    assert set(jobs) == {"pinned", "built"}
    assert jobs["pinned"]["permissions"] == {"contents": "read"}
    assert jobs["built"]["permissions"] == {"contents": "read"}
    for job in jobs.values():
        # Hosted only: Docker is needed and a registry credential is present.
        assert job["runs-on"] == "ubuntu-latest"
        assert "environment" not in job and "continue-on-error" not in job
        for step in job["steps"]:
            assert "continue-on-error" not in step and "if" not in step


def test_every_action_is_pinned_to_a_commit_and_checkout_keeps_no_credential() -> None:
    for line in WORKFLOW.read_text().splitlines():
        if re.match(r"\s*-?\s*uses:", line):
            assert re.search(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line), line
    for job in _workflow()["jobs"].values():
        checkout = job["steps"][0]
        assert checkout["uses"].startswith("actions/checkout@")
        assert checkout["with"] == {"persist-credentials": False}


def test_no_secret_beyond_the_run_token_and_no_untrusted_text_in_a_script() -> None:
    text = WORKFLOW.read_text()
    assert set(re.findall(r"secrets\.([A-Za-z_]+)", text)) <= {"GITHUB_TOKEN"}
    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            # Values reach a script through env, never by expansion into its text.
            assert "${{" not in step.get("run", ""), step.get("name")


def test_the_pinned_job_scans_the_compose_file() -> None:
    steps = _workflow()["jobs"]["pinned"]["steps"]
    assert len(steps) == 2
    assert steps[1]["run"] == (
        "python3 scripts/scan_images.py --compose docker-compose.yml "
        '--cache "$RUNNER_TEMP/trivy-cache"'
    )


def test_the_compose_job_scans_every_image_the_compose_file_runs() -> None:
    compose = (REPO / "docker-compose.yml").read_text()
    refs = [ref for _, ref in scan_images.compose_refs(compose)]
    assert len(refs) == len(set(refs)) >= 4
    for service in yaml.safe_load(compose)["services"].values():
        if "image" in service:
            assert service["image"] in refs


def test_the_self_host_setups_pin_only_images_the_weekly_scan_reads() -> None:
    # The scan reads docker-compose.yml alone, so a pin that differs here would go unscanned.
    refs = [ref for _, ref in scan_images.compose_refs((REPO / "docker-compose.yml").read_text())]
    for name in ("compose.selfhost.yml", "compose.quickstart.yml"):
        services = yaml.safe_load((REPO / name).read_text())["services"].values()
        pinned = [s["image"] for s in services if "@sha256:" in s.get("image", "")]
        assert set(pinned) <= set(refs), name
        # The rest are the project's own images; the quick start takes its pins by `extends`.
        assert all(
            s["image"].startswith("${DM_IMAGE_")
            for s in services
            if "image" in s and s["image"] not in pinned
        )


@pytest.mark.parametrize(
    "ref",
    [
        f"{OWN}dossiermd-api:latest",
        "ghcr.io/someone-else/dossiermd-api@" + DIGEST_A,
        "evil.example/x/y@" + DIGEST_A,
        "--privileged",
        f"-v=/:/host {OWN}dossiermd-api@" + DIGEST_A,
        API + " extra",
        API + "\n",
        None,
        {"ref": API},
    ],
)
def test_a_release_map_with_an_unexpected_reference_is_refused(ref) -> None:
    with pytest.raises(scan_images.ScanInputError):
        scan_images.release_refs(json.dumps({"components": {"api": ref}}).encode())


@pytest.mark.parametrize("raw", [b"", b"[]", b"{}", b'{"components": {}}', b'{"components": []}'])
def test_a_release_map_that_names_no_image_is_refused(raw) -> None:
    with pytest.raises(scan_images.ScanInputError):
        scan_images.release_refs(raw)


PINNED = "services:\n  cache:\n    image: redis:7-alpine@" + DIGEST_A + "\n"


@pytest.mark.parametrize(
    "line",
    [
        "    image: postgres:16",
        "    image: postgres:16  # the database",
        "  db: {image: 'postgres:16'}",
        "    image : postgres:16",
        '    "image": postgres:16',
        "    image:",
        "    image: ${DB_IMAGE}",
    ],
)
def test_a_compose_image_without_a_digest_is_refused(line) -> None:
    # Beside a pinned image too: an image line the reader cannot place is never skipped.
    for text in ("services:\n  db:\n" + line + "\n", PINNED + "  db:\n" + line + "\n"):
        with pytest.raises(scan_images.ScanInputError):
            scan_images.compose_refs(text)


def test_a_compose_file_without_images_is_refused_and_comments_are_not_images() -> None:
    with pytest.raises(scan_images.ScanInputError):
        scan_images.compose_refs("services: {}\n")
    pinned = "redis:7-alpine@" + DIGEST_A
    text = (
        "services:\n  # image: postgres:16 was the old pin\n  cache:\n"
        f"    image: {pinned}  # the cache\n    environment:\n      BASE_IMAGE: x\n"
    )
    assert scan_images.compose_refs(text) == [("redis:7-alpine", pinned)]


FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\\n")
plan = json.loads(os.environ["FAKE_PLAN"])
ref = argv[-1]
severity = argv[argv.index("--severity") + 1]
wanted = argv[argv.index("--exit-code") + 1]
outcome = plan.get(ref, "clean")
if outcome == "broken":
    sys.exit(1)
if outcome == "gate-broken" and severity == "CRITICAL":
    sys.exit(1)
if outcome in ("eol", "eol-critical") and "--exit-on-eol" in argv:
    sys.exit(int(argv[argv.index("--exit-on-eol") + 1]))
if outcome == "eol-critical" and severity == "CRITICAL":
    sys.exit(int(wanted))
if outcome == "critical" and severity == "CRITICAL":
    sys.exit(int(wanted))
sys.exit(0)
"""


def _run(
    tmp_path: Path,
    components: dict[str, str],
    plan: dict[str, str],
    compose: str = "",
    extra: tuple[str, ...] = (),
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    release = tmp_path / "release.json"
    release.write_text(json.dumps({"components": components}))
    source = ["--release-json", str(release)]
    if compose:
        (tmp_path / "compose.yml").write_text(compose)
        source = ["--compose", str(tmp_path / "compose.yml")]
    log = tmp_path / "docker.log"
    summary = tmp_path / "summary.md"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "FAKE_LOG": str(log),
        "FAKE_PLAN": json.dumps(plan),
        "GITHUB_STEP_SUMMARY": str(summary),
        # The script reads its namespace from the owner; give it the one OWN was built from.
        "GITHUB_REPOSITORY_OWNER": scan_images._OWNER,
    }
    result = subprocess.run(  # noqa: S603 — fixed argv, never a shell
        [
            sys.executable,
            str(SCRIPT),
            *source,
            "--cache",
            str(tmp_path / "cache"),
            *extra,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls, summary.read_text() if summary.exists() else ""


def test_clean_images_pass_and_each_is_reported_then_gated(tmp_path) -> None:
    result, calls, summary = _run(tmp_path, {"api": API, "clamav": CLAMAV}, {})
    assert result.returncode == 0, result.stdout
    assert len(calls) == 4
    for call in calls:
        assert call[:2] == ["run", "--rm"]
        assert scan_images.TRIVY in call
        after = call[call.index(scan_images.TRIVY) + 1 :]
        assert after[:4] == ["image", "--ignore-unfixed", "--scanners", "vuln"]
    report, gate = calls[0], calls[1]
    assert report[-1] == gate[-1] == API
    assert report[report.index("--severity") + 1] == "HIGH,CRITICAL"
    assert report[report.index("--exit-code") + 1] == "0"
    # Only the report pass asks about end of support, with a code of its own.
    assert report[report.index("--exit-on-eol") + 1] == "4"
    assert "--exit-on-eol" not in gate
    # The gate is the release build's: CRITICAL, with a fix available.
    assert gate[gate.index("--severity") + 1] == "CRITICAL"
    # 3, not 1: Trivy itself exits 1 when a scan fails, and the two must stay apart.
    assert gate[gate.index("--exit-code") + 1] == "3"
    # Reviewed exceptions apply to the gate only: the report still prints the finding.
    assert gate[gate.index("--ignorefile") + 1] == "/exceptions.yaml"
    assert f"{scan_images.EXCEPTIONS}:/exceptions.yaml:ro" in gate
    assert "--ignorefile" not in report
    for call in calls:
        # Trivy's own limit is 5 minutes; the multi-gigabyte images need longer.
        assert call[call.index("--timeout") + 1] == "25m"
        assert call[call.index("-v") + 1] == f"{tmp_path / 'cache'}:/root/.cache/trivy"
    assert "Images scanned: 2" in summary


def test_a_platform_is_asked_of_every_registry_scan(tmp_path) -> None:
    # Trivy reads a registry index as linux/amd64 by default, so an image pushed for arm64
    # alone could not be scanned (the v0.2.0 release run): each leg names its architecture.
    result, calls, _ = _run(
        tmp_path, {"api": API, "clamav": CLAMAV}, {}, extra=("--platform", "linux/arm64")
    )
    assert result.returncode == 0, result.stdout
    assert len(calls) == 4
    for call in calls:
        assert call[call.index("--platform") + 1] == "linux/arm64"
    (tmp_path / "plain").mkdir()
    _, plain, _ = _run(tmp_path / "plain", {"api": API}, {})
    assert all("--platform" not in call for call in plain)


def test_the_registry_credential_is_mounted_only_for_our_own_images(tmp_path) -> None:
    _, calls, _ = _run(tmp_path, {"api": API, "clamav": CLAMAV}, {})
    for call in calls:
        mounts = [call[i + 1] for i, arg in enumerate(call) if arg == "-v"]
        credential = [m for m in mounts if m.endswith(":/root/.docker:ro")]
        assert bool(credential) == call[-1].startswith(OWN), call


def test_a_critical_finding_fails_the_run_and_the_rest_are_still_scanned(tmp_path) -> None:
    result, calls, summary = _run(tmp_path, {"api": API, "clamav": CLAMAV}, {API: "critical"})
    assert result.returncode == 1
    assert "::error::api: a CRITICAL vulnerability with a fix available" in result.stdout
    assert {call[-1] for call in calls} == {API, CLAMAV}
    assert "With a CRITICAL finding that has a fix: api" in summary


def test_a_scan_that_cannot_run_fails_the_run(tmp_path) -> None:
    result, _, summary = _run(tmp_path, {"api": API}, {API: "broken"})
    assert result.returncode == 1
    assert "::error::api: the scan did not run to the end" in result.stdout
    assert "Scan could not run: api" in summary


def test_a_bad_image_list_fails_before_anything_is_started(tmp_path) -> None:
    result, calls, _ = _run(tmp_path, {"api": f"{OWN}dossiermd-api:latest"}, {})
    assert result.returncode == 1
    assert calls == []
    assert "::error::image scan:" in result.stdout


def test_a_gate_pass_that_cannot_run_is_an_error_not_a_finding(tmp_path) -> None:
    result, _, summary = _run(tmp_path, {"api": API}, {API: "gate-broken"})
    assert result.returncode == 1
    assert "::error::api: the scan did not run to the end" in result.stdout
    assert "With a CRITICAL finding that has a fix: none" in summary


def test_the_compose_mode_scans_each_pinned_image_once(tmp_path) -> None:
    redis = "redis:7-alpine@" + DIGEST_A
    node = "node:20-alpine@" + DIGEST_B
    compose = (
        "services:\n"
        f"  redis:\n    image: {redis}\n"
        f"  web:\n    image: {node}\n"
        f"  admin:\n    image: {node}\n"
        "  api:\n    build: .\n"
    )
    result, calls, summary = _run(tmp_path, {}, {node: "critical"}, compose=compose)
    assert result.returncode == 1
    assert [call[-1] for call in calls] == [redis, redis, node, node]
    assert not any(m.endswith(":/root/.docker:ro") for call in calls for m in call)
    assert "Images scanned: 2" in summary
    assert "With a CRITICAL finding that has a fix: node:20-alpine" in summary


def test_a_scan_that_outlives_the_backstop_is_stopped_and_counts_as_not_run(
    tmp_path, monkeypatch
) -> None:
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "run":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(scan_images.subprocess, "run", fake_run)
    assert scan_images.scan([("api", API)], tmp_path / "cache") == 1
    run, kill = calls
    assert kill == ["docker", "kill", run[run.index("--name") + 1]]


def test_the_jobs_have_a_time_limit() -> None:
    assert _workflow()["jobs"]["pinned"]["timeout-minutes"] == 60
    assert _workflow()["jobs"]["built"]["timeout-minutes"] == 90


def test_the_built_job_scans_every_image_the_repository_builds() -> None:
    job = _workflow()["jobs"]["built"]
    assert job["strategy"]["matrix"]["image"] == sorted(scan_images.BUILT)
    assert job["strategy"]["fail-fast"] is False
    assert job["steps"][-1]["run"] == (
        'python3 scripts/scan_images.py --built "$IMAGE" --cache "$RUNNER_TEMP/trivy-cache"'
    )
    dockerfiles = {dockerfile for dockerfile, _ in scan_images.BUILT.values()}
    for dockerfile in dockerfiles:
        assert (REPO / dockerfile).is_file(), dockerfile
    # Every image Compose builds, and every public Dockerfile, is scanned.
    for service in yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"].values():
        build = service.get("build")
        if build:
            assert (build if isinstance(build, str) else build.get("dockerfile", "Dockerfile")) in (
                dockerfiles | {"."}
            )
    found = {
        str(path.relative_to(REPO))
        for pattern in ("Dockerfile", "*/Dockerfile")
        for path in REPO.glob(pattern)
    }
    assert found <= dockerfiles


def test_the_built_mode_builds_saves_and_scans_the_archive(tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER_BUILD)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "FAKE_LOG": str(log),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    argv = [sys.executable, str(SCRIPT), "--built", "parser-runner", "--cache"]
    result = subprocess.run(  # noqa: S603 — fixed argv, never a shell
        [*argv, str(tmp_path / "cache")], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout
    build, save, report, gate = [json.loads(line) for line in log.read_text().splitlines()]
    assert build[:2] == ["build", "--pull"]
    assert build[build.index("--target") + 1] == "runtime"
    assert build[build.index("-f") + 1] == str(REPO / "deploy/parser-runner/Dockerfile")
    assert build[-1] == str(REPO)
    archive = tmp_path / "images" / "parser-runner.tar"
    assert save == ["save", "-o", str(archive), "dossiermd-scan-parser-runner:local"]
    for call in (report, gate):
        assert call[-2:] == ["--input", "/scan/parser-runner.tar"]
        assert f"{archive.parent}:/scan:ro" in call
        assert not any(m.endswith(":/root/.docker:ro") for m in call)


def test_an_image_that_does_not_build_fails_the_run_before_any_scan(tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\nexit 1\n")
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    result = subprocess.run(  # noqa: S603 — fixed argv, never a shell
        [sys.executable, str(SCRIPT), "--built", "kms", "--cache", str(tmp_path / "cache")],
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "::error::image scan: kms: the image did not build" in result.stdout


FAKE_DOCKER_BUILD = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\\n")
if argv[0] == "save":
    open(argv[argv.index("-o") + 1], "w").close()
sys.exit(0)
"""


def test_a_base_system_past_end_of_support_fails_the_run_and_the_gate_still_runs(tmp_path) -> None:
    # Such a system gets no more fixes, so "CRITICAL with a fix" could never trip for it.
    result, calls, summary = _run(tmp_path, {"api": API, "clamav": CLAMAV}, {API: "eol"})
    assert result.returncode == 1
    assert "::error::api: base system past end of support: move the pin" in result.stdout
    assert [call[-1] for call in calls] == [API, API, CLAMAV, CLAMAV]
    assert "Base system past end of support: api" in summary
    assert "With a CRITICAL finding that has a fix: none" in summary
    assert "Scan could not run: none" in summary


def test_an_unsupported_base_with_a_critical_finding_reports_both(tmp_path) -> None:
    result, _, summary = _run(tmp_path, {"api": API}, {API: "eol-critical"})
    assert result.returncode == 1
    assert "Base system past end of support: api" in summary
    assert "With a CRITICAL finding that has a fix: api" in summary


def test_own_namespace_follows_the_repository_owner():
    for owner, expected in ((None, "ghcr.io/example/"), ("ExampleOrg", "ghcr.io/exampleorg/")):
        env = {} if owner is None else {"GITHUB_REPOSITORY_OWNER": owner}
        code = (
            "import importlib.util, sys; "
            f"spec = importlib.util.spec_from_file_location('scan_images', {str(SCRIPT)!r}); "
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
            "print(m.OWN_NAMESPACE)"
        )
        out = subprocess.run(  # noqa: S603 — fixed argv, never a shell
            [sys.executable, "-c", code],
            env={"PATH": os.environ["PATH"], **env},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert out == expected
