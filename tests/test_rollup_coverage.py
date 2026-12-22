"""Rollup coverage honesty.

The clients gate the bucketed chart on ``coverage.complete && !coverage.rebuilding`` and fall
back to a narrow raw window when it is false. Before this suite, ``complete`` could only ever
become true by running the nightly backfill — which is off by default — so a family whose every
bucket had been maintained synchronously by the write path still reported an incomplete cache
and had its wide windows silently clamped to 30 days.

The invariant these tests pin (it is the one ``rollup_coverage``'s own docstring states): a
family whose readings were ALL written through a rollup-maintaining path is complete by
construction, whether or not a backfill ever ran. A family that received readings by any other
route (restore, archive import, bulk demo seed) is NOT, until a backfill rebuilds it.
"""

from __future__ import annotations

import datetime

import pytest
import pytest_asyncio

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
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
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest_asyncio.fixture
async def rclient(client):
    """The ASGI client plus the rollup tables on the test engine (subset schema)."""
    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup, MeasurementRollupState

    async with _db.SessionLocal() as s:
        conn = await s.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await conn.run_sync(lambda c: MeasurementRollupState.__table__.create(c, checkfirst=True))
        await s.commit()
    return client


def _at(offset_days: int, hour: int = 12) -> str:
    d = datetime.date.today() - datetime.timedelta(days=offset_days)
    return f"{d.isoformat()}T{hour:02d}:00:00+00:00"


async def _log(client, token, unit_id, member_id, *, value: float, offset_days: int):
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": member_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": value,
            "measured_at": _at(offset_days),
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _coverage(client, token, unit_id, member_id, metric="weight"):
    r = await client.get(
        f"/families/{unit_id}/measurements/daily",
        params={"member_id": member_id, "metric_type": metric},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_in_band_writes_report_a_complete_cache(rclient):
    """Keystone. Readings logged through the API maintain their own buckets, so the
    cache IS complete — the client must not be told to fall back to a 30-day raw window."""
    token, unit_id, self_id = await _ctx(rclient, "cov-inband@example.com")
    for i in range(5):
        await _log(rclient, token, unit_id, self_id, value=80 - i, offset_days=200 - i * 30)

    body = await _coverage(rclient, token, unit_id, self_id)
    assert len(body["days"]) == 5, "every day should be aggregated by the write path"
    cov = body["coverage"]
    assert cov["rebuilding"] is False
    assert cov["complete"] is True, (
        "a family whose buckets were all maintained in-band is complete by construction; "
        "reporting otherwise clamps every wide window to 30 days"
    )


@pytest.mark.asyncio
async def test_empty_family_is_complete(rclient):
    """A family with no readings has a trivially complete (empty) cache. Saying otherwise
    makes the very first chart a user sees claim its history is being rebuilt."""
    token, unit_id, self_id = await _ctx(rclient, "cov-empty@example.com")
    cov = (await _coverage(rclient, token, unit_id, self_id))["coverage"]
    assert cov["complete"] is True
    assert cov["rebuilding"] is False


@pytest.mark.asyncio
async def test_out_of_band_writes_mark_the_cache_incomplete(rclient):
    """The safety half. A restore or import writes readings WITHOUT maintaining
    buckets, so the cache must read incomplete — and a later in-band write must NOT be
    able to flip it back to complete while that unaggregated history is still there."""
    import app.db as _db
    from app.services.measurement import mark_rollups_stale

    token, unit_id, self_id = await _ctx(rclient, "cov-stale@example.com")
    await _log(rclient, token, unit_id, self_id, value=80, offset_days=100)

    async with _db.SessionLocal() as s:
        import uuid as _uuid

        await mark_rollups_stale(s, _uuid.UUID(unit_id))
        await s.commit()

    cov = (await _coverage(rclient, token, unit_id, self_id))["coverage"]
    assert cov["complete"] is False, "a stale-marked cache must stay incomplete"

    # A single new in-band write only maintains ITS day — it says nothing about the
    # unaggregated history behind it, so it must not clear the stale marker.
    await _log(rclient, token, unit_id, self_id, value=79, offset_days=1)
    cov = (await _coverage(rclient, token, unit_id, self_id))["coverage"]
    assert cov["complete"] is False, (
        "one in-band write must not claim the whole restored history is aggregated"
    )


@pytest.mark.asyncio
async def test_backfill_clears_the_stale_marker(rclient):
    """And the recovery path still works: a backfill rebuilds and re-marks complete."""
    import uuid as _uuid

    import app.db as _db
    from app.security.boundary import Principal
    from app.services.measurement import backfill_rollups, mark_rollups_stale

    token, unit_id, self_id = await _ctx(rclient, "cov-backfill@example.com")
    await _log(rclient, token, unit_id, self_id, value=80, offset_days=10)

    async with _db.SessionLocal() as s:
        await mark_rollups_stale(s, _uuid.UUID(unit_id))
        await s.commit()
    assert (await _coverage(rclient, token, unit_id, self_id))["coverage"]["complete"] is False

    async with _db.SessionLocal() as s:
        await backfill_rollups(s, _uuid.UUID(unit_id), Principal.worker("test-backfill"))
        await s.commit()

    cov = (await _coverage(rclient, token, unit_id, self_id))["coverage"]
    assert cov["complete"] is True
    assert cov["rebuilding"] is False


@pytest.mark.asyncio
async def test_batch_ingest_keeps_the_cache_complete(rclient):
    """Bulk ingest (the device-sync seam) maintains rollups inside the same boundary, so a
    device sync must not knock the family into the raw fallback."""
    token, unit_id, self_id = await _ctx(rclient, "cov-batch@example.com")
    rows = [
        {
            "member_id": self_id,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 60 + i,
            "measured_at": _at(300 - i * 5),
        }
        for i in range(20)
    ]
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    body = await _coverage(rclient, token, unit_id, self_id, metric="heart_rate")
    assert len(body["days"]) == 20
    assert body["coverage"]["complete"] is True


async def _dated_readings(client, email, days=("2026-01-01", "2026-01-02", "2026-01-03")):
    token, family, member = await _ctx(client, email)
    for day in days:
        response = await client.post(
            f"/families/{family}/measurements",
            headers=_auth(token),
            json={
                "member_id": member,
                "metric_type": "weight",
                "value": 70,
                "unit": "kg",
                "measured_at": day + "T12:00:00Z",
            },
        )
        assert response.status_code == 201, response.text
    return token, family, member


async def _assert_daily_rebuild_interleaving(client, monkeypatch):
    """Finish a real rebuild after fetching an incomplete bucket set."""
    import uuid
    from contextlib import asynccontextmanager

    from sqlalchemy import delete

    from app import db
    from app.models.measurement import MeasurementDailyRollup
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    token, family, member = await _dated_readings(
        client, f"v3-read-race-{uuid.uuid4().hex}@example.com", ("2026-01-01", "2026-01-02")
    )
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        await s.execute(
            delete(MeasurementDailyRollup).where(
                MeasurementDailyRollup.family_id == fid,
                MeasurementDailyRollup.day == datetime.date(2026, 1, 2),
            )
        )
        await svc.mark_rollups_stale(s, fid)
        await s.commit()

    original = svc.open_family_cipher

    @asynccontextmanager
    async def finish_between_reads(session, *args, **kwargs):
        if kwargs.get("reason") == "read measurement rollups":
            # The bucket SELECT has finished, but the reader has not yet taken
            # The crypto lock. A rebuild after decryption would now skip as busy.
            if session.get_bind().dialect.name == "postgresql":
                async with db.SessionLocal() as rebuilder:
                    assert await svc.backfill_rollups(rebuilder, fid, REPAIR_PRINCIPAL) == 2
            else:
                await svc.backfill_rollups(session, fid, REPAIR_PRINCIPAL, commit=False)
        async with original(session, *args, **kwargs) as cipher:
            yield cipher

    with monkeypatch.context() as patch:
        patch.setattr(svc, "open_family_cipher", finish_between_reads)
        body = await _coverage(client, token, family, member)
    # The reader now takes its lease BEFORE it selects the buckets (it needs the cipher to
    # match a sealed custom-series name), so a rebuild that finishes while it waits for the
    # lease is already visible to its SELECT. What it may never do is certify them: the
    # coverage it read before the rebuild said incomplete.
    assert [r["day"] for r in body["days"]] == ["2026-01-01", "2026-01-02"]
    assert body["coverage"]["complete"] is False, "a read that began before the rebuild certified"
    body = await _coverage(client, token, family, member)
    assert [r["day"] for r in body["days"]] == ["2026-01-01", "2026-01-02"]
    assert body["coverage"]["complete"] is True


async def test_daily_read_does_not_certify_buckets_fetched_before_rebuild(rclient, monkeypatch):
    await _assert_daily_rebuild_interleaving(rclient, monkeypatch)


@pytest.mark.parametrize("missing_state", [False, True], ids=["current-v3", "missing-empty"])
async def test_unknown_lock_owner_never_certifies_coverage(rclient, monkeypatch, missing_state):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.measurement import MeasurementRollupState
    from app.services import measurement as svc

    _, family, _ = await _ctx(rclient, f"v3-unknown-owner-{missing_state}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        if missing_state:
            await s.execute(
                delete(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
            )
            await s.commit()
        assert (await svc.rollup_coverage(s, fid))["complete"] is True

    async def unknown_owner(*args):
        return None

    monkeypatch.setattr(svc, "_rollup_rebuild_active", unknown_owner)
    async with db.SessionLocal() as s:
        cov = await svc.rollup_coverage(s, fid)
        assert cov["complete"] is False
        assert cov["rebuilding"] is False


async def test_suffix_rebuild_cannot_certify_old_prefix(rclient):
    import uuid

    from app import db
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    _, family, _ = await _dated_readings(
        rclient, "v3-suffix@example.com", ("2026-01-01", "2026-03-01")
    )
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.version, state.built_through = 2, datetime.date(2026, 3, 1)
        await s.commit()
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, since=datetime.date(2026, 3, 1))
    async with db.SessionLocal() as s:
        cov = await svc.rollup_coverage(s, fid)
        assert not cov["complete"] and not cov["rebuilding"]
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)
    async with db.SessionLocal() as s:
        cov = await svc.rollup_coverage(s, fid)
        assert cov["version"] == 4 and cov["complete"] and not cov["rebuilding"]


async def test_failed_window_keeps_only_committed_prefix_and_access_audit(rclient, monkeypatch):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.audit.log import AUDIT_FIXED_REASON, AUDIT_FORMAT_VERSION
    from app.models.audit import AuditAction, AuditLog
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL
    from tests.test_measurement_rollup_v3 import payloads

    _, family, _ = await _dated_readings(rclient, "v3-failed-window@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.version, state.built_through = 2, datetime.date(2026, 1, 3)
        import json

        from app.models.measurement import MeasurementDailyRollup
        from app.security.boundary import open_family_cipher

        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="old cache fixture") as c:
            for row in await s.scalars(
                select(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == fid)
            ):
                p = json.loads(
                    c.decrypt_str(
                        row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                    )
                )
                p["v"] = 2
                row.payload_ciphertext = c.encrypt_str(
                    json.dumps(p), context=row.aad_context("payload_ciphertext")
                )
        before_audit_ids = set(
            await s.scalars(select(AuditLog.id).where(AuditLog.family_id == fid))
        )
        await s.commit()
    original, calls = svc._refresh_rollups, []

    async def fail_second(*args, **kwargs):
        calls.append(kwargs["keys"])
        await original(*args, **kwargs)
        if len(calls) == 2:
            raise RuntimeError("private fixture error must never escape")

    monkeypatch.setattr(svc, "_refresh_rollups", fail_second)
    async with db.SessionLocal() as s:
        with pytest.raises(RuntimeError, match="^measurement_rollup_rebuild_failed$"):
            await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        assert state.version == 0 and not state.rebuilding
        assert state.built_through == datetime.date(2026, 1, 1)
        audits = list(
            await s.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == fid, AuditLog.id.not_in(before_audit_ids)
                )
            )
        )
        unwraps = [a for a in audits if a.action == AuditAction.key_unwrap]
        assert len(unwraps) == 2
        assert all(a.reason == "backfill measurement rollups" for a in unwraps)
        failures = [a for a in audits if a.action == AuditAction.measurement_canonical_repair]
        assert len(failures) == 1
        assert failures[0].reason == AUDIT_FIXED_REASON
        assert all(a.format_version == AUDIT_FORMAT_VERSION for a in audits)
        assert all(a.resource is None and a.evidence_ids == [] for a in audits)
    partial = await payloads(fid)
    assert {day for (day, _, _), p in partial.items() if p["v"] == 4} == {datetime.date(2026, 1, 1)}
    monkeypatch.setattr(svc, "_refresh_rollups", original)
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)
    final = await payloads(fid)
    assert len(final) == 6 and all(p["v"] == 4 for p in final.values())


async def test_stale_marker_between_windows_restarts_the_prefix(rclient, monkeypatch):
    import uuid

    from app import db
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    _, family, _ = await _dated_readings(rclient, "v3-restart@example.com")
    fid, visited, invalidated = uuid.UUID(family), [], False
    original = svc._refresh_rollups

    async def track(*args, **kwargs):
        visited.append(min(k[3] for k in kwargs["keys"]))
        await original(*args, **kwargs)

    async def invalidate(_):
        nonlocal invalidated
        if not invalidated:
            invalidated = True
            async with db.SessionLocal() as s:
                await svc.mark_rollups_stale(s, fid)
                await s.commit()

    monkeypatch.setattr(svc, "_refresh_rollups", track)
    monkeypatch.setattr(svc.asyncio, "sleep", invalidate)
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1, pace_ms=1)
    assert visited == [
        datetime.date(2026, 1, 1),
        datetime.date(2026, 1, 1),
        datetime.date(2026, 1, 2),
        datetime.date(2026, 1, 3),
    ]
    async with db.SessionLocal() as s:
        assert (await svc.rollup_coverage(s, fid))["complete"]


async def test_every_window_uses_a_fresh_cipher_closed_before_commit(rclient, monkeypatch):
    import uuid

    from app import db
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    _, family, _ = await _dated_readings(rclient, "v3-cipher-window@example.com")
    ciphers = []
    original = svc._refresh_rollups

    async def capture(*args, **kwargs):
        assert any(kwargs["cipher"]._dek)
        ciphers.append(kwargs["cipher"])
        await original(*args, **kwargs)

    monkeypatch.setattr(svc, "_refresh_rollups", capture)
    async with db.SessionLocal() as s:
        commit = s.commit

        async def checked_commit():
            assert all(not any(c._dek) for c in ciphers)
            await commit()

        monkeypatch.setattr(s, "commit", checked_commit)
        await svc.backfill_rollups(s, uuid.UUID(family), REPAIR_PRINCIPAL, window_days=1)
    assert len(ciphers) == 3 and len({id(c) for c in ciphers}) == 3


async def test_stale_marker_clears_prefix_without_claiming_live_work(rclient):
    import uuid

    from app import db
    from app.services import measurement as svc

    _, family, _ = await _dated_readings(rclient, "v3-marker@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.built_through, state.rebuilding = datetime.date(2026, 1, 3), True
        await s.commit()
        await svc.mark_rollups_stale(s, fid)
        await s.commit()
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        assert (state.version, state.built_through, state.built_at, state.rebuilding) == (
            0,
            None,
            None,
            False,
        )


@pytest.mark.parametrize("version", [3, 5])
async def test_discovery_and_coverage_require_exact_version(rclient, version):
    import uuid

    from app import db
    from app.services import measurement as svc

    _, family, _ = await _dated_readings(rclient, f"v3-discovery-{version}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.version = version
        await s.commit()
    async with db.SessionLocal() as s:
        assert fid in await svc.families_needing_rollups(s)
        assert not (await svc.rollup_coverage(s, fid))["complete"]


@pytest.mark.parametrize("empty", [False, True])
async def test_full_rebuild_removes_orphan_hours_and_days(rclient, empty):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.measurement import Measurement
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL
    from tests.test_measurement_rollup_v3 import payloads

    _, family, _ = await _dated_readings(rclient, f"v3-orphan-{empty}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        stmt = delete(Measurement).where(Measurement.family_id == fid)
        if not empty:
            stmt = stmt.where(
                Measurement.measured_at < datetime.datetime(2026, 1, 3, tzinfo=datetime.UTC)
            )
        await s.execute(stmt)
        await svc.mark_rollups_stale(s, fid)
        await s.commit()
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)
    got = await payloads(fid)
    assert len(got) == (0 if empty else 2)
    if got:
        assert {d for d, _, _ in got} == {datetime.date(2026, 1, 3)}
    async with db.SessionLocal() as s:
        assert (await svc.rollup_coverage(s, fid))["complete"]


async def test_backfill_validates_window_size_before_work(db_session):
    import uuid

    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    with pytest.raises(ValueError, match="window_days"):
        await svc.backfill_rollups(db_session, uuid.uuid4(), REPAIR_PRINCIPAL, window_days=0)


async def test_rollup_integrity_failure_pauses_and_keeps_coverage_incomplete(rclient, monkeypatch):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_KEY, REPAIR_PRINCIPAL

    _, family, _ = await _dated_readings(rclient, "v3-integrity@example.com")
    fid = uuid.UUID(family)

    async def corrupt(*args, **kwargs):
        raise svc.MeasurementDataUnreadable()

    monkeypatch.setattr(svc, "_refresh_rollups", corrupt)
    async with db.SessionLocal() as s:
        assert await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL) == 0
    async with db.SessionLocal() as s:
        repair = await s.scalar(
            select(ClinicalDataRepairState).where(
                ClinicalDataRepairState.family_id == fid,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
        )
        assert repair.phase == "paused"
        cov = await svc.rollup_coverage(s, fid)
        assert not cov["complete"] and not cov["rebuilding"]
        assert fid not in await svc.families_needing_rollups(s)
    # An explicit standalone backfill also defers the paused family without opening another key.
    async with db.SessionLocal() as s:
        assert await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL) == 0


@pytest.mark.parametrize("skip", ["family-erasure", "member-erasure", "no-key", "busy"])
async def test_rollup_window_rechecks_eligibility_and_leaves_progress_untouched(
    rclient, monkeypatch, skip
):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.family import Family, FamilyMember
    from app.models.family_key import FamilyKey
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    _, family, member = await _dated_readings(rclient, f"v3-skip-{skip}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        await svc.mark_rollups_stale(s, fid)
        if skip == "no-key":
            await s.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        elif skip != "busy":
            row = await s.get(
                Family if skip == "family-erasure" else FamilyMember,
                fid if skip == "family-erasure" else mid,
            )
            row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await s.commit()

    def no_boundary(*args, **kwargs):
        raise AssertionError("ineligible family opened a crypto boundary")

    monkeypatch.setattr(svc, "open_family_cipher", no_boundary)
    if skip == "busy":

        async def busy(*args, **kwargs):
            return False

        monkeypatch.setattr(svc, "acquire_family_crypto_lock", busy)
    async with db.SessionLocal() as s:
        assert await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL) == 0
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        assert (state.version, state.built_through, state.rebuilding) == (0, None, False)
        if skip != "busy":
            assert fid not in await svc.families_needing_rollups(s)


async def test_entering_canonical_rollup_phase_clears_unproven_checkpoint(rclient):
    import uuid

    from app import db
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import (
        REPAIR_KEY,
        REPAIR_PRINCIPAL,
        repair_measurement_canonical_batch,
    )

    _, family, _ = await _ctx(rclient, "v3-enter-rollups@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.version, state.built_through = 2, datetime.date(2026, 1, 3)
        s.add(
            ClinicalDataRepairState(
                family_id=fid, repair_key=REPAIR_KEY, phase="chunks", registry_version=1
            )
        )
        await s.commit()
    async with db.SessionLocal() as s:
        result = await repair_measurement_canonical_batch(s, fid, REPAIR_PRINCIPAL)
        assert result.phase == "rollups"
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        assert (state.version, state.built_through, state.built_at, state.rebuilding) == (
            0,
            None,
            None,
            False,
        )
        # Visiting an already-entered phase does not destroy a checkpoint made by its v3 walk.
        state.built_through = datetime.date(2026, 1, 1)
        await s.commit()
    async with db.SessionLocal() as s:
        assert (
            await repair_measurement_canonical_batch(s, fid, REPAIR_PRINCIPAL)
        ).phase == "rollups"
    async with db.SessionLocal() as s:
        assert (await svc.get_rollup_state(s, fid)).built_through == datetime.date(2026, 1, 1)


async def test_live_rebuild_observation_applies_without_a_state_row(rclient, monkeypatch):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.measurement import MeasurementRollupState
    from app.services import measurement as svc

    _, family, _ = await _ctx(rclient, "v3-live-no-state@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        await s.execute(
            delete(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
        )
        await s.commit()

    async def active(*args):
        return True

    monkeypatch.setattr(svc, "_rollup_rebuild_active", active)
    async with db.SessionLocal() as s:
        cov = await svc.rollup_coverage(s, fid)
        assert cov["rebuilding"] is True and cov["complete"] is False


@pytest.mark.parametrize("empty", [False, True])
async def test_no_window_finalization_discards_unproven_checkpoints(rclient, empty):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.measurement import Measurement, MeasurementDailyRollup
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL

    _, family, _ = await _dated_readings(rclient, f"v3-no-window-{empty}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        state.version, state.built_through = 2, datetime.date(2026, 1, 3)
        if empty:
            await s.execute(delete(Measurement).where(Measurement.family_id == fid))
            await s.execute(
                delete(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == fid)
            )
        await s.commit()
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(
            s, fid, REPAIR_PRINCIPAL, since=None if empty else datetime.date(2026, 1, 4)
        )
    async with db.SessionLocal() as s:
        state = await svc.get_rollup_state(s, fid)
        assert state.built_through is None
        assert state.version == (4 if empty else 0)


async def test_rollup_discovery_filters_paused_families_before_its_limit(rclient):
    import uuid

    from app import db
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.services import measurement as svc
    from app.services.measurement_canonical_repair import REPAIR_KEY

    for i in range(3):
        _, family, _ = await _dated_readings(
            rclient, f"v3-discovery-limit-{i}@example.com", ("2026-01-01",)
        )
        async with db.SessionLocal() as s:
            await svc.mark_rollups_stale(s, uuid.UUID(family))
            await s.commit()
    async with db.SessionLocal() as s:
        ordered = await svc.families_needing_rollups(s)
        assert len(ordered) == 3
        for fid in ordered[:-1]:
            s.add(
                ClinicalDataRepairState(
                    family_id=fid, repair_key=REPAIR_KEY, phase="paused", registry_version=1
                )
            )
        await s.commit()
    async with db.SessionLocal() as s:
        assert await svc.families_needing_rollups(s, limit=1) == ordered[-1:]
