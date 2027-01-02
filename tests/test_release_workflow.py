"""The release workflow: what a v* tag publishes, in what order, and what a dry run does not do.

publish-release.yml builds every image of ``scan_images.BUILT`` for two architectures, scans each by its
pushed digest, signs one multi-architecture index per image and the release map, and only then
adds version tags and publishes the GitHub release (ADR-0069).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github/workflows/publish-release.yml"

sys.path.insert(0, str(REPO / "scripts"))
import scan_images  # noqa: E402

PUBLISH = "needs.verify.outputs.publish == 'true'"


def _doc() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _index(steps: list[dict], text: str) -> int:
    return next(i for i, step in enumerate(steps) if text in step.get("run", ""))


def test_a_tag_publishes_and_a_manual_run_is_a_dry_run() -> None:
    doc = _doc()
    assert doc[True] == {"push": {"tags": ["v*"]}, "workflow_dispatch": {}}
    mode = doc["jobs"]["verify"]["steps"][1]["run"]
    assert '"$GITHUB_EVENT_NAME" = push' in mode
    assert '"$REPO" = Dossiermd/dossiermd-core' in mode
    assert doc["jobs"]["publish"]["if"] == PUBLISH


def test_nothing_is_published_until_the_android_release_app_was_walked() -> None:
    jobs = _doc()["jobs"]
    assert jobs["walk"]["uses"] == "./.github/workflows/android-walk.yml"
    assert "if" not in jobs["walk"]
    assert jobs["walk"]["permissions"] == {"contents": "read"}
    # With no always() or failure() in its condition, publish is skipped when the walk fails.
    assert "walk" in jobs["publish"]["needs"]


def test_the_version_files_are_checked_before_anything_is_built() -> None:
    steps = _doc()["jobs"]["verify"]["steps"]
    guard = _index(steps, "merge-base --is-ancestor")
    check = _index(steps, "scripts/release_version.py check")
    assert guard < check
    assert steps[check]["if"] == "steps.mode.outputs.publish == 'true'"


def test_every_built_image_is_released_on_both_architectures() -> None:
    build = _doc()["jobs"]["build"]
    assert build["strategy"]["matrix"]["image"] == sorted(scan_images.BUILT)
    assert build["strategy"]["matrix"]["arch"] == ["amd64", "arm64"]
    assert "ubuntu-24.04-arm" in build["runs-on"]


def test_a_dry_run_pushes_nothing() -> None:
    for step in _doc()["jobs"]["build"]["steps"]:
        uses = step.get("uses", "")
        if uses.startswith(("docker/", "actions/upload-artifact")):
            assert step["if"] == PUBLISH, uses
        elif "--built" in step.get("run", ""):
            assert step["if"] == "needs.verify.outputs.publish != 'true'"


def test_an_image_is_pushed_by_digest_with_an_sbom_and_scanned_before_it_is_signed() -> None:
    steps = _doc()["jobs"]["build"]["steps"]
    build = next(step for step in steps if step.get("uses", "").startswith("docker/build-push"))
    assert "push-by-digest=true" in build["with"]["outputs"]
    assert "tags" not in build["with"]
    assert build["with"]["sbom"] is True
    assert build["with"]["provenance"] == "mode=max"
    scan = steps[_index(steps, "--release-json")]
    assert scan["if"] == PUBLISH
    # Each leg reads its own architecture from the pushed index, never Trivy's amd64 default.
    assert '--platform "linux/$ARCH"' in scan["run"]
    assert not any("cosign" in step.get("run", "") for step in steps)


def test_version_tags_come_only_after_every_signature_is_verified() -> None:
    steps = _doc()["jobs"]["publish"]["steps"]
    sign = _index(steps, "cosign sign --yes")
    blob = _index(steps, "cosign sign-blob")
    verify = _index(steps, "cosign verify ")
    tags = _index(steps, 'tags=("$VERSION")')
    release = _index(steps, "gh release create")
    assert sign < blob < verify < tags < release
    # Before the version tags, an index is named only by its commit tag.
    assert ':sha-$GITHUB_SHA"' in steps[sign]["run"]
    assert re.search(r"--certificate-identity \"\$signer\"", steps[verify]["run"])


def test_every_action_is_pinned_and_no_checkout_keeps_a_credential() -> None:
    for job in _doc()["jobs"].values():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
            if str(uses).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


def test_each_job_holds_only_the_token_scopes_it_needs() -> None:
    doc = _doc()
    assert doc["permissions"] == {}
    jobs = doc["jobs"]
    assert jobs["verify"]["permissions"] == {"contents": "read"}
    assert jobs["build"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["publish"]["permissions"] == {
        "contents": "write",
        "packages": "write",
        "id-token": "write",
    }
