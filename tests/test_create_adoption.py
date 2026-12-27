"""Single-resource response-loss recovery, using the real routes and database."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app import db
from app.models import Base
from app.models.idempotency import IdempotencyKey
from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_idempotency_subject import NOT_COMPARED


@pytest_asyncio.fixture(autouse=True)
async def enabled_features(client):
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        for name in ("insurance", "genetics"):
            flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == name))
            if flag is None:
                flag = FeatureFlag(key=name)
                session.add(flag)
            flag.default_enabled = True
            flag.rules = {}
        await session.commit()


@dataclass(frozen=True)
class CreateCase:
    kind: str
    suffix: str
    table: str
    body: dict
    changed: str

    def payload(self, member):
        return {k: member if v == "MEMBER" else v for k, v in self.body.items()}


CREATE_CASES = [
    CreateCase(
        "care_provider",
        "care-providers",
        "care_providers",
        {"member_id": "MEMBER", "name": "W2B GP", "record_ids": []},
        "name",
    ),
    CreateCase(
        "insurance_policy",
        "insurance-policies",
        "insurance_policies",
        {"member_id": "MEMBER", "insurer": "W2B cover"},
        "insurer",
    ),
    CreateCase(
        "insurance_claim",
        "insurance-claims",
        "insurance_claims",
        {"member_id": "MEMBER", "description": "W2B claim", "service_date": "2026-10-16"},
        "description",
    ),
    CreateCase(
        "medical_expense",
        "medical-expenses",
        "medical_expenses",
        {
            "member_id": "MEMBER",
            "expense_date": "2026-10-16",
            "amount": 12.5,
            "paid_to": "W2B clinic",
        },
        "paid_to",
    ),
    CreateCase(
        "genetic_variant",
        "genetic-variants",
        "genetic_variants",
        {
            "member_id": "MEMBER",
            "gene": "HFE",
            "notes": "W2B fictional variant",
            "exclude_from_processing": True,
        },
        "notes",
    ),
    CreateCase(
        "pregnancy",
        "pregnancies",
        "pregnancies",
        {
            "member_id": "MEMBER",
            "due_date": "2027-05-01",
            "started_on": "2026-10-16",
            "notes": "W2B pregnancy",
        },
        "notes",
    ),
    CreateCase(
        "annotation",
        "measurement-annotations",
        "measurement_annotations",
        {
            "member_id": "MEMBER",
            "metric_type": "weight",
            "at": "2026-10-16T08:15:00Z",
            "note": "W2B annotation",
        },
        "note",
    ),
    CreateCase(
        "food_catalog",
        "food-catalog",
        "food_catalog_items",
        {"name": "W2B food", "calories": 100, "serving_qty": 1, "serving_unit": "serving"},
        "name",
    ),
    CreateCase(
        "meal_preset",
        "meal-presets",
        "meal_presets",
        {"name": "W2B meal", "member_id": "MEMBER", "nutrients": {"calories": 100}},
        "name",
    ),
    CreateCase(
        "exercise_catalog",
        "exercise-catalog",
        "exercise_catalog_items",
        {"name": "W2B exercise", "measurement_type": "duration", "category": "cardio"},
        "name",
    ),
    CreateCase(
        "routine",
        "workout-routines",
        "workout_routines",
        {"name": "W2B routine", "member_id": "MEMBER", "exercises": []},
        "name",
    ),
    CreateCase(
        "workout_plan",
        "workout-plans",
        "workout_plans",
        {"name": "W2B plan", "member_id": "MEMBER", "days": []},
        "name",
    ),
    CreateCase(
        "supp_catalog",
        "supplement-catalog",
        "supplement_catalog_items",
        {"name": "W2B supplement", "kind": "supplement"},
        "name",
    ),
    CreateCase(
        "report_template",
        "report-templates",
        "report_templates",
        {"member_id": "MEMBER", "name": "W2B report", "sections": ["records"], "window_days": 30},
        "name",
    ),
]


async def counts(case, family):
    table = Base.metadata.tables[case.table]
    async with db.SessionLocal() as session:
        resources = await session.scalar(
            select(func.count()).select_from(table).where(table.c.family_id == uuid.UUID(family))
        )
        receipts = await session.scalar(
            select(func.count())
            .select_from(IdempotencyKey)
            .where(IdempotencyKey.endpoint == f"{case.kind}:{uuid.UUID(family).hex}")
        )
    return resources, receipts


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
async def test_new_form_response_loss_replays_original(client, case):
    token, family, member = await _ctx(client, f"w2b-{case.kind}@example.com")
    url = f"/families/{family}/{case.suffix}"
    body = case.payload(member)
    headers = _idem(token, f"w2b-{case.kind}-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    for retry_body in (body, {**body, case.changed: "Changed incoming value"}):
        replay = await client.post(url, json=retry_body, headers=headers)
        assert replay.status_code == 201, replay.text
        assert replay.json() == first.json()
    assert await counts(case, family) == (1, 1)
    fresh = await client.post(url, json=body, headers=_idem(token, f"w2b-{case.kind}-0002"))
    assert fresh.status_code == (409 if case.kind == "pregnancy" else 201), fresh.text
    assert await counts(case, family) == ((1, 1) if case.kind == "pregnancy" else (2, 2))


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
async def test_the_key_of_a_deleted_original_creates_again(client, case):
    token, family, member = await _ctx(client, f"w2b-delete-{case.kind}@example.com")
    url, body = f"/families/{family}/{case.suffix}", case.payload(member)
    headers = _idem(token, f"w2b-delete-{case.kind}-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    table = Base.metadata.tables[case.table]
    async with db.SessionLocal() as session:
        await session.execute(delete(table).where(table.c.id == uuid.UUID(first.json()["id"])))
        await session.commit()
    again = await client.post(url, json=body, headers=headers)
    assert again.status_code == 201, again.text
    assert again.json()["id"] != first.json()["id"]
    replay = await client.post(url, json=body, headers=headers)
    assert replay.json() == again.json()
    assert await counts(case, family) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
@pytest.mark.parametrize("key", [None, "invalid key"])
async def test_new_forms_preserve_unkeyed_compatibility(client, case, key):
    token, family, member = await _ctx(client, f"w2b-compat-{case.kind}@example.com")
    headers = _auth(token) if key is None else _idem(token, key)
    result = await client.post(
        f"/families/{family}/{case.suffix}", json=case.payload(member), headers=headers
    )
    assert result.status_code == 201, result.text
    assert await counts(case, family) == (1, 0)


@pytest.mark.asyncio
async def test_routine_copy_replays_destination_and_rechecks_connection(client):
    from app.models.connection import ConnectionStatus, UnitConnection

    token, family, _ = await _ctx(client, "w2b-copy@example.com")
    other_token, other_family, _ = await _ctx(client, "w2b-source@example.com")
    async with db.SessionLocal() as session:
        conn = UnitConnection(
            requester_family_id=uuid.UUID(family),
            addressee_family_id=uuid.UUID(other_family),
            status=ConnectionStatus.accepted,
        )
        session.add(conn)
        await session.commit()
        connection_id = conn.id
    source = await client.post(
        f"/families/{other_family}/workout-routines",
        json={"name": "Fictional shared routine", "exercises": [], "shared": True},
        headers=_auth(other_token),
    )
    assert source.status_code == 201, source.text
    url = f"/connections/{connection_id}/copy-routine?family_id={family}"
    headers = _idem(token, "w2b-copy-routine-0001")
    body = {"routine_id": source.json()["id"]}
    first = await client.post(url, json=body, headers=headers)
    replay = await client.post(url, json=body, headers=headers)
    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()
    rows = (await client.get(f"/families/{family}/workout-routines", headers=_auth(token))).json()
    assert [r["id"] for r in rows] == [first.json()["id"]]
    changed_source = await client.post(
        f"/families/{other_family}/workout-routines",
        json={"name": "Different fictional source", "exercises": [], "shared": True},
        headers=_auth(other_token),
    )
    assert changed_source.status_code == 201
    changed = await client.post(
        url, json={"routine_id": changed_source.json()["id"]}, headers=headers
    )
    assert changed.json() == first.json()

    from app.models.family import Membership, Role

    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    _, third_family, _ = await _ctx(client, "w2b-other-destination@example.com")
    async with db.SessionLocal() as session:
        session.add(
            Membership(family_id=uuid.UUID(third_family), user_id=user_id, role=Role.member)
        )
        third_connection = UnitConnection(
            requester_family_id=uuid.UUID(third_family),
            addressee_family_id=uuid.UUID(other_family),
            status=ConnectionStatus.accepted,
        )
        session.add(third_connection)
        await session.commit()
        third_id = third_connection.id
    wrong_destination = await client.post(
        f"/connections/{third_id}/copy-routine?family_id={third_family}", json=body, headers=headers
    )
    assert wrong_destination.status_code == 409, wrong_destination.text
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family), Membership.user_id == user_id
            )
        )
        membership.role = Role.viewer
        await session.commit()
    denied_viewer = await client.post(url, json=body, headers=headers)
    assert denied_viewer.status_code == 404, denied_viewer.text
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family), Membership.user_id == user_id
            )
        )
        membership.role = Role.owner
        await session.commit()
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        flag = FeatureFlag(key="exercise", default_enabled=False, rules={})
        session.add(flag)
        await session.commit()
    denied = await client.post(url, json=body, headers=headers)
    assert denied.status_code == 404, denied.text
    async with db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "exercise"))
        flag.default_enabled = True
        await session.commit()
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, connection_id)
        conn.status = ConnectionStatus.revoked
        await session.commit()
    assert (await client.post(url, json=body, headers=headers)).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
async def test_replay_rechecks_current_role_and_family(client, case):
    from app.models.family import Membership, Role

    token, family, member = await _ctx(client, f"w2b-authority-{case.kind}@example.com")
    body, headers = case.payload(member), _idem(token, f"w2b-authority-{case.kind}")
    url = f"/families/{family}/{case.suffix}"
    assert (await client.post(url, json=body, headers=headers)).status_code == 201
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    foreign = await client.post(
        f"/families/{uuid.uuid4()}/{case.suffix}", json=body, headers=headers
    )
    assert foreign.status_code in (403, 404)
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family), Membership.user_id == uuid.UUID(user)
            )
        )
        membership.role = Role.viewer
        await session.commit()
    for key in (headers["Idempotency-Key"], "w2b-new-role-refusal"):
        refusal = await client.post(url, json=body, headers=_idem(token, key))
        assert refusal.status_code in (403, 404), refusal.text
    assert await counts(case, family) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
async def test_receipt_and_resource_rollback_on_commit_failure(client, monkeypatch, case):
    from sqlalchemy.ext.asyncio import AsyncSession

    token, family, member = await _ctx(client, f"w2b-rollback-{case.kind}@example.com")
    body, headers = case.payload(member), _idem(token, f"w2b-rollback-{case.kind}")
    url = f"/families/{family}/{case.suffix}"

    async def fail_commit(session):
        raise RuntimeError("injected before transaction commit")

    with monkeypatch.context() as scoped:
        scoped.setattr(AsyncSession, "commit", fail_commit)
        refused = await client.post(url, json=body, headers=headers)
        assert refused.status_code == 500
    assert await counts(case, family) == (0, 0)
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    assert await counts(case, family) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", [c for c in CREATE_CASES if "member_id" in c.body], ids=lambda c: c.kind
)
async def test_replay_checks_persisted_subject_not_only_incoming_subject(client, case):
    import datetime

    from app.models.family import FamilyMember

    token, family, member = await _ctx(client, f"w2b-erased-{case.kind}@example.com")
    other = await client.post(
        f"/families/{family}/members",
        json={"display_name": "Fictional Robin"},
        headers=_auth(token),
    )
    assert other.status_code == 201
    person = other.json()["id"]
    url = f"/families/{family}/{case.suffix}"
    headers = _idem(token, f"w2b-subject-{case.kind}")
    first = await client.post(url, json=case.payload(person), headers=headers)
    assert first.status_code == 201, first.text
    async with db.SessionLocal() as session:
        row = await session.get(FamilyMember, uuid.UUID(person))
        row.erasure_requested_at = datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC)
        await session.commit()
    replay = await client.post(url, json=case.payload(member), headers=headers)
    # A kind that does not compare the person still never answers for one under erasure.
    expected = 404 if case.kind in NOT_COMPARED else 409
    assert replay.status_code == expected, replay.text
    assert first.json()["id"] not in replay.text


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CREATE_CASES, ids=lambda c: c.kind)
async def test_invalid_create_body_does_not_spend_key(client, case):
    token, family, member = await _ctx(client, f"w2b-invalid-{case.kind}@example.com")
    url = f"/families/{family}/{case.suffix}"
    headers = _idem(token, f"w2b-invalid-{case.kind}")
    invalid = await client.post(
        url, json={**case.payload(member), case.changed: {"invalid": "text"}}, headers=headers
    )
    assert invalid.status_code == 422, invalid.text
    assert await counts(case, family) == (0, 0)
    valid = await client.post(url, json=case.payload(member), headers=headers)
    assert valid.status_code == 201, valid.text
    assert await counts(case, family) == (1, 1)


@pytest.mark.asyncio
async def test_care_provider_links_replay_in_persisted_order_and_reject_foreign_links(
    client, monkeypatch
):
    import datetime

    from app.api import care_team
    from app.models.care_provider import CareProviderRecordLink

    token, family, member = await _ctx(client, "w2b-care-links@example.com")
    records = []
    for title in ("Fictional first", "Fictional second"):
        record = await client.post(
            f"/families/{family}/records",
            json={"member_id": member, "record_type": "condition", "title": title},
            headers=_auth(token),
        )
        assert record.status_code == 201, record.text
        records.append(record.json()["id"])
    create = care_team.create_provider

    async def with_fixed_link_order(session, **kwargs):
        provider = await create(session, **kwargs)
        links = (
            await session.scalars(
                select(CareProviderRecordLink).where(
                    CareProviderRecordLink.provider_id == provider.id
                )
            )
        ).all()
        for link in links:
            link.id = uuid.UUID(int=2 if str(link.record_id) == records[0] else 1)
            link.created_at = datetime.datetime(2026, 10, 16, tzinfo=datetime.UTC)
        await session.flush()
        return provider

    monkeypatch.setattr(care_team, "create_provider", with_fixed_link_order)
    url = f"/families/{family}/care-providers"
    headers = _idem(token, "w2b-care-record-links")
    body = {"member_id": member, "name": "Fictional GP", "record_ids": records + [records[0]]}
    first = await client.post(url, json=body, headers=headers)
    replay = await client.post(url, json=body, headers=headers)
    assert first.status_code == replay.status_code == 201
    assert first.json()["record_ids"] == list(reversed(records))
    assert replay.json() == first.json()
    other_token, other_family, other_member = await _ctx(client, "w2b-foreign-care@example.com")
    denied = await client.post(
        f"/families/{other_family}/care-providers",
        json={**body, "member_id": other_member},
        headers=_idem(other_token, "w2b-foreign-links-key"),
    )
    assert denied.status_code == 404
    assert await counts(CREATE_CASES[0], other_family) == (0, 0)


@pytest.mark.asyncio
async def test_insurance_link_refusals_do_not_reserve_and_valid_retry_replays(client):
    token, family, member = await _ctx(client, "w2b-insurance-links@example.com")
    other_token, other_family, other_member = await _ctx(
        client, "w2b-insurance-foreign@example.com"
    )
    policies = []
    for bearer, fid, person in ((token, family, member), (other_token, other_family, other_member)):
        policy = await client.post(
            f"/families/{fid}/insurance-policies",
            json={"member_id": person, "insurer": "Fictional cover"},
            headers=_auth(bearer),
        )
        assert policy.status_code == 201, policy.text
        policies.append(policy.json()["id"])
    claims = []
    for index, (bearer, fid, person) in enumerate(
        ((token, family, member), (other_token, other_family, other_member))
    ):
        body = {"member_id": person, "policy_id": policies[index], "description": "Fictional claim"}
        headers = _idem(bearer, "w2b-policy-link-key")
        url = f"/families/{fid}/insurance-claims"
        invalid = await client.post(
            url, json={**body, "policy_id": policies[1 - index]}, headers=headers
        )
        assert invalid.status_code == 404, invalid.text
        assert await counts(CREATE_CASES[2], fid) == (0, 0)
        first = await client.post(url, json=body, headers=headers)
        assert first.status_code == 201, first.text
        replay = await client.post(url, json=body, headers=headers)
        assert replay.json() == first.json()
        assert await counts(CREATE_CASES[2], fid) == (1, 1)
        claims.append(first.json()["id"])
    body = {
        "member_id": member,
        "claim_id": claims[1],
        "expense_date": "2026-10-16",
        "amount": 12.5,
    }
    headers = _idem(token, "w2b-claim-link-key")
    url = f"/families/{family}/medical-expenses"
    invalid = await client.post(url, json=body, headers=headers)
    assert invalid.status_code == 404, invalid.text
    assert await counts(CREATE_CASES[3], family) == (0, 0)
    body["claim_id"] = claims[0]
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.json() == first.json()
    assert await counts(CREATE_CASES[3], family) == (1, 1)
