"""The clinical correctness check is wired so it cannot pass vacuously."""

from __future__ import annotations

import uuid
from pathlib import Path

import yaml

from tests.test_measurement_summary import rclient as rclient

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/clinical-correctness-gate.yml"
SCRIPT = ROOT / "scripts/check_clinical_gate.sh"
CHECK_NAME = "Clinical correctness (mixed units across outputs)"
PINNED = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-node": "949feb2413d6458794dcd2491c4babbbce0c15c1",
    "actions/setup-python": "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",  # v7.1.0
    "astral-sh/setup-uv": "36300bab3f61b84e19f32b6bd26b7897f3c7e951",  # v10.4.2
}


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def test_runs_on_every_ready_pull_request_with_no_path_filter():
    on = _workflow()[True]  # YAML 1.1 reads the bare `on` key as True
    assert "workflow_call" in on and "workflow_dispatch" in on
    # ci.yml calls it on every ready pull request, with no path filter and no `changes` gate.
    ci = yaml.safe_load((WORKFLOW.parent / "ci.yml").read_text())
    assert ci[True]["pull_request"]["types"] == [
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    ]
    assert "paths" not in ci[True]["pull_request"]
    (caller,) = [
        job
        for job in ci["jobs"].values()
        if job.get("uses") == "./.github/workflows/clinical-correctness-gate.yml"
    ]
    assert caller["if"] == "github.event_name != 'pull_request' || !github.event.pull_request.draft"
    assert "needs" not in caller


def test_one_named_job_skips_only_drafts():
    jobs = _workflow()["jobs"]
    assert list(jobs) == ["clinical"]
    job = jobs["clinical"]
    assert job["name"] == CHECK_NAME
    assert "if" not in job


def test_no_bypass_and_pinned_actions():
    text = WORKFLOW.read_text()
    for bypass in ("continue-on-error", "|| true", "test.skip", "--exitfirst=0", "if: always()"):
        assert bypass not in text
    for step in _workflow()["jobs"]["clinical"]["steps"]:
        if "uses" in step:
            action, _, ref = step["uses"].partition("@")
            assert PINNED[action] == ref, step["uses"]


def test_inventory_runs_before_the_output_matrix_and_the_viewer():
    names = [s.get("name", s.get("uses", "")) for s in _workflow()["jobs"]["clinical"]["steps"]]
    runs = [s.get("run", "") for s in _workflow()["jobs"]["clinical"]["steps"]]
    inventory = next(i for i, r in enumerate(runs) if "test_clinical_consumer_inventory.py" in r)
    strict = next(i for i, r in enumerate(runs) if "scripts/clinical_consumer_inventory.py" in r)
    matrix = next(i for i, r in enumerate(runs) if "tests/test_clinical_correctness.py" in r)
    viewer = next(i for i, r in enumerate(runs) if "src/data/measurementSummary.test.ts" in r)
    assert inventory < strict < matrix < viewer, names
    assert "tests/test_measurement_policy_export.py" in runs[matrix]


BROWSER_WORKFLOW = ROOT / ".github/workflows/clinical-browser-gate.yml"
BROWSER_SCRIPT = ROOT / ".github/scripts/clinical-browser-gate.sh"
E2E = ROOT / "web/e2e"


def test_the_pr_job_announces_that_the_browser_gate_is_dispatch_only():
    runs = "\n".join(s.get("run", "") for s in _workflow()["jobs"]["clinical"]["steps"])
    assert "clinical-browser-gate.yml" in runs and "workflow_dispatch only" in runs


def test_the_browser_gate_is_dispatch_only_pinned_and_runs_the_whole_runner():
    workflow = yaml.safe_load(BROWSER_WORKFLOW.read_text())
    # Until its first green run it must not be a pull_request check (tracked as an issue).
    assert workflow[True] == {"workflow_dispatch": {}}
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["name"] == "Clinical correctness (real-stack browser)"
    pinned = {**PINNED, "actions/upload-artifact": "cf430e030ddbb5b0abf93d22962f4752f3646cd9"}
    for step in job["steps"]:
        if "uses" in step:
            action, _, ref = step["uses"].partition("@")
            assert pinned[action] == ref, step["uses"]
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "uv sync --locked" in runs
    assert "bash .github/scripts/clinical-browser-gate.sh" in runs
    text = BROWSER_WORKFLOW.read_text()
    for bypass in ("continue-on-error", "|| true", "test.skip"):
        assert bypass not in text


def test_the_browser_runner_uses_the_isolated_stack_and_every_required_suite():
    text = BROWSER_SCRIPT.read_text()
    assert text.startswith("#!/usr/bin/env bash\n") and "set -euo pipefail" in text
    assert "E2E_CLINICAL_PROJECT=dossiermd-clinical" in text
    assert "web/e2e/docker-compose.clinical.yml" in text
    assert "Refusing to run: .env exists" in text and "down --volumes" in text
    assert "VITE_API_URL=http://localhost:27400" in text and "--port 27401" in text
    # Order: emitted archives → discovery → the journey (downloads live archives) → the viewer.
    order = [
        text.index("-k real_archives"),
        text.index("--list --project=clinical-correctness"),
        text.index("--trace=off --project=clinical-correctness"),
        text.index("npm --prefix viewer run e2e:clinical"),
    ]
    assert order == sorted(order)
    for bypass in ("|| true", "continue-on-error", "--pass-with-no-tests"):
        assert bypass not in text


def test_the_isolated_stack_stays_on_loopback_and_wipes_only_a_temp_archive_root():
    # Compose's `!override` tag is not plain YAML, so the published port is checked as text.
    compose = (E2E / "docker-compose.clinical.yml").read_text()
    assert '- "127.0.0.1:27400:8000"' in compose and '- "27400:8000"' not in compose
    text = BROWSER_SCRIPT.read_text()
    assert "clinical-browser-gate.yml" in text.splitlines()[2]  # the workflow that calls it
    guard, wipe = (
        text.index('case "$DM_CLINICAL_ARCHIVE_DIR" in'),
        text.index('rm -rf "$DM_CLINICAL_ARCHIVE_DIR"'),
    )
    assert guard < wipe
    assert (
        "/tmp/?*" in text  # noqa: S108 - asserting the guard's pattern, not using a temp path
        and '${RUNNER_TEMP:-/nonexistent}"/?*' in text
        and "*..* | *//*" in text
    )


def test_playwright_discovers_the_root_clinical_spec_only_in_its_own_project():
    config = (E2E / "playwright.config.ts").read_text()
    assert 'testDir: "."' in config
    assert 'testMatch: ["tests/**/*.spec.ts", clinicalSpec]' in config
    assert 'const clinicalSpec = "clinical-correctness.spec.ts"' in config
    # The portability journeys and the clinical spec are never also in "chromium".
    assert 'const portabilitySpecs = ["**/your-data-plan.spec.ts",' in config
    assert "...portabilitySpecs, `**/${clinicalSpec}`]" in config
    assert 'name: "clinical-correctness",\n      testMatch: clinicalSpec,' in config
    assert "http://localhost:27401" in config
    discovery = (E2E / "project-discovery.test.cjs").read_text()
    assert '["clinical-correctness.spec.ts"]' in discovery
    assert (E2E / "clinical-correctness.spec.ts").is_file()


def test_the_viewer_real_archive_suite_has_its_own_config_and_fails_on_missing_archives():
    viewer = ROOT / "viewer"
    assert (
        'testIgnore: "**/clinical-archives.spec.ts"'
        in (viewer / "playwright.config.ts").read_text()
    )
    clinical = (viewer / "playwright.clinical.config.ts").read_text()
    assert 'testMatch: "clinical-archives.spec.ts"' in clinical and "globalSetup:" not in clinical
    assert (
        '"e2e:clinical": "playwright test -c playwright.clinical.config.ts"'
        in (viewer / "package.json").read_text()
    )
    spec = (viewer / "e2e/clinical-archives.spec.ts").read_text()
    assert '["rows", "packed", "live-rows", "live-packed"]' in spec
    assert "Required clinical archive is missing" in spec and "test.skip" not in spec


def _load(name: str, monkeypatch, *, stack: bool = True):
    import importlib.util
    import sys

    if stack:
        monkeypatch.setenv("DM_CLINICAL_TEST_STACK", "1")
    else:
        monkeypatch.delenv("DM_CLINICAL_TEST_STACK", raising=False)
    monkeypatch.setenv(
        "DM_CLINICAL_FIXTURE", str(ROOT / "tests/fixtures/clinical_correctness.json")
    )
    # The stack runs both scripts from /srv, side by side: `clinical_server` imports
    # `clinical_seed` as a top-level module, so the e2e folder is on the path as /srv is there.
    monkeypatch.syspath_prepend(str(E2E))
    spec = importlib.util.spec_from_file_location(f"_clinical_{name}", E2E / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_the_clinical_server_refuses_outside_the_test_stack(monkeypatch):
    import pytest

    with pytest.raises(RuntimeError, match="test-only"):
        _load("clinical_server", monkeypatch, stack=False)


async def test_the_clinical_server_pins_only_the_report_hub_and_archive_clocks(monkeypatch):
    import datetime as dt

    from app.api import data, hubs
    from app.main import app
    from app.services import report_share

    seen: dict = {}

    async def fake_build(*args, **kwargs):
        seen.update(kwargs)
        return "spool", "name.zip"

    # monkeypatch restores every seam the module replaces when the test ends.
    monkeypatch.setattr(report_share, "_now", report_share._now)
    monkeypatch.setattr(hubs, "_now", hubs._now)
    monkeypatch.setattr(data, "build_portable_archive", fake_build)
    server = _load("clinical_server", monkeypatch)
    as_of = dt.datetime(2026, 10, 16, 9, 1, tzinfo=dt.UTC)
    assert server.AS_OF == as_of
    assert report_share._now() == as_of and hubs._now() == as_of
    assert await data.build_portable_archive("s", "f", "p", member_ids=None) == (
        "spool",
        "name.zip",
    )
    assert seen == {"member_ids": None, "now": as_of}
    assert server.app is app


async def test_the_seed_cli_refuses_without_the_stack_flag(monkeypatch):
    seed = _load("clinical_seed", monkeypatch, stack=False)
    assert (
        seed.main(
            [
                "--family-id",
                "00000000-0000-0000-0000-000000000000",
                "--member-id",
                "00000000-0000-0000-0000-000000000000",
            ]
        )
        == 2
    )


def _vault_grant(token: str, family) -> dict:
    """A grant sealed exactly as the e2e process's ``grantHeaders`` seals one for the CLI.

    The test family is server-custody (``legacy_kms``), so the bundle's key is never used for
    plaintext; the grant itself still goes through the real seal and the seed's real open
    (epoch keyring, bearer binding, method/path binding, family check).
    """
    import os
    import time

    from app.security.grant_context import EPOCH_STORE
    from app.security.vault_grant import VaultKeyBundle, seal_vault_grant

    path = f"/families/{family}/measurements"
    header = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(
            family_id=uuid.UUID(str(family)),
            key_epoch=1,
            dk_standard=bytearray(os.urandom(32)),
            priv_vault_seed=None,
        ),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    return {
        "authorization": f"Bearer {token}",
        "x-vault-grant": header,
        "method": "GET",
        "path": path,
    }


async def test_the_seed_cli_packs_and_adds_the_invalid_original_through_real_writers(
    rclient, monkeypatch
):
    import argparse

    import pytest

    from tests.test_clinical_correctness import CLINICAL_BOUNDS, FIXTURE, seed_clinical_readings
    from tests.test_measurement_summary import _auth, _ctx

    seed = _load("clinical_seed", monkeypatch)
    token, family, member = await _ctx(rclient, "clinical-seed@example.com")
    ids = await seed_clinical_readings(rclient, token, family, member)
    args = argparse.Namespace(
        family_id=str(family),
        member_id=str(member),
        packed=True,
        legacy_invalid=True,
        enable_hub_builder=True,
    )
    grant = _vault_grant(token, family)
    # Wrong account zone: refused before any write.
    with pytest.raises(seed.SeedRefused, match="zone"):
        await seed.seed(args, grant)
    zone = await rclient.patch("/me", headers=_auth(token), json={"timezone": FIXTURE["timezone"]})
    assert zone.status_code == 200
    # No grant, or one sealed for another family: refused before any key is opened.
    with pytest.raises(seed.SeedRefused, match="vault grant"):
        await seed.seed(args, None)
    with pytest.raises(seed.SeedRefused, match="not for this family"):
        await seed.seed(args, _vault_grant(token, uuid.uuid4()))
    await seed.seed(args, grant)
    rows = await rclient.get(
        f"/families/{family}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, "metric_type": "blood_glucose", **CLINICAL_BOUNDS},
    )
    s = rows.json()[0]
    assert (s["n"], s["n_total"]) == (5, 6)
    assert s["mean"] == pytest.approx(7.58)
    # Packed: no row-form originals remain, so a second run is refused (not the five rows).
    with pytest.raises(seed.SeedRefused, match="five fixture observations"):
        await seed.seed(args, grant)
    assert len(ids) == 5

    from sqlalchemy import select

    from app import db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
    assert flag is not None and flag.default_enabled is True


def test_strict_owner_script_fails_closed():
    text = SCRIPT.read_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert "scripts/clinical_consumer_inventory.py" in text
    assert "web/e2e/clinical-correctness.spec.ts" in text and "fail " in text
    assert "--tests" not in text  # Android runs full and unfiltered
    assert "pip install" not in text and "npm ci" not in text.replace("(npm ci in", "")
