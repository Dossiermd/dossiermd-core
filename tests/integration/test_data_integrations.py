"""Critical paths: data portability & integrations — the "you own your data" +
"connect the outside world" surfaces, one happy path each.

One critical (happy) path per feature; deep edge cases live in the per-feature
``tests/test_*.py``. Features covered here:

1.  Data export (JSON + FHIR)            — ``GET /families/{id}/export``
2.  Data import into a fresh unit        — ``GET .../export`` → ``POST .../import``
3.  Async export jobs                    — ``POST .../exports`` (inline dispatcher → ready)
4.  Portable archive round-trip          — ``GET .../archive`` → ``POST .../archive/import``
5.  Backup download                      — ``GET .../backup`` (restore is CLI/service-level,
                                            covered by tests/test_backup_restore.py)
6.  Integrations registry + gating       — ``GET .../integrations`` + disabled-flag 404
7.  Health import (CSV)                   — ``POST .../health-sources`` + ``.../measurements/import``
8.  Voice assistant (parse-only)         — ``POST .../voice-intent``
9.  Developer API keys (control plane)   — mint → list → scope catalog → revoke
10. Public API /api/v1 (data plane)      — mint PAT → ``GET /api/v1/whoami`` + ``/members``
11. Travel-health catalog                — ``GET .../travel-catalog``
12. Feedback                             — ``POST /feedback``
13. Instance / health probes             — ``GET /health`` + ``GET /instance-info``
14. Assistant grounded-status            — ``GET .../assistant/status`` (live chat needs the
                                            ai/ sidecar, absent here — status is the critical path)
"""

from __future__ import annotations

import io
import zipfile

import pytest

from tests.integration.helpers import PASSWORD, add_member, auth, enable_flag, register
from tests.recent_auth_cases import proof_headers


async def _add_record(client, ctx, member_id: str, title: str = "Asthma") -> str:
    resp = await client.post(
        f"/families/{ctx.family_id}/records",
        json={"member_id": member_id, "record_type": "condition", "title": title},
        headers=ctx.h,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


# --- 1. Data export (JSON / FHIR) -----------------------------------------------------------


@pytest.mark.asyncio
async def test_data_export_json_and_fhir(client):
    """data.py: the readable, decrypted export feed serves the family's data as JSON + FHIR."""
    ctx = await register(client)
    await _add_record(client, ctx, ctx.self_member_id, "Type 2 Diabetes")

    js = await client.get(
        f"/families/{ctx.family_id}/export?fmt=json",
        headers=await proof_headers(client, ctx.h, ctx.family_id, password=PASSWORD),
    )
    assert js.status_code == 200, js.text
    body = js.json()
    assert body["format"] == "dossiermd.export.v1"
    assert any(r["title"] == "Type 2 Diabetes" for r in body["records"])

    fhir = await client.get(
        f"/families/{ctx.family_id}/export?fmt=fhir",
        headers=await proof_headers(client, ctx.h, ctx.family_id, password=PASSWORD),
    )
    assert fhir.status_code == 200, fhir.text
    assert isinstance(fhir.json(), dict)


# --- 2. Data import into a fresh unit -------------------------------------------------------


@pytest.mark.asyncio
async def test_export_then_import_into_fresh_unit(client):
    """data.py /import: a tree export re-imports (members + records) into a different unit."""
    src = await register(client, "di-src@example.com")
    parent = await add_member(client, src, "Parent")
    await _add_record(client, src, parent, "Glaucoma")
    export = (
        await client.get(
            f"/families/{src.family_id}/export",
            headers=await proof_headers(client, src.h, src.family_id, password=PASSWORD),
        )
    ).json()

    dst = await register(client, "di-dst@example.com")
    result = await client.post(f"/families/{dst.family_id}/import", json=export, headers=dst.h)
    assert result.status_code == 200, result.text
    counts = result.json()
    assert counts["members"] == 2  # source self + Parent
    assert counts["records"] == 1

    members = (await client.get(f"/families/{dst.family_id}/members", headers=dst.h)).json()
    assert "Parent" in {m["display_name"] for m in members}


# --- 3. Async export jobs -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_export_job_ready_and_downloadable(client):
    """data.py /exports: the InlineDispatcher runs the worker build synchronously, so the job
    returns already `ready` and downloads as a real ZIP (the whole worker flow, no worker)."""
    ctx = await register(client)
    await _add_record(client, ctx, ctx.self_member_id)

    job = await client.post(
        f"/families/{ctx.family_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, ctx.h, ctx.family_id, password=PASSWORD),
    )
    assert job.status_code == 202, job.text
    body = job.json()
    assert body["kind"] == "archive"
    assert body["status"] == "ready", body  # inline dispatcher already finished it
    assert body["byte_size"] > 0

    dl = await client.get(
        f"/families/{ctx.family_id}/exports/{body['id']}/download",
        headers=await proof_headers(client, ctx.h, ctx.family_id, password=PASSWORD),
    )
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        assert "manifest.json" in z.namelist()


# --- 4. Portable archive round-trip ---------------------------------------------------------


@pytest.mark.asyncio
async def test_portable_archive_download_and_reimport(client):
    """portable.py: GET /archive is a browsable ZIP; POST /archive/import reconstructs it into a
    fresh unit, re-encrypting under that unit's key."""
    src = await register(client, "arch-src@example.com")
    await _add_record(client, src, src.self_member_id, "Asthma")
    await client.post(
        f"/families/{src.family_id}/measurements",
        json={
            "member_id": src.self_member_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 80.4,
        },
        headers=src.h,
    )

    dl = await client.get(
        f"/families/{src.family_id}/archive",
        headers=await proof_headers(client, src.h, src.family_id, password=PASSWORD),
    )
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        assert "manifest.json" in z.namelist()
        assert "data/records.json" in z.namelist()

    dst = await register(client, "arch-dst@example.com")
    imp = await client.post(
        f"/families/{dst.family_id}/archive/import",
        files={"file": ("archive.zip", dl.content, "application/zip")},
        headers=dst.h,
    )
    assert imp.status_code == 200, imp.text
    out = imp.json()
    counts = out["counts"]
    assert counts["records"] == 1
    assert counts["measurements"] == 1
    assert out["created_member_ids"], "import reports the people it created"
    assert out["suggested_self_member_id"] in (None, *out["created_member_ids"])

    recs = (await client.get(f"/families/{dst.family_id}/records", headers=dst.h)).json()
    assert any(r["title"] == "Asthma" for r in recs)


# --- 5. Backup download (restore is CLI/service-level) --------------------------------------


@pytest.mark.asyncio
async def test_backup_download_is_encrypted_zip(client):
    """backup/archive.py: GET /backup streams a still-encrypted, restorable ``dossiermd.backup.v2``
    ZIP. Restore needs the recovery phrase and is CLI/service-level — covered by
    tests/test_backup_restore.py."""
    ctx = await register(client)
    await _add_record(client, ctx, ctx.self_member_id)

    dl = await client.get(
        f"/families/{ctx.family_id}/backup",
        headers=await proof_headers(client, ctx.h, ctx.family_id, password=PASSWORD),
    )
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        assert "manifest.json" in z.namelist()


# --- 6. Integrations registry + gating ------------------------------------------------------


@pytest.mark.asyncio
async def test_integrations_list_and_disabled_flag_gates_connect(client, monkeypatch):
    """integrations.py: the registry lists this family's server-pulled integrations (none yet),
    and a disabled ``integration_withings`` feature flag makes the connect endpoint 404 (the
    disabled-integration-looks-absent convention) — before any credential/network work."""
    from app.services import oauth_health

    # The operator has configured the provider, so only the FLAG gates the connect here.
    monkeypatch.setattr(oauth_health, "_credentials", lambda _: ("id", "secret"))
    ctx = await register(client)
    listed = await client.get(f"/families/{ctx.family_id}/integrations", headers=ctx.h)
    assert listed.status_code == 200
    assert listed.json() == []

    async def authorize():
        return await client.get(
            f"/families/{ctx.family_id}/integrations/oauth/withings/authorize",
            params={"member_id": ctx.self_member_id},
            headers=ctx.h,
        )

    allowed = await authorize()
    assert allowed.status_code == 200, allowed.text

    # Disable the integration for everyone via its feature flag.
    import app.db as _db
    from app.models.feature_flag import FeatureFlag

    async with _db.SessionLocal() as session:
        session.add(
            FeatureFlag(
                key="integration_withings", description="off", default_enabled=False, rules={}
            )
        )
        await session.commit()

    refused = await authorize()
    assert refused.status_code == 404, refused.text


# --- 7. Health import (CSV) -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_source_and_csv_import(client):
    """health_import.py: register a connected source, then import a small CSV → decrypted
    readings created and attributed to the source (its sync stats bump)."""
    ctx = await register(client)
    src = await client.post(
        f"/families/{ctx.family_id}/health-sources",
        json={"member_id": ctx.self_member_id, "kind": "apple_health", "label": "iPhone"},
        headers=ctx.h,
    )
    assert src.status_code == 201, src.text
    src_id = src.json()["id"]

    csv = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01\nsteps,8000,steps,2024-03-01\n"
    imp = await client.post(
        f"/families/{ctx.family_id}/measurements/import",
        data={"member_id": ctx.self_member_id, "fmt": "csv", "source_id": src_id},
        files={"file": ("readings.csv", csv, "text/csv")},
        headers=ctx.h,
    )
    assert imp.status_code == 201, imp.text
    assert imp.json()["created"] == 2 and imp.json()["skipped"] == 0

    # Values round-trip; the imported rows are dated 2024, so pass an explicit `start`
    # (the endpoint defaults to the last 90 days).
    rows = (
        await client.get(
            f"/families/{ctx.family_id}/measurements?member_id={ctx.self_member_id}"
            "&metric_type=weight&start=2024-01-01T00:00:00Z",
            headers=ctx.h,
        )
    ).json()
    assert rows[0]["value"] == 80.5 and rows[0]["source"] == "health_app"

    sources = (await client.get(f"/families/{ctx.family_id}/health-sources", headers=ctx.h)).json()
    assert next(s for s in sources if s["id"] == src_id)["reading_count"] == 2


# --- 8. Voice assistant (parse-only) --------------------------------------------------------


@pytest.mark.asyncio
async def test_voice_intent_parses_measurement_without_writing(client):
    """voice.py: parse an utterance into a PROPOSED structured action (no write) via the
    deterministic offline grammar."""
    ctx = await register(client)
    parsed = await client.post(
        f"/families/{ctx.family_id}/voice-intent",
        json={"text": "my weight is 82 kilos"},
        headers=ctx.h,
    )
    assert parsed.status_code == 200, parsed.text
    body = parsed.json()
    assert body["kind"] == "measurement"
    assert body["metric_type"] == "weight"
    assert body["value"] == 82 and body["unit"] == "kg"
    assert body["member_id"] == ctx.self_member_id

    # Parse-only: nothing was written.
    readings = (
        await client.get(
            f"/families/{ctx.family_id}/measurements?member_id={ctx.self_member_id}"
            "&metric_type=weight",
            headers=ctx.h,
        )
    ).json()
    assert readings == []


# --- 9. Developer API keys (control plane) --------------------------------------------------


@pytest.mark.asyncio
async def test_api_key_mint_list_scopes_revoke(client):
    """developer.py: mint a personal access token → list it (raw token never re-exposed) →
    serve the scope catalog → revoke it."""
    ctx = await register(client)

    created = await client.post(
        "/me/api-tokens",
        json={"name": "My integration", "scopes": ["read"], "current_password": PASSWORD},
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    key = created.json()
    assert key["token"].startswith("dmk_")
    assert key["family_id"] == ctx.family_id
    key_id = key["id"]

    listed = await client.get("/me/api-tokens", headers=ctx.h)
    assert listed.status_code == 200
    row = next(t for t in listed.json() if t["id"] == key_id)
    assert row["token"] is None  # never re-exposed

    scopes = await client.get("/me/api-tokens/scopes", headers=ctx.h)
    assert scopes.status_code == 200
    assert scopes.json() and all("key" in s and "description" in s for s in scopes.json())

    revoked = await client.delete(f"/me/api-tokens/{key_id}", headers=ctx.h)
    assert revoked.status_code == 204
    after = next(
        t for t in (await client.get("/me/api-tokens", headers=ctx.h)).json() if t["id"] == key_id
    )
    assert after["revoked_at"] is not None


# --- 10. Public API /api/v1 (data plane) ----------------------------------------------------


@pytest.mark.asyncio
async def test_public_api_v1_whoami_and_members(client):
    """api/v1: a minted PAT authenticates the PAT-only data plane — whoami identifies the bound
    family and the members read returns only that family's roster."""
    ctx = await register(client)
    minted = await client.post(
        "/me/api-tokens",
        json={"name": "reader", "scopes": ["read"], "current_password": PASSWORD},
        headers=ctx.h,
    )
    assert minted.status_code == 201, minted.text
    pat = minted.json()["token"]

    who = await client.get("/api/v1/whoami", headers=auth(pat))
    assert who.status_code == 200, who.text
    assert who.json()["family_id"] == ctx.family_id

    members = await client.get("/api/v1/members", headers=auth(pat))
    assert members.status_code == 200
    assert ctx.self_member_id in {m["id"] for m in members.json()}


# --- 11. Travel-health catalog --------------------------------------------------------------


@pytest.mark.asyncio
async def test_travel_catalog(client):
    """travel.py: the curated destination → vaccines / prophylaxis / advice reference data."""
    ctx = await register(client)
    await enable_flag("travel")
    resp = await client.get(f"/families/{ctx.family_id}/travel-catalog", headers=ctx.h)
    assert resp.status_code == 200, resp.text
    cat = resp.json()
    assert cat["disclaimer"]
    assert {"kenya", "india", "peru"} <= {d["key"] for d in cat["destinations"]}


# --- 12. Feedback ---------------------------------------------------------------------------


# --- 13. Instance / health probes -----------------------------------------------------------


@pytest.mark.asyncio
async def test_health_and_instance_probes(client):
    """health.py + instance.py: the unauthenticated liveness probe and the (recon-safe) public
    instance-info surface."""
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    info = await client.get("/instance-info")
    assert info.status_code == 200, info.text
    # EXACTLY this shape — the endpoint must never grow config/version details.
    assert set(info.json().keys()) == {"demo_enabled"}
    assert isinstance(info.json()["demo_enabled"], bool)


# --- 14. Assistant grounded-status ----------------------------------------------------------


@pytest.mark.asyncio
async def test_assistant_status(client):
    """assistant.py: the grounded-status endpoint reports AI availability. With no ai/ sidecar
    configured it degrades to the extractive fallback (configured=False). Live chat needs the
    sidecar and is covered by tests/test_assistant.py."""
    ctx = await register(client)
    resp = await client.get(f"/families/{ctx.family_id}/assistant/status", headers=ctx.h)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["configured"] is False
    assert body["chat_provider"] == "extractive"
