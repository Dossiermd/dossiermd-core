"""Historical encrypted-record repair: exact scope, atomic batches and durable rediscovery."""

import asyncio
import datetime
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, select, update

from app import db
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.instance_setting import InstanceSetting
from app.models.record import MedicalRecord, RecordType
from app.security.boundary import open_family_cipher
from app.security.field_aad import field_aad
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import condition_catalog_repair as repair
from app.services.erasure import cut
from app.services.erasure.cut import cut_person
from app.services.erasure.sweep import sweep_person, sweep_person_rows
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_records_tree import _add_member, _auth, _ctx

pytestmark = pytest.mark.usefixtures("enforced_mode")

AT = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
USER = Principal.user("00000000-0000-0000-0000-000000000001")


async def test_private_record_needs_explicit_user_action(client, monkeypatch):
    from app.api import records as routes

    token, family, member = await _ctx(client, "private-correction@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy_records(fid, mid, private=True)
    await backfill(fid)
    before, counts = await stored_snapshot(rid), await status(fid)
    url = f"/families/{family}/records/{rid}"
    for path in (url, f"/families/{family}/records"):
        read = await client.get(path, headers=_auth(token))
        row = read.json()[0] if isinstance(read.json(), list) else read.json()
        assert row["catalog_repair_status"] == "available"
        assert await stored_snapshot(rid) == before
        assert await status(fid) == counts

    published = []

    async def publish(_redis, family_id, resource):
        # Fresh observer proves the event follows the commit.
        assert (await stored_snapshot(rid))["content_version"] == 8
        published.append((family_id, resource))

    monkeypatch.setattr(routes, "publish_change", publish)
    first = await client.post(f"{url}/repair-catalog", headers=_auth(token))
    second = await client.post(f"{url}/repair-catalog", headers=_auth(token))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["code"] == "Z91.018"
    assert first.json()["catalog_repair_status"] is None
    assert first.json()["exclude_from_processing"] is True
    assert first.headers["cache-control"] == "no-store, private"
    after = await stored_snapshot(rid)
    for field, value in before.items():
        if field not in {"concept_ciphertext", "content_version", "updated_at"}:
            assert after[field] == value
    assert after["content_version"] == 8
    [audit] = await repair_audits(rid)
    me = (await client.get("/me", headers=_auth(token))).json()
    assert audit.actor_id == me["id"]
    assert audit.actor_type.value == "user"
    assert published == [(fid, "records"), (fid, "hubs")]
    assert (await status(fid)).phase == "pending"


@pytest.mark.parametrize(
    "options,expected,hint",
    [
        ({"display": None}, 409, "needs_review"),
        ({"display": "Milk allergy"}, 409, "needs_review"),
        ({"title": "Milk allergy", "display": "Milk allergy"}, 200, None),
        ({"code": "Z91.018"}, 200, None),
        ({"code": None, "system": None}, 200, None),
    ],
)
async def test_catalog_action_noop_or_ambiguous_preserves_state(client, options, expected, hint):
    token, family, member = await _ctx(client, "catalog-action-noop@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), **options)
    await backfill(fid)
    before, counts = await stored_snapshot(rid), await status(fid)
    url = f"/families/{family}/records/{rid}"
    assert (await client.get(url, headers=_auth(token))).json()["catalog_repair_status"] == hint
    response = await client.post(f"{url}/repair-catalog", headers=_auth(token))
    assert response.status_code == expected, response.text
    if expected == 409:
        assert response.json()["detail"]["code"] == "catalog_repair_ambiguous"
    assert await stored_snapshot(rid) == before
    assert await status(fid) == counts
    assert await repair_audits(rid) == []


@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
async def test_catalog_action_and_counts_roles(client, monkeypatch, role):
    from app.models.family import Membership, Role

    token, family, member = await _ctx(client, "catalog-action-role@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), private=True)
    async with db.SessionLocal() as session:
        membership = await session.scalar(select(Membership).where(Membership.family_id == fid))
        membership.role = Role(role)
        await session.commit()
    calls = spy_decrypt(monkeypatch)
    counts = await client.get(f"/families/{family}/catalog-repair", headers=_auth(token))
    assert counts.status_code == (200 if role in {"owner", "admin"} else 403)
    assert calls == []
    if counts.status_code == 200:
        assert counts.json() == (await status(fid)).model_dump()
        assert counts.json()["counts_complete"] is False
        assert counts.headers["cache-control"] == "no-store, private"
    action = await client.post(
        f"/families/{family}/records/{rid}/repair-catalog", headers=_auth(token)
    )
    assert action.status_code == (403 if role == "viewer" else 200), action.text
    assert bool(calls) == (role != "viewer")


@pytest.mark.parametrize(
    "denial",
    [
        "foreign_record",
        "foreign_family",
        "foreign_member",
        "person_cut",
        "family_cut",
        "missing_key",
        "departed",
        "revoked",
        "anonymous",
        "operator",
    ],
)
async def test_catalog_action_denies_before_plaintext(client, monkeypatch, denial):
    from app.models.family import Membership
    from app.models.user import User
    from tests.test_admin_realm import _admin_login, _seed_admin

    token, family, member = await _ctx(client, "catalog-action-denied@example.com")
    _, other, other_member = await _ctx(client, "catalog-action-other@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy_records(fid, mid, private=True)
    expected = 404
    async with db.SessionLocal() as session:
        if denial == "foreign_record":
            [rid] = await seed_legacy_records(uuid.UUID(other), uuid.UUID(other_member))
        elif denial == "foreign_family":
            family, expected = other, 403
        elif denial == "foreign_member":
            (await session.get(MedicalRecord, rid)).member_id = uuid.UUID(other_member)
        elif denial == "person_cut":
            (await session.get(FamilyMember, mid)).erasure_requested_at = AT
        elif denial == "family_cut":
            (await session.get(Family, fid)).erasure_requested_at = AT
        elif denial == "missing_key":
            await session.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        elif denial == "departed":
            await session.execute(delete(Membership).where(Membership.family_id == fid))
            expected = 403
        elif denial == "revoked":
            user = await session.get(User, (await session.get(FamilyMember, mid)).user_id)
            user.token_version += 1
            expected = 401
        elif denial in {"anonymous", "operator"}:
            expected = 401
        await session.commit()
    before = await stored_snapshot(rid)
    boundary = AsyncMock(side_effect=AssertionError("denied before plaintext"))
    monkeypatch.setattr(repair, "open_family_cipher", boundary)
    headers = {} if denial == "anonymous" else _auth(token)
    if denial == "operator":
        await _seed_admin()
        headers = _auth(await _admin_login(client))
    response = await client.post(
        f"/families/{family}/records/{rid}/repair-catalog", headers=headers
    )
    assert response.status_code == expected, response.text
    boundary.assert_not_called()
    assert await stored_snapshot(rid) == before
    assert await repair_audits(rid) == []


async def test_catalog_action_service_rejects_worker_before_plaintext(client, monkeypatch):
    _, family, member = await _ctx(client, "catalog-action-worker@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), private=True)
    boundary = AsyncMock(side_effect=AssertionError("worker cannot open private content"))
    monkeypatch.setattr(repair, "open_family_cipher", boundary)
    async with db.SessionLocal() as session:
        with pytest.raises(PermissionError):
            await repair.repair_catalog_record(session, fid, rid, repair.REPAIR_PRINCIPAL)
    boundary.assert_not_called()


async def test_catalog_hint_does_not_enter_pat_report_or_share_egress(client):
    from tests.test_api_v1 import _mint

    token, family, member = await _ctx(client, "catalog-action-egress@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [public] = await seed_legacy_records(fid, mid)
    await seed_legacy_records(
        fid, mid, private=True, title="Private synthetic history", first_id=2000
    )
    pat = await _mint(client, token, ["records:read"])
    response = await client.get("/api/v1/records", headers=_auth(pat))
    assert response.status_code == 200, response.text
    [row] = response.json()
    assert row["id"] == str(public)
    assert row["catalog_repair_status"] is None
    report = await client.get(
        f"/families/{family}/members/{member}/report",
        params={"sections": "records"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    [item] = report.json()["records"]
    assert item["title"] == "Tree nut allergy"
    assert "catalog_repair_status" not in item
    link = await mint_report_link(
        client, family, member, {"sections": ["records"], "password_protect": False}, _auth(token)
    )
    assert link.status_code == 201, link.text
    share_token = link_token(link.json()["url"])
    shared = await report_content(client, share_token)
    assert shared.status_code == 200, shared.text
    [item] = shared.json()["records"]
    assert item["title"] == "Tree nut allergy"
    assert "catalog_repair_status" not in item


@pytest.mark.security_foundation
@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("unavailable", [False, True])
async def test_catalog_repair_budget_denies_before_effects(
    client, monkeypatch, method, unavailable
):
    from app.services import ratelimit

    token, family, member = await _ctx(client, "catalog-budget@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    before = await stored_snapshot(rid)
    evaluator = AsyncMock(return_value=[0, 2000])
    if unavailable:
        evaluator.side_effect = ConnectionError("synthetic store failure")
    monkeypatch.setattr(ratelimit, "_auth_eval", evaluator)
    boundary = AsyncMock(side_effect=AssertionError("admission precedes plaintext"))
    monkeypatch.setattr(repair, "open_family_cipher", boundary)
    path = "catalog-repair" if method == "get" else f"records/{rid}/repair-catalog"
    response = await client.request(method, f"/families/{family}/{path}", headers=_auth(token))
    assert response.status_code == (503 if unavailable else 429), response.text
    assert int(response.headers["Retry-After"]) > 0
    assert evaluator.call_count == 1
    boundary.assert_not_called()
    assert await stored_snapshot(rid) == before
    assert await repair_audits(rid) == []


async def seed_legacy_records(
    family_id,
    member_id,
    *,
    count=1,
    private=False,
    title="Tree nut allergy",
    display="Tree nut allergy",
    code="Z91.011",
    system="icd10",
    record_type=RecordType.allergy,
    first_id=1000,
):
    ids = [uuid.UUID(int=(family_id.int & ~((1 << 32) - 1)) + first_id + i) for i in range(count)]
    async with db.SessionLocal() as session:
        async with open_family_cipher(session, family_id, USER, reason="fixture") as cipher:
            for rid in ids:
                row = MedicalRecord(
                    id=rid,
                    family_id=family_id,
                    member_id=member_id,
                    record_type=record_type,
                    code_system=system,
                    exclude_from_processing=private,
                    content_version=7,
                    occurred_on=datetime.date(2020, 4, 3),
                    ended_on=datetime.date(2021, 5, 6),
                    title_ciphertext=b"",
                )
                row.title_ciphertext = cipher.encrypt_str(
                    title, context=row.aad_context("title_ciphertext")
                )
                row.body_ciphertext = cipher.encrypt_str(
                    "Fictional body", context=row.aad_context("body_ciphertext")
                )
                row.details_ciphertext = cipher.encrypt_str(
                    '{"reaction":"Fictional"}', context=row.aad_context("details_ciphertext")
                )
                if code is not None:
                    row.concept_ciphertext = cipher.encrypt_str(
                        json.dumps({"code": code, "display": display, "extra": "preserved"}),
                        context=row.aad_context("concept_ciphertext"),
                    )
                session.add(row)
        await session.commit()
    return ids


async def stored_snapshot(rid):
    async with db.SessionLocal() as session:
        return dict(
            (
                await session.execute(
                    select(*MedicalRecord.__table__.columns).where(MedicalRecord.id == rid)
                )
            )
            .mappings()
            .one()
        )


async def repair_audits(rid):
    async with db.SessionLocal() as session:
        return list(
            (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.record_update,
                        AuditLog.resource == str(rid),
                        AuditLog.reason == repair.TREE_NUT_RULE_VERSION,
                    )
                )
            ).all()
        )


async def state_for(session, fid):
    return await session.scalar(
        select(ClinicalDataRepairState).where(
            ClinicalDataRepairState.family_id == fid,
            ClinicalDataRepairState.repair_key == repair.TREE_NUT_RULE_VERSION,
        )
    )


async def batch(fid, **kwargs):
    async with db.SessionLocal() as session:
        return await repair.repair_condition_catalog_batch(
            session, fid, repair.REPAIR_PRINCIPAL, **kwargs
        )


async def backfill(fid, **kwargs):
    async with db.SessionLocal() as session:
        return await repair.backfill_condition_catalog(
            session, fid, repair.REPAIR_PRINCIPAL, **kwargs
        )


async def status(fid):
    async with db.SessionLocal() as session:
        return await repair.catalog_repair_counts(session, fid)


def spy_decrypt(monkeypatch):
    calls = []
    boundary = repair.open_family_cipher

    @asynccontextmanager
    async def wrapped(*args, **kwargs):
        async with boundary(*args, **kwargs) as cipher:
            original = cipher.decrypt_str

            def decrypt(value, **options):
                calls.append(value)
                return original(value, **options)

            monkeypatch.setattr(cipher, "decrypt_str", decrypt)
            yield cipher

    monkeypatch.setattr(repair, "open_family_cipher", wrapped)
    return calls


async def test_exact_repair_is_atomic_and_idempotent(client, monkeypatch):
    _, family, member = await _ctx(client, "catalog-repair@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy_records(fid, mid)
    before = await stored_snapshot(rid)
    calls = spy_decrypt(monkeypatch)
    assert (await batch(fid)).changed == 1
    after = await stored_snapshot(rid)
    assert after["concept_ciphertext"] != before["concept_ciphertext"]
    assert after["content_version"] == 8
    assert {
        k: v
        for k, v in after.items()
        if k not in {"concept_ciphertext", "content_version", "updated_at"}
    } == {
        k: v
        for k, v in before.items()
        if k not in {"concept_ciphertext", "content_version", "updated_at"}
    }
    assert set(calls) == {before["title_ciphertext"], before["concept_ciphertext"]}
    assert (await batch(fid)).scanned == 0
    assert await stored_snapshot(rid) == after
    [audit] = await repair_audits(rid)
    assert audit.actor_id == "condition-catalog-repair"
    async with db.SessionLocal() as session:
        async with open_family_cipher(session, fid, USER, reason="verify") as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    after["concept_ciphertext"],
                    context=field_aad("record", rid, "concept_ciphertext"),
                )
            )
            assert payload == {
                "code": "Z91.018",
                "display": "Tree nut allergy",
                "extra": "preserved",
            }
            with pytest.raises(InvalidTag):
                cipher.decrypt_str(after["concept_ciphertext"], context=b"record:another")


@pytest.mark.parametrize(
    "title,display,changed,ambiguous",
    [
        ("  TREE  NUT allergy ", "Tree nut ALLERGY", 1, 0),
        ("Custom tree nut allergy", "Tree nut allergy", 0, 1),
        ("Tree nut allergy", None, 0, 1),
        ("Tree nut allergy", "", 0, 1),
        ("Tree nut allergy", "Milk allergy", 0, 1),
        ("nut allergy", "nut allergy", 0, 1),
        ("Milk allergy", "Milk allergy", 0, 0),
        ("Peanut allergy", "Peanut allergy", 0, 1),
    ],
)
async def test_stored_signature_requires_both_title_and_display(
    client, title, display, changed, ambiguous
):
    _, family, member = await _ctx(client, "signature@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), title=title, display=display)
    before = await stored_snapshot(rid)
    result = await batch(fid)
    assert (result.changed, result.ambiguous) == (changed, ambiguous)
    if not changed:
        assert await stored_snapshot(rid) == before
        assert await repair_audits(rid) == []


@pytest.mark.parametrize(
    "options",
    [
        {"code": "Z91.010", "title": "Peanut allergy", "display": "Peanut allergy"},
        {"code": "91934008", "system": "snomed"},
        {"code": None},
        {"code": "Z91.018"},
        {"record_type": RecordType.condition},
    ],
)
async def test_milk_peanut_snomed_uncoded_and_corrected_are_unchanged(client, options):
    _, family, member = await _ctx(client, "unchanged@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), **options)
    before = await stored_snapshot(rid)
    result = await batch(fid)
    assert (result.changed, result.ambiguous) == (0, 0)
    assert await stored_snapshot(rid) == before


async def test_private_candidate_is_counted_without_read_or_write(client, monkeypatch):
    _, family, member = await _ctx(client, "private-candidate@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), private=True)
    async with db.SessionLocal() as session, session.begin():
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == rid)
            .values(title_ciphertext=b"unreadable", concept_ciphertext=b"unreadable")
        )
    before = await stored_snapshot(rid)
    monkeypatch.setattr(
        repair, "open_family_cipher", lambda *a, **kw: pytest.fail("private unwrap")
    )
    result = await batch(fid)
    assert (result.scanned, result.private_skipped, result.changed) == (1, 1, 0)
    assert await stored_snapshot(rid) == before


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(b"", id="empty-ciphertext"),
        b"bad-auth-tag",
        "not json",
        "[]",
        '{"code":42}',
        '{"display":[]}',
    ],
)
async def test_integrity_error_pauses_until_explicit_retry(client, bad):
    _, family, member = await _ctx(client, "broken@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, rid)
        async with open_family_cipher(session, fid, USER, reason="fixture") as cipher:
            row.concept_ciphertext = (
                bad
                if isinstance(bad, bytes)
                else cipher.encrypt_str(bad, context=row.aad_context("concept_ciphertext"))
            )
        await session.commit()
    before = await stored_snapshot(rid)
    assert (await backfill(fid)).phase == "paused"
    assert (await backfill(fid)).phase == "paused"
    assert (await backfill(fid, resume_paused=True)).phase == "paused"
    assert await stored_snapshot(rid) == before
    async with db.SessionLocal() as session:
        state = await state_for(session, fid)
        assert state.cursor is None and state.processed_count == 0


async def test_batch_failure_preserves_prefix_and_checkpoint(client, monkeypatch):
    _, family, member = await _ctx(client, "atomic@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy_records(fid, uuid.UUID(member), count=4)
    assert (await batch(fid, batch_size=1)).changed == 1
    before = [await stored_snapshot(rid) for rid in ids]
    original = repair.apply_catalog_record_repair
    calls = 0

    async def fail(*args, **kwargs):
        nonlocal calls
        result = await original(*args, **kwargs)
        calls += 1
        if calls == 2:
            raise RuntimeError("sensitive exception text")
        return result

    monkeypatch.setattr(repair, "apply_catalog_record_repair", fail)
    with pytest.raises(RuntimeError, match="^condition_catalog_repair_failed$"):
        await batch(fid)
    assert [await stored_snapshot(rid) for rid in ids] == before
    async with db.SessionLocal() as session:
        state = await state_for(session, fid)
        assert (state.cursor, state.processed_count, state.changed_count) == (ids[0], 1, 1)
        audits = list(
            (await session.scalars(select(AuditLog).where(AuditLog.family_id == fid))).all()
        )
        assert all("sensitive" not in (a.reason or "") for a in audits)
        assert any(
            a.action == AuditAction.key_unwrap and a.actor_id == repair.REPAIR_PRINCIPAL.actor_id
            for a in audits
        )
    assert await repair_audits(ids[1]) == []


async def test_two_hundred_bound_and_resume_after_postcommit_crash(client):
    _, family, member = await _ctx(client, "pages@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy_records(fid, uuid.UUID(member), count=401)
    assert (await batch(fid)).changed == 200
    async with db.SessionLocal() as session:
        assert (await state_for(session, fid)).cursor == ids[199]
    assert (await batch(fid)).changed == 200
    last = await batch(fid)
    assert (last.phase, last.scanned, last.changed) == ("complete", 1, 1)
    assert (await status(fid)).changed == 401
    assert (await batch(fid)).changed == 0
    async with db.SessionLocal() as session:
        audits = list(
            (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.family_id == fid,
                        AuditLog.action == AuditAction.record_update,
                        AuditLog.reason == repair.TREE_NUT_RULE_VERSION,
                    )
                )
            ).all()
        )
        assert len(audits) == 401


@pytest.mark.parametrize("size", [0, 201])
async def test_batch_rejects_invalid_sizes_and_dirty_session(client, size):
    async with db.SessionLocal() as session:
        with pytest.raises(ValueError, match="batch_size"):
            await repair.repair_condition_catalog_batch(
                session, uuid.uuid4(), USER, batch_size=size
            )
        await session.begin()
        with pytest.raises(ValueError, match="clean session"):
            await repair.repair_condition_catalog_batch(session, uuid.uuid4(), USER)


@pytest.mark.parametrize("unavailable", ["erasing", "key", "absent"])
async def test_erasing_family_and_absent_key_fail_before_plaintext(
    client, monkeypatch, unavailable
):
    _, family, member = await _ctx(client, "unavailable@example.com")
    fid = uuid.UUID(family)
    await seed_legacy_records(fid, uuid.UUID(member))
    async with db.SessionLocal() as session, session.begin():
        if unavailable == "erasing":
            (await session.get(Family, fid)).erasure_requested_at = AT
        elif unavailable == "key":
            await session.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        else:
            fid = uuid.uuid4()
    monkeypatch.setattr(
        repair, "open_family_cipher", lambda *a, **kw: pytest.fail("unavailable unwrap")
    )
    assert (await batch(fid)).missing
    assert (await status(fid)).unavailable
    assert not (await status(fid)).counts_complete


async def test_erasing_and_foreign_member_rows_are_never_decrypted(client, monkeypatch):
    token, family, member = await _ctx(client, "owned@example.com")
    _, foreign, outsider = await _ctx(client, "foreign@example.com")
    fid = uuid.UUID(family)
    subject = uuid.UUID(await _add_member(client, token, family, "Synthetic subject"))
    bad = await seed_legacy_records(fid, subject)
    bad += await seed_legacy_records(fid, uuid.UUID(outsider), first_id=2000)
    foreign_ids = await seed_legacy_records(uuid.UUID(foreign), uuid.UUID(outsider))
    await seed_legacy_records(fid, uuid.UUID(member), first_id=3000)
    async with db.SessionLocal() as session, session.begin():
        (await session.get(FamilyMember, subject)).erasure_requested_at = AT
        await session.execute(
            update(MedicalRecord).where(MedicalRecord.id.in_(bad)).values(title_ciphertext=b"bad")
        )
    snapshots = [await stored_snapshot(rid) for rid in bad + foreign_ids]
    calls = spy_decrypt(monkeypatch)
    result = await batch(fid)
    assert (result.scanned, result.changed) == (1, 1)
    assert b"bad" not in calls
    assert [await stored_snapshot(rid) for rid in bad + foreign_ids] == snapshots


async def test_counts_are_current_pass_and_do_not_double_on_retry(client, monkeypatch):
    _, family, member = await _ctx(client, "counts@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy_records(fid, mid)
    await seed_legacy_records(fid, mid, title="Milk allergy", display="Milk allergy", first_id=2000)
    await seed_legacy_records(fid, mid, display=None, first_id=3000)
    await seed_legacy_records(fid, mid, private=True, first_id=4000)
    result = await backfill(fid)
    assert result.model_dump() == {
        "repair_key": "condition_catalog_tree_nut_v1",
        "version": 1,
        "phase": "complete",
        "scanned": 4,
        "changed": 1,
        "ambiguous": 1,
        "private_skipped": 1,
        "unresolved": 2,
        "counts_complete": True,
        "busy": False,
        "unavailable": False,
    }
    assert await backfill(fid) == result
    monkeypatch.setattr(
        repair, "open_family_cipher", lambda *a, **kw: pytest.fail("counts decrypt")
    )
    assert await status(fid) == result
    async with db.SessionLocal() as session, session.begin():
        await acquire_family_crypto_lock(session, fid, blocking=True)
        await repair.mark_catalog_repair_pending(session, fid)
        state = await state_for(session, fid)
        assert state.cursor is None
    pending = await status(fid)
    assert (
        pending.phase,
        pending.counts_complete,
        pending.scanned,
        pending.changed,
        pending.ambiguous,
        pending.private_skipped,
    ) == ("pending", False, 0, 0, 0, 0)


async def test_completed_global_marker_does_not_hide_new_family(client):
    _, family, _ = await _ctx(client, "rediscover@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as session, session.begin():
        session.add(
            InstanceSetting(
                key=repair.TREE_NUT_RULE_VERSION, value={"version": 1, "state": "complete"}
            )
        )
    async with db.SessionLocal() as session:
        assert fid in await repair.catalog_repair_candidates(session)
    assert (await backfill(fid)).counts_complete
    async with db.SessionLocal() as session:
        assert fid not in await repair.catalog_repair_candidates(session)


@pytest.mark.parametrize(
    "change,restarts",
    [
        # Renaming a coded record is a deliberate coding choice (here: clear it).
        ({"title": "Milk allergy", "code_system": None, "code": None, "code_display": None}, True),
        ({"record_type": "condition"}, True),
        ({"exclude_from_processing": True}, True),
        ({"body": "New fictional body"}, False),
        (
            {
                "title": "Tree nut allergy",
                "record_type": "allergy",
                "exclude_from_processing": False,
            },
            False,
        ),
    ],
)
async def test_relevant_edit_below_cursor_restarts_pass(client, change, restarts):
    token, family, member = await _ctx(client, "cursor-edit@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy_records(fid, uuid.UUID(member), count=2)
    assert (await batch(fid, batch_size=1)).changed == 1
    response = await client.patch(
        f"/families/{family}/records/{ids[0]}", json=change, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        state = await state_for(session, fid)
        assert (state.phase, state.cursor, state.processed_count) == (
            ("pending", None, 0) if restarts else ("rows", ids[0], 1)
        )


async def test_shared_create_and_delete_reopen_counts(client):
    token, family, member = await _ctx(client, "create-delete@example.com")
    fid = uuid.UUID(family)
    assert (await backfill(fid)).counts_complete
    response = await client.post(
        f"/families/{family}/records",
        json={
            "member_id": member,
            "record_type": "allergy",
            "title": "Custom allergy",
            "code_system": "icd10",
            "code": "Z91.011",
            "code_display": "Conflicting",
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    assert (await status(fid)).phase == "pending"
    assert (await backfill(fid)).ambiguous == 1
    response = await client.delete(
        f"/families/{family}/records/{response.json()['id']}", headers=_auth(token)
    )
    assert response.status_code == 204, response.text
    assert (await status(fid)).phase == "pending"
    assert (await backfill(fid)).scanned == 0


async def test_paused_family_is_not_automatically_reopened(client):
    token, family, member = await _ctx(client, "paused-reset@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    async with db.SessionLocal() as session, session.begin():
        await session.execute(
            update(MedicalRecord).where(MedicalRecord.id == rid).values(concept_ciphertext=b"bad")
        )
    assert (await batch(fid)).phase == "paused"
    async with db.SessionLocal() as session, session.begin():
        await acquire_family_crypto_lock(session, fid, blocking=True)
        await repair.mark_catalog_repair_pending(session, fid)
    assert (await status(fid)).phase == "paused"
    async with db.SessionLocal() as session:
        assert fid not in await repair.catalog_repair_candidates(session)


@pytest.fixture
def catalog_erasure_clock(monkeypatch, tmp_path):
    class FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, tzinfo=datetime.UTC)

    monkeypatch.setattr(cut, "datetime", SimpleNamespace(datetime=FixedDatetime, UTC=datetime.UTC))
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.parametrize(
    "stays", ["nothing", "placeholder", "placeholder_hereditary", "everything"]
)
async def test_person_cut_and_sweep_reopen_completed_counts(
    client, catalog_erasure_clock, stays, monkeypatch
):
    token, family, survivor = await _ctx(client, "catalog-erasure@example.com")
    subject = await _add_member(client, token, family, "Synthetic subject")
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    fid, mid = uuid.UUID(family), uuid.UUID(subject)
    erased = await seed_legacy_records(fid, mid, display="Conflicting display")
    erased += await seed_legacy_records(fid, mid, private=True, first_id=2000)
    [kept] = await seed_legacy_records(
        fid, uuid.UUID(survivor), title="Milk allergy", display="Milk allergy", first_id=3000
    )
    before = [await stored_snapshot(rid) for rid in erased + [kept]]
    assert (await backfill(fid)).unresolved == 2
    calls = spy_decrypt(monkeypatch)
    async with db.SessionLocal() as session, session.begin():
        await cut_person(
            session,
            fid,
            member_id=mid,
            stays=stays,
            new_owner_user_id=None,
            via="owner",
            actor_id=actor,
            detach=False,
        )
    if stays == "everything":
        assert (await status(fid)).counts_complete
        async with db.SessionLocal() as session, session.begin():
            await sweep_person(session, fid, mid, stays=stays)
        assert [await stored_snapshot(rid) for rid in erased + [kept]] == before
        assert (await status(fid)).scanned == 3
        return
    for final in (False, True):
        pending = await status(fid)
        assert (
            pending.phase,
            pending.counts_complete,
            pending.scanned,
            pending.changed,
            pending.ambiguous,
            pending.private_skipped,
        ) == ("pending", False, 0, 0, 0, 0)
        async with db.SessionLocal() as session:
            assert (await state_for(session, fid)).cursor is None
        result = await backfill(fid)
        assert (result.scanned, result.unresolved, result.counts_complete) == (1, 0, True)
        if not final:
            async with db.SessionLocal() as session, session.begin():
                await sweep_person(session, fid, mid, stays=stays)
    assert await stored_snapshot(kept) == before[-1]
    assert all(
        row["title_ciphertext"] not in calls and row["concept_ciphertext"] not in calls
        for row in before[:2]
    )
    async with db.SessionLocal() as session:
        assert all([await session.get(MedicalRecord, rid) is None for rid in erased])
        assert (await session.get(FamilyMember, mid) is None) == (stays == "nothing")
    assert all([await repair_audits(rid) == [] for rid in erased])


async def test_direct_person_rows_sweep_reopens_catalog_counts(client, catalog_erasure_clock):
    token, family, _ = await _ctx(client, "direct-sweep@example.com")
    mid = uuid.UUID(await _add_member(client, token, family, "Synthetic subject"))
    fid = uuid.UUID(family)
    await seed_legacy_records(fid, mid, private=True)
    assert (await backfill(fid)).private_skipped == 1
    async with db.SessionLocal() as session, session.begin():
        await sweep_person_rows(session, fid, mid, keep_hereditary_records=False)
    assert (await status(fid)).phase == "pending"
    assert (await backfill(fid)).scanned == 0
    # A replay which deletes zero rows still invalidates a completed inventory.
    async with db.SessionLocal() as session, session.begin():
        await sweep_person_rows(session, fid, mid, keep_hereditary_records=False)
    assert not (await status(fid)).counts_complete


async def test_person_sweep_recounts_retained_hereditary_candidates(client, catalog_erasure_clock):
    token, family, _ = await _ctx(client, "hereditary-sweep@example.com")
    mid = uuid.UUID(await _add_member(client, token, family, "Synthetic subject"))
    fid = uuid.UUID(family)
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    [kept] = await seed_legacy_records(fid, mid, display=None)
    removed = await seed_legacy_records(fid, mid, private=True, first_id=2000)
    async with db.SessionLocal() as session, session.begin():
        (await session.get(MedicalRecord, kept)).is_hereditary = True
    assert (await backfill(fid)).unresolved == 2
    async with db.SessionLocal() as session, session.begin():
        await cut_person(
            session,
            fid,
            member_id=mid,
            stays="placeholder_hereditary",
            new_owner_user_id=None,
            via="owner",
            actor_id=actor,
            detach=False,
        )
    assert (await backfill(fid)).scanned == 0
    async with db.SessionLocal() as session, session.begin():
        await sweep_person(session, fid, mid, stays="placeholder_hereditary")
    result = await backfill(fid)
    assert (result.scanned, result.ambiguous, result.private_skipped) == (1, 1, 0)
    async with db.SessionLocal() as session:
        assert await session.get(MedicalRecord, removed[0]) is None


@pytest.mark.parametrize("operation", ["cut", "sweep"])
async def test_person_cut_and_sweep_rollback_preserve_catalog_checkpoint(
    client, catalog_erasure_clock, operation
):
    token, family, _ = await _ctx(client, "rollback-erasure@example.com")
    mid = uuid.UUID(await _add_member(client, token, family, "Synthetic subject"))
    fid = uuid.UUID(family)
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    [rid] = await seed_legacy_records(fid, mid, private=True)
    before = await stored_snapshot(rid)
    completed = await backfill(fid)
    with pytest.raises(RuntimeError, match="abort transaction"):
        async with db.SessionLocal() as session, session.begin():
            if operation == "cut":
                await cut_person(
                    session,
                    fid,
                    member_id=mid,
                    stays="nothing",
                    new_owner_user_id=None,
                    via="owner",
                    actor_id=actor,
                    detach=False,
                )
            else:
                await sweep_person_rows(session, fid, mid, keep_hereditary_records=False)
            assert (await state_for(session, fid)).phase == "pending"
            raise RuntimeError("abort transaction")
    assert await status(fid) == completed
    assert await stored_snapshot(rid) == before


async def test_family_erase_removes_catalog_state_without_recreation(client, catalog_erasure_clock):
    from app.services.erasure.sweep import sweep_family

    token, family, member = await _ctx(client, "erase-family@example.com")
    fid = uuid.UUID(family)
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    await seed_legacy_records(fid, uuid.UUID(member), private=True)
    await backfill(fid)
    async with db.SessionLocal() as session, session.begin():
        await cut.cut_family(
            session, fid, requested_by=uuid.UUID(actor), actor_id=actor, via="owner"
        )
    assert (await status(fid)).unavailable
    assert not (await status(fid)).counts_complete
    async with db.SessionLocal() as session, session.begin():
        await sweep_family(session, fid)
    assert (await batch(fid)).missing
    async with db.SessionLocal() as session, session.begin():
        await acquire_family_crypto_lock(session, fid, blocking=True)
        await repair.mark_catalog_repair_pending(session, fid)
        assert await state_for(session, fid) is None
        assert await session.get(Family, fid) is None
        assert await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None
        assert fid not in await repair.catalog_repair_candidates(session)


async def test_hourly_sweep_isolates_failed_family_and_recovers_lost_wakeup(client, monkeypatch):
    from app.worker import main as worker

    families = []
    for i in range(3):
        _, family, member = await _ctx(client, f"sweep-{i}@example.com")
        fid = uuid.UUID(family)
        await seed_legacy_records(fid, uuid.UUID(member))
        families.append(fid)
    families.sort()
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    original = repair.repair_condition_catalog_batch

    async def one_failure(session, family_id, *args, **kwargs):
        if family_id == families[0]:
            raise RuntimeError("sensitive failure")
        return await original(session, family_id, *args, **kwargs)

    monkeypatch.setattr(repair, "repair_condition_catalog_batch", one_failure)
    publish = AsyncMock(side_effect=RuntimeError("postcommit publish failed"))
    monkeypatch.setattr(worker, "publish_change", publish)
    await worker.condition_catalog_repair({})
    assert (await status(families[0])).phase == "pending"
    assert all([(await status(fid)).changed == 1 for fid in families[1:]])
    async with db.SessionLocal() as session:
        assert (await session.get(InstanceSetting, repair.TREE_NUT_RULE_VERSION)).value[
            "state"
        ] == "pending"
    monkeypatch.setattr(repair, "repair_condition_catalog_batch", original)
    monkeypatch.setattr(worker, "publish_change", AsyncMock())
    await worker.condition_catalog_repair({})
    assert all([(await status(fid)).changed == 1 for fid in families])
    async with db.SessionLocal() as session:
        marker = (await session.get(InstanceSetting, repair.TREE_NUT_RULE_VERSION)).value
        assert marker["state"] == "complete"
        assert not any(str(fid) in json.dumps(marker) for fid in families)
        audits = list(
            (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.record_update,
                        AuditLog.reason == repair.TREE_NUT_RULE_VERSION,
                    )
                )
            ).all()
        )
        assert len(audits) == 3
    redis = SimpleNamespace(enqueue_job=AsyncMock())
    await worker.enqueue_condition_catalog_repair({"redis": redis})
    redis.enqueue_job.assert_awaited_once_with(
        "condition_catalog_repair", _job_id="repair:condition_catalog_tree_nut_v1"
    )
    assert any(
        getattr(job, "name", "") == "condition_catalog_repair"
        for job in worker.WorkerSettings.functions
    )
    assert any(
        "enqueue_condition_catalog_repair" in job.name and job.minute == 19
        for job in worker.WorkerSettings.cron_jobs
    )


@pytest.mark.parametrize("size", ["0", "201"])
def test_cli_batch_bounds(size):
    from app.cli import build_parser

    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["backfill-condition-catalog", "--batch-size", size])
    assert exc.value.code == 2


async def test_cli_status_only_includes_complete_without_boundary_or_writes(
    client, monkeypatch, capsys
):
    from app import cli

    _, family, member = await _ctx(client, "cli-status@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), private=True)
    await backfill(fid)
    before = await stored_snapshot(rid)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(
        repair, "open_family_cipher", lambda *a, **kw: pytest.fail("status decrypt")
    )
    args = cli.build_parser().parse_args(["backfill-condition-catalog", "--status-only"])
    async with db.SessionLocal() as session:
        audit_before = len(list((await session.scalars(select(AuditLog))).all()))
    with pytest.raises(SystemExit) as exc:
        await cli._backfill_condition_catalog(args)
    assert exc.value.code == 2
    result = json.loads(capsys.readouterr().out)
    assert result["families"] == 1 and result["private_skipped"] == 1
    assert result["counts_complete"]
    assert str(rid) not in json.dumps(result) and str(fid) not in json.dumps(result)
    assert await stored_snapshot(rid) == before
    async with db.SessionLocal() as session:
        assert len(list((await session.scalars(select(AuditLog))).all())) == audit_before


@pytest.mark.parametrize(
    ("fields", "exit_code"),
    [
        ({}, 1),
        ({"phase": "paused"}, 1),
        ({"phase": "complete", "unavailable": True}, 1),
        ({"phase": "complete", "counts_complete": True}, 0),
        (
            {
                "phase": "complete",
                "counts_complete": True,
                "private_skipped": 1,
                "unresolved": 1,
            },
            2,
        ),
    ],
)
async def test_cli_family_status_shape_and_exit_codes(monkeypatch, capsys, fields, exit_code):
    from app import cli
    from app.schemas import CatalogRepairStatusOut

    @asynccontextmanager
    async def store():
        yield object()

    fid = uuid.uuid4()
    expected = CatalogRepairStatusOut(**fields)
    monkeypatch.setattr(cli, "SessionLocal", store)
    monkeypatch.setattr(repair, "catalog_repair_counts", AsyncMock(return_value=expected))
    run = AsyncMock(side_effect=AssertionError("status-only cannot repair"))
    monkeypatch.setattr(repair, "repair_condition_catalog_batch", run)
    args = cli.build_parser().parse_args(
        ["backfill-condition-catalog", "--family", str(fid), "--status-only"]
    )
    if exit_code:
        with pytest.raises(SystemExit) as exc:
            await cli._backfill_condition_catalog(args)
        assert exc.value.code == exit_code
    else:
        await cli._backfill_condition_catalog(args)
    output = json.loads(capsys.readouterr().out)
    assert output == {"family": str(fid), **expected.model_dump(), "failed": 0}
    assert output["busy"] is False
    run.assert_not_awaited()


@pytest.mark.parametrize("retention", ["full_copy", "placeholder", "placeholder_hereditary"])
async def test_moveout_catalog_inventory_follows_retention(
    client, catalog_erasure_clock, retention, mail
):
    from tests.test_scaling_moveout import _claim_teen, _person_erasure_counts

    token, family, _ = await _ctx(client, "moveout-catalog@example.com")
    teen_token, member, _ = await _claim_teen(client, token, family, mail=mail)
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [kept] = await seed_legacy_records(fid, mid, display=None)
    [private] = await seed_legacy_records(fid, mid, private=True, first_id=2000)
    async with db.SessionLocal() as session, session.begin():
        (await session.get(MedicalRecord, kept)).is_hereditary = True
    before = [await stored_snapshot(rid) for rid in (kept, private)]
    assert (await backfill(fid)).unresolved == 2
    response = await client.post(
        f"/families/{family}/members/{member}/move-out",
        json={
            "create_connection": False,
            "retention": retention,
            "password": "correct horse battery staple",
        },
        headers=_auth(teen_token),
    )
    assert response.status_code == 200, response.text
    if retention == "full_copy":
        assert (await status(fid)).counts_complete
        assert [await stored_snapshot(rid) for rid in (kept, private)] == before
    else:
        await _person_erasure_counts(family, member)
        assert (await status(fid)).phase == "pending"
        result = await backfill(fid)
        assert result.scanned == (1 if retention == "placeholder_hereditary" else 0)
        assert result.private_skipped == 0
    # The fresh destination is independently discovered; existing-target importer
    # invalidation and restore hooks are tested elsewhere.
    target = uuid.UUID(response.json()["new_family_id"])
    assert not (await status(target)).counts_complete
    assert (await backfill(target)).scanned == 2


async def test_cancellation_rolls_back_batch_and_preserves_attribution(client, monkeypatch):
    _, family, member = await _ctx(client, "cancel-catalog@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    before = await stored_snapshot(rid)
    original = repair.apply_catalog_record_repair

    async def cancel(*args, **kwargs):
        await original(*args, **kwargs)
        raise asyncio.CancelledError()

    monkeypatch.setattr(repair, "apply_catalog_record_repair", cancel)
    with pytest.raises(asyncio.CancelledError):
        await batch(fid)
    assert await stored_snapshot(rid) == before
    assert await repair_audits(rid) == []
    assert (await status(fid)).scanned == 0
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == fid,
                    AuditLog.actor_id == repair.REPAIR_PRINCIPAL.actor_id,
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )
            is not None
        )


async def test_worker_cannot_apply_private_record_directly(client, monkeypatch):
    _, family, member = await _ctx(client, "private-apply@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), private=True)
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, rid)
        with pytest.raises(PermissionError, match="private_catalog_repair_requires_user"):
            await repair.apply_catalog_record_repair(session, row, None, repair.REPAIR_PRINCIPAL)


async def test_repair_evicts_record_chunks_and_explanations(client, monkeypatch):
    from app.models.embedding import RecordChunk
    from app.models.family import FamilyMember
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource

    _, family, member = await _ctx(client, "repair-caches@example.com")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    async with db.SessionLocal() as session, session.begin():
        session.add(
            RecordChunk(
                family_id=fid,
                record_id=rid,
                content_version=7,
                embedding_ciphertext=b"old",
                chunk_ciphertext=b"old",
            )
        )
        owner = (await session.get(FamilyMember, uuid.UUID(member))).user_id
        artifact = RecordExplanation(
            family_id=fid,
            member_id=uuid.UUID(member),
            requested_by=owner,
            state="basic",
            selection_key="synthetic",
            generation_token=uuid.uuid4(),
            request_ciphertext=b"old",
            payload_ciphertext=b"old",
            schema_version=1,
            prompt_version="1",
            library_version="1",
            evidence_builder_version="1",
        )
        session.add(artifact)
        await session.flush()
        session.add(
            RecordExplanationSource(
                family_id=fid, explanation_id=artifact.id, kind="record", source_id=rid, ordinal=0
            )
        )
        artifact_id = artifact.id
    assert (await batch(fid)).changed == 1
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(select(RecordChunk.id).where(RecordChunk.record_id == rid)) is None
        )
        assert await session.get(RecordExplanation, artifact_id) is None


async def test_new_shared_create_id_below_cursor_restarts_pass(client):
    from sqlalchemy import event

    token, family, member = await _ctx(client, "insert-cursor@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy_records(fid, uuid.UUID(member), count=2)
    assert (await batch(fid, batch_size=1)).changed == 1
    low_id = uuid.UUID(int=ids[0].int - 1)

    def earlier_uuid(mapper, connection, row):
        row.id = low_id

    event.listen(MedicalRecord, "before_insert", earlier_uuid)
    try:
        response = await client.post(
            f"/families/{family}/records",
            json={
                "member_id": member,
                "record_type": "allergy",
                "title": "Uncertain coding",
                "code_system": "icd10",
                "code": "Z91.011",
                "code_display": "Uncertain coding",
            },
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        assert response.json()["id"] == str(low_id)
    finally:
        event.remove(MedicalRecord, "before_insert", earlier_uuid)
    assert (await status(fid)).phase == "pending"
    result = await backfill(fid)
    assert (result.scanned, result.changed, result.ambiguous) == (3, 1, 1)


@pytest.mark.parametrize("kind", ["json", "archive"])
@pytest.mark.parametrize("rollback", [False, True])
@pytest.mark.parametrize("private_source", [False, True])
@pytest.mark.parametrize("starting_phase", ["complete", "rows"])
async def test_import_reopens_catalog_counts_below_cursor(
    client, monkeypatch, kind, rollback, private_source, starting_phase
):
    from sqlalchemy import event

    from app.export.importer import import_tree
    from app.export.portable import apply_portable_import, prepare_portable_import
    from app.services.malware import get_scanner
    from app.tasks import InlineDispatcher
    from tests.recent_auth_cases import proof_headers

    token, source, source_member = await _ctx(client, "catalog-import-source@example.com")
    await seed_legacy_records(uuid.UUID(source), uuid.UUID(source_member), private=private_source)
    target_token, family, member = await _ctx(client, "catalog-import-target@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [ambiguous] = await seed_legacy_records(fid, mid, display=None, first_id=5000)
    [private] = await seed_legacy_records(fid, mid, private=True, first_id=6000)
    await backfill(fid)
    originals = [await stored_snapshot(rid) for rid in (ambiguous, private)]
    completed = await status(fid)
    assert (completed.ambiguous, completed.private_skipped) == (1, 1)
    # Complete states have null cursors; explicitly exercise the in-progress cursor too.
    if starting_phase == "rows":
        async with db.SessionLocal() as session:
            state = await state_for(session, fid)
            state.phase, state.cursor = "rows", private
            await session.commit()
    original_status = await status(fid)
    path = "export" if kind == "json" else "archive"
    response = await client.get(
        f"/families/{source}/{path}", headers=await proof_headers(client, _auth(token), source)
    )
    assert response.status_code == 200, response.text
    low_id = uuid.UUID(int=ambiguous.int - 1)

    def earlier_uuid(row, args, kwargs):
        kwargs["id"] = low_id

    async def apply(session):
        if kind == "json":
            payload = response.json()
            payload["clinical_data_repair_state"] = [{"phase": "complete"}]
            return await import_tree(session, fid, payload, USER)
        with await prepare_portable_import(
            response.content, get_scanner(), family_id=fid
        ) as prepared:
            return await apply_portable_import(
                session, fid, prepared, USER, dispatcher=InlineDispatcher()
            )

    event.listen(MedicalRecord, "init", earlier_uuid)
    try:
        async with db.SessionLocal() as session:
            if rollback:
                with pytest.raises(RuntimeError, match="injected"):
                    async with session.begin():
                        await apply(session)
                        assert (await repair.catalog_repair_counts(session, fid)).phase == "pending"
                        raise RuntimeError("injected")
            else:
                await apply(session)
                await session.commit()
    finally:
        event.remove(MedicalRecord, "init", earlier_uuid)
    assert [await stored_snapshot(rid) for rid in (ambiguous, private)] == originals
    if rollback:
        assert await status(fid) == original_status
        async with db.SessionLocal() as session:
            assert await session.get(MedicalRecord, low_id) is None
        return
    assert (await status(fid)).phase == "pending"
    async with db.SessionLocal() as session:
        state = await state_for(session, fid)
        assert state.cursor is None and state.processed_count == 0
    rows = (await client.get(f"/families/{family}/records", headers=_auth(target_token))).json()
    imported = next(row for row in rows if row["id"] == str(low_id))
    # The readable JSON import now carries coding through the same guarded writer.
    assert imported["code"] == "Z91.018"
    assert imported["exclude_from_processing"] is private_source
    result = await backfill(fid)
    assert (result.scanned, result.ambiguous, result.private_skipped) == (
        3,
        1,
        1 if not private_source else 2,
    )


async def test_nonempty_self_claim_preserves_records_and_completed_counts(client, mail):
    from tests.claim_helpers import authorize_claim

    token, family, member = await _ctx(client, "catalog-claim@example.com")
    target = await _add_member(client, token, family, "Synthetic imported person")
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member), display=None)
    before = await stored_snapshot(rid)
    completed = await backfill(fid)
    grant = await authorize_claim(client, mail, token, family, target, adult_year=1990)
    response = await client.post(
        f"/families/{family}/members/{target}/claim-self",
        headers=_auth(token),
        json={"grant_token": grant["token"]},
    )
    assert response.status_code == 409
    assert response.json()["detail"].startswith("self_not_empty")
    assert await stored_snapshot(rid) == before
    assert await status(fid) == completed
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, uuid.UUID(member))).user_id is not None
        assert (await session.get(FamilyMember, uuid.UUID(target))).user_id is None


async def test_person_erasure_replay_reopens_completed_catalog_counts(
    client, catalog_erasure_clock, monkeypatch
):
    from app.services.erasure.ledger import reapply_erasures, write_mirror

    token, family, survivor = await _ctx(client, "catalog-replay@example.com")
    subject = await _add_member(client, token, family, "Synthetic subject")
    fid, mid = uuid.UUID(family), uuid.UUID(subject)
    erased = await seed_legacy_records(fid, mid, display=None)
    erased += await seed_legacy_records(fid, mid, private=True, first_id=2000)
    [kept] = await seed_legacy_records(
        fid, uuid.UUID(survivor), title="Milk allergy", display="Milk allergy", first_id=3000
    )
    before = [await stored_snapshot(rid) for rid in erased + [kept]]
    assert (await backfill(fid)).unresolved == 2
    # The database predates this off-database erasure entry (the PITR replay seam).
    await write_mirror(
        {
            "request_id": str(uuid.uuid4()),
            "scope": "person",
            "target_family_id": family,
            "target_member_id": subject,
            "target_user_id": None,
            "accepted_at": AT.isoformat(),
            "stays": "placeholder",
        }
    )
    calls = spy_decrypt(monkeypatch)
    summary = await reapply_erasures()
    assert summary.persons == 1
    assert (await status(fid)).phase == "pending"
    result = await backfill(fid)
    assert (result.scanned, result.unresolved, result.counts_complete) == (1, 0, True)
    assert await stored_snapshot(kept) == before[-1]
    async with db.SessionLocal() as session:
        assert all([await session.get(MedicalRecord, rid) is None for rid in erased])
    assert all(
        row["title_ciphertext"] not in calls and row["concept_ciphertext"] not in calls
        for row in before[:2]
    )
    assert all([await repair_audits(rid) == [] for rid in erased])


@pytest.mark.foundation_redis
async def test_catalog_repair_real_budget_is_atomic_and_expires(real_auth_redis):
    from fastapi import HTTPException

    from app.services.ratelimit import catalog_repair_limit

    uid = uuid.uuid4()
    results = await asyncio.gather(
        *(catalog_repair_limit(real_auth_redis, uid) for _ in range(65)),
        return_exceptions=True,
    )
    assert sum(result is None for result in results) == 60
    refused = [result for result in results if isinstance(result, HTTPException)]
    assert len(refused) == 5
    assert all(
        result.status_code == 429 and result.detail == {"code": "rate_limited"}
        for result in refused
    )
    key = f"rl:catalog.repair:{uid}"
    assert 0 < await real_auth_redis.pttl(key) <= 60_000
    await real_auth_redis.pexpire(key, 0)
    await catalog_repair_limit(real_auth_redis, uid)
    await catalog_repair_limit(real_auth_redis, uuid.uuid4())
