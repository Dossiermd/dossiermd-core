"""Integration *endpoints* — the seams web + mobile clients push health data through.

These exercise the real ASGI app end-to-end (encrypt on the way in, decrypt on the way
out), so a change that breaks the device-sync / file-import / barcode contract fails CI:

* ``POST /measurements/import`` — file import (CSV / Apple Health / LibreView export).
* ``POST /measurements/batch``  — the mobile-companion bulk-ingest contract.
* ``POST/GET/DELETE /health-sources`` — the connected-source registry.
* ``GET  /food-barcode/{code}`` — barcode-scan lookup (web + mobile scanner).

Parser-level behaviour lives in test_health_import.py; this is the wiring around it.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import uuid
import zipfile
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.models.integration import Integration
from app.models.nutrition import FoodCatalogItem
from app.services import oauth_health
from app.services.health_import import IMPORTERS
from app.services.nutrition import lookup_barcode
from tests.account_acceptance import valid_acceptance
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.invitation_helpers import complete_invite_signup
from tests.test_oauth_sync import _creator_user_id


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_reimport_scoped_by_source_id_spares_file_imports(client):
    """The data-loss fix: a "Re-import" (bulk delete source=health_app) scoped to the Health
    Connect source_id must NOT wipe FILE imports, which share the coarse 'health_app' source
    but a different source_id."""
    token, unit, self_id = await _ctx(client, "reimport@example.com")

    async def _source(label: str) -> str:
        return (
            await client.post(
                f"/families/{unit}/health-sources",
                headers=_auth(token),
                json={"member_id": self_id, "kind": "google_health", "label": label},
            )
        ).json()["id"]

    hc_src = await _source("Health Connect")
    file_src = await _source("Apple export")

    async def _batch(source_id: str, value: int) -> None:
        r = await client.post(
            f"/families/{unit}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "health_app",
                "source_id": source_id,
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "heart_rate",
                        "unit": "bpm",
                        "value": value,
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text

    await _batch(hc_src, 61)  # a Health Connect reading
    await _batch(file_src, 62)  # a file-imported reading (same coarse source)

    # Re-import scoped to the Health Connect source only.
    d = await client.delete(
        f"/families/{unit}/measurements?member_id={self_id}&source=health_app&source_id={hc_src}",
        headers=_auth(token),
    )
    assert d.status_code == 204, d.text

    hr = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=heart_rate",
            headers=_auth(token),
        )
    ).json()
    values = {m["value"] for m in hr}
    assert values == {62.0}  # the HC reading is gone; the file import survived


# --- File import (CSV / platform exports) --------------------------------------


@pytest.mark.asyncio
async def test_csv_import_creates_decrypted_readings(client):
    token, unit, self_id = await _ctx(client, "imp-csv@example.com")
    csv = (
        b"metric,value,unit,date\n"
        b"weight,80.5,kg,2024-03-01\n"
        b"heart rate,61,bpm,2024-03-01T07:30:00\n"
        b"blood pressure,120/80,mmHg,2024-03-01\n"
    )
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv"},
        files={"file": ("readings.csv", csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created"] == 3 and body["skipped"] == 0

    # Values round-trip through the crypto boundary and are stamped as a health-app import.
    # (Explicit `start` — the imported rows are dated 2024, older than the 90-day default.)
    weight = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=weight"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert weight[0]["value"] == 80.5
    assert weight[0]["source"] == "health_app"
    bp = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=blood_pressure"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert (bp[0]["value"], bp[0]["value2"]) == (120.0, 80.0)


@pytest.mark.asyncio
async def test_apple_health_zip_import(client):
    token, unit, self_id = await _ctx(client, "imp-apple@example.com")
    xml = (
        b'<?xml version="1.0"?><HealthData>'
        b'<Record type="HKQuantityTypeIdentifierBodyMass" unit="kg" '
        b'startDate="2024-03-01 08:00:00 +0000" value="81.2"/>'
        b"</HealthData>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("apple_health_export/export.xml", xml)
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "apple_health"},
        files={"file": ("export.zip", buf.getvalue(), "application/zip")},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["created"] == 1


@pytest.mark.asyncio
async def test_import_unsupported_format_is_422(client):
    token, unit, self_id = await _ctx(client, "imp-bad@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "totally_unknown_format"},
        files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert resp.status_code == 422, resp.text
    # The error lists the formats that ARE supported, so the client can guide the user.
    assert "csv" in resp.text


@pytest.mark.security_foundation
@pytest.mark.parametrize("fmt", sorted(IMPORTERS))
@pytest.mark.asyncio
async def test_every_registered_importer_is_reachable(client, fmt):
    """Every registered provider must create readings through the actual HTTP runner path.
    Valid fixtures distinguish a working importer from an empty successful response."""
    token, unit, self_id = await _ctx(client, f"imp-{fmt}@example.com")
    from tests.test_health_import import APPLE_XML, DEXCOM_CSV, GARMIN_WEIGHT_CSV, LIBRE_CSV

    payload = {
        "csv": b"metric,value,date\nweight,80,2026-10-16\n",
        "apple_health": APPLE_XML,
        "google_fit": b"Date,Step count\n2026-10-16,123\n",
        "fitbit": b'[{"weight":80,"date":"03/01/24"}]',
        "libreview": LIBRE_CSV,
        "dexcom": DEXCOM_CSV,
        "garmin": GARMIN_WEIGHT_CSV,
    }[fmt]
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": fmt},
        files={"file": ("probe.csv", payload, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["created"] > 0, resp.text


@pytest.mark.asyncio
async def test_import_empty_file_is_400(client):
    token, unit, self_id = await _ctx(client, "imp-empty@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv"},
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_import_reports_bad_rows_without_failing(client):
    token, unit, self_id = await _ctx(client, "imp-rows@example.com")
    csv = b"metric,value,date\nweight,80,2024-03-01\nweight,notanumber,2024-03-02\n"
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv"},
        files={"file": ("mixed.csv", csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created"] == 1
    # Exactly ONE row failed to parse. `skipped` counts ROWS, not messages.
    assert body["skipped"] == 1
    assert body["errors"] == ["Row 3: 'notanumber' isn't a number."]


@pytest.mark.asyncio
async def test_import_stamps_source_and_bumps_its_stats(client):
    token, unit, self_id = await _ctx(client, "imp-src@example.com")
    src = (
        await client.post(
            f"/families/{unit}/health-sources",
            headers=_auth(token),
            json={"member_id": self_id, "kind": "apple_health", "label": "iPhone"},
        )
    ).json()
    csv = b"metric,value,date\nsteps,8000,2024-03-01\n"
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv", "source_id": src["id"]},
        files={"file": ("s.csv", csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text

    # Reading is attributed to the source; the source's sync stats are bumped.
    # (Explicit `start` — the imported row is dated 2024, older than the 90-day default.)
    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=steps"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert rows[0]["source_id"] == src["id"]
    sources = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    bumped = next(s for s in sources if s["id"] == src["id"])
    assert bumped["reading_count"] == 1
    assert bumped["last_synced_at"] is not None


@pytest.mark.asyncio
async def test_import_rejects_member_from_another_family(client):
    token_a, unit_a, _ = await _ctx(client, "imp-a@example.com")
    _, _, self_b = await _ctx(client, "imp-b@example.com")
    # A reading for B's member posted into A's family must not be accepted (IDOR guard).
    resp = await client.post(
        f"/families/{unit_a}/measurements/import",
        headers=_auth(token_a),
        data={"member_id": self_b, "fmt": "csv"},
        files={"file": ("x.csv", b"metric,value,date\nweight,80,2024-03-01\n", "text/csv")},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_skipped_counts_rows_not_messages_when_a_reimport_dedups(client):
    """`skipped` used to be len(errors), and `errors` also gains a
    duplicates line — so a re-import of a file with ONE bad row reported skipped=2.
    `duplicates` owns the deduped rows; `skipped` owns only the unreadable ones."""
    token, unit, self_id = await _ctx(client, "imp-skipped@example.com")
    csv = (
        b"metric,value,date\n"
        b"weight,80,2024-03-01\n"
        b"weight,81,2024-03-02\n"
        b"weight,notanumber,2024-03-03\n"
    )

    async def _post():
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("twice.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    first = await _post()
    assert (first["created"], first["duplicates"], first["skipped"]) == (2, 0, 1)

    second = await _post()
    # Nothing new lands; both good rows are duplicates; the ONE bad row is still the
    # only thing `skipped` counts. Pre-fix this was 2 (one row message + one summary).
    assert (second["created"], second["duplicates"], second["skipped"]) == (0, 2, 1)
    # The summary line LEADS, so a file with 25+ bad rows can no longer bury it.
    assert second["errors"][0] == "skipped 2 reading(s) already imported"
    assert "Row 4: 'notanumber' isn't a number." in second["errors"]


@pytest.mark.asyncio
async def test_a_whole_file_rejection_skips_no_rows(client):
    """A file the parser rejected WHOLESALE has no unreadable rows — it has no rows at
    all. Pre-fix this reported skipped=1, implying one bad line the user could go fix."""
    token, unit, self_id = await _ctx(client, "imp-wholefile@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv"},
        files={"file": ("wrong-shape.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["created"] == 0
    assert body["skipped"] == 0
    assert body["errors"] == ["We couldn't read this file. Check its format and try again."]


@pytest.mark.asyncio
async def test_summary_lines_survive_a_file_with_more_than_25_bad_rows(client):
    """`errors` is truncated to 25 for the client. The truncation/dedup/rejected notices
    are prepended, so the cap drops row detail — never the notice that explains the run."""
    token, unit, self_id = await _ctx(client, "imp-cap@example.com")
    rows = b"".join(f"weight,bad{i},2024-03-01\n".encode() for i in range(40))
    csv = b"metric,value,date\nweight,80,2024-03-01\n" + rows

    async def _post():
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("noisy.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    await _post()
    second = await _post()
    assert second["skipped"] == 40  # all 40 unreadable rows counted, not just the shown 25
    assert len(second["errors"]) == 25
    assert second["errors"][0] == "skipped 1 reading(s) already imported"


@pytest.mark.asyncio
async def test_import_with_a_foreign_source_id_is_404_and_writes_nothing(client):
    """Security invariant #2: the observation-KIND derivation checked ownership, but
    the FK itself was passed straight onto every draft, so a caller could stamp their
    readings with another family's HealthDataSource."""
    token_a, unit_a, self_a = await _ctx(client, "srcguard-a@example.com")
    token_b, unit_b, self_b = await _ctx(client, "srcguard-b@example.com")
    foreign = (
        await client.post(
            f"/families/{unit_b}/health-sources",
            headers=_auth(token_b),
            json={"member_id": self_b, "kind": "apple_health", "label": "B's iPhone"},
        )
    ).json()["id"]

    resp = await client.post(
        f"/families/{unit_a}/measurements/import",
        headers=_auth(token_a),
        data={"member_id": self_a, "fmt": "csv", "source_id": foreign},
        files={"file": ("x.csv", b"metric,value,date\nweight,80,2024-03-01\n", "text/csv")},
    )
    assert resp.status_code == 404, resp.text
    assert "source not found" in resp.text

    # Nothing was written — the 404 lands BEFORE the drafts are built, not after.
    rows = (
        await client.get(
            f"/families/{unit_a}/measurements?member_id={self_a}&metric_type=weight"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token_a),
        )
    ).json()
    assert rows == []


@pytest.mark.asyncio
async def test_import_with_an_unknown_source_id_is_404(client):
    token, unit, self_id = await _ctx(client, "srcguard-unknown@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": self_id, "fmt": "csv", "source_id": str(uuid4())},
        files={"file": ("x.csv", b"metric,value,date\nweight,80,2024-03-01\n", "text/csv")},
    )
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_batch_with_a_foreign_source_id_is_404_and_writes_nothing(client):
    """Same hole on the device-sync seam: req.source_id lands on every draft."""
    token_a, unit_a, self_a = await _ctx(client, "srcguard-batch-a@example.com")
    token_b, unit_b, self_b = await _ctx(client, "srcguard-batch-b@example.com")
    foreign = (
        await client.post(
            f"/families/{unit_b}/health-sources",
            headers=_auth(token_b),
            json={"member_id": self_b, "kind": "google_health", "label": "B's Pixel"},
        )
    ).json()["id"]

    resp = await client.post(
        f"/families/{unit_a}/measurements/batch",
        headers=_auth(token_a),
        json={
            "source": "health_app",
            "source_id": foreign,
            "measurements": [
                {"member_id": self_a, "metric_type": "steps", "value": 8000, "unit": "steps"}
            ],
        },
    )
    assert resp.status_code == 404, resp.text
    rows = (
        await client.get(
            f"/families/{unit_a}/measurements?member_id={self_a}&metric_type=steps",
            headers=_auth(token_a),
        )
    ).json()
    assert rows == []


@pytest.mark.asyncio
async def test_batch_with_a_deleted_source_id_succeeds_with_no_source(client):
    """A source that was hard-deleted (DELETE /health-sources/{id}, e.g. from the web
    Import data page's "Remove" button) is NOT the same as a foreign-family source: it's
    not an attack, just a row that's gone. Both mobile clients cache their registered
    source id forever and never revalidate it, so 404ing an unknown-but-not-foreign
    source would permanently brick that device's sync the moment anyone deletes the
    source it's pinned to. The batch must succeed and write readings with source_id
    unset, never a dangling FK."""
    token, unit, self_id = await _ctx(client, "srcguard-deleted@example.com")
    src_id = (
        await client.post(
            f"/families/{unit}/health-sources",
            headers=_auth(token),
            json={"member_id": self_id, "kind": "google_health", "label": "Deleted phone"},
        )
    ).json()["id"]
    deleted = await client.delete(f"/families/{unit}/health-sources/{src_id}", headers=_auth(token))
    assert deleted.status_code == 204, deleted.text

    resp = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "health_app",
            "source_id": src_id,
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 8000, "unit": "steps"}
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    [row] = resp.json()
    assert row["source_id"] is None
    assert row["source"] == "health_app"

    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=steps",
            headers=_auth(token),
        )
    ).json()
    assert len(rows) == 1
    assert rows[0]["source_id"] is None


@pytest.mark.asyncio
async def test_batch_with_a_foreign_source_id_still_404s_after_the_unknown_source_fix(client):
    """Companion to the deleted-source test above: an unknown-but-real id belonging to
    ANOTHER family must still 404 — that's the actual IDOR, not a deletion race."""
    token_a, unit_a, self_a = await _ctx(client, "srcguard-batch-c-a@example.com")
    token_b, unit_b, self_b = await _ctx(client, "srcguard-batch-c-b@example.com")
    foreign = (
        await client.post(
            f"/families/{unit_b}/health-sources",
            headers=_auth(token_b),
            json={"member_id": self_b, "kind": "google_health", "label": "B's other Pixel"},
        )
    ).json()["id"]

    resp = await client.post(
        f"/families/{unit_a}/measurements/batch",
        headers=_auth(token_a),
        json={
            "source": "health_app",
            "source_id": foreign,
            "measurements": [
                {"member_id": self_a, "metric_type": "steps", "value": 8000, "unit": "steps"}
            ],
        },
    )
    assert resp.status_code == 404, resp.text
    assert "source not found" in resp.text


@pytest.mark.asyncio
async def test_reimport_of_an_identical_file_still_dedups(client):
    """The dedup guard. A column select once replaced ORM hydration; the current guard
    REPLACES this query with existing_reading_keys/read_series — so what has to be
    pinned is not the query's shape but its result: a re-imported identical file must still
    land nothing, before and after that replacement."""
    token, unit, self_id = await _ctx(client, "dedup-columns@example.com")
    csv = (
        b"metric,value,unit,date\n"
        b"weight,80.5,kg,2024-03-01T08:00:00Z\n"
        b"heart rate,61,bpm,2024-03-01T08:30:00Z\n"
    )

    async def _post():
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("same.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    assert (await _post())["created"] == 2
    second = await _post()
    assert second["created"] == 0 and second["duplicates"] == 2


@pytest.mark.asyncio
async def test_reimport_dedups_against_compacted_history(client):
    """The dedup set read Measurement ROWS only. Compaction packs old device/health_app
    readings into encrypted MeasurementChunk day-blobs and DELETES the rows, so after a
    compaction the set came back empty and re-importing the same export DOUBLED the data.
    Per-reading timestamps live inside the chunk ciphertext, so dedup has to go through
    read_series with an open cipher."""
    import datetime as _dt
    import uuid as _uuid

    from sqlalchemy import func

    import app.db as _db
    from app.models.measurement import Measurement, MeasurementChunk
    from tests.compaction_helpers import compact_family

    token, unit, self_id = await _ctx(client, "dedup-compacted@example.com")

    # One (member, metric, custom, day) group, 30 readings at distinct minutes, dated well
    # past the 90-day compaction watermark. 30 >= MIN_READINGS_PER_CHUNK (24), so the group
    # is large enough for the compactor to pack rather than skip.
    day = (_dt.datetime.now(tz=_dt.UTC) - _dt.timedelta(days=120)).date()
    lines = b"".join(
        f"blood glucose,{5.0 + (i % 7) * 0.3:.1f},mmol/L,{day.isoformat()}T08:{i:02d}:00Z\n".encode()
        for i in range(30)
    )
    csv = b"metric,value,unit,date\n" + lines

    async def _post():
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("cgm.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    assert (await _post())["created"] == 30

    # Run the compactor the way the cron does, with `now` pushed past the 24h settle window.
    now = _dt.datetime.now(tz=_dt.UTC) + _dt.timedelta(hours=25)
    async with _db.SessionLocal() as s:
        stats = await compact_family(s, _uuid.UUID(unit), now=now)
    assert stats.chunks_written == 1 and stats.rows_packed == 30

    async with _db.SessionLocal() as s:
        rows = (
            await s.execute(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == _uuid.UUID(unit))
            )
        ).scalar()
        chunks = (
            await s.execute(
                select(func.count())
                .select_from(MeasurementChunk)
                .where(MeasurementChunk.family_id == _uuid.UUID(unit))
            )
        ).scalar()
    assert (rows, chunks) == (0, 1), "the readings now live only inside the chunk"

    # Re-importing the identical export must land NOTHING. Pre-fix this created 30 again.
    second = await _post()
    assert second["created"] == 0
    assert second["duplicates"] == 30


@pytest.mark.asyncio
async def test_second_pass_advances_instead_of_re_reading_the_capped_prefix(client, monkeypatch):
    """The MAX_IMPORT_ROWS cap was applied BEFORE the dedup set was built, so the
    second import of an over-cap file re-read the same capped prefix, found it all already
    present, and landed nothing — "import again to continue" never advanced.

    Driven at a monkeypatched cap of 4 over a 6-row file: importing 10,000+ encrypted
    readings twice in the SQLite lane would take minutes and prove the same ordering.
    """
    monkeypatch.setattr("app.api.measurement.MAX_IMPORT_ROWS", 4)
    token, unit, self_id = await _ctx(client, "imp-multipass@example.com")
    csv = b"metric,value,unit,date\n" + b"".join(
        f"weight,{80 + i},kg,2024-03-{i + 1:02d}\n".encode() for i in range(6)
    )

    async def _post():
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("big.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    first = await _post()
    assert (first["created"], first["duplicates"]) == (4, 0)
    assert first["errors"][0] == "only the first 4 readings were imported"

    # Pass two picks up where pass one stopped. Pre-fix: created 0, duplicates 4.
    second = await _post()
    assert (second["created"], second["duplicates"]) == (2, 4)
    assert not any(e.startswith("only the first") for e in second["errors"])

    # A third pass is a clean no-op — everything is in.
    third = await _post()
    assert (third["created"], third["duplicates"]) == (0, 6)

    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=weight"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(rows) == 6, "all six readings landed across the two passes, none duplicated"
    assert sorted(r["value"] for r in rows) == [80.0, 81.0, 82.0, 83.0, 84.0, 85.0]


@pytest.mark.asyncio
async def test_the_cap_counts_only_NEW_readings(client, monkeypatch):
    """`truncated` is recognised NEW readings the cap dropped — duplicates don't consume
    the budget, which is exactly what makes the second pass advance."""
    monkeypatch.setattr("app.api.measurement.MAX_IMPORT_ROWS", 3)
    token, unit, self_id = await _ctx(client, "imp-cap-new@example.com")

    async def _post(csv: bytes):
        r = await client.post(
            f"/families/{unit}/measurements/import",
            headers=_auth(token),
            data={"member_id": self_id, "fmt": "csv"},
            files={"file": ("f.csv", csv, "text/csv")},
        )
        assert r.status_code == 201, r.text
        return r.json()

    # Seed two readings, then re-offer them alongside three new ones.
    seed = b"metric,value,unit,date\nweight,80,kg,2024-03-01\nweight,81,kg,2024-03-02\n"
    assert (await _post(seed))["created"] == 2

    wider = seed + (b"weight,82,kg,2024-03-03\nweight,83,kg,2024-03-04\nweight,84,kg,2024-03-05\n")
    body = await _post(wider)
    # Both seeded rows dedup and cost nothing; all three new readings fit the cap of 3.
    assert (body["created"], body["duplicates"]) == (3, 2)
    assert not any(e.startswith("only the first") for e in body["errors"])


# --- Mobile-companion bulk-ingest contract (/measurements/batch) ---------------


@pytest.mark.asyncio
async def test_batch_creates_readings_with_per_reading_source(client):
    token, unit, self_id = await _ctx(client, "batch-ok@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "health_app",
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 8000, "unit": "steps"},
                {
                    "member_id": self_id,
                    "metric_type": "heart_rate",
                    "value": 64,
                    "unit": "bpm",
                    "source": "device",  # per-reading source overrides the batch default
                },
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert len(out) == 2
    by_metric = {m["metric_type"]: m for m in out}
    assert by_metric["steps"]["source"] == "health_app"
    assert by_metric["heart_rate"]["source"] == "device"


@pytest.mark.asyncio
async def test_batch_overwrite_is_idempotent(client):
    """A device sync that RE-READS an overlapping window (to catch back-dated Health Connect
    writes) must not duplicate: an `overwrite` reading replaces the same (member, metric, time)
    instead of adding a second row."""
    token, unit, self_id = await _ctx(client, "batch-overwrite@example.com")
    at = "2026-06-01T08:00:00Z"
    # GET /measurements defaults to the last 90 days when start/end/limit are all absent
    # (app/CLAUDE.md — an unbounded call must never decrypt a decade of CGM), so every
    # read-back below passes an explicit `start`. Without it this test silently began
    # failing on 2026-08-30, 90 days after the hard-coded `at` above — the reading was
    # written fine, but the default window had moved past it. The other read-backs in this
    # file already do this (see the CSV-import tests).
    window = "&start=2024-01-01T00:00:00Z"

    async def send(value: float, overwrite: bool) -> None:
        r = await client.post(
            f"/families/{unit}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "health_app",
                "measurements": [
                    {
                        "member_id": self_id,
                        "metric_type": "steps",
                        "value": value,
                        "unit": "steps",
                        "measured_at": at,
                        "overwrite": overwrite,
                    }
                ],
            },
        )
        assert r.status_code == 201, r.text

    await send(8000, overwrite=True)  # first sync
    await send(9500, overwrite=True)  # re-read of the same day — should REPLACE, not duplicate

    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=steps{window}",
            headers=_auth(token),
        )
    ).json()
    assert len(rows) == 1, "overwrite must replace the same-timestamp reading, not duplicate"
    assert rows[0]["value"] == 9500

    # Without overwrite, a re-read DOES duplicate (the default create path) — proving the flag
    # is what dedupes.
    await send(9500, overwrite=False)
    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=steps{window}",
            headers=_auth(token),
        )
    ).json()
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_batch_skips_invalid_rows_without_422(client):
    """The core device-sync contract: one bad reading must NOT fail the whole sync."""
    token, unit, self_id = await _ctx(client, "batch-skip@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "device",
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 5000},
                {"member_id": self_id, "metric_type": "steps"},  # missing value -> invalid
                {"member_id": self_id, "metric_type": "not_a_metric", "value": 1},  # bad enum
                {"member_id": str(uuid4()), "metric_type": "steps", "value": 9},  # unknown member
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    # Only the one valid reading is stored; the three bad ones are skipped, not 422'd.
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_batch_rejects_empty_and_oversized(client):
    token, unit, self_id = await _ctx(client, "batch-bounds@example.com")
    empty = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={"measurements": []},
    )
    assert empty.status_code == 422  # min_length=1
    oversized = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "measurements": [
                {"member_id": self_id, "metric_type": "steps", "value": 1} for _ in range(2001)
            ]
        },
    )
    assert oversized.status_code == 422  # max_length=2000 (per-call cap)


# --- Connected-source registry (/health-sources) -------------------------------


@pytest.mark.asyncio
async def test_health_source_lifecycle(client):
    token, unit, self_id = await _ctx(client, "src-life@example.com")
    created = await client.post(
        f"/families/{unit}/health-sources",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "kind": "google_health",
            "label": "Pixel · Health Connect",
            "external_id": "device-123",
        },
    )
    assert created.status_code == 201, created.text
    src_id = created.json()["id"]
    assert created.json()["reading_count"] == 0

    listed = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    assert [s["id"] for s in listed] == [src_id]

    # Logging then deleting the source leaves the readings it logged intact.
    await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={
            "source_id": src_id,
            "measurements": [{"member_id": self_id, "metric_type": "steps", "value": 100}],
        },
    )
    deleted = await client.delete(f"/families/{unit}/health-sources/{src_id}", headers=_auth(token))
    assert deleted.status_code == 204
    assert (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json() == []
    remaining = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=steps",
            headers=_auth(token),
        )
    ).json()
    assert len(remaining) == 1  # the reading survives the source's removal


@pytest.mark.asyncio
async def test_register_source_for_foreign_member_is_404(client):
    token_a, unit_a, _ = await _ctx(client, "src-a@example.com")
    _, _, self_b = await _ctx(client, "src-b@example.com")
    resp = await client.post(
        f"/families/{unit_a}/health-sources",
        headers=_auth(token_a),
        json={"member_id": self_b, "kind": "device", "label": "x"},
    )
    assert resp.status_code == 404


# --- Barcode-scan lookup (/food-barcode) ---------------------------------------


@pytest.mark.asyncio
async def test_barcode_lookup_unknown_is_404(client):
    token, unit, _ = await _ctx(client, "bc@example.com")
    resp = await client.get(f"/families/{unit}/food-barcode/0000000000000", headers=_auth(token))
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_barcode_lookup_finds_global_food(db_session):
    # A global (family_id=None) imported food is found from any family, code is trimmed.
    db_session.add(
        FoodCatalogItem(name="Test Cereal", barcode="0123456789012", source="off", verified=True)
    )
    await db_session.commit()
    found = await lookup_barcode(db_session, uuid4(), "  0123456789012  ")
    assert found is not None
    item, is_custom = found
    assert item.name == "Test Cereal" and is_custom is False
    assert await lookup_barcode(db_session, uuid4(), "no-such-code") is None
    assert await lookup_barcode(db_session, uuid4(), "") is None


# --- the two-phase import: preview (dry run) -----------------------------------


@pytest.mark.asyncio
async def test_preview_stages_without_writing_anything(client):
    """A preview is a DRY RUN. It persists an ImportRun so the commit has something to
    write, and it must persist nothing else — no measurement, no measurement_create."""
    token, unit, self_id = await _ctx(client, "prev-dry@example.com")
    csv = (
        b"metric,value,unit,date\n"
        b"weight,80.5,kg,2024-03-01T07:00:00\n"
        b"weight,81.0,kg,2024-03-02T07:00:00\n"
        b"heart rate,61,bpm,2024-03-01T07:30:00\n"
    )
    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": ("readings.csv", csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["rows"] == 3 and body["staged"] == 3
    assert body["duplicates"] == 0 and body["skipped"] == 0 and body["truncated"] == 0
    assert body["rejected"] == []
    assert body["filename"] == "readings.csv"
    assert body["format"] == "csv"
    assert body["member_id"] == str(self_id)
    assert body["limits"]["max_upload_mb"] == 25
    assert body["limits"]["max_import_rows"] == 10_000
    assert body["limits"]["max_parse_rows"] == 20_000
    labels = {s["label"]: s for s in body["series"]}
    assert labels["Weight"]["count"] == 2
    assert (labels["Weight"]["min_value"], labels["Weight"]["max_value"]) == (80.5, 81.0)
    assert labels["Weight"]["unit"] == "kg"

    # Nothing was written.
    readings = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert readings == []
    audit = (
        await client.get(f"/families/{unit}/audit?action=measurement_create", headers=_auth(token))
    ).json()
    assert audit == []


@pytest.mark.asyncio
async def test_preview_truncates_a_filename_longer_than_the_column(client):
    """``ImportRun.filename`` is ``VARCHAR(255)`` (like ``archive_imports.filename``,
    ``app/services/archive_import.py``). A multipart filename longer than that used to be
    persisted verbatim and raise ``StringDataRightTruncation`` on Postgres — a 500 for
    picking a descriptively-named file. It must be truncated the same way its sibling is."""
    token, unit, self_id = await _ctx(client, "prev-longname@example.com")
    csv = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01T07:00:00\n"
    long_name = ("a" * 300) + ".csv"
    assert len(long_name) > 255

    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": (long_name, csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["filename"] == long_name[:255]
    assert len(body["filename"]) == 255

    # The truncated name is what actually persisted on the ImportRun row, not just an
    # artefact of the preview DTO.
    commit = await client.post(
        f"/families/{unit}/measurements/import/{body['run_id']}/commit", headers=_auth(token)
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["filename"] == long_name[:255]

    history = (await client.get(f"/families/{unit}/import-runs", headers=_auth(token))).json()
    assert history["runs"][0]["filename"] == long_name[:255]


@pytest.mark.asyncio
async def test_preview_and_legacy_import_refuse_a_zip_bomb(client):
    """Pre-launch fix: a small upload that inflates past MAX_UNZIPPED_BYTES used to be read
    whole by `z.read()`. Both import paths must answer with the ordinary user-facing parse
    error — no 500, nothing staged or written."""
    from app.services.health_import import MAX_UNZIPPED_BYTES

    token, unit, self_id = await _ctx(client, "prev-bomb@example.com")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("Weight.csv", "w", force_zip64=True) as fh:
            chunk = b"0" * (1024 * 1024)
            for _ in range(MAX_UNZIPPED_BYTES // len(chunk) + 1):
                fh.write(chunk)
    bomb = buf.getvalue()
    assert len(bomb) < 1024 * 1024  # well under the upload cap

    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "garmin"},
        files={"file": ("garmin.zip", bomb, "application/zip")},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["detail"]["code"] == "input_limit_exceeded"

    legacy = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": str(self_id), "fmt": "garmin"},
        files={"file": ("garmin.zip", bomb, "application/zip")},
    )
    assert legacy.status_code == 413, legacy.text
    assert legacy.json()["detail"]["code"] == "input_limit_exceeded"


@pytest.mark.asyncio
async def test_preview_detects_the_format_when_none_is_given(client):
    """Detection is server-side. A LibreView export is recognised from its header and
    comes back `ask` — one confirming tap, never a silent guess."""
    token, unit, self_id = await _ctx(client, "prev-detect@example.com")
    csv = (
        b"Glucose Data,Generated on,01-02-2024\n"
        b"Device,Serial Number,Device Timestamp,Record Type,Historic Glucose mmol/L\n"
        b"FreeStyle,ABC,03-01-2024 08:00,0,5.4\n"
    )
    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id)},
        files={"file": ("glucose.csv", csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["format"] == "libreview"
    assert body["detection"] == "ask"
    assert body["staged"] == 1


@pytest.mark.asyncio
async def test_preview_rejects_an_unsupported_explicit_format(client):
    token, unit, self_id = await _ctx(client, "prev-badfmt@example.com")
    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "totally_unknown_format"},
        files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert resp.status_code == 422, resp.text
    assert "csv" in resp.text


@pytest.mark.asyncio
async def test_preview_empty_file_is_400_and_unknown_member_is_404(client):
    token, unit, self_id = await _ctx(client, "prev-guards@example.com")
    empty = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert empty.status_code == 400
    stranger = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(uuid4()), "format": "csv"},
        files={"file": ("x.csv", b"metric,value,date\nweight,80,2024-03-01\n", "text/csv")},
    )
    assert stranger.status_code == 404


@pytest.mark.asyncio
async def test_preview_opens_the_crypto_boundary_exactly_once(client):
    """The boundary-open budget, as an ASSERTION rather than prose.

    A preview does a dedup READ over packed + raw history and an encrypted staged WRITE. Both
    must ride ONE open_family_cipher, or every import doubles its key_unwrap cost. The
    per-request aggregation folds a request's unwraps into one audit row whose reason
    carries the count, so the counts are a literal measurement of this. The person check
    before the file is read keeps a row of its own.
    """
    token, unit, self_id = await _ctx(client, "prev-budget@example.com")

    async def unwrap_rows():
        return (
            await client.get(
                f"/families/{unit}/audit?action=key_unwrap&limit=500", headers=_auth(token)
            )
        ).json()

    before = {r["id"] for r in await unwrap_rows()}
    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": ("readings.csv", b"metric,value,date\nweight,80,2024-03-01\n", "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    new = [r for r in await unwrap_rows() if r["id"] not in before]
    # First the person's sealed name; then, after the parse, the name again and the whole preview.
    assert sorted(r["reason"] for r in new) == ["1 key unwrap", "2 key unwraps"]


# --- the two-phase import: commit ----------------------------------------------


async def _preview(client, token, unit, member_id, csv_bytes, filename="readings.csv"):
    resp = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(member_id), "format": "csv"},
        files={"file": (filename, csv_bytes, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


_THREE_ROWS = (
    b"metric,value,unit,date\n"
    b"weight,80.5,kg,2024-03-01T07:00:00\n"
    b"weight,81.0,kg,2024-03-02T07:00:00\n"
    b"heart rate,61,bpm,2024-03-01T07:30:00\n"
)


@pytest.mark.asyncio
async def test_commit_writes_exactly_what_the_preview_promised(client):
    """preview.staged == run.created. If those ever diverge the page's headline is a lie."""
    token, unit, self_id = await _ctx(client, "commit-agree@example.com")
    preview = await _preview(client, token, unit, self_id, _THREE_ROWS)

    resp = await client.post(
        f"/families/{unit}/measurements/import/{preview['run_id']}/commit", headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    run = resp.json()
    assert run["created"] == preview["staged"] == 3
    assert run["status"] == "completed"
    assert run["rows"] == run["created"] + run["duplicates"] + run["rejected_count"]
    assert run["filename"] == "readings.csv"
    assert run["source_id"]
    assert run["completed_at"]

    readings = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(readings) == 3
    assert all(r["source_id"] == run["source_id"] for r in readings)

    # The provenance inventory is populated at the data layer, with real stats.
    sources = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    assert len(sources) == 1
    assert sources[0]["kind"] == "file_import"
    assert sources[0]["reading_count"] == 3
    assert sources[0]["last_synced_at"] is not None  # retires the "Never synced" badge


@pytest.mark.asyncio
async def test_committing_twice_is_409_and_writes_nothing_the_second_time(client):
    """A retried tap must not double the data."""
    token, unit, self_id = await _ctx(client, "commit-twice@example.com")
    preview = await _preview(client, token, unit, self_id, _THREE_ROWS)
    url = f"/families/{unit}/measurements/import/{preview['run_id']}/commit"

    assert (await client.post(url, headers=_auth(token))).status_code == 200
    again = await client.post(url, headers=_auth(token))
    assert again.status_code == 409, again.text
    assert "already completed" in again.text

    readings = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(readings) == 3


@pytest.mark.asyncio
async def test_committing_an_expired_run_is_410(client):
    """Abandoned staging expires. The client re-uploads; there is no discard endpoint."""
    import datetime

    import app.db as _appdb
    from app.models.import_run import ImportRun

    token, unit, self_id = await _ctx(client, "commit-stale@example.com")
    preview = await _preview(client, token, unit, self_id, _THREE_ROWS)

    async with _appdb.SessionLocal() as session:
        run = await session.get(ImportRun, uuid.UUID(preview["run_id"]))
        run.expires_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()

    resp = await client.post(
        f"/families/{unit}/measurements/import/{preview['run_id']}/commit", headers=_auth(token)
    )
    assert resp.status_code == 410, resp.text


@pytest.mark.asyncio
async def test_committing_another_familys_run_is_404(client):
    """Security invariant #2: a member-scoped resource checks the PATH family_id — never
    trusts the caller-supplied run id alone."""
    token_a, unit_a, self_a = await _ctx(client, "commit-mine@example.com")
    token_b, unit_b, _self_b = await _ctx(client, "commit-theirs@example.com")
    preview = await _preview(client, token_a, unit_a, self_a, _THREE_ROWS)

    resp = await client.post(
        f"/families/{unit_b}/measurements/import/{preview['run_id']}/commit",
        headers=_auth(token_b),
    )
    assert resp.status_code == 404, resp.text
    assert (
        await client.post(
            f"/families/{unit_a}/measurements/import/{preview['run_id']}/commit",
            headers=_auth(token_a),
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_re_importing_the_same_file_stages_zero_and_commits_zero(client):
    """The page's central promise — 'safe to re-import' — observed end to end."""
    token, unit, self_id = await _ctx(client, "commit-redo@example.com")
    first = await _preview(client, token, unit, self_id, _THREE_ROWS)
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{first['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200

    second = await _preview(client, token, unit, self_id, _THREE_ROWS)
    assert second["staged"] == 0
    assert second["duplicates"] == 3
    assert second["rows"] == 3
    resp = await client.post(
        f"/families/{unit}/measurements/import/{second['run_id']}/commit", headers=_auth(token)
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 0

    readings = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(readings) == 3


@pytest.mark.asyncio
async def test_commit_opens_the_crypto_boundary_exactly_once(client):
    """For the write half: decrypt-staged + re-dedup + bulk write all ride ONE
    open_family_cipher, which is what create_measurements_bulk's `cipher=` parameter is for."""
    token, unit, self_id = await _ctx(client, "commit-budget@example.com")
    preview = await _preview(client, token, unit, self_id, _THREE_ROWS)

    async def unwrap_rows():
        return (
            await client.get(
                f"/families/{unit}/audit?action=key_unwrap&limit=500", headers=_auth(token)
            )
        ).json()

    before = {r["id"] for r in await unwrap_rows()}
    resp = await client.post(
        f"/families/{unit}/measurements/import/{preview['run_id']}/commit", headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    new = [r for r in await unwrap_rows() if r["id"] not in before]
    assert len(new) == 1, f"commit opened the boundary {len(new)} times: {new}"
    assert new[0]["reason"] == "1 key unwrap"


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_commits_of_the_same_run_never_double_write(pg_client):
    """CRITICAL race, Postgres-only: two commits of the SAME run_id firing at once must
    serialise on the row lock, never both read status="pending" and both decrypt-dedup-write.
    Before the fix, `session.get(ImportRun, run_id)` took no lock, so two concurrent commits
    could both pass the status check, both write, and double the person's imported readings.
    `test_committing_twice_is_409_and_writes_nothing_the_second_time` above CANNOT catch this
    — it awaits the first response before sending the second, so it only proves the sequential
    case. Real concurrency needs a real lock: SQLite compiles `with_for_update()` into a no-op,
    so this genuinely races only against Postgres (see the `pg_client` fixture and
    app/api/units.py's identical `with_for_update()` precedent, and the concurrent-session
    technique in test_pg_compaction.py)."""
    email = f"import-commit-race-{uuid4().hex[:10]}@example.com"
    token, unit, self_id = await _ctx(pg_client, email)
    preview = await _preview(pg_client, token, unit, self_id, _THREE_ROWS)
    url = f"/families/{unit}/measurements/import/{preview['run_id']}/commit"

    # Two literally-concurrent commits of the same run. Whichever wins the row lock writes
    # and returns 200; the other blocks on `with_for_update()`, then re-reads status =
    # "completed" once the winner commits, and 409s — never a second write.
    results = await asyncio.gather(
        pg_client.post(url, headers=_auth(token)),
        pg_client.post(url, headers=_auth(token)),
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 409], [r.text for r in results]

    readings = (
        await pg_client.get(
            f"/families/{unit}/measurements?member_id={self_id}&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(readings) == 3  # never 6 — the loser's decode-dedup-write never happened


# --- the two-phase import: history ---------------------------------------------


@pytest.mark.asyncio
async def test_import_history_lists_completed_runs_newest_first(client):
    """Deterministic by construction, not by luck. Both runs are created inside the same test
    second, and `created_at` is `server_default=func.now()` — CURRENT_TIMESTAMP on SQLite, one
    second of resolution — so the older row is aged EXPLICITLY rather than relying on a tie
    falling the way this assertion wants. (The endpoint also carries an `id.desc()` tiebreak
    so a genuine tie is at least stable; this test pins the ordering KEY, `created_at`.)"""
    import datetime as _dt
    import uuid as _uuid

    import app.db as _db
    from app.models.import_run import ImportRun

    token, unit, self_id = await _ctx(client, "hist-list@example.com")
    first = await _preview(client, token, unit, self_id, _THREE_ROWS, filename="march.csv")
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{first['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200
    async with _db.SessionLocal() as s:
        aged = await s.get(ImportRun, _uuid.UUID(first["run_id"]))
        aged.created_at = aged.created_at - _dt.timedelta(hours=1)
        await s.commit()
    second_csv = b"metric,value,unit,date\nsteps,9034,steps,2024-04-01T12:00:00\n"
    second = await _preview(client, token, unit, self_id, second_csv, filename="april.csv")
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{second['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200

    resp = await client.get(f"/families/{unit}/import-runs", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["filename"] for r in body["runs"]] == ["april.csv", "march.csv"]
    assert body["runs"][0]["created"] == 1
    # The ceilings ride the LIST too, so the hero can state them before any file exists.
    assert body["limits"] == {
        "max_import_rows": 10_000,
        "max_parse_rows": 20_000,
        "max_upload_mb": 25,
    }


@pytest.mark.asyncio
async def test_import_history_never_shows_pending_staging_rows(client):
    """A `pending` run is transient staging, not history — showing one would offer the user
    a row for something that never happened."""
    token, unit, self_id = await _ctx(client, "hist-pending@example.com")
    await _preview(client, token, unit, self_id, _THREE_ROWS)

    body = (await client.get(f"/families/{unit}/import-runs", headers=_auth(token))).json()
    assert body["runs"] == []
    assert body["limits"]["max_upload_mb"] == 25  # populated even on an EMPTY list


@pytest.mark.asyncio
async def test_import_history_is_family_scoped_and_member_filterable(client):
    token_a, unit_a, self_a = await _ctx(client, "hist-mine@example.com")
    token_b, unit_b, _self_b = await _ctx(client, "hist-theirs@example.com")
    mine = await _preview(client, token_a, unit_a, self_a, _THREE_ROWS)
    assert (
        await client.post(
            f"/families/{unit_a}/measurements/import/{mine['run_id']}/commit",
            headers=_auth(token_a),
        )
    ).status_code == 200

    theirs = (await client.get(f"/families/{unit_b}/import-runs", headers=_auth(token_b))).json()
    assert theirs["runs"] == []

    filtered = (
        await client.get(
            f"/families/{unit_a}/import-runs?member_id={self_a}&limit=5", headers=_auth(token_a)
        )
    ).json()
    assert len(filtered["runs"]) == 1
    stranger = (
        await client.get(
            f"/families/{unit_a}/import-runs?member_id={uuid4()}", headers=_auth(token_a)
        )
    ).json()
    assert stranger["runs"] == []


@pytest.mark.asyncio
async def test_import_history_never_opens_the_crypto_boundary(client):
    """Tier-0 only: it selects columns, never entities, and must not touch the deferred
    ciphertext columns (both deferred(), so touching them under async raises MissingGreenlet)."""
    token, unit, self_id = await _ctx(client, "hist-tier0@example.com")
    run = await _preview(client, token, unit, self_id, _THREE_ROWS)
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{run['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200

    async def unwrap_rows():
        return (
            await client.get(
                f"/families/{unit}/audit?action=key_unwrap&limit=500", headers=_auth(token)
            )
        ).json()

    before = {r["id"] for r in await unwrap_rows()}
    listed = await client.get(f"/families/{unit}/import-runs", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert [r["id"] for r in await unwrap_rows() if r["id"] not in before] == []


# --- operator gating ------------------------------------------------------------


async def _disable_file_import():
    """Turn the integration_file_import flag hard off, the way the admin Integrations page
    does (no new flag key: this is the SAME switch that already gates the cards)."""
    from sqlalchemy import select as _select

    import app.db as _appdb
    from app.models.feature_flag import FeatureFlag

    async with _appdb.SessionLocal() as session:
        flag = (
            await session.execute(
                _select(FeatureFlag).where(FeatureFlag.key == "integration_file_import")
            )
        ).scalar_one_or_none()
        if flag is None:
            flag = FeatureFlag(
                key="integration_file_import",
                description="File import",
                default_enabled=False,
                rules={},
            )
            session.add(flag)
        flag.default_enabled = False
        flag.rules = {}
        await session.commit()


@pytest.mark.asyncio
async def test_disabling_file_import_closes_every_write_path(client):
    """The clients hide the card when the flag is off; without this the server still
    accepted the upload, so the gate was decorative. All THREE write paths close."""
    token, unit, self_id = await _ctx(client, "gate-off@example.com")
    csv = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01T07:00:00\n"
    preview = await _preview(client, token, unit, self_id, csv)

    await _disable_file_import()

    legacy = await client.post(
        f"/families/{unit}/measurements/import",
        headers=_auth(token),
        data={"member_id": str(self_id), "fmt": "csv"},
        files={"file": ("readings.csv", csv, "text/csv")},
    )
    assert legacy.status_code == 404, legacy.text

    dry_run = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": ("readings.csv", csv, "text/csv")},
    )
    assert dry_run.status_code == 404, dry_run.text

    commit = await client.post(
        f"/families/{unit}/measurements/import/{preview['run_id']}/commit", headers=_auth(token)
    )
    assert commit.status_code == 404, commit.text


@pytest.mark.asyncio
async def test_disabling_file_import_leaves_history_readable(client):
    """History of imports that ALREADY happened must survive the switch — otherwise
    turning the feature off looks like data loss."""
    token, unit, self_id = await _ctx(client, "gate-hist@example.com")
    csv = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01T07:00:00\n"
    run = await _preview(client, token, unit, self_id, csv)
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{run['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200

    await _disable_file_import()

    resp = await client.get(f"/families/{unit}/import-runs", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["runs"]) == 1


def test_file_import_registry_entry_is_current():
    """The registry drove the admin console's description and the platform badges; it named
    only 4 of the 7 shipped formats (LibreView / Apple Health / Google Fit / a generic CSV —
    missing Dexcom, Fitbit and Garmin) and claimed iOS didn't ship, though
    ios/DossierMD/Screens/ImportSection.swift has shipped."""
    from app.services.health_import import IMPORTERS
    from app.services.integration_registry import get_integration

    entry = get_integration("file_import")
    assert entry is not None
    assert set(entry.platforms) == {"web", "android", "ios"}
    assert str(len(IMPORTERS)) in entry.description
    for name in ("Apple Health", "Google Fit", "Fitbit", "Garmin", "Dexcom", "LibreView", "CSV"):
        assert name in entry.description, f"{name} missing from the file-import description"


# --- the seams between preview / commit / history --------------------------------


@pytest.mark.asyncio
async def test_preview_counts_duplicates_skipped_and_rejected_exactly(client):
    """All five count names on one file, so a rename shows up here rather than as three
    clients quietly disagreeing about what a number means."""
    token, unit, self_id = await _ctx(client, "counts-exact@example.com")
    seed = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01T07:00:00\n"
    first = await _preview(client, token, unit, self_id, seed)
    assert (
        await client.post(
            f"/families/{unit}/measurements/import/{first['run_id']}/commit", headers=_auth(token)
        )
    ).status_code == 200

    mixed = (
        b"metric,value,unit,date\n"
        b"weight,80.5,kg,2024-03-01T07:00:00\n"  # duplicate of the committed row
        b"weight,81.2,kg,2024-03-02T07:00:00\n"  # new
        b"weight,-999,kg,2024-03-03T07:00:00\n"  # implausible -> rejected
        b"weight,notanumber,kg,2024-03-04T07:00:00\n"  # unreadable -> skipped
    )
    body = await _preview(client, token, unit, self_id, mixed, filename="mixed.csv")

    assert body["staged"] == 1
    assert body["duplicates"] == 1
    assert body["skipped"] == 1  # ROWS, not messages, observed
    # FROZEN: the PREVIEW itemises rejections and carries no `rejected_count`; only the
    # completed RUN carries the scalar. Asserted so nobody "helpfully" adds the field and
    # gives clients two disagreeing places to read the same number from.
    assert "rejected_count" not in body
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["reason"].startswith("outside the plausible range")
    assert body["truncated"] == 0
    # The preview invariant.
    assert body["rows"] == body["staged"] + body["duplicates"] + len(body["rejected"])
    assert body["rows"] == 3
    # "In file" is rows + truncated + skipped — every addend sent by the SERVER.
    assert body["rows"] + body["truncated"] + body["skipped"] == 4
    # Row messages and whole-file messages are separated.
    assert "Row 5: 'notanumber' isn't a number." in body["errors"]
    assert not any(w.startswith("row ") for w in body["warnings"])

    run = (
        await client.post(
            f"/families/{unit}/measurements/import/{body['run_id']}/commit", headers=_auth(token)
        )
    ).json()
    assert run["created"] == 1
    assert run["skipped"] == 1 and run["duplicates"] == 1 and run["rejected_count"] == 1
    assert run["rows"] == run["created"] + run["duplicates"] + run["rejected_count"]


@pytest.mark.asyncio
async def test_preview_normalises_units_before_showing_the_range(client):
    """The per-metric range carries the CANONICAL unit, so a lb/kg mis-parse is
    visible before commit rather than after."""
    token, unit, self_id = await _ctx(client, "counts-units@example.com")
    csv = (
        b"metric,value,unit,date\n"
        b"weight,80.5,Kilogrammes,2024-03-01T07:00:00\n"
        b"weight,81.0,kg,2024-03-02T07:00:00\n"
    )
    body = await _preview(client, token, unit, self_id, csv)
    assert body["normalised_units"] == {"Kilogrammes": "kg"}
    assert body["series"][0]["unit"] == "kg"


@pytest.mark.asyncio
async def test_preview_is_unavailable_to_viewer(client, *, mail):
    """Belt-and-braces beside the exhaustive walker: a viewer may READ history but may not
    stage or commit. Stated explicitly so the intent survives a refactor of the walker."""
    owner, unit, self_id = await _ctx(client, "vw-owner@example.com")
    invite = await client.post(
        f"/units/{unit}/invitations",
        headers=_auth(owner),
        json={"email": "vw-viewer@example.com", "role": "viewer"},
    )
    assert invite.status_code == 201, invite.text
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "display_name": "Viewer",
            "country": "GB",
        },
    )
    assert accepted.status_code == 201, accepted.text
    viewer = accepted.json()["access_token"]

    dry_run = await client.post(
        f"/families/{unit}/measurements/import/preview",
        headers=_auth(viewer),
        data={"member_id": str(self_id), "format": "csv"},
        files={"file": ("x.csv", _THREE_ROWS, "text/csv")},
    )
    assert dry_run.status_code == 404, dry_run.text
    assert dry_run.json() == {"detail": "feature not available"}
    assert (
        await client.get(f"/families/{unit}/import-runs", headers=_auth(viewer))
    ).status_code == 200


@pytest.mark.asyncio
async def test_the_legacy_endpoint_and_the_two_phase_path_agree_exactly(client, monkeypatch):
    """THE ONE-HELPER GUARD.

    Both paths now run the SAME `plan_import`: the one-shot
    `import_measurements` goes through it instead of keeping its own inline dedup/cap loop. This
    fixture is what PROVES the delegation, and what catches anyone re-introducing a second
    loop later.

    The last row is the essential one — it repeats a reading the cap TRUNCATED, and that is
    the only case where the two mechanics disagree:

      * an inline loop capping with `truncated += 1; continue` never adds the truncated key to
        its `existing` set, so the repeat looks NEW and is truncated again
        -> (created 3, duplicates 1, skipped 1, rejected 1) with truncated=2;
      * `plan_import` adds every KEPT key to `seen` BEFORE slicing to `max_rows`, so the repeat
        is a duplicate
        -> (created 3, duplicates 2, skipped 1, rejected 1) with truncated=1.

    Those are different answers to the same file, which is why the fix was one helper and not a
    pinning test. (An earlier draft of this fixture put its only duplicate BEFORE the cap, where
    both mechanics agree — so it passed over provably unequal code.)

    If this ever fails, do NOT adjust the numbers: a second dedup implementation has appeared.
    Delete it and call `plan_import`.
    """
    monkeypatch.setattr("app.api.measurement.MAX_IMPORT_ROWS", 3)
    mixed = (
        b"metric,value,unit,date\n"
        b"weight,80.5,kg,2024-03-01T07:00:00\n"  # new
        b"weight,80.5,kg,2024-03-01T07:00:30\n"  # same minute -> duplicate of the above
        b"weight,-999,kg,2024-03-03T07:00:00\n"  # implausible -> rejected
        b"weight,notanumber,kg,2024-03-04T07:00:00\n"  # unreadable -> skipped
        b"weight,81.2,kg,2024-03-05T07:00:00\n"  # new
        b"weight,82.0,kg,2024-03-06T07:00:00\n"  # new
        b"weight,83.0,kg,2024-03-07T07:00:00\n"  # new, and over the cap of 3 -> truncated
        b"weight,83.0,kg,2024-03-07T07:00:30\n"  # SAME MINUTE as the truncated row above
    )

    old_token, old_unit, old_self = await _ctx(client, "rival-legacy@example.com")
    legacy = (
        await client.post(
            f"/families/{old_unit}/measurements/import",
            headers=_auth(old_token),
            data={"member_id": str(old_self), "fmt": "csv"},
            files={"file": ("mixed.csv", mixed, "text/csv")},
        )
    ).json()

    new_token, new_unit, new_self = await _ctx(client, "rival-twophase@example.com")
    preview = await _preview(client, new_token, new_unit, new_self, mixed, filename="mixed.csv")
    run = (
        await client.post(
            f"/families/{new_unit}/measurements/import/{preview['run_id']}/commit",
            headers=_auth(new_token),
        )
    ).json()

    legacy_counts = (
        legacy["created"],
        legacy["duplicates"],
        legacy["skipped"],
        len(legacy["rejected"]),
    )
    run_counts = (run["created"], run["duplicates"], run["skipped"], run["rejected_count"])
    # (created, duplicates, skipped, rejected_count). The `2` is the whole point: row 2 is a
    # same-minute repeat BEFORE the cap and row 8 is a same-minute repeat of the TRUNCATED row 7.
    # Only a `plan_import`-backed path counts the second one as a duplicate; an inline loop that
    # caps before `existing.add(key)` would answer (3, 1, 1, 1) here with truncated=2.
    assert legacy_counts == run_counts == (3, 2, 1, 1)

    # The invariant on a completed run: rows == created + duplicates + rejected_count.
    assert run["rows"] == 6
    assert run["rows"] == run["created"] + run["duplicates"] + run["rejected_count"]

    # And the cap dropped the same ONE reading on both paths — the legacy endpoint can only say
    # so in its leading notice, the two-phase path carries it as a first-class count.
    assert legacy["errors"][0] == "only the first 3 readings were imported"
    assert preview["truncated"] == 1


def test_the_new_import_endpoints_are_swept_not_skipped(client):
    """The demo/viewer write rule, as executable fact.

    A preview persists an ImportRun row, so it counts as a WRITE. Both mutation sweeps read
    the LIVE spec and must therefore pick these up with no skip entry of any kind (the hosted
    demo's sweep is checked by the hosted suite). If a
    future change adds one, this test says so out loud instead of the exemption being
    discovered years later.
    """
    from app.main import app as _app
    from tests.test_viewer_permissions import _WALKER_SKIP

    paths = set(_app.openapi()["paths"])
    preview = "/families/{family_id}/measurements/import/preview"
    commit = "/families/{family_id}/measurements/import/{run_id}/commit"
    history = "/families/{family_id}/import-runs"
    assert {preview, commit, history} <= paths

    for path in (preview, commit):
        assert ("post", path) not in _WALKER_SKIP, f"{path} was exempted from the viewer walker"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "credentials"),
    [
        ("withings", (None, None)),
        ("oura", (None, None)),
        ("fitbit", (None, None)),
        ("dexcom", (None, None)),
        ("polar", (None, None)),
        ("dexcom", ("id", None)),
        ("dexcom", (None, "secret")),
    ],
)
@pytest.mark.parametrize("path", ["authorize", "native-authorize", "complete"])
async def test_unconfigured_oauth_connect_is_404(client, monkeypatch, provider, credentials, path):
    monkeypatch.setattr(oauth_health, "_credentials", lambda _: credentials)
    # Exercise missing configuration independently of Fitbit's API retirement.
    monkeypatch.setattr(oauth_health, "fitbit_connect_retired", lambda: False)
    token, unit, self_id = await _ctx(client, "oauth-unconfigured@example.com")
    base = f"/families/{unit}/integrations/oauth/{provider}"
    if path == "complete":
        state = oauth_health.sign_state(provider, uuid.UUID(unit), uuid.UUID(self_id))
        response = await client.post(
            f"{base}/complete",
            headers=_auth(token),
            json={"member_id": self_id, "code": "test-code", "state": state},
        )
    else:
        response = await client.get(
            f"{base}/authorize",
            headers=_auth(token),
            params={"member_id": self_id, "native": path == "native-authorize"},
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "This connection isn't set up on this server."
    listed = await client.get(f"/families/{unit}/integrations", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json() == []


async def test_polar_oauth_completion_runs_direct_sync_and_persists_credentials(
    client, monkeypatch
):
    from unittest.mock import AsyncMock

    import app.db as app_db
    from app.api import integrations as integrations_api

    token, unit, self_id = await _ctx(client, "polar-direct-api@example.com")
    monkeypatch.setattr(oauth_health, "is_enabled", lambda provider: provider == "polar")
    monkeypatch.setattr(integrations_api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(
        oauth_health,
        "exchange_code",
        AsyncMock(
            return_value={
                "access_token": "AT",
                "refresh_token": "RT",
                "x_user_id": 42,
                "scope": "accesslink.read_all",
                "token_type": "Bearer",
            }
        ),
    )
    calls = []

    async def sync(session, row, principal, *, reauthorize=None):
        bundle = await oauth_health._load_bundle(session, row, principal)
        assert bundle["x_user_id"] == 42
        assert row.provider == "polar"
        row.reading_count = 6
        row.last_synced_at = datetime.datetime.now(datetime.UTC)
        calls.append(row.id)
        return 6

    monkeypatch.setattr(oauth_health, "sync_oauth_integration", sync)
    publication = AsyncMock()
    monkeypatch.setattr(integrations_api, "publish_change", publication)
    state = oauth_health.sign_state("polar", uuid.UUID(unit), uuid.UUID(self_id))
    response = await client.post(
        f"/families/{unit}/integrations/oauth/polar/complete",
        headers=_auth(token),
        json={"code": "code", "state": state, "member_id": self_id},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "active" and body["reading_count"] == 6
    assert body["last_synced_at"] is not None
    assert calls == [uuid.UUID(body["id"])]
    assert "sync_state" not in body
    assert [call.args[1:] for call in publication.await_args_list] == [
        (uuid.UUID(unit), "measurements"),
        (uuid.UUID(unit), "integrations"),
    ]
    async with app_db.SessionLocal() as session:
        stored = await session.get(Integration, calls[0])
        assert stored is not None and stored.credentials_ciphertext != b""
        assert stored.reading_count == 6


async def test_oauth_completion_refuses_pending_erasure_before_exchange_and_sync(
    client, monkeypatch
):
    from unittest.mock import AsyncMock

    import app.db as app_db
    from app.api import integrations as integrations_api
    from app.models.family import FamilyMember

    token, unit, _ = await _ctx(client, "polar-pending-erasure@example.com")
    async with app_db.SessionLocal() as session:
        member = FamilyMember(
            family_id=uuid.UUID(unit),
            display_name="Pending erasure",
            erasure_requested_at=datetime.datetime.now(datetime.UTC),
        )
        session.add(member)
        await session.commit()
        member_id = member.id

    monkeypatch.setattr(oauth_health, "is_enabled", lambda provider: provider == "polar")
    monkeypatch.setattr(integrations_api, "integration_enabled_for", AsyncMock(return_value=True))
    exchange = AsyncMock(return_value={"access_token": "AT", "x_user_id": 42})
    sync = AsyncMock(return_value=0)
    monkeypatch.setattr(oauth_health, "exchange_code", exchange)
    monkeypatch.setattr(oauth_health, "sync_oauth_integration", sync)
    state = oauth_health.sign_state("polar", uuid.UUID(unit), member_id)
    response = await client.post(
        f"/families/{unit}/integrations/oauth/polar/complete",
        headers=_auth(token),
        json={"code": "code", "state": state, "member_id": str(member_id)},
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "family member not found"
    exchange.assert_not_awaited()
    sync.assert_not_awaited()
    async with app_db.SessionLocal() as session:
        assert (
            not (
                await session.execute(select(Integration).where(Integration.member_id == member_id))
            )
            .scalars()
            .all()
        )


@pytest.mark.parametrize("failed", [False, True])
async def test_polar_manual_sync_returns_the_direct_result(client, monkeypatch, failed):
    import app.db as app_db
    from app.models.feature_flag import FeatureFlag

    token, unit, self_id = await _ctx(client, f"polar-direct-manual-{failed}@example.com")
    async with app_db.SessionLocal() as session:
        session.add(FeatureFlag(key="integration_polar", default_enabled=True))
        row = Integration(
            connected_by_user_id=await _creator_user_id(uuid.UUID(unit), session=session),
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(self_id),
            provider="polar",
            credentials_ciphertext=b"test-only",
        )
        session.add(row)
        await session.commit()
        integration_id = row.id

    async def sync(session, integration, principal, *, reauthorize=None):
        assert integration.id == integration_id
        integration.status = "error" if failed else "active"
        integration.last_error = "partial: spo2" if failed else None
        integration.reading_count = 3
        return 3

    monkeypatch.setattr("app.api.integrations.sync_integration", sync)
    result = await client.post(
        f"/families/{unit}/integrations/{integration_id}/sync", headers=_auth(token)
    )
    assert result.status_code == 200, result.text
    assert result.json()["status"] == ("error" if failed else "active")
    assert result.json()["last_error"] == ("partial: spo2" if failed else None)
    assert result.json()["reading_count"] == 3
    assert "sync_state" not in result.json()


async def test_worker_dispatches_polar_with_the_ordinary_job_id(client, monkeypatch):
    from unittest.mock import AsyncMock

    import app.db as app_db
    from app.worker import main as worker

    _, unit, self_id = await _ctx(client, "polar-direct-worker@example.com")
    async with app_db.SessionLocal() as session:
        active = Integration(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(self_id),
            provider="polar",
            status="active",
            credentials_ciphertext=b"test-only",
        )
        disabled = Integration(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(self_id),
            provider="polar",
            status="disabled",
            credentials_ciphertext=b"test-only",
        )
        session.add_all([active, disabled])
        await session.commit()
        integration_id, disabled_id = active.id, disabled.id
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    monkeypatch.setattr(worker, "provider_enabled", lambda provider: provider == "polar")
    redis = AsyncMock()
    assert await worker.integrations_sync({"redis": redis}) == 1
    redis.enqueue_job.assert_awaited_once_with(
        "sync_one_integration", str(integration_id), _job_id=f"intsync:{integration_id}"
    )
    sync = AsyncMock(return_value=0)
    monkeypatch.setattr(worker, "sync_integration", sync)
    assert await worker.sync_one_integration({}, str(integration_id)) == 0
    assert sync.await_count == 1
    assert await worker.sync_one_integration({}, str(disabled_id)) == 0
    assert await worker.sync_one_integration({}, str(uuid.uuid4())) == 0
    assert sync.await_count == 1


@pytest.mark.asyncio
async def test_integration_list_exposes_registry_beta(client):
    import app.db as app_db
    from app.services.integration_registry import INTEGRATIONS

    token, unit, member = await _ctx(client, "beta-list@example.com")
    providers = ["withings", "dexcom", "oura", "fitbit", "strava", "polar", "libreview"]
    async with app_db.SessionLocal() as session:
        for provider in providers:
            session.add(
                Integration(
                    family_id=uuid.UUID(unit),
                    member_id=uuid.UUID(member),
                    provider=provider,
                    status="error",
                    reading_count=0,
                    credentials_ciphertext=b"beta-list-test-fixture",
                )
            )
        await session.commit()
    response = await client.get(f"/families/{unit}/integrations", headers=_auth(token))
    assert response.status_code == 200, response.text
    expected = {d.key: d.beta and not d.switched_off for d in INTEGRATIONS}
    assert {row["provider"]: row["beta"] for row in response.json()} == {
        provider: expected[provider] for provider in providers
    }


async def test_reconnecting_a_provider_replaces_the_bundle_on_the_same_row(client, monkeypatch):
    from unittest.mock import AsyncMock

    from app import db
    from app.api import integrations as api
    from app.models.integration import Integration
    from app.security.principal import Principal
    from app.services import oauth_health as oh
    from tests.test_sleep import _auth, _ctx

    token, family, member = await _ctx(client, f"oura-reconnect-{uuid.uuid4().hex}@example.com")
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    grants = iter([{"access_token": "old-grant"}, {"access_token": "new-grant"}])
    monkeypatch.setattr(oh, "exchange_code", AsyncMock(side_effect=lambda *a, **k: next(grants)))
    seen_cursors = []
    seen_withheld = []
    seen_ledger_keys = []

    async def sync(session, integration, principal, *, reauthorize=None):
        seen_cursors.append(integration.last_synced_at)
        bundle = await oh._load_bundle(session, integration, principal)
        seen_ledger_keys.append(bundle[oh.DEDUP_KEY])
        # The old consent lacked `workout`; the new one has it.
        integration.unavailable = "workout" if bundle["access_token"] == "old-grant" else None
        seen_withheld.append(integration.coverage_withheld)
        integration.coverage_withheld = "sleep"
        integration.last_synced_at = oh._now()
        return 0

    monkeypatch.setattr(oh, "sync_oauth_integration", sync)

    async def complete():
        state = oh.sign_state("oura", uuid.UUID(family), uuid.UUID(member))
        response = await client.post(
            f"/families/{family}/integrations/oauth/oura/complete",
            headers=_auth(token),
            json={"code": "code", "state": state, "member_id": member},
        )
        assert response.status_code == 201, response.text
        return response.json()

    first = await complete()
    assert first["unavailable"] == ["workout"]
    long_ago = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        await session.execute(update(Integration).values(connected_at=long_ago))
        await session.commit()
    second = await complete()
    assert second["id"] == first["id"]
    assert second["unavailable"] == [] and second["status"] == "active"
    # The reconnect re-reads the whole backfill window for the newly granted collections.
    assert seen_cursors[1] is None and seen_withheld == [None, None]
    # Under a new ledger key, that window would be stored a second time.
    assert seen_ledger_keys[0] == seen_ledger_keys[1]
    listed = (await client.get(f"/families/{family}/integrations", headers=_auth(token))).json()
    assert [row["id"] for row in listed if row["provider"] == "oura"] == [first["id"]]
    async with db.SessionLocal() as session:
        rows = (await session.execute(select(Integration))).scalars().all()
        assert len(rows) == 1
        bundle = await oh._load_bundle(session, rows[0], Principal.worker("test"))
        assert bundle["access_token"] == "new-grant"
        # The reconnect is the new coverage anchor, not the row's birth.
        assert rows[0].connected_at.year > 2020


async def test_oauth_completion_member_lock_allows_sync_foreign_key_checks(client, monkeypatch):
    from unittest.mock import AsyncMock

    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql

    from app import db
    from app.api import integrations as api
    from app.services import oauth_health as oh

    token, family, member = await _ctx(client, f"oura-lock-sql-{uuid.uuid4().hex}@example.com")
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(oh, "exchange_code", AsyncMock(return_value={"access_token": "grant"}))
    monkeypatch.setattr(oh, "ensure_fresh", AsyncMock(side_effect=lambda c, p, bundle: bundle))
    monkeypatch.setattr(oh, "fetch_readings", AsyncMock(return_value=oh.FetchResult([], [])))
    # The first request with the keys re-seals the names the sign-up left, under their own locks.
    await client.get(f"/families/{family}/members", headers=_auth(token))
    locks = []

    def track_sql(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is None:
            return
        stmt = context.compiled.statement
        if getattr(stmt, "_for_update_arg", None) is not None and any(
            getattr(table, "name", None) in {"family_members", "integrations"}
            for table in stmt.get_final_froms()
        ):
            sql = str(stmt.compile(dialect=postgresql.dialect()))
            # Not the re-sealing of what arrived without keys, which picks rows by their first byte.
            if "substr(" not in sql:
                locks.append(sql)

    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", track_sql)
    try:
        state = oh.sign_state("oura", uuid.UUID(family), uuid.UUID(member))
        response = await client.post(
            f"/families/{family}/integrations/oauth/oura/complete",
            headers=_auth(token),
            json={"code": "code", "state": state, "member_id": member},
        )
        assert response.status_code == 201, response.text
    finally:
        event.remove(engine, "before_cursor_execute", track_sql)
    # Connect holds the person/grant pair. Credential read and final apply also
    # lock the grant while checking actor authority and the current grant identity.
    assert ["member" if "FROM family_members" in sql else "grant" for sql in locks] == [
        "member",
        "grant",
        "grant",
        "grant",
        "grant",
        "grant",
        "grant",
    ]
    assert all(
        sql.endswith("FOR NO KEY UPDATE" if "FROM family_members" in sql else "FOR UPDATE")
        for sql in locks
    )


async def test_reconnect_during_initial_vendor_pull_keeps_new_grant_and_discards_old_night(
    client, monkeypatch
):
    """The committed connect survives unlocked I/O; stale results cannot undo reconnect."""
    from unittest.mock import AsyncMock

    from app import db
    from app.api import integrations as api
    from app.models.sleep import SleepEntry
    from app.security.principal import Principal
    from app.services import oauth_health as oh
    from tests.test_connector_activity import night

    token, family, member = await _ctx(
        client, f"oura-pull-reconnect-{uuid.uuid4().hex}@example.com"
    )
    state = oh.sign_state("oura", uuid.UUID(family), uuid.UUID(member))
    monkeypatch.setattr(oh, "_now", lambda: datetime.datetime(2024, 1, 17, tzinfo=datetime.UTC))
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))

    async def exchange(client, provider, code, *, native=False):
        return {"access_token": code}

    monkeypatch.setattr(oh, "exchange_code", exchange)
    monkeypatch.setattr(oh, "ensure_fresh", AsyncMock(side_effect=lambda c, p, bundle: bundle))
    pulling = asyncio.Event()
    release = asyncio.Event()
    first_id = None

    async def fetch(client, provider, token, since, until, *, scopes=None):
        nonlocal first_id
        if token == "first-grant":
            # Independent visibility proves the grant committed before vendor I/O.
            async with db.SessionLocal() as session:
                row = (await session.scalars(select(Integration))).one()
                first_id = row.id
                assert (await oh._load_bundle(session, row, Principal.worker("test")))[
                    "access_token"
                ] == "first-grant"
            pulling.set()
            await release.wait()
            return oh.FetchResult([], [], nights=[night()])
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "fetch_readings", fetch)

    async def complete(code):
        return await client.post(
            f"/families/{family}/integrations/oauth/oura/complete",
            headers=_auth(token),
            json={"code": code, "state": state, "member_id": member},
        )

    first = asyncio.create_task(complete("first-grant"))
    try:
        await asyncio.wait_for(pulling.wait(), timeout=10)
        second = await asyncio.wait_for(complete("second-grant"), timeout=10)
        assert second.status_code == 201, second.text
        assert second.json()["id"] == str(first_id)
        release.set()
        response = await asyncio.wait_for(first, timeout=10)
        assert response.status_code == 201, response.text
        assert response.json()["id"] == str(first_id)
    finally:
        release.set()
        if not first.done():
            first.cancel()
        await asyncio.gather(first, return_exceptions=True)

    async with db.SessionLocal() as session:
        row = (await session.scalars(select(Integration))).one()
        assert (await oh._load_bundle(session, row, Principal.worker("test")))[
            "access_token"
        ] == "second-grant"
        assert (await session.scalars(select(SleepEntry))).all() == []


@pytest.mark.pg
@pytest.mark.pg_race
async def test_reconnect_overlapping_a_sync_inserting_a_night_has_no_deadlock(
    pg_race, pg_client, monkeypatch, frozen_app_clock
):
    """A post-network sync holds families before its grant/member FK writes."""
    from unittest.mock import AsyncMock

    from sqlalchemy import text

    from app.api import integrations as api
    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.security.principal import Principal
    from app.services import oauth_health as oh
    from app.services.inbound_mail import retention
    from tests.test_connector_activity import night
    from tests.test_oauth_sync import _make_integration

    token, family, member = await _ctx(pg_client, f"oura-fk-race-{uuid.uuid4().hex}@example.com")
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    actor = await _creator_user_id(family)
    iid = await _make_integration(
        family, member, {"access_token": "old-grant"}, connected_by_user_id=actor
    )
    state = oh.sign_state("oura", family_id, member_id)
    from dataclasses import replace

    from app.services.oauth_health import SleepSegment

    original_night = night()
    start = frozen_app_clock - datetime.timedelta(hours=14)
    end = frozen_app_clock - datetime.timedelta(hours=6)
    assert start.date() < end.date()
    pulled = replace(
        original_night,
        start=start,
        end=end,
        tz_offset_min=0,
        duration_min=480,
        stages=[SleepSegment("light", start, end)],
    )
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(oh, "exchange_code", AsyncMock(return_value={"access_token": "new-grant"}))
    monkeypatch.setattr(oh, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))

    async def fetch(client, provider, access, since, until, **kwargs):
        return oh.FetchResult([], [], nights=[pulled] if access == "old-grant" else [])

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    gate = pg_race.checkpoint("before-sleep-fk")
    gate.start.set()
    persist = oh._persist_pulled_activities

    async def paused(*args, **kwargs):
        if kwargs["result"].nights and not gate.arrived.is_set():
            await gate.pause()
        nights, workouts = await persist(*args, **kwargs)
        if kwargs["result"].nights:
            assert nights.created == 1 and nights.skipped == 0
        return nights, workouts

    monkeypatch.setattr(oh, "_persist_pulled_activities", paused)
    pids = {}
    waiting = asyncio.Event()
    lock = retention.acquire_family_crypto_lock

    async def tracked(session, fid, **kwargs):
        pid = await session.scalar(text("SELECT pg_backend_pid()"))
        if gate.arrived.is_set() and pid != pids.get("sync"):
            pids["reconnect"] = pid
            waiting.set()
        return await lock(session, fid, **kwargs)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", tracked)

    async def sync():
        async with pg_race.participant("sync") as participant:
            pids["sync"] = participant.pid
            row = await participant.session.get(Integration, iid)
            assert (
                await oh.sync_oauth_integration(
                    participant.session, row, Principal.worker("integrations")
                )
                == 0
            )
            assert row.status == "active" and row.last_error is None
            assert oh.sync_resources(row, 0) == ("sleep", "notifications", "integrations")
            await participant.session.commit()

    async def reconnect():
        await gate.arrived.wait()
        task = asyncio.create_task(
            pg_client.post(
                f"/families/{family}/integrations/oauth/oura/complete",
                headers=_auth(token),
                json={"code": "code", "state": state, "member_id": member},
            )
        )
        try:
            await waiting.wait()
            await pg_race.assert_blocked(pids["reconnect"], pids["sync"])
            gate.release.set()
            response = await task
            assert response.status_code == 201, response.text
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    await pg_race.run(sync, reconnect)
    async with pg_race.observer() as observer:
        rows = list(
            await observer.scalars(select(SleepEntry).where(SleepEntry.member_id == member_id))
        )
        assert len(rows) == 1 and rows[0].source_app == "Oura"
        assert rows[0].source == ObservationSource.device
        # night_of is the wake date, including when bedtime was the previous day.
        assert rows[0].night_of == end.date()
        row = await observer.get(Integration, iid)
        assert row.connected_by_user_id == actor
        assert (await oh._load_bundle(observer, row, Principal.worker("test")))[
            "access_token"
        ] == "new-grant"


@pytest.mark.pg
async def test_concurrent_first_oauth_completions_reuse_the_same_row(pg_client, monkeypatch):
    """The member lock serializes the absent-row case on two real PostgreSQL sessions."""
    from unittest.mock import AsyncMock

    from sqlalchemy import text

    from app import db
    from app.api import integrations as api
    from app.security.principal import Principal
    from app.services import oauth_health as oh

    token, family, member = await _ctx(pg_client, f"oura-first-race-{uuid.uuid4().hex}@example.com")
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))

    async def exchange(client, provider, code, *, native=False):
        return {"access_token": code}

    monkeypatch.setattr(oh, "exchange_code", exchange)
    first_staged = asyncio.Event()
    second_fetch = asyncio.Event()
    release_first = asyncio.Event()
    holder_pid = None
    real_store = oh.store_bundle

    async def store(session, integration, bundle, principal):
        nonlocal holder_pid
        await real_store(session, integration, bundle, principal)
        if bundle["access_token"] == "first-grant":
            await session.flush()
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            first_staged.set()
            await release_first.wait()

    async def fetch(client, provider, token, since, until, *, scopes=None):
        if token == "second-grant":
            second_fetch.set()
        return oh.FetchResult([], [])

    # Park the actual credential write before commit, not the vendor phase:
    # the latter deliberately releases all locks.
    monkeypatch.setattr(oh, "store_bundle", store)
    monkeypatch.setattr(oh, "ensure_fresh", AsyncMock(side_effect=lambda c, p, bundle: bundle))
    monkeypatch.setattr(oh, "fetch_readings", fetch)

    async def complete(code):
        state = oh.sign_state("oura", uuid.UUID(family), uuid.UUID(member))
        return await pg_client.post(
            f"/families/{family}/integrations/oauth/oura/complete",
            headers=_auth(token),
            json={"code": code, "state": state, "member_id": member},
        )

    first = asyncio.create_task(complete("first-grant"))
    second = None
    try:
        await asyncio.wait_for(first_staged.wait(), timeout=10)
        second = asyncio.create_task(complete("second-grant"))
        # Prove actual lock contention, rather than hoping the requests overlap.
        async with db.SessionLocal() as observer, asyncio.timeout(10):
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder_pid},
            ):
                assert not second_fetch.is_set(), (
                    "second first-connect inserted before the first committed"
                )
                if second.done():
                    response = second.result()
                    pytest.fail(
                        f"second completion finished without serialization: {response.text}"
                    )
                await asyncio.sleep(0.01)
        assert not second_fetch.is_set()
        release_first.set()
        responses = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
    finally:
        release_first.set()
        tasks = [first] + ([second] if second is not None else [])
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    assert [r.status_code for r in responses] == [201, 201], [r.text for r in responses]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    async with db.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(Integration).where(
                        Integration.family_id == uuid.UUID(family),
                        Integration.member_id == uuid.UUID(member),
                        Integration.provider == "oura",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        bundle = await oh._load_bundle(session, rows[0], Principal.worker("test"))
        assert bundle["access_token"] == "second-grant"


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
async def test_health_algorithm_refusal_is_typed_and_atomic(client, refusing_parser_client, entry):
    from sqlalchemy import func

    from app.db import SessionLocal as TestSession
    from app.models.import_run import ImportRun
    from app.models.measurement import HealthDataSource, Measurement

    token, family, member = await _ctx(client, "health-refuse@example.com")
    path = f"/families/{family}/measurements/import" + ("/preview" if entry == "preview" else "")
    response = await client.post(
        path,
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", b"metric,value,date\nweight,80,2026-10-16\n", "text/csv")},
    )
    assert response.status_code == 503 and response.json()["detail"]["code"] == "parser_unavailable"
    assert response.headers["Retry-After"] == "5"
    async with TestSession() as session:
        for model in (ImportRun, Measurement, HealthDataSource):
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.family_id == uuid.UUID(family))
                )
                == 0
            )


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
async def test_health_algorithm_warning_leads_considered_prefix(client, monkeypatch, entry):
    from app.api import measurement

    monkeypatch.setattr(measurement, "MAX_IMPORT_ROWS", 3)
    token, family, member = await _ctx(client, "health-prefix@example.com")
    data = (
        b"metric,value,date\n"
        + b"weight,bad,2026-10-16\n" * 30
        + b"weight,80,2026-10-16\n" * 20_001
    )
    path = f"/families/{family}/measurements/import" + ("/preview" if entry == "preview" else "")
    response = await client.post(
        path,
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", data, "text/csv")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    messages = body["warnings"] if entry == "preview" else body["errors"]
    assert messages[:2] == [
        "stopped after 20000 readings (very large export)",
        "Additional input was not counted; split the file to import the rest.",
    ]
    assert body["skipped"] == 30
    if entry == "preview":
        assert body["rows"] == body["staged"] + body["duplicates"] + len(body["rejected"])
        assert body["rows"] + body["truncated"] == 19970


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
async def test_health_algorithm_crypto_lock_precedes_fresh_authority(client, monkeypatch, entry):
    from app.api import measurement

    token, family, member = await _ctx(client, "health-crypto-fence@example.com")
    rechecks = []
    real_recheck = measurement.recheck_session_upload_authority

    async def recheck(session, authority):
        # Observe the current transaction, including locks taken by the shared
        # mirror-set helper rather than this module's single-family alias.
        locks = list(session.info.get("family_crypto_locks", {}))
        assert authority.family_id in locks, "fresh authority ran before the crypto lock"
        assert locks == sorted(set(locks))
        rechecks.append(locks)
        return await real_recheck(session, authority)

    monkeypatch.setattr(measurement, "recheck_session_upload_authority", recheck)
    response = await client.post(
        f"/families/{family}/measurements/import" + ("/preview" if entry == "preview" else ""),
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", b"metric,value,date\nweight,80,2026-10-16\n", "text/csv")},
    )
    assert response.status_code == 201, response.text
    assert len(rechecks) == 1


@pytest.mark.security_foundation
@pytest.mark.parametrize("configured,effective", [(1, 1), (50, 25)])
async def test_health_algorithm_advertises_effective_file_cap(
    client, monkeypatch, configured, effective
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_upload_mb", configured)
    token, family, member = await _ctx(client, "health-effective-cap@example.com")
    preview = await _preview(
        client, token, family, member, b"metric,value,date\nweight,80,2026-10-16\n"
    )
    assert preview["limits"]["max_upload_mb"] == effective
    history = await client.get(f"/families/{family}/import-runs", headers=_auth(token))
    assert history.json()["limits"]["max_upload_mb"] == effective


@pytest.mark.security_foundation
@pytest.mark.parametrize("discovery", ["profile", "health"])
async def test_health_algorithm_new_unlocked_destination_refuses_atomically(
    client, monkeypatch, discovery
):
    from sqlalchemy import func

    from app.api import measurement
    from app.db import SessionLocal
    from app.models.measurement import Measurement
    from app.services import profile_sync

    token, family, member = await _ctx(client, "health-new-destination@example.com")
    module = profile_sync if discovery == "profile" else measurement
    name = "_profile_family_ids" if discovery == "profile" else "_health_write_families"
    real = getattr(module, name)
    rechecks = []
    new_destination = uuid.UUID(int=1)

    async def destinations(session, *args, **kwargs):
        result = await real(session, *args, **kwargs)
        held = set(session.info.get("family_crypto_locks", {}))
        if not held:
            assert discovery == "profile"  # Initial discovery precedes the freeze.
            return result
        assert uuid.UUID(family) in held
        assert new_destination not in held
        rechecks.append(held)
        return result | {new_destination}

    monkeypatch.setattr(module, name, destinations)
    response = await client.post(
        f"/families/{family}/measurements/import",
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", b"metric,value,date\nweight,80,2026-10-16\n", "text/csv")},
    )
    assert response.status_code == 409
    assert len(rechecks) == 1
    async with SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == uuid.UUID(family))
            )
            == 0
        )


@pytest.mark.parametrize("query", ["", "?report_skipped_cloud=true"])
async def test_an_empty_batch_records_the_sync_on_its_source(client, query):
    """A phone that shares only sleep has no readings: its sync still shows on the source."""
    token, unit, member = await _ctx(client, f"empty{len(query)}@example.com")
    src = (
        await client.post(
            f"/families/{unit}/health-sources",
            headers=_auth(token),
            json={"member_id": member, "kind": "google_health", "label": "Phone"},
        )
    ).json()
    assert src["last_synced_at"] is None
    r = await client.post(
        f"/families/{unit}/measurements/batch{query}",
        headers=_auth(token),
        json={"source_id": src["id"], "measurements": []},
    )
    assert r.status_code in (200, 201), r.text
    (row,) = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    assert row["last_synced_at"] is not None
    assert row["reading_count"] == 0
