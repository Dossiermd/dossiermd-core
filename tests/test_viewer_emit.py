"""The archive's offline-viewer emission path: bundle, shards, boot, and the API shape.

The viewer is a real app reading real data out of the archive, so three things have to
hold and none of them are visible by eye:

* the committed bundle ships in every archive, and its absence is a loud build error;
* every shard file is ONE parseable statement whose payload can never break out of its
  script tag, and the shards together are exactly the dataset ``data/*.json`` carries;
* every shard row satisfies the ``*Out`` schema the viewer's reused components are typed
  against — the check that stops the emitter and the UI drifting apart silently.

Plus the two things that must NOT change: an archive with a ``viewer/`` folder still
imports (and nothing in ``viewer/`` can smuggle in a document), and so does one without.

The COMMITTED bundle's own claims — what it can render, which feature keys it knows, the
protocol it was built against — are held against the backend in ``tests/test_viewer_assets.py``
(Gate A); this file is about what the exporter WRITES.
"""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app import db
from app.export.portable import _DATA_KEYS, ARCHIVE_TOTAL_CAP_MULTIPLIER
from app.export.viewer import (
    BOOT_PROTOCOL,
    MEASUREMENTS_DAILY_KEY,
    VIEWER_DATASETS,
    daily_buckets,
)
from app.models.feature_flag import FeatureFlag
from app.schemas.hubs import HubDataOut, HubOut
from app.services.hubs.archive import HUB_DATA_KEY
from tests.recent_auth_cases import proof_headers
from tests.test_portable import DOC, _auth, _ctx, _seed

VIEWER_FILES = ("viewer/app.js", "viewer/app.css", "viewer/viewer-manifest.json")
BREAKOUT = 'Asthma </script><!-- "escape"'


def shard_payload(text: str, key: str, part: int = 0) -> dict:
    """Strip the delivery wrapper off a shard file and parse the payload it pushes.

    ``<\\!--`` is a JavaScript-only escape (JS drops the unknown backslash, JSON rejects
    it), so undo that one before parsing — the file is a script, not a JSON document.
    """
    prefix = (
        "window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];"
        f'window.__DMD_DELIVER__.push(["{key}",{part},'
    )
    assert text.startswith(prefix), f"unexpected shard wrapper: {text[:160]!r}"
    assert text.endswith("]);"), f"unexpected shard tail: {text[-40:]!r}"
    body = text[len(prefix) : -len("]);")]
    parsed = json.loads(body.replace("<\\!--", "<!--"))
    assert isinstance(parsed, dict)
    return parsed


async def _seed_extra(client, token, unit_id, self_id) -> None:
    """The domains ``tests/test_portable._seed`` doesn't reach, so every dataset in the
    archive has at least one row whose shard shape is actually checked."""
    # The baseline migration holds these domains OFF at launch. Enable fixture writes for
    # this family only; archive/export itself must never require a product flag.
    async with db.SessionLocal() as session:
        for key in ("insurance", "genetics", "treatments"):
            row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
            if row is None:
                row = FeatureFlag(key=key, default_enabled=False)
                session.add(row)
            row.rules = {"allow": {"families": [str(unit_id)]}}
        await session.commit()
    h = _auth(token)
    members = (await client.get(f"/families/{unit_id}/members", headers=h)).json()
    other = next(m["id"] for m in members if m["id"] != self_id)

    async def post(path: str, body: dict) -> dict:
        resp = await client.post(f"/families/{unit_id}{path}", json=body, headers=h)
        assert resp.status_code in (200, 201), f"{path}: {resp.text}"
        return resp.json()

    # A record whose decrypted title would end the script tag if the shard didn't escape.
    explained = await post(
        "/records", {"member_id": self_id, "record_type": "condition", "title": BREAKOUT}
    )
    # A real saved artifact, emitted through the same private envelope as export/import.
    from uuid import UUID

    from app.schemas.record_explanations import SourceRef
    from tests.test_record_explanation_lifecycle import _persist

    uid = UUID((await client.get("/me", headers=h)).json()["id"])
    async with db.SessionLocal() as session:
        await _persist(
            session, (token, unit_id, self_id), uid, SourceRef(kind="record", id=explained["id"])
        )
    await post(
        "/relationships",
        {
            "from_member_id": other,
            "to_member_id": self_id,
            "relation_type": "parent",
            "note": "mum",
        },
    )
    await post(
        "/episodes",
        {
            "member_id": self_id,
            "started_at": "2026-06-02T08:00:00Z",
            "ended_at": "2026-06-02T14:00:00Z",
            "kind": "migraine",
            "severity": 7,
            "notes": "aura first",
            "fields": {"aura": "yes"},
        },
    )
    await post(
        "/care-providers",
        {"member_id": self_id, "name": "Dr Ada", "specialty": "GP", "phone": "555-0100"},
    )
    policy = await post(
        "/insurance-policies",
        {"member_id": self_id, "insurer": "Acme Health", "policy_number": "P-1"},
    )
    await post(
        "/insurance-claims",
        {
            "member_id": self_id,
            "policy_id": policy["id"],
            "service_date": "2026-05-01",
            "billed_amount": 120.0,
        },
    )
    await post(
        "/medical-expenses",
        {
            "member_id": self_id,
            "expense_date": "2026-05-02",
            "amount": 42.0,
            "category": "prescription",
        },
    )
    await post(
        "/newborn-logs",
        {
            "member_id": self_id,
            "kind": "bottle",
            "started_at": "2026-06-03T02:00:00Z",
            "volume_ml": 90.0,
        },
    )
    await post(
        "/genetic-variants",
        {"member_id": self_id, "gene": "BRCA1", "variant": "c.68_69del", "lab": "City Genetics"},
    )
    await post(
        "/treatment-cycles",
        {
            "member_id": self_id,
            "started_on": "2026-04-01",
            "cycle_length_days": 21,
            "regimen": "FOLFOX",
        },
    )
    await post(
        "/assessments",
        {
            "member_id": self_id,
            "questionnaire_key": "phq9",
            "taken_on": "2026-05-05",
            "answers": {f"q{i}": 1 for i in range(1, 10)},
        },
    )
    await post(
        "/lab-panels",
        {
            "member_id": self_id,
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": "2026-05-06",
            "lab_name": "City Labs",
            "results": [{"analyte": "ldl", "value": 3.1, "unit": "mmol/L"}],
        },
    )
    supplements = (await client.get(f"/families/{unit_id}/supplements", headers=h)).json()
    await post(
        f"/supplements/{supplements[0]['id']}/log",
        {"taken_on": datetime.date.today().isoformat()},
    )
    routines = (await client.get(f"/families/{unit_id}/workout-routines", headers=h)).json()
    await post(
        "/workout-plans",
        {"name": "Week A", "days": [{"label": "Mon", "routine_id": routines[0]["id"]}]},
    )
    await post(f"/members/{self_id}/intake-submissions", {"answers": {}})

    # A hub layout (data/hubs.json) — hub_builder is fail-closed, so switch it on here.
    from tests.hub_helpers import enable_flag

    await enable_flag("hub_builder")
    await post(f"/members/{self_id}/hubs", {"mode": "blank", "title": "Energy"})


async def _archive(client, email: str, *, proof_code=None) -> tuple[zipfile.ZipFile, str, str, str]:
    """A fully-seeded archive. Returns (zip, token, unit_id, self_member_id)."""
    token, unit_id, self_id = await _ctx(client, email)
    await _seed(client, token, unit_id, self_id)
    await _seed_extra(client, token, unit_id, self_id)
    resp = await client.get(
        f"/families/{unit_id}/archive",
        headers=await proof_headers(
            client, _auth(token), unit_id, totp_code=proof_code() if proof_code else None
        ),
    )
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content)), token, unit_id, self_id


# --- 1. the committed bundle -------------------------------------------------------


def test_devices_are_account_metadata_outside_all_family_artifacts():
    from app.backup.archive import BACKUP_TABLES
    from app.export.portable import ARCHIVE_TABLES
    from app.models.device import UserDevice

    assert "family_id" not in UserDevice.__table__.columns
    assert "user_devices" not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    assert "user_devices" not in ARCHIVE_TABLES
    assert {
        "user_devices",
        "devices",
        "last_ip",
        "ip_source",
        "os_name",
        "browser_name",
        "totp_recovery_generation",
        "totp_recovery_acknowledged_at",
    }.isdisjoint(_DATA_KEYS)
    from app.backup.archive import BACKUP_EXCLUDED_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES

    for exclusions in (BACKUP_EXCLUDED_TABLES, ARCHIVE_EXCLUDED_TABLES):
        for table in ("users", "user_devices"):
            assert (
                exclusions[table]
                == "Account authentication state; never restored or exported with family health data."
            )


def test_account_format_styles_are_excluded_from_archive_datasets():
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.models.user import User

    assert {"date_style", "time_style"} <= set(User.__table__.columns.keys())
    assert "users" in ARCHIVE_EXCLUDED_TABLES
    assert "users" not in ARCHIVE_TABLES
    assert {"users", "date_style", "time_style"}.isdisjoint(_DATA_KEYS)


@pytest.mark.asyncio
async def test_account_styles_ride_the_viewer_context_and_no_dataset(client):
    token, unit_id, _ = await _ctx(client, "format-viewer@example.com")
    response = await client.patch(
        "/me", json={"date_style": "long", "time_style": "h12"}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    response = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["viewer_context"]["version"] == 2
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        assert boot["viewer_context"] == manifest["viewer_context"]
        assert boot["viewer_context"]["user"]["date_style"] == "long"
        assert boot["viewer_context"]["user"]["time_style"] == "h12"
        for name in archive.namelist():
            if name != "viewer/data/boot.js" and name.startswith(("data/", "viewer/data/")):
                payload = archive.read(name)
                assert b'"date_style"' not in payload
                assert b'"time_style"' not in payload


@pytest.mark.asyncio
async def test_archive_and_viewer_shards_exclude_device_identity(client, monkeypatch):

    from tests.account_security_artifacts import assert_no_account_state, seed_account_security
    from tests.test_twofa import _code

    security_sentinels = []
    seeded = _seed_extra

    async def seed_with_device(client, token, unit_id, self_id):
        await seeded(client, token, unit_id, self_id)
        _, _, sentinels = await seed_account_security(client, token)
        security_sentinels.extend(sentinels)

    monkeypatch.setattr("tests.test_viewer_emit._seed_extra", seed_with_device)
    z, token, unit_id, _ = await _archive(
        client, "device-exclusion@example.com", proof_code=lambda: _code(security_sentinels[5])
    )
    names = z.namelist()
    assert not any("device" in name for name in names if name.startswith(("data/", "viewer/data/")))
    payloads = [
        z.read(name).decode()
        for name in names
        if (name.startswith("data/") and name.endswith(".json"))
        or (name.startswith("viewer/data/") and name.endswith(".js"))
    ]
    for fmt in ("json", "fhir"):
        readable = await client.get(
            f"/families/{unit_id}/export?fmt={fmt}",
            headers=await proof_headers(
                client, _auth(token), unit_id, totp_code=_code(security_sentinels[5])
            ),
        )
        assert readable.status_code == 200, readable.text
        payloads.append(readable.text)
    assert security_sentinels
    assert_no_account_state(payloads, security_sentinels)
    # Include archive manifest, viewer boot/context and the entrypoint, not just shards.
    assert_no_account_state(
        [
            z.read(name).decode()
            for name in names
            if name.endswith((".json", ".html", ".js")) and not name.endswith("app.js")
        ],
        security_sentinels,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("seed_launch_flags", [False, True])
async def test_archive_ships_the_viewer_bundle(client, seed_launch_flags):
    if seed_launch_flags:
        # Match the baseline migration's flag seed, including the rows absent in the SQLite schema.
        async with db.SessionLocal() as session:
            for key in (
                "insurance",
                "year_review",
                "genetics",
                "screening",
                "travel",
                "treatments",
                "hub_builder",
            ):
                row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
                if row is None:
                    row = FeatureFlag(key=key)
                    session.add(row)
                row.default_enabled, row.rules = False, {}
            await session.commit()
    z, *_ = await _archive(client, "viewer-assets@example.com")
    names = set(z.namelist())
    assert "viewer/THIRD-PARTY-LICENSES.txt" in names
    from app.export.viewer import load_viewer_assets

    assert z.read("viewer/THIRD-PARTY-LICENSES.txt") == load_viewer_assets().third_party_licences
    for expected in ("index.html", *VIEWER_FILES, "viewer/data/boot.js"):
        assert expected in names, f"missing {expected}"
    assert json.loads(z.read("viewer/viewer-manifest.json"))["boot_protocol"] == BOOT_PROTOCOL

    # The page must work from file:// with the network off, forever: no remote asset can
    # be referenced, and no `type="module"` (modules are blocked by CORS under file://).
    index = z.read("index.html").decode()
    assert "http://" not in index and "https://" not in index
    assert 'type="module"' not in index


# --- 2. the shard protocol ---------------------------------------------------------


@pytest.mark.asyncio
async def test_shards_parse_and_carry_every_row(client):
    z, *_ = await _archive(client, "viewer-shards@example.com")
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")

    assert boot["boot_protocol"] == BOOT_PROTOCOL
    assert boot["manifest"] == json.loads(z.read("manifest.json"))
    assert BOOT_PROTOCOL == boot["boot_protocol"] == 1
    assert boot["viewer_context"] == boot["manifest"].get("viewer_context")
    context = boot["viewer_context"]
    if context is not None:
        assert context["version"] == 2
    # File safety rejects the seed's PDF bytes wearing a DICOM name before rendering.
    # The unsupported original still rides the archive; real/corrupt DICOM preview
    # outcomes are covered in tests/test_viewer_previews.py.
    (slice_document,) = (
        row for row in json.loads(z.read("data/documents.json")) if row["filename"] == "slice1.dcm"
    )
    assert slice_document["content_type"] == "application/octet-stream"
    assert z.read(slice_document["file_path"]) == DOC
    assert boot["previews"] == {}
    assert slice_document["preview_kind"] == "unsupported"
    assert slice_document["file_path"].endswith(".bin")
    index = {d["key"]: d for d in boot["datasets"]}

    for key in _DATA_KEYS:
        full = json.loads(z.read(f"data/{key}.json"))
        assert full, f"{key} has no rows — seed it in _seed_extra so its shape is checked"
        entry = index[key]
        assert entry["rows"] == len(full), key
        rows = []
        for part, name in enumerate(entry["files"]):
            rows.extend(shard_payload(z.read(f"viewer/data/{name}").decode(), key, part)["rows"])
        assert len(rows) == len(full), key

    # A decrypted value that would otherwise close the script tag / open an HTML comment.
    records = index["records"]
    raw = z.read(f"viewer/data/{records['files'][0]}").decode()
    assert "<\\/script>" in raw and "<\\!--" in raw
    assert "</script>" not in raw
    titles = [r["title"] for r in shard_payload(raw, "records", 0)["rows"]]
    assert BREAKOUT in titles


@pytest.mark.asyncio
async def test_empty_datasets_emit_no_shard_files(client):
    """An unused domain costs the archive nothing: boot lists it with zero rows and no
    files, rather than shipping an empty script per dataset."""
    token, unit_id, _ = await _ctx(client, "viewer-empty@example.com")
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        empties = [d for d in boot["datasets"] if d["rows"] == 0]
        assert empties, "a fresh unit has empty datasets"
        assert all(d["files"] == [] for d in empties)
        assert not [n for n in z.namelist() if n.startswith("viewer/data/journal_entries")]


# --- 3. registry drift -------------------------------------------------------------


def test_every_exported_dataset_has_a_viewer_spec():
    missing = sorted(set(_DATA_KEYS) - set(VIEWER_DATASETS))
    assert not missing, (
        f"no VIEWER_DATASETS entry for {missing} — add one (schema + adapter) in "
        f"app/export/viewer.py, or the viewer gets rows it has no shape for"
    )


def test_authentication_tables_never_become_viewer_datasets():
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from tests.test_scaling_backup import AUTH_EXCLUSION_REASON, AUTH_TABLES

    # Authentication is account state, never offline health data or a viewer section.
    for name in AUTH_TABLES:
        assert ARCHIVE_EXCLUDED_TABLES.get(name) == AUTH_EXCLUSION_REASON
    assert AUTH_TABLES.isdisjoint(ARCHIVE_TABLES)
    assert AUTH_TABLES.isdisjoint(_DATA_KEYS)
    assert AUTH_TABLES.isdisjoint(VIEWER_DATASETS)


# --- 4. API-shaped rows ------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_shard_row_matches_its_api_schema(client):
    z, *_ = await _archive(client, "viewer-shapes@example.com")
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")

    failures: list[str] = []
    for entry in boot["datasets"]:
        if entry["key"] == HUB_DATA_KEY:
            for part, name in enumerate(entry["files"]):
                payload = shard_payload(z.read(f"viewer/data/{name}").decode(), HUB_DATA_KEY, part)
                for row in payload["rows"]:
                    HubOut.model_validate(row["hub"])
                    HubDataOut.model_validate(row["data"])
                    assert row["hub"]["inherited_private"] is False
            continue
        spec = VIEWER_DATASETS.get(entry["key"])
        if spec is None or spec.schema is None:
            continue
        for part, name in enumerate(entry["files"]):
            payload = shard_payload(z.read(f"viewer/data/{name}").decode(), entry["key"], part)
            for row in payload["rows"]:
                if entry["key"] == "hubs":
                    assert row["inherited_private"] is False
                lenient = dict.fromkeys(spec.lenient_fields)
                try:
                    spec.schema.model_validate({**row, **lenient})
                except ValidationError as exc:
                    # One report per dataset, but every dataset's problems in one run.
                    failures.append(f"{entry['key']} ({spec.schema.__name__}): {exc}")
                    break
    assert not failures, "shard rows are not API-shaped:\n" + "\n".join(failures)


@pytest.mark.asyncio
async def test_metric_range_shards_drop_the_favourite_star_but_the_archive_keeps_it(client):
    """The viewer's metric-range rows never carry ``favorite`` (a per-user nav preference,
    see viewer/src/data/datasets.ts); ``data/metric_ranges.json`` keeps it for re-import."""
    z, *_ = await _archive(client, "viewer-range-star@example.com")
    full = json.loads(z.read("data/metric_ranges.json"))
    assert any(r["favorite"] for r in full)
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    entry = next(d for d in boot["datasets"] if d["key"] == "metric_ranges")
    rows = []
    for part, name in enumerate(entry["files"]):
        payload = shard_payload(z.read(f"viewer/data/{name}").decode(), "metric_ranges", part)
        rows.extend(payload["rows"])
    assert len(rows) == len(full)
    assert all("favorite" not in r for r in rows)
    # The diastolic band rides the shard.
    assert any(r["value2_low"] is not None for r in rows)


@pytest.mark.asyncio
async def test_supplement_shards_carry_the_dose_schedule(client):
    """The viewer describes a regimen and measures its adherence from the dose schedule, so
    every supplement row carries one — for an item saved with a schedule, and for one saved
    with only a legacy ``frequency`` (which the create path translates and stores). A row
    with NO stored schedule is covered by test_portable's
    ``test_row_without_a_stored_schedule_exports_what_the_live_app_shows``."""
    token, unit_id, self_id = await _ctx(client, "viewer-schedule@example.com")
    h = _auth(token)
    mwf = {
        "pattern": "weekdays",
        "weekdays": [0, 2, 4],
        "anchor_date": "2026-09-07",
        "slots": [{"time": "08:00", "label": None}],
        "remind": False,
        "tz": "Europe/London",
    }
    for body in (
        {"member_id": self_id, "name": "Magnesium", "schedule": mwf},
        {"member_id": self_id, "name": "Zinc", "frequency": "twice_daily"},
    ):
        resp = await client.post(f"/families/{unit_id}/supplements", json=body, headers=h)
        assert resp.status_code == 201, resp.text
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    (entry,) = [d for d in boot["datasets"] if d["key"] == "supplements"]
    rows = {
        r["name"]: r
        for part, name in enumerate(entry["files"])
        for r in shard_payload(z.read(f"viewer/data/{name}").decode(), "supplements", part)["rows"]
    }
    magnesium = rows["Magnesium"]["schedule"]
    assert (magnesium["pattern"], magnesium["weekdays"]) == ("weekdays", [0, 2, 4])
    assert magnesium["slots"] == [{"time": "08:00", "label": None}]
    zinc = rows["Zinc"]["schedule"]
    assert (zinc["pattern"], len(zinc["slots"])) == ("daily", 2)


# --- 5. daily buckets --------------------------------------------------------------


def test_daily_buckets_are_exact():
    rows = [
        {
            "member_id": "m",
            "metric_type": "blood_glucose",
            "custom_metric": None,
            "unit": "mmol/L",
            "measured_at": "2026-03-01T23:30:00+00:00",
            "value": 5.0,
        },
        {
            "member_id": "m",
            "metric_type": "blood_glucose",
            "custom_metric": None,
            "unit": "mmol/L",
            "measured_at": "2026-03-01T06:00:00+00:00",
            "value": 7.0,
        },
        {
            "member_id": "m",
            "metric_type": "blood_glucose",
            "custom_metric": None,
            "unit": "mmol/L",
            "measured_at": "2026-03-01T12:00:00+00:00",
            "value": 4.0,
        },
        # 00:30 in +02:00 is still 22:30 UTC the day BEFORE — the bucket is a UTC day.
        {
            "member_id": "m",
            "metric_type": "blood_glucose",
            "custom_metric": None,
            "unit": "mmol/L",
            "measured_at": "2026-03-02T00:30:00+02:00",
            "value": 9.0,
        },
        # Same series, different unit: never folded into one bucket.
        {
            "member_id": "m",
            "metric_type": "blood_glucose",
            "custom_metric": None,
            "unit": "mg/dL",
            "measured_at": "2026-03-01T09:00:00+00:00",
            "value": 90.0,
        },
    ]
    buckets = {(b["unit"], b["day"]): b for b in daily_buckets(rows)}
    assert set(buckets) == {("mmol/L", "2026-03-01"), ("mg/dL", "2026-03-01")}

    day = buckets[("mmol/L", "2026-03-01")]
    assert day["count"] == 4
    assert day["total"] == 25.0
    assert day["min"] == 4.0 and day["max"] == 9.0
    assert day["first"] == 7.0  # 06:00
    assert day["last"] == 5.0  # 23:30
    assert buckets[("mg/dL", "2026-03-01")]["count"] == 1


@pytest.mark.asyncio
async def test_measurements_daily_matches_the_readings(client):
    z, *_ = await _archive(client, "viewer-daily@example.com")
    boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    entry = next(d for d in boot["datasets"] if d["key"] == MEASUREMENTS_DAILY_KEY)
    rows = []
    for part, name in enumerate(entry["files"]):
        payload = shard_payload(
            z.read(f"viewer/data/{name}").decode(), MEASUREMENTS_DAILY_KEY, part
        )
        rows.extend(payload["rows"])
    assert rows == daily_buckets(json.loads(z.read("data/measurements.json")))
    assert "data/measurements_daily.json" not in z.namelist()  # derived, never canonical


# --- 6. import tolerance -----------------------------------------------------------


def _rebuilt(z: zipfile.ZipFile, *, drop_viewer: bool, extra: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in z.namelist():
            if drop_viewer and (name.startswith("viewer/") or name == "index.html"):
                continue
            if name == "manifest.json":
                manifest = json.loads(z.read(name))
                manifest["schema_version"] = 2 if drop_viewer else 3
                manifest.pop("measurement_units", None)
                if drop_viewer:
                    manifest.pop("viewer", None)
                dst.writestr(name, json.dumps(manifest, indent=2))
                continue
            dst.writestr(name, z.read(name))
        for name, body in extra.items():
            dst.writestr(name, body)
    return out.getvalue()


@pytest.mark.asyncio
async def test_v3_and_v2_shaped_archives_both_import(client):
    z, *_ = await _archive(client, "viewer-import-src@example.com")
    v3 = _rebuilt(z, drop_viewer=False, extra={"viewer/evil.html": b"<script>alert(1)</script>"})
    v2 = _rebuilt(z, drop_viewer=True, extra={})

    async def _import(email: str, blob: bytes) -> dict:
        token, unit, _ = await _ctx(client, email)
        resp = await client.post(
            f"/families/{unit}/archive/import",
            files={"file": ("archive.zip", blob, "application/zip")},
            headers=_auth(token),
        )
        assert resp.status_code == 200, resp.text
        docs = (await client.get(f"/families/{unit}/documents", headers=_auth(token))).json()
        return {"counts": resp.json()["counts"], "documents": docs}

    new = await _import("viewer-import-v3@example.com", v3)
    old = await _import("viewer-import-v2@example.com", v2)

    # Nothing under viewer/ is data: only documents.json decides what a document is.
    assert not [d for d in new["documents"] if d["filename"] == "evil.html"]
    assert new["counts"] == old["counts"]
    assert new["counts"]["documents"] == 2


# --- 7. boot extras ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_boot_resolves_favourite_hub_titles(client):
    token, unit_id, self_id = await _ctx(client, "viewer-favs@example.com")
    await _seed(client, token, unit_id, self_id)
    h = _auth(token)
    records = (await client.get(f"/families/{unit_id}/records", headers=h)).json()
    hub = records[0]
    stale = str(uuid.uuid4())
    me = await client.patch("/me", json={"favorite_hubs": [hub["id"], stale]}, headers=h)
    assert me.status_code == 200, me.text

    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
    assert boot["viewer_context"]["favorite_hubs"] == [hub["id"], stale]
    # A favourite the archive doesn't carry simply isn't offered.
    assert boot["favorite_hub_titles"] == {hub["id"]: hub["title"]}


# --- 8. import caps ----------------------------------------------------------------


def test_total_cap_leaves_room_for_the_second_copy():
    # data/*.json + the viewer's shards + previews: a v3 archive carries the structured
    # data more than once, so the decompressed-total guard has to allow for it.
    assert ARCHIVE_TOTAL_CAP_MULTIPLIER == 12


def test_lab_viewer_projection_preserves_portable_child_identity():
    from app.export.viewer import _adapt_lab_panels

    child_id = str(uuid.uuid4())
    projected = _adapt_lab_panels({"id": str(uuid.uuid4()), "results": [{"id": child_id}]})
    assert projected["results"][0]["id"] == child_id
    legacy = _adapt_lab_panels({"id": "legacy-panel", "results": [{"name": "Hemoglobin"}]})
    assert legacy["results"][0]["id"]


async def test_connector_activity_shards_carry_provenance_and_identity(client):
    from app.export.portable import ARCHIVE_TABLES
    from tests.test_scaling_backup import _auth, _ctx, _seed_connector_activity

    token, family, member, _ = await _ctx(client, "activity-shards@example.com")
    await _seed_connector_activity(client, family, member)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    assert ARCHIVE_TABLES["sleep_entries"] == "sleep_entries"
    assert ARCHIVE_TABLES["workout_sessions"] == "workouts"
    assert {"sleep_entries", "workouts"} <= set(_DATA_KEYS)
    assert {"sleep_entries", "workouts"} <= VIEWER_DATASETS.keys()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        for key in ("sleep_entries", "workouts"):
            entry = next(row for row in boot["datasets"] if row["key"] == key)
            rows = []
            for part, name in enumerate(entry["files"]):
                rows.extend(
                    shard_payload(archive.read(f"viewer/data/{name}").decode(), key, part)["rows"]
                )
            assert len(rows) == 1 and rows[0]["source_app"] == "Oura"
            assert "vendor_sha256" not in rows[0]  # replay bookkeeping never rides a shard
            VIEWER_DATASETS[key].schema.model_validate(rows[0])
            if key == "workouts":
                assert rows[0]["external_id"] == "oura:1"
                assert rows[0]["moving_seconds"] is None
                assert rows[0]["calories"] == 350.5


def test_schema4_daily_buckets_use_canonical_lanes_and_retain_excluded_identities():
    rows = []
    for i, (metric, value, unit, canonical, status) in enumerate(
        [
            ("blood_glucose", 90.091, "mg/dL", 5, "ready"),
            ("blood_glucose", 7, "mmol/L", 7, "ready"),
            ("blood_glucose", 99, "cups", None, "unconvertible"),
            ("weight", 99, "cups", None, "unconvertible"),
            ("other", 2, None, None, "custom"),
            ("other", 100, "cups", None, "custom"),
        ]
    ):
        rows.append(
            dict(
                member_id="m",
                metric_type=metric,
                custom_metric="Scoops" if metric == "other" else None,
                measured_at=f"2026-10-16T08:{i:02d}:00Z",
                value=value,
                unit=unit,
                canonical_value=canonical,
                canonical_value2=None,
                canonical_unit="mmol/L" if status == "ready" else None,
                canonical_status=status,
                canonical_version=1,
            )
        )
    buckets = daily_buckets(rows)
    assert len(buckets) == 4
    glucose = next(b for b in buckets if b["metric_type"] == "blood_glucose")
    assert (
        glucose["unit"],
        glucose["count"],
        glucose["n_total"],
        glucose["excluded_unconvertible"],
    ) == ("mmol/L", 2, 3, 1)
    assert (
        glucose["total"],
        glucose["min"],
        glucose["max"],
        glucose["first"],
        glucose["last"],
    ) == (12, 5, 7, 5, 7)
    excluded = next(b for b in buckets if b["metric_type"] == "weight")
    assert (
        excluded["unit"],
        excluded["count"],
        excluded["n_total"],
        excluded["excluded_unconvertible"],
    ) == ("kg", 0, 1, 1)
    assert all(excluded[k] is None for k in ("total", "min", "max", "first", "last"))
    assert excluded["unavailable_reason"] == "no_convertible_values"
    assert {(b["unit"], b["last"]) for b in buckets if b["metric_type"] == "other"} == {
        (None, 2),
        ("cups", 100),
    }


def test_optional_measurement_metadata_is_mirrored_without_interpreting_future_versions():
    from app.export.viewer import emit_viewer_payload, load_viewer_assets
    from app.services.output_encoding import ZipEntries

    metadata = {
        "measurement_units": {"registry_version": 99},
        "measurement_policy_version": 99,
        "resolved_measurement_ranges": {"version": 99},
        "urgent_resources": {"version": 99},
        "nutrient_reference": {"version": 99},
    }
    manifest = {"created_at": "2026-10-16T09:01:00Z", **metadata}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        emit_viewer_payload(ZipEntries(archive), manifest, {}, None, {}, load_viewer_assets())
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        assert boot["boot_protocol"] == 1
        assert {key: boot[key] for key in metadata} == metadata


@pytest.mark.asyncio
async def test_patient_and_viewer_shards_exclude_processor_authority(client):
    from tests.inbound_consent_helpers import assert_no_authority_bytes, seed_inbound_state

    token, family_id, member_id = await _ctx(client, "inbound-viewer@example.com")
    await seed_inbound_state(token, family_id, member_id)
    response = await client.get(
        f"/families/{family_id}/archive",
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        for name in archive.namelist():
            if name.endswith((".json", ".js")) and (
                name.startswith(("data/", "viewer/data/")) or name == "manifest.json"
            ):
                assert_no_authority_bytes(archive.read(name))
        documents = json.loads(archive.read("data/documents.json"))
        assert documents[0]["document_type"] == "email"


@pytest.mark.asyncio
async def test_record_shards_preserve_saved_corrected_milk_and_legacy_coding(client):
    from tests.test_portable import _seed_catalogue_coding

    token, family, ids = await _seed_catalogue_coding(client)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        portable = {row["id"]: row for row in json.loads(archive.read("data/records.json"))}
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        entry = next(entry for entry in boot["datasets"] if entry["key"] == "records")
        viewer = {
            row["id"]: row
            for part, name in enumerate(entry["files"])
            for row in shard_payload(archive.read(f"viewer/data/{name}").decode(), "records", part)[
                "rows"
            ]
        }
    assert set(viewer) == set(portable) == set(ids)
    for identity, code, display in [
        (ids[0], "Z91.018", "Tree nut allergy"),
        (ids[1], "Z91.011", "Milk allergy"),
        (ids[2], "Z91.011", "Tree nut allergy"),
    ]:
        assert portable[identity]["code"] == viewer[identity]["code"] == code
        assert portable[identity]["display"] == viewer[identity]["code_display"] == display
        assert portable[identity]["code_system"] == viewer[identity]["code_system"] == "icd10"
    assert viewer[ids[2]]["exclude_from_processing"] is True


@pytest.mark.asyncio
async def test_connection_codes_never_enter_portable_or_viewer_payloads(client, monkeypatch):
    from app.services.connection_codes import connection_code_hash
    from tests.connection_code_support import mint_for

    original_seed = _seed_extra
    secrets = []

    async def seed_with_code(client, token, unit_id, self_id):
        await original_seed(client, token, unit_id, self_id)
        raw = await mint_for(client, unit_id, _auth(token))
        secrets.extend([raw, connection_code_hash(raw)])

    monkeypatch.setattr("tests.test_viewer_emit._seed_extra", seed_with_code)
    archive, *_ = await _archive(client, "code-artifact@example.com")
    assert not any("connection_codes" in name for name in archive.namelist())
    payloads = [
        archive.read(name).decode()
        for name in archive.namelist()
        if name.endswith((".json", ".js", ".html"))
    ]
    assert secrets and payloads
    for payload in payloads:
        assert all(secret not in payload for secret in secrets)


@pytest.mark.asyncio
async def test_prepackage_archive_roundtrip_keeps_permitted_originals_without_authority(
    client, frozen_app_clock
):
    from pathlib import Path

    from sqlalchemy import select

    from app import db
    from app.export.portable import import_portable_archive
    from app.models.assistant import (
        AssistantMessage,
        AssistantThread,
        AssistantThreadSource,
        AssistantThreadSubject,
    )
    from app.models.family import FamilyMember
    from app.models.measurement import Measurement
    from app.security.principal import Principal
    from app.tasks import InlineDispatcher

    fixture = json.loads(
        (Path(__file__).parent / "fixtures/legacy_prepackage_archive.json").read_text()
    )
    assert fixture["manifest"]["schema_version"] == 3
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as z:
        z.writestr("manifest.json", json.dumps(fixture["manifest"]))
        for key, rows in fixture["datasets"].items():
            z.writestr(f"data/{key}.json", json.dumps(rows))
    token, fid, _ = await _ctx(client, "prepackage-archive@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        result = await import_portable_archive(
            session,
            uuid.UUID(fid),
            zipped.getvalue(),
            Principal.user(str(uid)),
            dispatcher=InlineDispatcher(),
        )
        assert result.counts["measurements"] == result.counts["journal_entries"] == 1
        for model in (
            AssistantThread,
            AssistantMessage,
            AssistantThreadSubject,
            AssistantThreadSource,
        ):
            assert not (await session.execute(select(model.id))).all()
        measurement = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(fid))
        )
        person = await session.get(FamilyMember, measurement.member_id)
        assert person.user_id is None and person.journal_author_user_id is None
        person.user_id = uid
        person.journal_author_user_id = uid
        await session.commit()
    exported = await client.get(
        f"/families/{fid}/archive", headers=await proof_headers(client, _auth(token), fid)
    )
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        rows = json.loads(archive.read("data/measurements.json"))
        assert rows[0]["value"] == 61
        assert datetime.datetime.fromisoformat(rows[0]["measured_at"]).replace(
            tzinfo=datetime.UTC
        ).astimezone(datetime.UTC) == datetime.datetime.fromisoformat("2026-10-17T18:30:00+00:00")
        journal = json.loads(archive.read("data/journal_entries.json"))
        assert journal[0]["text"] == "Synthetic private diary"
        boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        datasets = {row["key"] for row in boot["datasets"]}
        assert {"measurements", "journal_entries"} <= datasets
        assert (
            not {
                "integrations",
                "assistant_threads",
                "assistant_messages",
                "assistant_thread_subjects",
                "assistant_thread_sources",
                "instance_settings",
            }
            & datasets
        )
        assert "data/integrations.json" not in archive.namelist()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer"])
@pytest.mark.parametrize("empty", [False, True])
async def test_intake_omission_boot_metadata_matches_authorized_shards(client, role, empty):
    from tests.test_intake_egress_policy import intake_egress_case

    case = await intake_egress_case(client, role, empty=empty)
    archive = await case.read_archive()
    boot = shard_payload(archive["files"]["viewer/data/boot.js"].decode(), "boot")
    assert boot["boot_protocol"] == BOOT_PROTOCOL == 1
    assert boot["manifest"] == archive["manifest"]
    assert boot["manifest"]["schema_version"] == 6
    expected = {"intake_submissions": "not_authorized"} if role == "viewer" else {}
    assert boot["manifest"]["dataset_omissions"] == expected
    assert "_authorization" not in (boot["viewer_context"] or {})
    entry = next(row for row in boot["datasets"] if row["key"] == "intake_submissions")
    rows = []
    for part, filename in enumerate(entry["files"]):
        rows.extend(
            shard_payload(
                archive["files"][f"viewer/data/{filename}"].decode(), "intake_submissions", part
            )["rows"]
        )
    assert len(rows) == entry["rows"] == (0 if empty or role == "viewer" else 3)
    if empty or role == "viewer":
        assert entry["files"] == []
        assert not any(
            name.startswith("viewer/data/intake_submissions-") for name in archive["files"]
        )
    else:
        assert {row["status"] for row in rows} == {"pending", "applied", "rejected"}
        assert {row["answers"]["notes"] for row in rows} == case.answer_sentinels
    if role == "viewer":
        assert all(
            sentinel.encode() not in content
            for content in archive["files"].values()
            for sentinel in case.answer_sentinels
        )


async def test_sleep_shard_matches_readable_provenance_and_derived_span(client):
    from app.services.sleep import PAYLOAD_FIELDS
    from tests.test_scaling_backup import _auth, _ctx, _seed_connector_activity

    assert {"duration_min", "duration_basis", "legacy_duration_min"} <= set(PAYLOAD_FIELDS)
    assert "in_bed_min" not in PAYLOAD_FIELDS
    token, family, member, _ = await _ctx(client, "sleep-semantic-shards@example.com")
    await _seed_connector_activity(client, family, member)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        row = json.loads(archive.read("data/sleep_entries.json"))[0]
        name = next(n for n in archive.namelist() if n.startswith("viewer/data/sleep_entries-"))
        shard = shard_payload(archive.read(name).decode(), "sleep_entries", 0)["rows"][0]
        for key in ("duration_min", "duration_basis", "in_bed_min", "legacy_duration_min"):
            assert shard[key] == row[key]
        assert (shard["duration_basis"], shard["duration_min"], shard["in_bed_min"]) == (
            "device",
            180,
            210,
        )
        assert "vendor_sha256" not in shard


def test_file_policy_attestation_passes_through_without_inventing_approval():
    from app.export.viewer import _adapt_documents

    original = {
        "id": "00000000-0000-0000-0000-000000000024",
        "filename": "active.html",
        "file_path": "documents/00000000-0000-0000-0000-000000000024.bin",
        "content_type": "application/octet-stream",
        "file_policy_version": 1,
        "preview_kind": "unsupported",
    }
    result = _adapt_documents(original)
    assert result["scan_status"] is None
    assert all(result[key] == value for key, value in original.items())
    assert "scan_status" not in original


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_archive_title_and_shards_round_trip(client):
    """The family title is escaped once into index.html; JSON and the classic-
    script shards carry hostile text unchanged (no markup escaping, no double escaping)."""
    import html
    import re

    from sqlalchemy import update

    from app.models.family import Family

    sep = chr(0x2028) + chr(0x2029)
    family_name = f'Rivera </title><script>x()</script> & "fam" it\'s &lt; {sep}'
    record_title = f"</script><!-- {sep} back\\slash &amp; <b>bold</b>"
    token, unit_id, self_id = await _ctx(client, "enc-viewer@example.com")
    h = _auth(token)
    created = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": record_title},
        headers=h,
    )
    assert created.status_code == 201, created.text
    record_id = created.json()["id"]
    assert (
        await client.patch("/me", json={"favorite_hubs": [record_id]}, headers=h)
    ).status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(
            update(Family).where(Family.id == uuid.UUID(unit_id)).values(name=family_name)
        )
        await session.commit()
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        names = set(z.namelist())
        page = z.read("index.html").decode()
        boot = shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        family = json.loads(z.read("data/family.json"))
        records = json.loads(z.read("data/records.json"))
        entry = next(d for d in boot["datasets"] if d["key"] == "records")
        shard_rows = [
            row
            for part, name in enumerate(entry["files"])
            for row in shard_payload(z.read(f"viewer/data/{name}").decode(), "records", part)[
                "rows"
            ]
        ]
    [title] = re.findall(r"<title>(.*?)</title>", page, re.DOTALL)
    assert html.unescape(title) == family_name
    assert "<script>x()" not in page and "&amp;lt;" in title
    assert family["name"] == family_name
    assert [r["title"] for r in records if r["id"] == record_id] == [record_title]
    assert [r["title"] for r in shard_rows if r["id"] == record_id] == [record_title]
    assert boot["favorite_hub_titles"] == {record_id: record_title}
    assert boot["manifest"]["family"]["name"] == family_name
    assert {
        "viewer/app.js",
        "viewer/app.css",
        "viewer/THIRD-PARTY-LICENSES.txt",
        "viewer/viewer-manifest.json",
        "viewer/data/boot.js",
    } <= names


def test_optional_link_and_availability_fields_follow_the_archive():
    """Collections: an older archive without ``linked_record_ids`` emits a successful empty;
    a current one keeps its ids. Documents: availability is the archive's own answer — the
    original rode this copy only if it has a ``file_path``."""
    from app.export.viewer import _api_rows

    base = {"member_id": "m", "name": "Study", "document_type": "imaging", "collection_date": None}
    collections = list(
        _api_rows(
            "collections",
            [{**base, "id": "old"}, {**base, "id": "new", "linked_record_ids": ["record-a"]}],
            created_at="2026-10-20T12:00:00Z",
            document_counts={},
        )
    )
    assert [c["linked_record_ids"] for c in collections] == [[], ["record-a"]]
    doc = {"member_id": "m", "filename": "a.pdf", "scan_status": "pending"}
    documents = list(
        _api_rows(
            "documents",
            [
                {**doc, "id": "missing", "file_path": None},
                {**doc, "id": "kept", "file_path": "documents/m/kept.pdf", "scan_status": "clean"},
            ],
            created_at="2026-10-20T12:00:00Z",
            document_counts={},
        )
    )
    assert [(d["id"], d["file_available"]) for d in documents] == [
        ("missing", False),
        ("kept", True),
    ]


# --- The frozen public nutrient reference rides every archive -------------


def _reference_of(archive: zipfile.ZipFile) -> tuple[dict, dict]:
    manifest = json.loads(archive.read("manifest.json"))
    boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
    return manifest, boot


@pytest.mark.asyncio
async def test_every_archive_freezes_the_public_nutrient_reference(client):
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal
    from app.services.feature_flags import PolicyActor
    from app.services.nutrient_interpretation import NUTRIENT_UPPER_LIMITS, UPPER_LIMIT_VERSION

    token, unit_id, self_id = await _ctx(client, "nutrient-ref-archive@example.com")
    await _seed(client, token, unit_id, self_id)
    expected = {
        "version": UPPER_LIMIT_VERSION,
        "references": [dict(r) for r in NUTRIENT_UPPER_LIMITS],
    }
    # The signed-in export (with a viewer_context).
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
        manifest, boot = _reference_of(archive)
        assert manifest["nutrient_reference"] == expected
        assert boot["nutrient_reference"] == manifest["nutrient_reference"]
        # Public reference only: no person's age, population choice or assessment.
        assert "population_choice" not in json.dumps(manifest["nutrient_reference"])
    # The CLI/operator export (no viewer_context) and a one-person slice carry the same rows.
    async with db.SessionLocal() as session:
        for member_ids in (None, {uuid.UUID(self_id)}):
            spool, _ = await build_portable_archive(
                session,
                uuid.UUID(unit_id),
                Principal.worker("nutrient-reference-test"),
                member_ids=member_ids,
                export_actor=PolicyActor(None, export_mode="operator"),
            )
            try:
                with zipfile.ZipFile(spool) as archive:
                    manifest, boot = _reference_of(archive)
                    assert manifest.get("viewer_context") is None
                    assert manifest["nutrient_reference"] == expected
                    assert boot["nutrient_reference"] == expected
            finally:
                spool.close()


@pytest.mark.asyncio
async def test_cli_archive_carries_the_owner_date_format(client):
    """Regression: a CLI archive (no signed-in user) showed US dates for a UK account.

    It now carries the family owner's country, zone and styles, which the viewer formats with when
    there is no ``viewer_context``. A signed-in export keeps using its own snapshot."""
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal
    from app.services.feature_flags import PolicyActor

    token, unit_id, self_id = await _ctx(client, "cli-archive-format@example.com")
    patched = await client.patch(
        "/me",
        json={
            "country": "GB",
            "timezone": "Europe/London",
            "date_style": "ymd",
            "time_style": "h12",
        },
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    async with db.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(unit_id),
            Principal.worker("cli-archive-format-test"),
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        try:
            with zipfile.ZipFile(spool) as archive:
                manifest, boot = _reference_of(archive)
        finally:
            spool.close()
    assert manifest.get("viewer_context") is None
    assert manifest["display_format"] == {
        "country": "GB",
        "timezone": "Europe/London",
        "date_style": "ymd",
        "time_style": "h12",
    }
    assert boot["manifest"]["display_format"] == manifest["display_format"]

    # A move-out transport has no viewer_context either, but carries none of the owner's prefs.
    async with db.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session,
            uuid.UUID(unit_id),
            Principal.worker("cli-archive-format-transport"),
            member_ids={uuid.UUID(self_id)},
            export_actor=PolicyActor(
                None, export_mode="transport", member_ids=frozenset({uuid.UUID(self_id)})
            ),
        )
        try:
            with zipfile.ZipFile(spool) as archive:
                transport, _ = _reference_of(archive)
        finally:
            spool.close()
    assert "display_format" not in transport

    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
        manifest, _ = _reference_of(archive)
    assert manifest["viewer_context"]["user"]["country"] == "GB"
    assert manifest["viewer_context"]["user"]["date_style"] == "ymd"
    assert "display_format" not in manifest
