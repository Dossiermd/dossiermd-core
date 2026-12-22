"""Workflow and image guards: Android SDK setup and the API image's operator-security marker."""

import re
from pathlib import Path

import yaml

_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def test_setup_android_never_requests_the_retired_tools_package():
    """The action's default `packages` is `tools platform-tools`, and sdkmanager exits 1
    on the retired `tools`. Every setup-android step names its packages, without `tools`."""
    found = []
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        for job_id, job in yaml.safe_load(path.read_text())["jobs"].items():
            for step in job.get("steps") or []:
                uses = str(step.get("uses", ""))
                if not uses.startswith("android-actions/setup-android@"):
                    continue
                found.append(f"{path.name}::{job_id}")
                assert re.fullmatch(r"[0-9a-f]{40}", uses.split("@", 1)[1]), uses
                packages = (step.get("with") or {}).get("packages")
                assert isinstance(packages, str) and packages.strip(), found[-1]
                assert "tools" not in packages.split(), found[-1]
    # Never vacuous: the Android test gate is checked.
    for job in ("lint", "assemble", "test", "coverage"):
        assert f"android.yml::{job}" in found, found


def test_api_image_carries_the_operator_security_marker():
    dockerfile = (_WORKFLOWS.parents[1] / "Dockerfile").read_text()
    # The default (last) target is the api stage itself, named at the end of the file.
    assert dockerfile.rsplit("\nFROM ", 1)[1].strip() == "api"
    api_stage = dockerfile.split(" AS api\n", 1)[1].split("\nFROM ", 1)[0]
    assert 'LABEL org.dossiermd.operator-security="1"' in api_stage
