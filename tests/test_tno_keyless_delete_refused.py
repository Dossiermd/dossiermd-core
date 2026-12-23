"""A keyless request never deletes a ``tno_v3`` family's Tier-1 rows.

Measurement DELETE/PATCH already refused a bare session token (428 ``vault_locked``). The ad-hoc
dose log and the chart notes did not: a session token with no ``X-Vault-Grant`` deleted them.
The first test creates a dose and a chart note with the family's keys, tries to delete each
without them (refused, row kept), then deletes it with them (204). The sweep below found the
same gap on every other Tier-1 DELETE (records, documents, events, labs, regimens, logs, …):
each now refuses a keyless caller up front with the same helper.
"""

from __future__ import annotations

import datetime
import re

import pytest
from sqlalchemy import BigInteger, Boolean, Date, DateTime, Integer, LargeBinary, select
from sqlalchemy import Enum as SAEnum

import app.db as _db
import app.models  # noqa: F401  (registers every mapper for the factory)
from app.models.annotation import MeasurementAnnotation
from app.models.base import Base
from app.models.dose import DoseLog
from app.models.feature_flag import FeatureFlag
from app.security.tokens import create_token
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import _grant


def _cases(fid, mid):
    return (
        (
            f"/families/{fid}/doses",
            {"member_id": str(mid), "name": "Insulin", "amount": 4, "kind": "insulin"},
            DoseLog,
        ),
        (
            f"/families/{fid}/measurement-annotations",
            {
                "member_id": str(mid),
                "metric_type": "weight",
                "at": "2026-06-01T10:00:00Z",
                "note": "started",
            },
            MeasurementAnnotation,
        ),
    )


async def _count(model, fid) -> int:
    async with _db.SessionLocal() as s:
        return len((await s.scalars(select(model).where(model.family_id == fid))).all())


@pytest.mark.asyncio
async def test_keyless_delete_of_dose_and_chart_note_is_refused(client):
    uid, fid, mid, tv, dk_std, *_ = await _seed_tno_family(email="tno-keyless@example.com")
    token = create_token(str(uid), "access", token_version=tv)
    for path, body, model in _cases(fid, mid):
        r = await client.post(
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path),
            },
            json=body,
        )
        assert r.status_code == 201, r.text
        target = f"{path}/{r.json()['id']}"

        bare = await client.delete(target, headers={"Authorization": f"Bearer {token}"})
        assert bare.status_code == 428, (path, bare.status_code, bare.text)
        assert bare.json()["detail"]["code"] == "vault_locked"
        background = await client.delete(
            target,
            headers={"Authorization": f"Bearer {token}", "X-DossierMD-Background-Write": "1"},
        )
        assert background.status_code == 428, (path, background.status_code)
        assert await _count(model, fid) == 1

        keyed = await client.delete(
            target,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "DELETE", target),
            },
        )
        assert keyed.status_code == 204, (path, keyed.text)
        assert await _count(model, fid) == 0


# --- the sweep: every Tier-1 DELETE of a tno_v3 family needs the family's keys -------------
#
# Rows are seeded straight through the ORM (opaque ciphertext; a refused delete never reads
# it), so one generic factory covers every domain.

BYNAME = {m.class_.__name__: m for m in Base.registry.mappers}


def _value(col):
    t = col.type
    if isinstance(t, SAEnum):
        return list(t.enum_class)[0] if t.enum_class is not None else t.enums[0]
    if isinstance(t, DateTime):
        return datetime.datetime(2026, 6, 1, 10, tzinfo=datetime.UTC)
    if isinstance(t, Date):
        return datetime.date(2026, 6, 1)
    if isinstance(t, Integer | BigInteger):
        return 1
    if isinstance(t, LargeBinary):
        return b"\x01" * 40
    if isinstance(t, Boolean):
        return False
    return "x"


async def _make(s, name: str, fid, mid, **fks):
    mapper = BYNAME[name]
    by_column = {p.columns[0].name: p.key for p in mapper.column_attrs}
    kw = {"family_id": fid}
    if "member_id" in by_column:
        kw["member_id"] = mid
    for col in mapper.local_table.columns:
        if col.primary_key or col.name in kw or col.name in fks:
            continue
        if not col.nullable and col.default is None and col.server_default is None:
            assert not col.foreign_keys, (name, col.name)
            kw[col.name] = _value(col)
    kw.update(fks)
    obj = mapper.class_(**{by_column[c]: v for c, v in kw.items()})
    s.add(obj)
    await s.flush()
    return obj


# (model to delete, path under /families/{fid}, parent rows it needs)
SWEEP = [
    ("Assessment", "/assessments/{id}", None),
    ("CareProvider", "/care-providers/{id}", None),
    ("CycleLog", "/cycle-logs/{id}", None),
    ("Document", "/documents/{id}", None),
    ("Episode", "/episodes/{id}", None),
    ("WorkoutSession", "/workout-sessions/{id}", None),
    ("GeneticVariant", "/genetic-variants/{id}", None),
    ("Immunization", "/immunizations/{id}", None),
    ("InsurancePolicy", "/insurance-policies/{id}", None),
    ("InsuranceClaim", "/insurance-claims/{id}", None),
    ("MedicalExpense", "/medical-expenses/{id}", None),
    ("LabPanel", "/lab-panels/{id}", None),
    ("NewbornLog", "/newborn-logs/{id}", None),
    ("FoodEntry", "/food-entries/{id}", None),
    ("Pregnancy", "/pregnancies/{id}", None),
    ("PregnancyLog", "/pregnancy-logs/{id}", ("Pregnancy", "pregnancy_id")),
    ("MedicalRecord", "/records/{id}", None),
    ("CalendarEvent", "/events/{id}", None),
    ("SleepEntry", "/sleep-entries/{id}", None),
    ("Supplement", "/supplements/{id}", None),
    ("SupplementIntake", "/supplement-intakes/{id}", ("Supplement", "supplement_id")),
    (
        "SupplementStockEvent",
        "/supplements/{parent}/stock/{id}",
        ("Supplement", "supplement_id"),
    ),
    ("TreatmentCycle", "/treatment-cycles/{id}", None),
    ("DailyCheckin", "/daily-checkins/{id}", None),
    ("StandTest", "/stand-tests/{id}", None),
    # Found by the route walk below: six more DELETEs that removed an
    # encrypted row (or, for the reminders, the encrypted calendar series) without keys.
    ("JournalEntry", "/journal-entries/{id}", None),
    ("AssistantThread", "/assistant/threads/{id}", None),
    ("RecordExplanation", "/record-explanations/{id}", None),
    ("MealPhoto", "/meal-photos/{id}", None),
    ("FamilyMember", "/members/{id}/photo", None),
    ("TreatmentCycle", "/treatment-cycles/{id}/reminders", None),
]


async def _enable_explanations(s) -> None:
    flag = await s.scalar(select(FeatureFlag).where(FeatureFlag.key == "record_explanations"))
    if flag is None:
        s.add(FeatureFlag(key="record_explanations", default_enabled=True))
    else:
        flag.default_enabled = True


# Columns a refused request must leave as seeded, where the route clears a field rather than
# deleting its row.
KEPT = {
    "/members/{id}/photo": {"has_photo": True, "photo_ciphertext": b"\x02" * 40},
    "/treatment-cycles/{id}/reminders": {"reminders_armed": True},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "path", "parent"), SWEEP, ids=[c[1] for c in SWEEP])
async def test_keyless_delete_of_a_tier1_row_is_refused(client, name, path, parent):
    uid, fid, mid, tv, *_ = await _seed_tno_family(
        email=f"tno-sweep-{name.lower()}-{len(path)}@example.com"
    )
    kept = KEPT.get(path, {})
    async with _db.SessionLocal() as s:
        fks, parent_id = dict(kept), None
        if parent is not None:
            parent_id = (await _make(s, parent[0], fid, mid)).id
            fks[parent[1]] = parent_id
        if name == "SupplementStockEvent":
            fks["kind"] = "refill"
        if name == "AssistantThread":
            # Only the author's own, complete conversation reaches the guard.
            fks |= {"created_by": uid, "provenance_complete": True}
        if name == "RecordExplanation":
            await _enable_explanations(s)  # off by default; authorised before the guard
        rid = (await _make(s, name, fid, mid, **fks)).id
        await s.commit()
    token = create_token(str(uid), "access", token_version=tv)
    # A journal or cycle day is deleted by version; the other routes ignore the parameter.
    seen = {"expected_updated_at": "2026-01-01T00:00:00Z"}
    url = f"/families/{fid}" + path.format(id=rid, parent=parent_id)
    for extra in ({}, {"X-DossierMD-Background-Write": "1"}):
        r = await client.delete(
            url, params=seen, headers={"Authorization": f"Bearer {token}", **extra}
        )
        assert r.status_code == 428, (name, r.status_code, r.text)
        assert r.json()["detail"]["code"] == "vault_locked"
    async with _db.SessionLocal() as s:
        row = await s.get(BYNAME[name].class_, rid)
        assert row is not None, name
        for attr, value in kept.items():
            await s.refresh(row, [attr])
            assert getattr(row, attr) == value, (name, attr)


# --- the drift gate: every DELETE under a family path is guarded or exempt with a reason -------

# Guarded DELETEs whose keyless refusal is pinned elsewhere in this file or another one.
GUARDED_ELSEWHERE = {
    # test_keyless_delete_of_dose_and_chart_note_is_refused (above)
    "/families/{}/doses/{}",
    "/families/{}/measurement-annotations/{}",
    # test_keyless_collection_ungroup_still_works_but_deleting_its_files_does_not (below)
    "/families/{}/collections/{}",
    # tests/test_tno_keyless_dedup_login.py
    "/families/{}/measurements/{}",
    "/families/{}/measurements",
}

# DELETEs that need no keys, each with why. A new route lands in the sweep or here.
EXEMPT = {
    "/families/{}/hubs/{}": "opens the keyed boundary (open_family_cipher) before it deletes",
    "/families/{}/members/{}": "queued person erasure behind password + factor re-auth",
    "/families/{}/memberships/{}": "detaches a login; the person and its history stay",
    "/units/{}/invitations/{}": "revokes an invitation (Tier-0); revocation never needs keys",
    "/families/{}/members/{}/claim-grants": "revokes claim grants (Tier-0)",
    "/units/{}/connection-code": "revokes a connection code (Tier-0)",
    "/families/{}/report-links/{}": "revokes a share link; revocation never needs keys",
    "/families/{}/relationships/{}": "a family-tree edge (Tier-0)",
    "/families/{}/report-templates/{}": "report configuration (Tier-0); retires its runs",
    "/families/{}/report-schedules/{}": "revokes a schedule; revocation never needs keys",
    "/families/{}/metric-ranges/{}": "a person's reference range (Tier-0)",
    "/families/{}/health-sources/{}": "a source registry row (Tier-0); readings stay",
    "/families/{}/break-glass-grants/{}": "withdraws emergency access; never needs keys",
    "/families/{}/meal-presets/{}": "a meal template (Tier-0)",
    "/families/{}/food-estimate/consent": "withdraws a consent (Tier-0)",
    "/families/{}/workout-routines/{}": "a workout template (Tier-0)",
    "/families/{}/workout-plans/{}": "a workout plan (Tier-0)",
    "/families/{}/integrations/{}": "disconnects a connector; readings already pulled stay",
    "/families/{}/members/{}/weight-goal": "a weight goal (Tier-0)",
    "/families/{}/intake-links/{}": "revokes an intake link; revocation never needs keys",
    "/families/{}/document-share-links/{}": "revokes a share link; revocation never needs keys",
    "/families/{}/documents/{}/links/{}": "removes a record-document link (Tier-0)",
    "/families/{}/collections/{}/links/{}": "removes a record-collection link (Tier-0)",
    "/families/{}/share-history/{}": "clears a dead share link's Tier-0 history row",
    "/families/{}/exports/{}": "drops an export artifact, a copy; no record is deleted",
}


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def test_every_family_delete_route_is_guarded_or_exempt():
    from fastapi.routing import APIRoute

    from app.main import app
    from scripts.generate_route_policy import _effective

    swept = {_shape("/families/{}" + path) for _, path, _ in SWEEP}
    guarded = swept | GUARDED_ELSEWHERE
    assert not guarded & EXEMPT.keys()
    routes = set()
    for ctx in _effective(app.routes):
        route = getattr(ctx, "original_route", None)
        if not isinstance(route, APIRoute) or "DELETE" not in route.methods:
            continue
        if ctx.path.startswith(("/families/{", "/units/{")):
            routes.add(_shape(ctx.path))
    assert len(routes) > 40, "the walk found almost nothing: the route inventory changed"
    unclassified = routes - guarded - EXEMPT.keys()
    assert not unclassified, (
        f"add to SWEEP (with the guard) or EXEMPT with a reason: {unclassified}"
    )
    stale = (guarded | EXEMPT.keys()) - routes
    assert not stale, f"no such DELETE route any more: {stale}"


@pytest.mark.asyncio
async def test_keyless_collection_ungroup_still_works_but_deleting_its_files_does_not(client):
    uid, fid, mid, tv, *_ = await _seed_tno_family(email="tno-collection@example.com")
    async with _db.SessionLocal() as s:
        cid = (await _make(s, "DocumentCollection", fid, mid)).id
        did = (await _make(s, "Document", fid, mid, collection_id=cid)).id
        await s.commit()
    token = create_token(str(uid), "access", token_version=tv)
    url = f"/families/{fid}/collections/{cid}"
    auth = {"Authorization": f"Bearer {token}"}
    r = await client.delete(url, headers=auth)
    assert r.status_code == 428, r.text
    async with _db.SessionLocal() as s:
        assert await s.get(BYNAME["Document"].class_, did) is not None
    # Ungrouping touches Tier-0 only and stays possible without keys.
    r = await client.delete(url, params={"delete_documents": "false"}, headers=auth)
    assert r.status_code == 204, r.text
    async with _db.SessionLocal() as s:
        doc = await s.get(BYNAME["Document"].class_, did)
        assert doc is not None and doc.collection_id is None


@pytest.mark.asyncio
async def test_a_non_member_learns_nothing_about_the_lock_state(client):
    # The guard runs only after the caller is authorised for the family: a 428 to a stranger
    # would tell them the family is device-keyed and locked.
    uid, fid, mid, tv, *_ = await _seed_tno_family(email="tno-owner-stranger@example.com")
    other_uid, *_rest, other_tv = (await _seed_tno_family(email="tno-stranger@example.com"))[:4]
    async with _db.SessionLocal() as s:
        thread = await _make(
            s, "AssistantThread", fid, mid, created_by=uid, provenance_complete=True
        )
        await _enable_explanations(s)
        explanation = await _make(s, "RecordExplanation", fid, mid)
        await s.commit()
    stranger = create_token(str(other_uid), "access", token_version=other_tv)
    for path in (
        f"/families/{fid}/assistant/threads/{thread.id}",
        f"/families/{fid}/record-explanations/{explanation.id}",
        f"/families/{fid}/journal-entries/{mid}?expected_updated_at=2026-01-01T00:00:00Z",
    ):
        r = await client.delete(path, headers={"Authorization": f"Bearer {stranger}"})
        assert r.status_code in (403, 404), (path, r.status_code, r.text)
