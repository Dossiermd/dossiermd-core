"""Lossless sleep repair lifecycle; SQLite proves semantics, not lock schedules."""

import datetime
import json
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.security.boundary import open_family_cipher
from app.services.sleep import decrypt_sleep
from app.services.sleep_semantics_repair import (
    REPAIR_KEY,
    REPAIR_PRINCIPAL,
    backfill_sleep_semantics,
    repair_sleep_semantics_batch,
    sleep_repair_families,
)
from tests.test_sleep import _ctx


async def seed_legacy(fid, mid, n=501):
    ids = sorted(uuid.uuid4() for _ in range(n))
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="sleep repair fixture") as c:
            for i, rid in enumerate(ids):
                day = datetime.date(2024, 1, 1) + datetime.timedelta(days=i)
                e = SleepEntry(
                    id=rid,
                    family_id=fid,
                    member_id=mid,
                    night_of=day,
                    source=ObservationSource.manual,
                    payload_ciphertext=b"",
                )
                p = {
                    "sleep_start": f"{day}T00:00:00Z",
                    "sleep_end": f"{day}T08:00:00Z",
                    "duration_min": 480,
                    "latency_min": 60,
                    "awakenings": 4,
                    "journal": "keep this note",
                    "historical_extension": {"keep": True},
                }
                e.payload_ciphertext = c.encrypt_str(
                    json.dumps(p), context=e.aad_context("payload_ciphertext")
                )
                s.add(e)
        await s.commit()
    return ids


async def state(s, fid, key=REPAIR_KEY):
    return await s.scalar(
        select(ClinicalDataRepairState).where(
            ClinicalDataRepairState.family_id == fid, ClinicalDataRepairState.repair_key == key
        )
    )


async def test_sleep_batch_is_bounded_and_checkpoint_commits_with_payload(client):
    _, family, member = await _ctx(client, "sleep-repair-batch@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid)
    async with db.SessionLocal() as s:
        b = await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL)
        assert (b.scanned, b.processed) == (500, 500)
    async with db.SessionLocal() as s:
        st = await state(s, fid)
        assert st.cursor == ids[499] and st.processed_count == st.ready_count == 500
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify sleep repair") as c:
            p = decrypt_sleep(c, await s.get(SleepEntry, ids[499]))
            assert (p["duration_basis"], p["duration_min"], p["legacy_duration_min"]) == (
                "unknown",
                None,
                480,
            )
            assert (p["latency_min"], p["awakenings"], p["journal"]) == (60, 4, "keep this note")
            assert p["historical_extension"] == {"keep": True} and "in_bed_min" not in p
            assert "duration_basis" not in decrypt_sleep(c, await s.get(SleepEntry, ids[500]))
    async with db.SessionLocal() as s:
        result = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL)
        assert result == {
            "family": family,
            "phase": "complete",
            "version": 1,
            "processed": 501,
            "busy": False,
        }
    async with db.SessionLocal() as s:
        before = dict((await s.execute(select(SleepEntry.id, SleepEntry.payload_ciphertext))).all())
        await s.rollback()
        again = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL)
        assert again["processed"] == 501
        assert (
            dict((await s.execute(select(SleepEntry.id, SleepEntry.payload_ciphertext))).all())
            == before
        )


async def test_verification_finds_legacy_behind_cursor_and_complete_rediscovery(client):
    _, family, member = await _ctx(client, "sleep-repair-behind@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 2)
    async with db.SessionLocal() as s:
        await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL, batch_size=1)
    # Historical restore-like insertion behind the cursor. No existing-family restore API.
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="old sleep fixture") as c:
            e = SleepEntry(
                id=uuid.UUID(int=1),
                family_id=fid,
                member_id=mid,
                night_of=datetime.date(2023, 1, 1),
                source=ObservationSource.manual,
                payload_ciphertext=b"",
            )
            e.payload_ciphertext = c.encrypt_str(
                '{"duration_min":600}', context=e.aad_context("payload_ciphertext")
            )
            s.add(e)
        await s.commit()
    async with db.SessionLocal() as s:
        r = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL, batch_size=1)
        assert r["processed"] == 3 and r["phase"] == "complete"
        # Pin the clock: SQLite timestamps have whole-second resolution.
        (await state(s, fid)).updated_at = _LATER
        await s.commit()
        assert await sleep_repair_families(s) == []
        await s.rollback()
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="old sleep fixture") as c:
            e = await s.get(SleepEntry, ids[0])
            e.payload_ciphertext = c.encrypt_str(
                '{"duration_min":500}', context=e.aad_context("payload_ciphertext")
            )
            e.updated_at = _LATER + datetime.timedelta(hours=1)
        await s.commit()
        assert await sleep_repair_families(s) == [fid]
        assert await sleep_repair_families(s, after=fid) == []
        await s.rollback()
    async with db.SessionLocal() as s:
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["processed"] == 4


# Well after any checkpoint a test run writes: the sweep's change test compares timestamps.
_LATER = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)


async def _audits(s, fid, action):
    return await s.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.family_id == fid, AuditLog.action == action)
    )


async def test_sweep_skips_unchanged_complete_family_and_noop_batches_are_unaudited(
    client, monkeypatch
):
    """Every hourly sweep reset each complete family to a full
    two-pass rescan, costing key unwraps and repair audits per family per hour forever."""
    from app.worker import main as worker

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)

    async def publish(*_args):
        return None

    monkeypatch.setattr(worker, "publish_change", publish)
    _, family, member = await _ctx(client, "sleep-repair-skip@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 2)
    assert await worker.sleep_semantics_backfill({}) == 2
    async with db.SessionLocal() as s:
        (await state(s, fid)).updated_at = _LATER
        await s.commit()
        before = (
            await _audits(s, fid, AuditAction.key_unwrap),
            await _audits(s, fid, AuditAction.sleep_semantics_repair),
        )
        await s.rollback()
    # No night written since the checkpoint: the sweep opens no key and writes no audit.
    assert await worker.sleep_semantics_backfill({}) == 0
    async with db.SessionLocal() as s:
        assert await sleep_repair_families(s) == []
        assert (
            await _audits(s, fid, AuditAction.key_unwrap),
            await _audits(s, fid, AuditAction.sleep_semantics_repair),
        ) == before
        await s.rollback()
        # An explicit run still re-verifies; its batches rewrite nothing, so the only audits
        # are the key accesses.
        result = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL)
        assert (result["phase"], result["processed"]) == ("complete", 2)
        assert await _audits(s, fid, AuditAction.sleep_semantics_repair) == before[1]
        assert await _audits(s, fid, AuditAction.key_unwrap) > before[0]
        (await state(s, fid)).updated_at = _LATER
        await s.commit()
    # A night created after the checkpoint (an archive import, an old writer) is swept again.
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="new legacy fixture") as c:
            e = SleepEntry(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                night_of=datetime.date(2023, 6, 1),
                source=ObservationSource.manual,
                payload_ciphertext=b"",
                created_at=_LATER + datetime.timedelta(hours=1),
                updated_at=_LATER + datetime.timedelta(hours=1),
            )
            e.payload_ciphertext = c.encrypt_str(
                '{"duration_min":450}', context=e.aad_context("payload_ciphertext")
            )
            s.add(e)
        await s.commit()
        assert await sleep_repair_families(s) == [fid]
        await s.rollback()
    assert await worker.sleep_semantics_backfill({}) == 1


@pytest.mark.parametrize("provider", ["oura", "polar"])
@pytest.mark.parametrize(
    "evidence,want", [("fingerprint", "device"), ("stale", "unknown"), ("label", "unknown")]
)
async def test_legacy_cloud_needs_reconstructable_payload_evidence(
    client, provider, evidence, want
):
    from app.services.connector_activity import upsert_pulled_night
    from tests.test_connector_activity import ids, night

    _, family, member = await _ctx(client, f"sleep-evidence-{provider}-{evidence}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        await upsert_pulled_night(s, night=night(), **ids(family, member, provider))
        e = await s.scalar(select(SleepEntry))
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="legacy sleep fixture") as c:
            p = decrypt_sleep(c, e)
            p.pop("duration_basis")
            if evidence == "stale":
                p["duration_min"] = 175
            if evidence == "label":
                p.pop("vendor_sha256")
            e.payload_ciphertext = c.encrypt_str(
                json.dumps(p), context=e.aad_context("payload_ciphertext")
            )
        eid = e.id
        await s.commit()
        r = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL)
        assert r["processed"] == 1
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify evidence") as c:
            p = decrypt_sleep(c, await s.get(SleepEntry, eid))
            old = 175 if evidence == "stale" else 180
            assert p["duration_basis"] == want and p["legacy_duration_min"] == old
            assert p["duration_min"] == (180 if want == "device" else None)


@pytest.mark.parametrize("corruption", ["authentication", "empty", "array", "malformed_json"])
async def test_corruption_rolls_back_whole_batch_and_pauses_with_safe_audits(client, corruption):
    _, family, member = await _ctx(client, "sleep-repair-corrupt@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 2)
    async with db.SessionLocal() as s:
        first = (await s.get(SleepEntry, ids[0])).payload_ciphertext
        broken = await s.get(SleepEntry, ids[1])
        if corruption in ("authentication", "empty"):
            broken.payload_ciphertext = b"broken" if corruption == "authentication" else b""
        else:
            async with open_family_cipher(
                s, fid, REPAIR_PRINCIPAL, reason="malformed sleep fixture"
            ) as c:
                broken.payload_ciphertext = c.encrypt_str(
                    "[]" if corruption == "array" else "{broken",
                    context=broken.aad_context("payload_ciphertext"),
                )
        unreadable = broken.payload_ciphertext
        await s.commit()
    async with db.SessionLocal() as s:
        b = await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL)
        assert b.phase == "paused" and b.processed == 0
        assert b.scanned == 2
    async with db.SessionLocal() as s:
        st = await state(s, fid)
        assert st.cursor is None and st.processed_count == st.ready_count == 0
        assert (await s.get(SleepEntry, ids[0])).payload_ciphertext == first
        assert (await s.get(SleepEntry, ids[1])).payload_ciphertext == unreadable
        audits = (await s.scalars(select(AuditLog).where(AuditLog.family_id == fid))).all()
        assert any(a.action == AuditAction.key_unwrap for a in audits)
        failed = [a for a in audits if a.action == AuditAction.sleep_semantics_repair]
        assert len(failed) == 1 and failed[0].reason == "integrity failure"
        assert "keep this note" not in str([(a.reason, a.resource) for a in failed])
        assert await sleep_repair_families(s) == []
        await s.rollback()
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["phase"] == "paused"
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, REPAIR_PRINCIPAL, reason="repair test corruption"
        ) as c:
            e = await s.get(SleepEntry, ids[1])
            e.payload_ciphertext = c.encrypt_str(
                '{"duration_min":480}', context=e.aad_context("payload_ciphertext")
            )
        await s.commit()
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL, resume_paused=True))[
            "processed"
        ] == 2


@pytest.mark.parametrize("size", [0, 501])
async def test_batch_size_refused_before_unwrap(client, size):
    async with db.SessionLocal() as s:
        with pytest.raises(ValueError):
            await repair_sleep_semantics_batch(s, uuid.uuid4(), REPAIR_PRINCIPAL, batch_size=size)
        assert not s.in_transaction()


@pytest.mark.parametrize("missing", ["family", "key", "erasing_family", "erasing_member"])
async def test_discovery_and_batch_never_recreate_missing_or_erasing_targets(client, missing):
    _, family, member = await _ctx(client, f"sleep-repair-missing-{missing}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as s:
        if missing == "family":
            await s.delete(await s.get(Family, fid))
        elif missing == "key":
            await s.delete(await s.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)))
        elif missing == "erasing_family":
            (await s.get(Family, fid)).erasure_requested_at = datetime.datetime.now(datetime.UTC)
        else:
            (await s.get(FamilyMember, mid)).erasure_requested_at = datetime.datetime.now(
                datetime.UTC
            )
        await s.commit()
        assert fid not in await sleep_repair_families(s)
        await s.rollback()
        b = await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL)
        assert b.missing and b.processed == 0
        assert await state(s, fid) is None


async def test_sleep_state_version_does_not_touch_measurement_or_other_family(client):
    _, family, member = await _ctx(client, "sleep-repair-version@example.com")
    _, other, other_member = await _ctx(client, "sleep-repair-other@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 1)
    other_ids = await seed_legacy(uuid.UUID(other), uuid.UUID(other_member), 1)
    async with db.SessionLocal() as s:
        s.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key=REPAIR_KEY,
                phase="rows",
                cursor=uuid.UUID(int=2**128 - 1),
                registry_version=0,
            )
        )
        m = ClinicalDataRepairState(
            family_id=fid,
            repair_key="measurement_canonical_v1",
            phase="chunks",
            registry_version=91,
            processed_count=42,
            ready_count=20,
            unconvertible_count=12,
            custom_count=10,
            cursor=uuid.uuid4(),
        )
        s.add(m)
        await s.commit()
        before = (
            m.phase,
            m.registry_version,
            m.processed_count,
            m.ready_count,
            m.unconvertible_count,
            m.custom_count,
            m.cursor,
            m.updated_at,
        )
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["processed"] == 1
        m = await state(s, fid, "measurement_canonical_v1")
        assert (
            m.phase,
            m.registry_version,
            m.processed_count,
            m.ready_count,
            m.unconvertible_count,
            m.custom_count,
            m.cursor,
            m.updated_at,
        ) == before
        async with open_family_cipher(
            s, uuid.UUID(other), REPAIR_PRINCIPAL, reason="verify isolation"
        ) as c:
            assert "duration_basis" not in decrypt_sleep(c, await s.get(SleepEntry, other_ids[0]))


@pytest.mark.parametrize("failure_type", [RuntimeError, __import__("asyncio").CancelledError])
async def test_interrupted_batch_keeps_access_audit_and_resumes_committed_checkpoint(
    client, monkeypatch, failure_type
):
    from app.services import sleep_semantics_repair as repair

    _, family, member = await _ctx(client, f"sleep-interrupted-{failure_type.__name__}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 3)
    async with db.SessionLocal() as s:
        assert (
            await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL, batch_size=1)
        ).processed == 1
    real = repair.prepare_sleep_payload

    def fail(**kwargs):
        raise failure_type("PHI must not escape")

    monkeypatch.setattr(repair, "prepare_sleep_payload", fail)
    async with db.SessionLocal() as s:
        with pytest.raises(failure_type) as exc:
            await repair_sleep_semantics_batch(s, fid, REPAIR_PRINCIPAL)
        if failure_type is RuntimeError:
            assert str(exc.value) == "sleep_semantics_repair_failed"
    async with db.SessionLocal() as s:
        st = await state(s, fid)
        assert st.cursor == ids[0] and st.processed_count == 1 and st.phase == "rows"
        assert any(
            a.reason == "batch interrupted"
            for a in await s.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.sleep_semantics_repair)
            )
        )
    monkeypatch.setattr(repair, "prepare_sleep_payload", real)
    async with db.SessionLocal() as s:
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["processed"] == 3


async def test_sleep_repair_ignores_private_record_ciphertext(client):
    from app.models.record import MedicalRecord, RecordType

    _, family, member = await _ctx(client, "sleep-private-egress@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as s:
        private = MedicalRecord(
            family_id=fid,
            member_id=mid,
            record_type=RecordType.note,
            title_ciphertext=b"unreadable private title",
            body_ciphertext=b"unreadable private body",
            exclude_from_processing=True,
        )
        s.add(private)
        await s.commit()
        private_id = private.id
        result = await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL)
        assert result["processed"] == 1
        private = await s.get(MedicalRecord, private_id)
        assert (
            private.body_ciphertext == b"unreadable private body"
            and private.exclude_from_processing
        )
        assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "evidence,want",
    [
        ("matching", "device"),
        # Old phone uploads stored the session span. Like ingress
        # for that wire shape, the valid asleep stages are the total; the span stays legacy.
        ("span_total", "device"),
        ("overlap", "unknown"),
    ],
)
async def test_legacy_phone_total_comes_from_valid_asleep_stages(client, evidence, want):
    _, family, member = await _ctx(client, f"sleep-old-stages-{evidence}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as s:
        e = await s.get(SleepEntry, ids[0])
        e.source, e.source_app = ObservationSource.health_app, "Health Connect"
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="legacy stage fixture") as c:
            p = decrypt_sleep(c, e)
            p["duration_min"] = 480 if evidence == "span_total" else 420
            p["stages"] = [
                {"stage": "light", "start": "2024-01-01T00:00:00Z", "end": "2024-01-01T07:00:00Z"},
                {
                    "stage": "awake",
                    "start": "2024-01-01T06:00:00Z"
                    if evidence == "overlap"
                    else "2024-01-01T07:00:00Z",
                    "end": "2024-01-01T08:00:00Z",
                },
            ]
            e.payload_ciphertext = c.encrypt_str(
                json.dumps(p), context=e.aad_context("payload_ciphertext")
            )
        await s.commit()
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["processed"] == 1
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify legacy stages") as c:
            saved = decrypt_sleep(c, await s.get(SleepEntry, ids[0]))
            assert saved["duration_basis"] == want
            assert saved["duration_min"] == (420 if want == "device" else None)
            assert saved["legacy_duration_min"] == p["duration_min"]
