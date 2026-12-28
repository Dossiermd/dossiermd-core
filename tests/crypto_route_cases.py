"""Real authenticated API writers, with commit failures after actual target DML."""

import copy
import json
from dataclasses import dataclass, field, replace
from functools import partial
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.api.v1 import api_v1
from app.db import get_session
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.assessment import Assessment
from app.models.care_provider import CareProvider
from app.models.episode import Episode
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.genetics import GeneticVariant
from app.models.hub import Hub
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.lifestyle import SocialHistory
from app.models.measurement import Measurement, MeasurementDailyRollup
from app.models.newborn import NewbornLog
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.treatment import TreatmentCycle
from app.models.user import User
from app.security.capability_wrap import wrap_dk_for_pat
from app.services.api_key import hash_token
from tests.device_transport import DeviceTransport, _family_devices
from tests.session_cases import issue_access


@dataclass(frozen=True)
class RouteSpec:
    name: str
    callable: str
    resource: str
    model: type
    prepare_writer: str
    body: dict
    json_changes: dict = field(default_factory=dict)
    raw_changes: dict = field(default_factory=dict)
    method: str = "PATCH"
    success_status: int = 200
    failure_status: int = 500
    extra_callables: tuple[str, ...] = ()


async def _actor(session, seed):
    actor_id = uuid4()
    session.add(
        User(
            id=actor_id,
            email=f"crypto-{actor_id}@example.com",
            password_hash="unused",
            display_name="Synthetic writer",
            is_active=True,
            token_version=0,
        )
    )
    await session.flush()
    session.add(Membership(family_id=seed.family_id, user_id=actor_id, role=Role.owner))
    await session.flush()
    seed.rows["actor"] = actor_id


async def _request(session, seed, spec, body, *, path=None, bearer_token=None):
    from tests.crypto_write_cases import WRITE_COMMIT_OUTCOME, writer_commit_fault

    async def participant_session():
        yield session

    sentinel = object()
    previous = {
        application: application.dependency_overrides.get(get_session, sentinel)
        for application in (app, api_v1)
    }
    for application in previous:
        application.dependency_overrides[get_session] = participant_session
    # Work after the commit opens `db.SessionLocal`. On the app's own engine it would leave a
    # pooled connection on this test's event loop, which breaks the next test to start the app.
    # A case that already replaced it keeps its own.
    app_sessions, app_pool = db.SessionLocal, db.engine.sync_engine.pool.status()
    if getattr(app_sessions, "kw", {}).get("bind") is db.engine:
        db.SessionLocal = async_sessionmaker(
            session.bind, expire_on_commit=False, sync_session_class=db.RestoreGuardedSession
        )
    try:

        async def access():
            # A session of its own: the raced one must hold nothing but the write under test.
            return bearer_token or await issue_access(
                seed.rows["actor"], async_sessionmaker(session.bind, expire_on_commit=False)
            )

        token = await access()
        with writer_commit_fault(session, seed, (spec.model,)) as evidence:
            transport = DeviceTransport(
                app=app, raise_app_exceptions=WRITE_COMMIT_OUTCOME.get() != "rollback"
            )
            transport.logins["writer"] = replace(
                _family_devices[seed.family_id], user_id=seed.rows["actor"]
            )
            async with AsyncClient(transport=transport, base_url="http://test") as client:

                async def send(token):
                    return await client.request(
                        spec.method,
                        path
                        or f"/families/{seed.family_id}/{spec.resource}/{seed.rows['api_target']}",
                        headers={"Authorization": f"Bearer {token}"},
                        json=body,
                    )

                response = await send(token)
                if "vault_key_epoch_mismatch" in response.text:
                    # The key change won: the app fetches the new keys and sends it once more.
                    await session.rollback()
                    response = await send(await access())
            if bearer_token and response.status_code == 401 != spec.success_status:
                token = await session.scalar(
                    select(PersonalAccessToken).where(
                        PersonalAccessToken.token_hash == hash_token(bearer_token)
                    )
                )
                assert token.revoked_at, "only a key change ends the family's API tokens"
                return False
            if WRITE_COMMIT_OUTCOME.get() == "rollback":
                assert evidence.wrote_target and evidence.aborted
                assert response.status_code == spec.failure_status, response.text
                await session.rollback()
                return False
            assert response.status_code == spec.success_status, response.text
            assert db.engine.sync_engine.pool.status() == app_pool, "the app's engine was used"
            return True
    finally:
        db.SessionLocal = app_sessions
        for application, override in previous.items():
            if override is sentinel:
                application.dependency_overrides.pop(get_session, None)
            else:
                application.dependency_overrides[get_session] = override


async def _prepare(session, seed, *, spec):
    from sqlalchemy import select

    from tests import crypto_write_cases as writers

    await _actor(session, seed)
    flag_key = {
        GeneticVariant: "genetics",
        InsurancePolicy: "insurance",
        InsuranceClaim: "insurance",
        MedicalExpense: "insurance",
        TreatmentCycle: "treatments",
    }.get(spec.model)
    if flag_key is not None:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == flag_key))
        if flag is None:
            flag = FeatureFlag(key=flag_key, default_enabled=False, rules={})
            session.add(flag)
        rules = copy.deepcopy(flag.rules or {})
        rules.setdefault("allow", {}).setdefault("users", []).append(str(seed.rows["actor"]))
        flag.rules = rules
        await session.flush()
    cells = await getattr(writers, spec.prepare_writer)(session, seed)
    seed.rows["api_target"] = cells[0].row_id
    seed.controls.extend(cells)


async def _run(session, seed, *, spec):
    from tests.crypto_write_cases import EncryptedCell

    if not await _request(session, seed, spec, spec.body):
        return []
    cells = [cell for cell in seed.controls if cell.model is spec.model]
    assert cells
    expected = []
    for cell in cells:
        if cell.column == "payload_ciphertext" and spec.json_changes:
            payload = json.loads(cell.expected_plaintext)
            payload.update(spec.json_changes)
            cell = replace(cell, expected_plaintext=json.dumps(payload).encode())
        elif cell.column in spec.raw_changes:
            cell = replace(cell, expected_plaintext=spec.raw_changes[cell.column])
        expected.append(cell)
    for column, plaintext in spec.raw_changes.items():
        if not any(cell.column == column for cell in expected):
            first = cells[0]
            expected.append(
                EncryptedCell(
                    spec.model,
                    first.row_id,
                    column,
                    spec.model(id=first.row_id).aad_context(column),
                    plaintext,
                )
            )
    return expected


SOCIAL_PAYLOAD = {
    "smoking_status": "never",
    "smoking_quit_date": None,
    "cigarettes_per_day": None,
    "smoking_years": None,
    "alcohol_units_per_week": None,
    "alcohol_notes": "Synthetic social note",
    "drug_use_notes": None,
}


async def _prepare_social(session, seed, *, spec):
    from sqlalchemy import select

    from tests.crypto_write_cases import _cell

    await _actor(session, seed)
    await session.commit()  # signing in needs a stored user
    await _request(
        session,
        seed,
        spec,
        SOCIAL_PAYLOAD,
        path=f"/families/{seed.family_id}/members/{seed.member_id}/social-history",
    )
    row = await session.scalar(
        select(SocialHistory).where(SocialHistory.member_id == seed.member_id)
    )
    seed.rows["api_target"] = row.id
    seed.controls.append(_cell(row, SOCIAL_PAYLOAD))


async def _run_social(session, seed, *, spec):
    if not await _request(
        session,
        seed,
        spec,
        spec.body,
        path=f"/families/{seed.family_id}/members/{seed.member_id}/social-history",
    ):
        return []
    cell = next(cell for cell in seed.controls if cell.model is SocialHistory)
    return [replace(cell, expected_plaintext=json.dumps(spec.body).encode())]


HUB_JSON = b'{"title":"Synthetic hub","template_key":null,"default_window":{"preset":"90d","start":null,"end":null},"tiles":[]}'


async def _prepare_hub_actor(session, seed):
    from sqlalchemy import select

    await _actor(session, seed)
    flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
    if flag is None:
        flag = FeatureFlag(key="hub_builder", default_enabled=False, rules={})
        session.add(flag)
    rules = copy.deepcopy(flag.rules or {})
    rules.setdefault("allow", {}).setdefault("users", []).append(str(seed.rows["actor"]))
    flag.rules = rules
    await session.flush()


async def _run_hub_create(session, seed):
    from sqlalchemy import func, select

    from tests.crypto_write_cases import EncryptedCell

    if not await _request(
        session,
        seed,
        HUB_CREATE_SPEC,
        {"mode": "blank", "title": "Synthetic hub"},
        path=f"/families/{seed.family_id}/members/{seed.member_id}/hubs",
    ):
        assert (
            await session.scalar(
                select(func.count()).select_from(Hub).where(Hub.family_id == seed.family_id)
            )
            == 0
        )
        return []
    row = await session.scalar(select(Hub).where(Hub.family_id == seed.family_id))
    return [
        EncryptedCell(
            Hub, row.id, "payload_ciphertext", row.aad_context("payload_ciphertext"), HUB_JSON
        )
    ]


async def _prepare_hub_edit(session, seed):
    await _prepare_hub_actor(session, seed)
    await session.commit()  # signing in needs a stored user
    cells = await _run_hub_create(session, seed)
    seed.rows["api_target"] = cells[0].row_id
    seed.controls.extend(cells)


async def _run_hub_edit(session, seed):
    body = {"version": 1, "title": "Edited hub", "default_window": {"preset": "90d"}, "tiles": []}
    if not await _request(session, seed, HUB_EDIT_SPEC, body):
        return []
    cell = next(cell for cell in seed.controls if cell.model is Hub)
    return [replace(cell, expected_plaintext=HUB_JSON.replace(b"Synthetic hub", b"Edited hub"))]


async def _prepare_private_reminder(session, seed):
    from tests.crypto_write_cases import prepare_private_reminder

    await _actor(session, seed)
    await prepare_private_reminder(session, seed)
    original = next(cell for cell in seed.controls if cell.model is CalendarEvent)
    seed.rows["api_target"] = original.row_id


async def _run_resolve_private_reminder(session, seed):
    event = await session.get(CalendarEvent, seed.rows["api_target"])
    day = event.scheduled_for
    if not await _request(
        session,
        seed,
        RESOLVE_REMINDER_SPEC,
        {"status": "cancelled", "scheduled_for": day.isoformat()},
        path=f"/families/{seed.family_id}/events/{seed.rows['api_target']}/resolve",
    ):
        return []
    original = next(cell for cell in seed.controls if cell.model is CalendarEvent)
    return [replace(original, expected_plaintext=b"Supplement reminder")]


def _pat_bearer(seed):
    return f"dmk_{seed.rows['pat_nonce'].hex}"


async def _prepare_pat(session, seed):
    await _actor(session, seed)
    seed.rows["pat_nonce"] = uuid4()
    raw = _pat_bearer(seed)
    _epoch, vk = _family_devices[seed.family_id].families[seed.family_id]
    session.add(
        PersonalAccessToken(
            user_id=seed.rows["actor"],
            family_id=seed.family_id,
            name="Synthetic measurement writer",
            token_hash=hash_token(raw),
            last_four=raw[-4:],
            scopes=["measurements:read", "measurements:write"],
            read_only=False,
            wrapped_dk_standard=wrap_dk_for_pat(
                raw,
                family_id=seed.family_id,
                dk_standard=vk[:32],
                priv_vault_seed=vk[32:64],
            ),
        )
    )
    await session.flush()


async def _run_measurement_ingress(session, seed, *, spec, pat, batch):
    from sqlalchemy import func, select

    from tests.crypto_write_cases import EncryptedCell

    first = {
        "member_id": str(seed.member_id),
        "metric_type": "weight",
        "unit": "kg",
        "measured_at": "2026-01-15T12:00:00+00:00",
        "value": 70.0,
        "notes": "Synthetic adapter note",
    }
    readings = [first]
    if batch:
        readings.append(
            {
                **first,
                "measured_at": "2026-01-15T12:05:00+00:00",
                "value": 71.0,
                "notes": "Synthetic second adapter note",
            }
        )
    body = {"source": "device", "measurements": readings} if batch else first
    prefix = "/api/v1" if pat else f"/families/{seed.family_id}"
    path = f"{prefix}/measurements" + ("/batch" if batch else "")
    if not await _request(
        session, seed, spec, body, path=path, bearer_token=_pat_bearer(seed) if pat else None
    ):
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == seed.family_id)
            )
            == 0
        )
        return []
    rows = list(
        await session.scalars(
            select(Measurement)
            .where(Measurement.family_id == seed.family_id)
            .order_by(Measurement.measured_at)
        )
    )
    assert len(rows) == len(readings)
    cells = []
    for row, expected in zip(rows, readings, strict=True):
        cells.extend(
            [
                EncryptedCell(
                    Measurement,
                    row.id,
                    "value_ciphertext",
                    row.aad_context("value_ciphertext"),
                    json.dumps({"value": expected["value"], "value2": None}).encode(),
                ),
                EncryptedCell(
                    Measurement,
                    row.id,
                    "notes_ciphertext",
                    row.aad_context("notes_ciphertext"),
                    expected["notes"].encode(),
                ),
            ]
        )
    rollups = list(
        await session.scalars(
            select(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == seed.family_id)
        )
    )
    assert len(rollups) == 2
    count = 2 if batch else 1
    payload = {
        "sum": 141.0 if batch else 70.0,
        "total": 141.0 if batch else 70.0,
        "min": 70.0,
        "max": 71.0 if batch else 70.0,
        "first": 70.0,
        "last": 71.0 if batch else 70.0,
        "m2": 0.5 if batch else 0.0,
        "sum2": 9941.0 if batch else 4900.0,
        "min_at": "2026-01-15T12:00:00+00:00",
        "max_at": "2026-01-15T12:05:00+00:00" if batch else "2026-01-15T12:00:00+00:00",
        "count": count,
        "v": 4,
        "n_total": count,
        "excluded_unconvertible": 0,
        "units": {"kg": count},
        "status": "ready",
        "input_units": {"kg": count},
        "original_units": {"kg": count},
        "sources": ["device" if batch else "manual"],
    }
    cells.extend(
        EncryptedCell(
            MeasurementDailyRollup,
            row.id,
            "payload_ciphertext",
            row.aad_context("payload_ciphertext"),
            json.dumps(payload).encode(),
        )
        for row in rollups
    )
    return cells


SPECS = (
    RouteSpec(
        "api-assessment-edit",
        "app.api.assessments.update_assessment",
        "assessments",
        Assessment,
        "write_assessment",
        {"notes": "Edited assessment"},
        {"notes": "Edited assessment"},
    ),
    RouteSpec(
        "api-provider-edit",
        "app.api.care_team.update_care_provider",
        "care-providers",
        CareProvider,
        "write_provider",
        {"name": "Edited clinician"},
        {"name": "Edited clinician"},
    ),
    RouteSpec(
        "api-emergency-contact-edit",
        "app.api.care_team.update_care_provider",
        "care-providers",
        CareProvider,
        "write_emergency_contact",
        {"name": "Edited emergency contact", "phone": "555-0145"},
        {"name": "Edited emergency contact", "phone": "555-0145"},
    ),
    RouteSpec(
        "api-episode-edit",
        "app.api.episodes.update_episode",
        "episodes",
        Episode,
        "write_episode",
        {"notes": "Edited episode"},
        {"notes": "Edited episode"},
    ),
    RouteSpec(
        "api-variant-edit",
        "app.api.genetics.update_genetic_variant",
        "genetic-variants",
        GeneticVariant,
        "write_variant",
        {"gene": "EDITED"},
        {"gene": "EDITED"},
    ),
    RouteSpec(
        "api-policy-edit",
        "app.api.insurance.update_insurance_policy",
        "insurance-policies",
        InsurancePolicy,
        "write_policy",
        {"insurer": "Edited insurer"},
        {"insurer": "Edited insurer"},
    ),
    RouteSpec(
        "api-claim-edit",
        "app.api.insurance.update_insurance_claim",
        "insurance-claims",
        InsuranceClaim,
        "write_claim",
        {"description": "Edited claim"},
        {"description": "Edited claim"},
    ),
    RouteSpec(
        "api-expense-edit",
        "app.api.insurance.update_medical_expense",
        "medical-expenses",
        MedicalExpense,
        "write_expense",
        {"amount": 20},
        {"amount": 20.0},
    ),
    RouteSpec(
        "api-newborn-edit",
        "app.api.newborn.update_log",
        "newborn-logs",
        NewbornLog,
        "write_newborn",
        {"notes": "Edited feed"},
        {"notes": "Edited feed"},
    ),
    RouteSpec(
        "api-record-edit",
        "app.api.records.update_record",
        "records",
        MedicalRecord,
        "write_record_edit_target",
        # Renaming a coded record carries a deliberate coding choice (keep R54).
        {
            "title": "Edited condition",
            "code_system": "icd10",
            "code": "R54",
            "code_display": "Synthetic malaise",
        },
        raw_changes={"title_ciphertext": b"Edited condition"},
        # The route is a shell over the one PATCH core.
        extra_callables=("app.services.records.update_record",),
    ),
    RouteSpec(
        "api-event-edit",
        "app.api.schedule.update_calendar_event",
        "events",
        CalendarEvent,
        "write_event",
        {"title": "Edited visit"},
        raw_changes={"title_ciphertext": b"Edited visit"},
    ),
    RouteSpec(
        "api-treatment-edit",
        "app.api.treatment.update_cycle",
        "treatment-cycles",
        TreatmentCycle,
        "write_treatment",
        {"notes": "Edited treatment"},
        {"notes": "Edited treatment"},
    ),
    RouteSpec(
        "api-measurement-edit",
        "app.api.measurement.update_measurement",
        "measurements",
        Measurement,
        "write_measurement",
        {"notes": "Edited reading"},
        raw_changes={"notes_ciphertext": b"Edited reading"},
    ),
)

SOCIAL_SPEC = RouteSpec(
    "api-social-history",
    "app.api.lifestyle.put_social_history",
    "",
    SocialHistory,
    "",
    {**SOCIAL_PAYLOAD, "alcohol_notes": "Edited social note"},
    method="PUT",
)
HUB_CREATE_SPEC = RouteSpec(
    "api-hub-create", "app.api.hubs.create_hub", "", Hub, "", {}, method="POST", success_status=201
)
HUB_EDIT_SPEC = RouteSpec(
    "api-hub-edit", "app.api.hubs.update_hub", "hubs", Hub, "", {}, method="PUT"
)
RESOLVE_REMINDER_SPEC = RouteSpec(
    "api-reminder-canonicalize",
    "app.api.schedule._resolve",
    "events",
    CalendarEvent,
    "",
    {},
    method="POST",
)
PAT_SINGLE_SPEC = RouteSpec(
    "api-pat-measurement",
    "app.api.v1.measurements.create_measurement",
    "",
    Measurement,
    "",
    {},
    method="POST",
    success_status=201,
)
PAT_BATCH_SPEC = RouteSpec(
    "api-pat-measurement-batch",
    "app.api.v1.measurements.batch_create_measurements",
    "",
    Measurement,
    "",
    {},
    method="POST",
    success_status=201,
)
DEVICE_BATCH_SPEC = RouteSpec(
    "api-device-measurement-batch",
    "app.api.measurement.batch_log_measurements",
    "",
    Measurement,
    "",
    {},
    method="POST",
    success_status=201,
)

# Constructor arguments for crypto_write_cases.WriteCase. Keeping the descriptors here
# avoids importing a half-initialized writer registry when either module is imported first.
ROUTE_WRITE_CASES = tuple(
    (
        spec.name,
        (spec.callable, *spec.extra_callables),
        partial(_run, spec=spec),
        partial(_prepare, spec=spec),
        True,
    )
    for spec in SPECS
) + (
    (
        SOCIAL_SPEC.name,
        (SOCIAL_SPEC.callable,),
        partial(_run_social, spec=SOCIAL_SPEC),
        partial(_prepare_social, spec=SOCIAL_SPEC),
        True,
    ),
    (
        HUB_CREATE_SPEC.name,
        (HUB_CREATE_SPEC.callable, "app.services.hubs.store.encrypt_payload"),
        _run_hub_create,
        _prepare_hub_actor,
        True,
    ),
    (
        HUB_EDIT_SPEC.name,
        (HUB_EDIT_SPEC.callable, "app.services.hubs.store.encrypt_payload"),
        _run_hub_edit,
        _prepare_hub_edit,
        True,
    ),
    (
        RESOLVE_REMINDER_SPEC.name,
        # The canonical title is written, then moved to the event's effective slot.
        (RESOLVE_REMINDER_SPEC.callable, "app.api.schedule._reencrypt_event_slot"),
        _run_resolve_private_reminder,
        _prepare_private_reminder,
        True,
    ),
    *(
        (
            spec.name,
            (spec.callable,),
            partial(_run_measurement_ingress, spec=spec, pat=pat, batch=batch),
            _prepare_pat if pat else _actor,
            True,
        )
        for spec, pat, batch in (
            (PAT_SINGLE_SPEC, True, False),
            (PAT_BATCH_SPEC, True, True),
            (DEVICE_BATCH_SPEC, False, True),
        )
    ),
)
