"""Fictional, fixed-date inputs for the family crypto transaction regressions."""

import datetime
import json
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Family, FamilyMember
from app.security import recovery
from app.security.boundary import provision_family_key
from app.security.kms import KMS
from app.security.principal import Principal
from tests.edition import MODULE_PREFIXES

DAY = datetime.date(2026, 1, 15)
TAKEN_AT = datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC)
CREATED_AT = datetime.datetime(2026, 1, 16, 12, tzinfo=datetime.UTC)
PRINCIPAL = Principal.worker("crypto-write-test")
WRITE_COMMIT_OUTCOME = ContextVar("crypto_writer_commit_outcome", default="commit")


class AbortWriterCommit(RuntimeError):
    """Injected failure after real target DML, before an API owner's commit."""


@dataclass
class CommitFaultEvidence:
    wrote_target: bool = False
    aborted: bool = False


@contextmanager
def writer_commit_fault(session, seed, target_models):
    """Fail only a real target commit under this family's lock, never discovery/audits."""
    from sqlalchemy import event

    evidence = CommitFaultEvidence()

    def after_flush(sync_session, _context):
        if seed.family_id in sync_session.info.get("family_crypto_locks", {}):
            evidence.wrote_target |= any(
                isinstance(row, target_models)
                for row in sync_session.new | sync_session.dirty | sync_session.deleted
            )

    def before_commit(sync_session):
        if WRITE_COMMIT_OUTCOME.get() == "rollback" and seed.family_id in sync_session.info.get(
            "family_crypto_locks", {}
        ):
            sync_session.flush()
            if evidence.wrote_target:
                evidence.aborted = True
                raise AbortWriterCommit("synthetic target commit failure")

    event.listen(session.sync_session, "after_flush", after_flush)
    event.listen(session.sync_session, "before_commit", before_commit)
    try:
        yield evidence
    finally:
        event.remove(session.sync_session, "after_flush", after_flush)
        event.remove(session.sync_session, "before_commit", before_commit)


@contextmanager
def writer_ordering_observer(session, seed):
    """Observe real flushes/target locks; never substitute a production lock or writer."""
    from sqlalchemy import event, inspect

    from app.models.family_key import FamilyKey

    def encrypted(model):
        inspected = inspect(model, raiseerr=False)
        mapper = getattr(inspected, "mapper", inspected)
        return mapper is not None and (
            mapper.class_ is FamilyKey
            or any(column.key.endswith("_ciphertext") for column in mapper.columns)
        )

    def before_flush(sync_session, _context, _instances):
        held = set(sync_session.info.get("family_crypto_locks", {}))
        for row in sync_session.new | sync_session.dirty | sync_session.deleted:
            if not encrypted(type(row)):
                continue
            families = {
                getattr(row, key)
                for key in ("family_id", "owner_family_id", "recipient_family_id")
                if getattr(row, key, None) is not None
            }
            assert families <= held, f"{type(row).__name__} flushed before its family crypto lock"

    def before_execute(state):
        statement = state.statement
        if not (
            state.is_insert
            or state.is_update
            or state.is_delete
            or getattr(statement, "_for_update_arg", None) is not None
        ):
            return
        models = {
            description.get("entity")
            for description in getattr(statement, "column_descriptions", ())
        }
        description = getattr(statement, "entity_description", None)
        if description is not None:
            models.add(description.get("entity"))
        if not any(model is not None and encrypted(model) for model in models):
            return
        held = set(session.info.get("family_crypto_locks", {}))
        assert seed.family_id in held, (
            "encrypted target DML/row lock preceded the source family crypto lock"
        )
        parameters = statement.compile().params
        families = {
            value
            for key, value in parameters.items()
            if "family_id" in key and isinstance(value, UUID)
        }
        assert families <= held, "encrypted target SQL preceded its family's crypto lock"

    event.listen(session.sync_session, "before_flush", before_flush)
    event.listen(session.sync_session, "do_orm_execute", before_execute)
    try:
        yield
    finally:
        event.remove(session.sync_session, "before_flush", before_flush)
        event.remove(session.sync_session, "do_orm_execute", before_execute)


@dataclass(frozen=True)
class CryptoSeed:
    family_id: UUID
    member_id: UUID
    phrase: str
    rows: dict[str, UUID] = field(default_factory=dict)
    controls: list["EncryptedCell"] = field(default_factory=list)


async def seed_crypto_family(session: AsyncSession) -> CryptoSeed:
    from app.security.locks import acquire_family_crypto_lock

    family_id, member_id = uuid4(), uuid4()
    with await recovery.prepare_recovery_wrap(family_id) as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        session.add(Family(id=family_id, name="Synthetic crypto unit"))
        await session.flush()
        session.add(FamilyMember(id=member_id, family_id=family_id, display_name="Synthetic"))
        _, phrase = await provision_family_key(session, family_id, prepared=prepared)
        await session.flush()
    return CryptoSeed(family_id, member_id, phrase)


@dataclass(frozen=True)
class EncryptedCell:
    model: type
    row_id: UUID
    column: str
    context: bytes
    expected_plaintext: bytes
    family_id: UUID | None = None
    encrypted: bool = True


async def write_record(session, seed, *, code="R53", code_display="Synthetic fatigue"):
    from app.models.record import RecordType
    from app.security.principal import Principal
    from app.services.records import create_record

    row = await create_record(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        record_type=RecordType.condition,
        title="Synthetic condition",
        body="Synthetic record body",
        occurred_on=DAY,
        code_system="icd10",
        code=code,
        code_display=code_display,
        details={"note": "Synthetic details"},
        principal=Principal.worker("crypto-write-test"),
    )
    return [
        EncryptedCell(
            type(row),
            row.id,
            "title_ciphertext",
            row.aad_context("title_ciphertext"),
            b"Synthetic condition",
        ),
        EncryptedCell(
            type(row),
            row.id,
            "body_ciphertext",
            row.aad_context("body_ciphertext"),
            b"Synthetic record body",
        ),
        EncryptedCell(
            type(row),
            row.id,
            "concept_ciphertext",
            row.aad_context("concept_ciphertext"),
            json.dumps({"code": code, "display": code_display}).encode(),
        ),
        EncryptedCell(
            type(row),
            row.id,
            "details_ciphertext",
            row.aad_context("details_ciphertext"),
            b'{"note": "Synthetic details"}',
        ),
    ]


async def write_record_edit_target(session, seed):
    """The record an edit route changes: a second condition under ANOTHER code. Editing a
    condition into one the person already has is a 409 ``condition_exists``, and the seed's own
    record (``write_record``) holds R53."""
    return await write_record(session, seed, code="R54", code_display="Synthetic malaise")


async def prepare_catalog_repair(session, seed):
    from app.models.record import MedicalRecord, RecordType
    from app.security.boundary import open_family_cipher

    # The current record writer normalizes this obsolete code on creation. Seed
    # the actual historical encrypted payload so the repair must rewrite it.
    row = MedicalRecord(
        id=uuid4(),
        family_id=seed.family_id,
        member_id=seed.member_id,
        record_type=RecordType.allergy,
        code_system="icd10",
        content_version=7,
        occurred_on=DAY,
    )
    async with open_family_cipher(session, seed.family_id, PRINCIPAL, reason="fixture") as cipher:
        for column, plaintext in (
            ("title_ciphertext", b"Tree nut allergy"),
            ("body_ciphertext", b"Synthetic history"),
            (
                "concept_ciphertext",
                b'{"code": "Z91.011", "display": "Tree nut allergy", "extra": "preserved"}',
            ),
        ):
            setattr(row, column, cipher.encrypt(plaintext, context=row.aad_context(column)))
            seed.controls.append(
                EncryptedCell(type(row), row.id, column, row.aad_context(column), plaintext)
            )
        session.add(row)
        await session.flush()
    seed.rows["catalog-record"] = row.id


async def write_catalog_repair(session, seed):
    from app.models.record import MedicalRecord
    from app.security.locks import acquire_family_crypto_lock
    from app.services.condition_catalog_repair import repair_catalog_record

    # The explicit-action service inherits this lock from the route dependency.
    await acquire_family_crypto_lock(session, seed.family_id, blocking=True)
    assert await repair_catalog_record(
        session, seed.family_id, seed.rows["catalog-record"], Principal.user(str(seed.member_id))
    )
    row = await session.get(MedicalRecord, seed.rows["catalog-record"])
    assert row.content_version == 8
    return [
        EncryptedCell(
            type(row),
            row.id,
            "concept_ciphertext",
            row.aad_context("concept_ciphertext"),
            b'{"code": "Z91.018", "display": "Tree nut allergy", "extra": "preserved"}',
        ),
    ]


async def write_measurement(session, seed):
    import datetime

    from app.models.measurement import MetricType
    from app.security.principal import Principal
    from app.services.measurement import MeasurementValue, create_measurement

    row = await create_measurement(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        metric_type=MetricType.weight,
        unit="kg",
        measured_at=datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC),
        reading=MeasurementValue(70, None, None),
        principal=Principal.worker("crypto-write-test"),
    )
    row.created_at = CREATED_AT
    return [
        EncryptedCell(
            type(row),
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70, "value2": null}',
        )
    ]


async def write_measurements_bulk(session, seed):
    import datetime

    from app.models.measurement import MetricType
    from app.security.principal import Principal
    from app.services.measurement import (
        MeasurementDraft,
        MeasurementValue,
        create_measurements_bulk,
    )

    rows = await create_measurements_bulk(
        session,
        family_id=seed.family_id,
        principal=Principal.worker("crypto-write-test"),
        reason="synthetic bulk race",
        drafts=[
            MeasurementDraft(
                member_id=seed.member_id,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC),
                reading=MeasurementValue(70, None, None),
            )
        ],
    )
    for row in rows:
        row.created_at = CREATED_AT
    return [
        EncryptedCell(
            type(row),
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70, "value2": null}',
        )
        for row in rows
    ]


async def write_dose(session, seed):
    from app.services.measurement import create_dose

    payload = {"name": "Synthetic dose", "amount": 2, "unit": "mg", "notes": "Synthetic dose note"}
    row = await create_dose(session, **_base(seed), taken_at=TAKEN_AT, **payload)
    return [_cell(row, payload)]


async def write_annotation(session, seed):
    from app.models.measurement import MetricType
    from app.services.measurement import create_annotation

    row = await create_annotation(
        session,
        **_base(seed),
        metric_type=MetricType.weight,
        at=TAKEN_AT,
        note="Synthetic chart note",
    )
    return [_cell(row, "Synthetic chart note", "note_ciphertext", raw=True)]


def _base(seed):
    return {"family_id": seed.family_id, "member_id": seed.member_id, "principal": PRINCIPAL}


def _cell(row, payload, column="payload_ciphertext", *, raw=False):
    expected = payload.encode() if raw else json.dumps(payload).encode()
    return EncryptedCell(type(row), row.id, column, row.aad_context(column), expected)


async def write_assessment(session, seed):
    from app.services.assessment import create_assessment
    from app.services.questionnaire_catalog import get

    questionnaire = get("readiness_checkin")
    answers = {question.id: question.options[0].value for question in questionnaire.questions}
    row, payload = await create_assessment(
        session,
        **_base(seed),
        questionnaire_key=questionnaire.key,
        taken_on=DAY,
        answers=answers,
        notes="Synthetic assessment",
    )
    assert payload["answers"] == answers and payload["notes"] == "Synthetic assessment"
    return [_cell(row, payload)]


async def write_provider(session, seed):
    from app.services.care_team import create_provider

    row = await create_provider(
        session, **_base(seed), name="Synthetic clinician", notes="Synthetic note"
    )
    return [
        _cell(
            row,
            {"name": "Synthetic clinician", "roles": ["care_provider"], "notes": "Synthetic note"},
        )
    ]


async def write_emergency_contact(session, seed):
    from app.services.care_team import create_provider

    row = await create_provider(
        session,
        **_base(seed),
        name="Synthetic emergency contact",
        phone="555-0123",
        roles=["emergency_contact"],
        contact_relationship="Sibling",
    )
    return [
        _cell(
            row,
            {
                "name": "Synthetic emergency contact",
                "roles": ["emergency_contact"],
                "phone": "555-0123",
                "contact_relationship": "Sibling",
            },
        )
    ]


async def write_checkin(session, seed):
    from app.services.checkin import log_checkin

    row = await log_checkin(
        session,
        **_base(seed),
        logged_on=DAY,
        stress=2,
        toggles={"walk": True},
        notes="Synthetic note",
    )
    return [_cell(row, {"stress": 2, "toggles": {"walk": True}, "notes": "Synthetic note"})]


CYCLE_PAYLOAD = {
    "flow": "light",
    "symptoms": ["cramps"],
    "mood": None,
    "notes": "Synthetic note",
    "bbt": None,
    "lh_test": None,
    "cervical_mucus": None,
    "sexual_activity": None,
}


async def write_cycle(session, seed):
    from app.services.cycle import log_cycle_day

    row = await log_cycle_day(
        session, **_base(seed), logged_on=DAY, payload=CYCLE_PAYLOAD, expected_updated_at=None
    )
    return [_cell(row, CYCLE_PAYLOAD)]


async def write_cycle_merge(session, seed):
    from app.services.cycle import merge_cycle_day

    row, _ = await merge_cycle_day(
        session, **_base(seed), logged_on=DAY, patch={"notes": "Edited note"}
    )
    return [_cell(row, {**CYCLE_PAYLOAD, "notes": "Edited note"})]


async def prepare_cycle(session, seed):
    cells = await write_cycle(session, seed)
    seed.controls.extend(cells)
    seed.rows["cycle"] = cells[0].row_id


async def write_intimacy(session, seed):
    from app.services.cycle import set_sexual_activity

    row, _ = await set_sexual_activity(session, **_base(seed), logged_on=DAY, activity="protected")
    return [_cell(row, {**CYCLE_PAYLOAD, "sexual_activity": "protected"})]


async def write_variant(session, seed):
    from app.services.genetics import create_variant

    row = await create_variant(
        session, **_base(seed), tested_on=DAY, gene="SYNTHETIC", notes="Synthetic variant"
    )
    return [_cell(row, {"gene": "SYNTHETIC", "notes": "Synthetic variant"})]


async def write_policy(session, seed):
    from app.services.insurance import create_policy

    row = await create_policy(
        session,
        **_base(seed),
        renewal_date=DAY,
        insurer="Synthetic insurer",
        policy_number="SYNTHETIC",
    )
    return [_cell(row, {"insurer": "Synthetic insurer", "policy_number": "SYNTHETIC"})]


async def write_claim(session, seed):
    from app.services.insurance import create_claim

    row = await create_claim(
        session,
        **_base(seed),
        policy_id=None,
        document_id=None,
        service_date=DAY,
        status="submitted",
        provider="Synthetic provider",
        description="Synthetic claim",
    )
    return [_cell(row, {"provider": "Synthetic provider", "description": "Synthetic claim"})]


async def write_expense(session, seed):
    from app.services.insurance import create_expense

    row = await create_expense(
        session,
        **_base(seed),
        policy_id=None,
        claim_id=None,
        document_id=None,
        expense_date=DAY,
        category="other",
        reimbursable=True,
        amount=10,
        currency="GBP",
        description="Synthetic expense",
    )
    return [_cell(row, {"amount": 10, "currency": "GBP", "description": "Synthetic expense"})]


async def prepare_claim(session, seed):
    cells = await write_claim(session, seed)
    seed.controls.extend(cells)
    seed.rows["claim"] = cells[0].row_id


async def write_claim_edit(session, seed):
    from app.models.insurance import InsuranceClaim
    from app.security.locks import acquire_family_crypto_lock
    from app.services.insurance import update_claim

    # The route takes the family lock before it loads the row; the service relies on it.
    await acquire_family_crypto_lock(session, seed.family_id, blocking=True)
    row = await session.get(InsuranceClaim, seed.rows["claim"], populate_existing=True)
    data = await update_claim(session, row, {"description": "Edited claim"}, principal=PRINCIPAL)
    assert data["description"] == "Edited claim"
    return [
        _cell(row, {"provider": "Synthetic provider", "description": "Edited claim"}),
    ]


async def prepare_expense(session, seed):
    cells = await write_expense(session, seed)
    seed.controls.extend(cells)
    seed.rows["expense"] = cells[0].row_id


async def write_expense_edit(session, seed):
    from app.models.insurance import MedicalExpense
    from app.security.locks import acquire_family_crypto_lock
    from app.services.insurance import update_expense

    await acquire_family_crypto_lock(session, seed.family_id, blocking=True)
    row = await session.get(MedicalExpense, seed.rows["expense"], populate_existing=True)
    data = await update_expense(
        session, row, {"description": "Edited expense"}, principal=PRINCIPAL
    )
    assert data["description"] == "Edited expense"
    return [
        _cell(row, {"amount": 10, "currency": "GBP", "description": "Edited expense"}),
    ]


async def write_intake(session, seed):
    from app.services.intake import _store_submission

    payload = {"conditions": [{"title": "Synthetic condition"}]}
    row = await _store_submission(session, **_base(seed), answers=payload, source="link")
    return [_cell(row, payload, "answers_ciphertext")]


async def write_journal(session, seed):
    from app.services.journal import upsert_journal_entry

    payload = {"mood": 4, "text": "Synthetic journal", "factors": ["walk"]}
    row = await upsert_journal_entry(
        session, **_base(seed), entry_date=DAY, payload=payload, expected_updated_at=None
    )
    return [_cell(row, payload)]


async def prepare_journal(session, seed):
    cells = await write_journal(session, seed)
    seed.controls.extend(cells)
    seed.rows["journal"] = cells[0].row_id


async def write_journal_edit(session, seed):
    from app.services.journal import (
        JournalEntryConflictError,
        journal_day_revision,
        upsert_journal_entry,
    )

    payload = {"mood": 3, "text": "Edited journal", "factors": ["walk"]}
    base = _base(seed)

    async def save():
        saved = await journal_day_revision(session, base["family_id"], base["member_id"], DAY)
        return await upsert_journal_entry(
            session, **base, entry_date=DAY, payload=payload, expected_updated_at=saved
        )

    try:
        row = await save()
    except JournalEntryConflictError:
        # A key rotation that lands while this waits for the lock rewrites the day, so its revision
        # moves and the save is refused. Read the day again, as every client does.
        row = await save()
    return [_cell(row, payload)]


async def write_newborn(session, seed):
    from app.services.newborn import create_newborn_log

    row = await create_newborn_log(
        session,
        **_base(seed),
        kind="feed",
        started_at=TAKEN_AT,
        ended_at=None,
        side="left",
        notes="Synthetic feed",
    )
    return [_cell(row, {"side": "left", "notes": "Synthetic feed"})]


FOOD_PAYLOAD = {
    "name": "Synthetic meal",
    "quantity": 1,
    "serving_unit": "serving",
    "nutrients": {"calories": 200},
}


async def write_food(session, seed):
    from app.models.nutrition import Meal
    from app.services.nutrition import create_food_entry

    row = await create_food_entry(
        session, **_base(seed), logged_on=DAY, meal=Meal.lunch, payload=FOOD_PAYLOAD
    )
    return [_cell(row, FOOD_PAYLOAD)]


async def write_food_bulk(session, seed):
    from app.models.nutrition import Meal
    from app.services.nutrition import create_food_entries_bulk

    rows = await create_food_entries_bulk(
        session, **_base(seed), logged_on=DAY, meal=Meal.lunch, drafts=[FOOD_PAYLOAD]
    )
    payload = {
        "name": "Synthetic meal",
        "brand": None,
        "quantity": 1,
        "serving_unit": "serving",
        "nutrients": {"calories": 200},
    }
    return [_cell(row, payload) for row in rows]


async def prepare_food_preset(session, seed):
    from app.models.nutrition import Meal
    from app.services.nutrition import create_meal_preset

    row = await create_meal_preset(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        name="Synthetic preset",
        meal=Meal.lunch,
        items=None,
        nutrients={"calories": 200},
    )
    seed.rows["preset"] = row.id


async def write_food_preset(session, seed):
    from app.models.nutrition import NUTRIENTS, MealPreset
    from app.services.nutrition import log_preset

    preset = await session.get(MealPreset, seed.rows["preset"])
    row = await log_preset(
        session,
        preset=preset,
        member_id=seed.member_id,
        logged_on=DAY,
        meal=None,
        principal=PRINCIPAL,
    )
    payload = {
        "name": "Synthetic preset",
        "brand": None,
        "quantity": 1,
        "serving_unit": "meal",
        "nutrients": {key: 200.0 if key == "calories" else 0.0 for key in NUTRIENTS},
    }
    return [_cell(row, payload)]


async def write_pregnancy(session, seed):
    from app.services.pregnancy import create_pregnancy

    row = await create_pregnancy(
        session,
        **_base(seed),
        due_date=DAY + datetime.timedelta(days=200),
        last_period_date=None,
        started_on=DAY,
        notes="Synthetic pregnancy",
    )
    return [_cell(row, "Synthetic pregnancy", "notes_ciphertext", raw=True)]


async def prepare_pregnancy(session, seed):
    cells = await write_pregnancy(session, seed)
    seed.controls.extend(cells)
    seed.rows["pregnancy"] = cells[0].row_id


async def write_pregnancy_edit(session, seed):
    from app.models.pregnancy import Pregnancy
    from app.services.pregnancy import update_pregnancy

    row = await session.get(Pregnancy, seed.rows["pregnancy"])
    await update_pregnancy(
        session, pregnancy=row, fields={"notes": "Edited pregnancy"}, principal=PRINCIPAL
    )
    return [_cell(row, "Edited pregnancy", "notes_ciphertext", raw=True)]


async def write_pregnancy_log(session, seed):
    from app.services.pregnancy import add_pregnancy_log

    payload = {"count": 10, "intensity": None, "notes": "Synthetic movement"}
    row = await add_pregnancy_log(
        session,
        **_base(seed),
        pregnancy_id=seed.rows["pregnancy"],
        kind="movement",
        started_at=TAKEN_AT,
        ended_at=None,
        payload=payload,
    )
    return [_cell(row, payload)]


SLEEP_PAYLOAD = {
    "sleep_start": None,
    "sleep_end": None,
    "duration_min": 480,
    "quality": 4,
    "awakenings": None,
    "nocturia": None,
    "latency_min": None,
    "journal": "Synthetic night",
    "tz_offset_min": None,
    "stages": None,
    "vendor_sha256": None,
}


async def write_sleep(session, seed):
    from app.models.measurement import ObservationSource
    from app.services.sleep import _serialise, create_sleep_entry, prepare_sleep_payload

    row = await create_sleep_entry(session, **_base(seed), night_of=DAY, payload=SLEEP_PAYLOAD)
    # The stored night is the provenance-resolved, serialised payload.
    stored = prepare_sleep_payload(
        night_of=DAY,
        payload=SLEEP_PAYLOAD,
        source=ObservationSource.manual,
        source_app=None,
        origin="patient",
    )
    return [_cell(row, _serialise(stored), raw=True)]


async def prepare_sleep(session, seed):
    cells = await write_sleep(session, seed)
    seed.controls.extend(cells)
    seed.rows["sleep"] = cells[0].row_id


async def write_sleep_edit(session, seed):
    from app.models.sleep import SleepEntry
    from app.services.sleep import _serialise, update_sleep_entry

    row = await session.get(SleepEntry, seed.rows["sleep"])
    merged = await update_sleep_entry(
        session, entry=row, patch={"journal": "Edited night"}, principal=PRINCIPAL, today=DAY
    )
    assert merged["journal"] == "Edited night"
    return [_cell(row, _serialise(merged), raw=True)]


async def write_treatment(session, seed):
    from app.services.treatment import create_treatment_cycle

    row = await create_treatment_cycle(
        session,
        **_base(seed),
        started_on=DAY,
        cycle_length_days=21,
        cycles_planned=6,
        status="active",
        regimen="Synthetic regimen",
        notes="Synthetic note",
    )
    return [_cell(row, {"regimen": "Synthetic regimen", "notes": "Synthetic note"})]


async def write_private_treatment_reminder(session, seed):
    """A private course arms its infusion reminder in the private slot (``sync_reminders``)."""
    from app.services.treatment import REMINDER_TITLE, create_treatment_cycle, sync_reminders

    cycle = await create_treatment_cycle(
        session,
        **_base(seed),
        started_on=DAY,
        cycle_length_days=21,
        cycles_planned=6,
        status="active",
        regimen="Synthetic regimen",
        exclude_from_processing=True,
    )
    cycle.reminders_armed = True  # what the API sets when the person asks for reminders
    event, _ = await sync_reminders(session, cycle, principal=PRINCIPAL, today=DAY)
    assert event is not None and event.treatment_cycle_id == cycle.id
    return [_cell(event, REMINDER_TITLE, "title_ciphertext", raw=True)]


async def write_stand_test(session, seed):
    from app.services.stand_test import create_stand_test

    payload = {
        "supine_hr": 60,
        "readings": [{"minute": 10, "hr": 90}],
        "symptoms": ["dizzy"],
        "salt": None,
        "fluids": None,
        "notes": "Synthetic test",
    }
    row = await create_stand_test(session, **_base(seed), taken_at=TAKEN_AT, payload=payload)
    return [_cell(row, payload)]


async def write_episode(session, seed):
    from app.services.episode import create_episode

    payload = {"kind": "fatigue", "severity": 2, "notes": "Synthetic episode"}
    row = await create_episode(
        session, **_base(seed), started_at=TAKEN_AT, ended_at=None, **payload
    )
    return [_cell(row, payload)]


async def write_immunization(session, seed):
    from app.services.immunization import create_immunization

    payload = {"lot": "SYNTHETIC", "provider": "Synthetic clinic", "site": None, "notes": None}
    row = await create_immunization(
        session,
        **_base(seed),
        vaccine_code="influenza",
        dose_number=1,
        given_on=DAY,
        payload=payload,
    )
    return [_cell(row, payload)]


async def write_member_photo(session, seed):
    from app.services.blob_codec import compress_blob
    from app.services.photo import set_member_photo
    from tests.file_safety_helpers import CORPUS

    row = await session.get(FamilyMember, seed.member_id)
    data = (CORPUS / "control.jpg").read_bytes()
    await set_member_photo(session, row, content_type="image/jpeg", data=data, principal=PRINCIPAL)
    return [
        EncryptedCell(
            type(row),
            row.id,
            "photo_ciphertext",
            row.photo_aad("photo_ciphertext"),
            compress_blob(data),
        )
    ]


async def write_event(session, seed):
    from app.models.schedule import EventType
    from app.services.schedule import EventContent, create_event

    row = await create_event(
        session,
        **_base(seed),
        event_type=EventType.appointment,
        scheduled_for=DAY,
        scheduled_time="12:00",
        content=EventContent("Synthetic visit", "Synthetic note", "Synthetic clinic"),
        recurrence_interval=None,
        recurrence_unit=None,
        reminder_days_before=1,
        record_id=None,
    )
    return [
        _cell(row, "Synthetic visit", "title_ciphertext", raw=True),
        _cell(row, "Synthetic note", "notes_ciphertext", raw=True),
        _cell(row, "Synthetic clinic", "location_ciphertext", raw=True),
    ]


async def prepare_recurring_event(session, seed):
    from app.models.schedule import EventType, RecurrenceUnit
    from app.services.schedule import EventContent, create_event

    row = await create_event(
        session,
        **_base(seed),
        event_type=EventType.appointment,
        scheduled_for=DAY,
        scheduled_time="12:00",
        content=EventContent("Synthetic visit", "Synthetic note", "Synthetic clinic"),
        recurrence_interval=1,
        recurrence_unit=RecurrenceUnit.day,
        reminder_days_before=1,
        record_id=None,
    )
    seed.rows["event"] = row.id
    seed.controls.extend(
        [
            _cell(row, "Synthetic visit", "title_ciphertext", raw=True),
            _cell(row, "Synthetic note", "notes_ciphertext", raw=True),
            _cell(row, "Synthetic clinic", "location_ciphertext", raw=True),
        ]
    )


async def write_recurring_event(session, seed):
    from app.models.schedule import CalendarEvent, EventStatus
    from app.services.schedule import resolve_event

    event = await session.get(CalendarEvent, seed.rows["event"])
    row = await resolve_event(session, event, PRINCIPAL, status=EventStatus.completed, today=DAY)
    assert row is not None and row.scheduled_for == DAY + datetime.timedelta(days=1)
    return [
        _cell(row, "Synthetic visit", "title_ciphertext", raw=True),
        _cell(row, "Synthetic note", "notes_ciphertext", raw=True),
        _cell(row, "Synthetic clinic", "location_ciphertext", raw=True),
    ]


async def write_meal_photo(session, seed):
    from app.models.nutrition import Meal
    from app.services.image_sanitize import SanitizedImage
    from app.services.meal_photo import apply_prepared_meal_photo

    # The actual sandbox is covered by test_food_estimate; this is its trusted value seam.
    image = SanitizedImage(b"\xff\xd8synthetic JPEG\xff\xd9", 1, 1)
    row = await apply_prepared_meal_photo(
        session, **_base(seed), logged_on=DAY, meal=Meal.lunch, prepared=image
    )
    from app.services.blob_codec import compress_blob

    return [
        EncryptedCell(
            type(row),
            row.id,
            "image_ciphertext",
            row.aad_context("image_ciphertext"),
            compress_blob(image.jpeg),
        )
    ]


async def _panel_cells(session, panel, name):
    from sqlalchemy import select

    from app.models.lab import LabResult

    result = await session.scalar(select(LabResult).where(LabResult.panel_id == panel.id))
    payload = {
        # The analyte rides inside the sealed result too: a strict zero-knowledge family
        # stores only a blinded index in the SQL column and reads the name back from here.
        "analyte": "glucose",
        "value": 5.0,
        "value_text": None,
        "unit": "mmol/L",
        "ref_low": 3.0,
        "ref_high": 6.0,
        "ref_text": None,
        "ref_source": None,
        "flag": "normal",
        "flag_source": "user",
        "notes": "Synthetic result",
    }
    return [
        _cell(panel, name, "panel_name_ciphertext", raw=True),
        _cell(panel, "Synthetic laboratory", "lab_name_ciphertext", raw=True),
        _cell(panel, "Synthetic panel note", "notes_ciphertext", raw=True),
        _cell(result, payload, "data_ciphertext"),
    ]


def _lab_result():
    from app.models.lab import ResultFlag
    from app.services.lab import ResultInput

    return ResultInput(
        "glucose",
        value=5.0,
        unit="mmol/L",
        ref_low=3.0,
        ref_high=6.0,
        flag=ResultFlag.normal,
        notes="Synthetic result",
    )


async def write_lab(session, seed):
    from app.models.measurement import ObservationSource
    from app.services.lab import PanelContent, create_panel

    panel = await create_panel(
        session,
        **_base(seed),
        panel_type="metabolic",
        collected_on=DAY,
        fasting=True,
        source=ObservationSource.manual,
        document_id=None,
        content=PanelContent("Synthetic panel", "Synthetic laboratory", "Synthetic panel note"),
        results=[_lab_result()],
    )
    return await _panel_cells(session, panel, "Synthetic panel")


async def prepare_lab(session, seed):
    cells = await write_lab(session, seed)
    seed.controls.extend(cells)
    seed.rows["lab"] = cells[0].row_id


async def write_lab_edit(session, seed):
    from app.models.lab import LabPanel
    from app.services.lab import PanelContent, update_panel

    panel = await session.get(LabPanel, seed.rows["lab"])
    await update_panel(
        session,
        panel,
        principal=PRINCIPAL,
        content=PanelContent("Edited panel", "Synthetic laboratory", "Synthetic panel note"),
        results=[_lab_result()],
    )
    return await _panel_cells(session, panel, "Edited panel")


WORKOUT_PAYLOAD = {
    "title": "Synthetic workout",
    "notes": "Synthetic workout note",
    "class_name": None,
    "studio": None,
    "instructor": None,
    "duration_min": 30,
    "elapsed_seconds": None,
    "avg_hr": 80,
    "max_hr": None,
    "calories": None,
    "tz_offset_min": None,
    "vendor_sha256": None,
}
WORKOUT_EXERCISE = {"name": "Synthetic lift", "note": "Synthetic exercise note"}
WORKOUT_SET = {
    "weight": 20,
    "reps": 5,
    "distance_m": None,
    "duration_seconds": None,
    "rpe": None,
    "rir": None,
    "note": "Synthetic set note",
}
WORKOUT_ROUTE = [
    {"lat": 51.0, "lng": 0.0, "t": 1768478400.0},
    {"lat": 51.001, "lng": 0.001, "t": 1768478460.0},
]


def _workout_data(seed, *, edited=False):
    return {
        "member_id": seed.member_id,
        "performed_on": DAY,
        **WORKOUT_PAYLOAD,
        "title": "Edited workout" if edited else "Synthetic workout",
        "exercises": [{**WORKOUT_EXERCISE, "sets": [WORKOUT_SET]}],
        "route": WORKOUT_ROUTE,
    }


async def _workout_cells(session, workout_id, *, edited=False):
    from sqlalchemy import select

    from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
    from app.services.blob_codec import compress_blob

    row = await session.get(WorkoutSession, workout_id)
    exercise = await session.scalar(
        select(WorkoutExercise).where(WorkoutExercise.session_id == row.id)
    )
    wset = await session.scalar(select(WorkoutSet).where(WorkoutSet.exercise_id == exercise.id))
    payload = {**WORKOUT_PAYLOAD, "title": "Edited workout" if edited else "Synthetic workout"}
    return [
        _cell(row, payload),
        _cell(exercise, WORKOUT_EXERCISE),
        _cell(wset, WORKOUT_SET),
        EncryptedCell(
            type(row),
            row.id,
            "route_ciphertext",
            row.route_aad_context("route_ciphertext"),
            compress_blob(json.dumps({"points": WORKOUT_ROUTE}).encode()),
        ),
    ]


async def write_workout(session, seed):
    from app.services.exercise import create_workout_session

    result = await create_workout_session(
        session, family_id=seed.family_id, data=_workout_data(seed), principal=PRINCIPAL
    )
    return await _workout_cells(session, result["id"])


async def prepare_workout(session, seed):
    cells = await write_workout(session, seed)
    seed.controls.extend(cells)
    seed.rows["workout"] = cells[0].row_id


async def write_workout_edit(session, seed):
    from app.models.exercise import WorkoutSession
    from app.services.exercise import replace_workout_session

    row = await session.get(WorkoutSession, seed.rows["workout"])
    data = _workout_data(seed, edited=True)
    del data["avg_hr"]  # Server-owned metadata must survive an ordinary full-replace edit.
    await replace_workout_session(
        session, family_id=seed.family_id, ws=row, data=data, principal=PRINCIPAL
    )
    return await _workout_cells(session, row.id, edited=True)


SUPPLEMENT_PAYLOAD = {
    "name": "Synthetic supplement",
    "brand": "Synthetic brand",
    "dose": 1.0,
    "dose_unit": "mg",
    "form": None,
    "timing": None,
    "intake_timing": None,
    "route": None,
    "prescriber": None,
    "source_url": None,
    "notes": None,
    "storage": None,
    "nutrients": {},
    "unii_code": None,
    "unii_display": None,
    "supplement_class": "other",  # derived from the name when none is chosen
}


async def _supplement_cells(session, row, *, edited=False):
    from sqlalchemy import select

    from app.models.schedule import CalendarEvent

    name = "Edited supplement" if edited else "Synthetic supplement"
    event = await session.scalar(select(CalendarEvent).where(CalendarEvent.supplement_id == row.id))
    assert event is not None
    # A create without supply snapshots no `supply` key: the plaintext predates supply tracking.
    intent = _supplement_request(row.member_id).model_dump(
        mode="json", exclude={"confirm_duplicate", "review_version", "supply"}
    )
    intent["name"] = "synthetic supplement"
    return [
        _cell(row, {**SUPPLEMENT_PAYLOAD, "name": name, "_creation_request": intent}),
        _cell(event, f"Take {name}", "title_ciphertext", raw=True),
    ]


def _supplement_request(member_id):
    from app.schemas import SupplementCreate

    return SupplementCreate(
        member_id=member_id,
        name="Synthetic supplement",
        brand="Synthetic brand",
        dose=1.0,
        dose_unit="mg",
        started_on=DAY,
        reminder_times=["08:00"],
    )


async def write_supplement(session, seed):
    from app.services.supplement import create_supplement

    row = await create_supplement(
        session,
        family_id=seed.family_id,
        principal=PRINCIPAL,
        today=DAY,
        req=_supplement_request(seed.member_id),
    )
    return await _supplement_cells(session, row)


async def write_private_supplement_reminder(session, seed):
    """A private regimen's reminders are written by ``set_reminders`` with the generic title."""
    from sqlalchemy import select

    from app.models.schedule import CalendarEvent
    from app.services.supplement import SUPPLEMENT_REMINDER_TITLE, create_supplement

    request = _supplement_request(seed.member_id).model_copy(
        update={"exclude_from_processing": True}
    )
    row = await create_supplement(
        session, family_id=seed.family_id, principal=PRINCIPAL, today=DAY, req=request
    )
    event = await session.scalar(select(CalendarEvent).where(CalendarEvent.supplement_id == row.id))
    assert event is not None
    return [_cell(event, SUPPLEMENT_REMINDER_TITLE, "title_ciphertext", raw=True)]


async def prepare_supplement(session, seed):
    cells = await write_supplement(session, seed)
    seed.controls.extend(cells)
    seed.rows["supplement"] = cells[0].row_id


async def write_supplement_edit(session, seed):
    from app.models.supplement import Supplement
    from app.services.supplement import update_supplement

    row = await session.get(Supplement, seed.rows["supplement"])
    await update_supplement(
        session, supp=row, fields={"name": "Edited supplement"}, principal=PRINCIPAL, today=DAY
    )
    return await _supplement_cells(session, row, edited=True)


async def write_supplement_intake(session, seed):
    from app.models.supplement import Supplement
    from app.services.supplement import log_intake

    supp = await session.get(Supplement, seed.rows["supplement"])
    row = await log_intake(
        session,
        supp=supp,
        taken_on=DAY,
        taken_at=TAKEN_AT,
        source="manual",
        dose=" 2 mg ",
        principal=PRINCIPAL,
    )
    return [_cell(row, "2 mg", "dose_ciphertext", raw=True)]


SUPPLY_SETTINGS = {
    "unit": "tablet",
    "per_dose": 1.0,
    "pack_size": 30.0,
    "warn_days": 7,
    "warn_left": 5.0,
}


def _stock_cell(row, quantity, unit="tablet"):
    # Each ledger entry stores the unit it was recorded in beside its quantity.
    return _cell(row, {"quantity": quantity, "unit": unit}, "quantity_ciphertext")


async def write_supplement_supply(session, seed):
    """`apply_supply_settings` through an edit: tracking starts with a dose size and a count
    beside the re-encrypted payload."""
    from sqlalchemy import select

    from app.models.supplement import Supplement, SupplementStockEvent
    from app.services.supplement import update_supplement

    row = await session.get(Supplement, seed.rows["supplement"])
    await update_supplement(
        session,
        supp=row,
        fields={"supply": {"unit": "tablet", "per_dose": 1, "on_hand": 30}},
        principal=PRINCIPAL,
        today=DAY,
        now=CREATED_AT,
    )
    payload_cell, _ = await _supplement_cells(session, row)
    payload = {**json.loads(payload_cell.expected_plaintext), "supply": SUPPLY_SETTINGS}
    events = await session.scalars(
        select(SupplementStockEvent).where(SupplementStockEvent.supplement_id == row.id)
    )
    return [_cell(row, payload)] + [
        _stock_cell(e, 30.0 if e.kind == "count" else 1.0) for e in events
    ]


async def prepare_tracked_supplement(session, seed):
    await prepare_supplement(session, seed)
    cells = await write_supplement_supply(session, seed)
    replaced = {(cell.model, cell.row_id, cell.column) for cell in cells}
    seed.controls[:] = [
        cell for cell in seed.controls if (cell.model, cell.row_id, cell.column) not in replaced
    ] + cells


async def write_stock_event(session, seed):
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.services.supply import record_stock_event

    supp = await session.get(Supplement, seed.rows["supplement"])
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="record supply refill"
    ) as cipher:
        row = await record_stock_event(
            session,
            supp=supp,
            kind="refill",
            quantity=30,
            principal=PRINCIPAL,
            cipher=cipher,
        )
    return [_stock_cell(row, 30.0)]


async def prepare_private_reminder(session, seed):
    from app.models.supplement import Supplement

    await prepare_supplement(session, seed)
    # Legacy backups can carry a private flag beside an identifying old reminder title.
    row = await session.get(Supplement, seed.rows["supplement"])
    row.exclude_from_processing = True


async def write_private_reminder_repair(session, seed):
    from app.models.schedule import CalendarEvent
    from app.services.supplement import repair_private_reminder_title_batch

    changed, _ = await repair_private_reminder_title_batch(session, seed.family_id, PRINCIPAL)
    assert changed == 1
    original = next(cell for cell in seed.controls if cell.model is CalendarEvent)
    return [
        EncryptedCell(
            original.model,
            original.row_id,
            original.column,
            original.context,
            b"Supplement reminder",
        )
    ]


@dataclass(frozen=True)
class WriteCase:
    name: str
    callables: tuple[str, ...]
    run: object
    prepare: object = None
    owns_commit: bool = False
    replaced_models: tuple[str, ...] = ()
    nonblocking: bool = False
    race_phase: int = 1
    multi_family: bool = False


@dataclass(frozen=True)
class RaceResult:
    writer_pid: int
    rotation_pid: int
    observer_pid: int
    blocking_edge_seen: bool
    readable: bool
    retired_lease_rejected: bool


@contextmanager
def _patch_app_aliases(original, replacement):
    import sys

    def replace(before, after):
        for module in list(sys.modules.values()):
            # Extension packages (the hosted demo generator) import the same aliases.
            if module is not None and getattr(module, "__name__", "").startswith(MODULE_PREFIXES):
                for name, value in list(vars(module).items()):
                    if value is before:
                        setattr(module, name, after)

    replace(original, replacement)
    try:
        yield
    finally:
        # Include aliases imported lazily during the race. MonkeyPatch's original
        # binding list cannot restore those, leaving them bound to a retired gate.
        replace(replacement, original)


class FamilyRewrapKMS(KMS):
    """Use the new key only for the family whose transaction this race commits."""

    def __init__(self, old, new, family_id):
        self.old, self.new = old, new
        self.aad = f"family:{family_id}".encode()

    def wrap(self, dek, *, aad, owner_id=None):
        return (self.new if aad == self.aad else self.old).wrap(dek, aad=aad, owner_id=owner_id)

    def unwrap(self, wrapped, *, aad, owner_id=None):
        kms = self.new if aad == self.aad else self.old
        return kms.unwrap(wrapped, aad=aad, owner_id=owner_id)

    async def wrap_async(self, dek, *, aad, owner_id=None):
        kms = self.new if aad == self.aad else self.old
        return await kms.wrap_async(dek, aad=aad, owner_id=owner_id)

    async def unwrap_async(self, wrapped, *, aad, owner_id=None):
        kms = self.new if aad == self.aad else self.old
        return await kms.unwrap_async(wrapped, aad=aad, owner_id=owner_id)


async def commit_master_rewrap(session, active_kms, new_kms, rewrap_committed):
    """Finish the real cutover before cancellation permits reverse-wrap cleanup."""
    import asyncio

    async def commit():
        active_kms[0] = new_kms
        await session.commit()
        rewrap_committed[0] = True

    finish = asyncio.create_task(commit())
    try:
        await asyncio.shield(finish)
    except asyncio.CancelledError:
        await finish
        raise


async def run_write_rotation_race(
    harness,
    case: WriteCase,
    *,
    first: str,
    outcome: str,
    operation: str = "rotation",
    cleanup_seed: bool = False,
) -> RaceResult:
    """Race real writers and key changes, returning only independently witnessed facts."""
    import asyncio
    import os

    import pytest
    from sqlalchemy import delete, select, text
    from sqlalchemy.orm import undefer

    from app.models import Base
    from app.models.family_key import FamilyKey
    from app.security.kms import LocalKMS, get_kms
    from app.security.rotation import _rewrap_family, rotate_family_dek

    with ExitStack() as patched_aliases:
        from app.security import locks

        async with harness.observer() as seed_session:
            seed = await seed_crypto_family(seed_session)
            controls = await write_record(seed_session, seed)
            if case.prepare is not None:
                await case.prepare(seed_session, seed)
            controls.extend(seed.controls)
            await seed_session.commit()
        prepared = await recovery.prepare_recovery_wrap(
            seed.family_id, family_engine=harness.engine
        )
        old_kms = get_kms()
        new_kms = FamilyRewrapKMS(old_kms, LocalKMS(os.urandom(32)), seed.family_id)
        active_kms = [old_kms]
        rewrap_committed = [False]
        if operation == "rewrap":
            patched_aliases.enter_context(_patch_app_aliases(get_kms, lambda: active_kms[0]))
        real_lock = locks.acquire_family_crypto_lock
        # The production rewrap unit is one family transaction. The orchestrator's
        # separate commits/resume contract is covered by test_rotation_rewrap.
        race_family = seed.family_id
        held = harness.checkpoint("holder")
        waiting = harness.checkpoint("waiter")
        held.start.set()
        waiting.start.set()
        cells = []
        try_lock_failed = asyncio.Event()
        writer_done = asyncio.Event()
        retired_rejected = False
        blocking_edge_seen = False
        readable = False
        phase_times = []
        progress = {"writer": "not started", "rotation": "not started"}
        race_started = 0.0
        try:
            async with (
                harness.participant("writer") as writer,
                harness.participant("rotation") as rotation,
            ):
                participants = {"writer": writer, "rotation": rotation}
                holder = participants[first]
                waiter = participants["rotation" if first == "writer" else "writer"]
                # Keep strong references: SQLAlchemy identity-map entries are weak references.
                cached = []
                for participant in (writer, rotation):
                    cached.append(
                        await participant.session.scalar(
                            select(FamilyKey).where(FamilyKey.family_id == seed.family_id)
                        )
                    )
                    for mapper in Base.registry.mappers:
                        model = mapper.class_
                        if hasattr(model, "family_id") and model.__name__ != "AuditLog":
                            cached.extend(
                                await participant.session.scalars(
                                    select(model)
                                    .where(model.family_id == seed.family_id)
                                    .options(undefer("*"))
                                )
                            )
                acquired = set()
                phases = {}

                async def gate(session, family_id, **kwargs):
                    target_phase = False
                    if family_id == race_family and family_id not in session.info.get(
                        "family_crypto_locks", {}
                    ):
                        phases[id(session)] = phases.get(id(session), 0) + 1
                        phase_times.append(
                            (
                                "writer" if session is writer.session else "rotation",
                                phases[id(session)],
                                round(asyncio.get_running_loop().time() - race_started, 3),
                            )
                        )
                        # The lock ordering:
                        # a rotation-first writer must first finish its read phase
                        # before it can reach its final apply phase.
                        target_phase = phases[id(session)] == (
                            case.race_phase
                            if session is writer.session and first == "writer"
                            else 1
                        )
                    if (
                        family_id == race_family
                        and session is waiter.session
                        and id(session) not in acquired
                        and target_phase
                    ):
                        waiting.arrived.set()
                    got = await real_lock(session, family_id, **kwargs)
                    if not got and session is waiter.session and family_id == race_family:
                        try_lock_failed.set()
                    if (
                        got
                        and family_id == race_family
                        and session is holder.session
                        and id(session) not in acquired
                        and target_phase
                    ):
                        acquired.add(id(session))
                        if first == "writer":
                            await held.pause()
                    return got

                # Patch imported aliases, preserving the real DB acquisition itself.
                patched_aliases.enter_context(_patch_app_aliases(real_lock, gate))

                async def run_writer():
                    nonlocal cells
                    if first != "writer":
                        await held.arrived.wait()
                    finish = outcome if first == "writer" else "commit"
                    token = WRITE_COMMIT_OUTCOME.set(finish)
                    try:
                        with writer_ordering_observer(writer.session, seed):
                            progress["writer"] = "running writer"
                            cells = await case.run(writer.session, seed)
                            progress["writer"] = finish
                            await getattr(writer.session, finish)()
                            progress["writer"] = "finished"
                    finally:
                        WRITE_COMMIT_OUTCOME.reset(token)
                        writer_done.set()

                async def change_key():
                    progress["rotation"] = "staging key change"
                    if operation == "rotation":
                        await rotate_family_dek(
                            rotation.session,
                            seed.family_id,
                            PRINCIPAL,
                            prepared=prepared,
                        )
                    else:
                        await _rewrap_family(rotation.session, seed.family_id, old_kms, new_kms)
                    progress["rotation"] = "key change staged"

                async def run_rotation():
                    nonlocal retired_rejected
                    if first == "rotation":
                        await held.pause()
                    else:
                        await held.arrived.wait()
                        await change_key()
                    finish = outcome if first == "rotation" else "commit"
                    progress["rotation"] = finish
                    if operation == "rewrap" and finish == "commit":
                        # The waiter selects the new wrap after the real commit releases
                        # the lock. Drain it on cancellation so cleanup knows its outcome.
                        await commit_master_rewrap(
                            rotation.session, active_kms, new_kms, rewrap_committed
                        )
                    else:
                        await getattr(rotation.session, finish)()
                    progress["rotation"] = "finished"
                    with pytest.raises(RuntimeError, match="cipher is no longer active"):
                        retired.encrypt_str("synthetic")
                    retired_rejected = True

                async def witness():
                    nonlocal blocking_edge_seen
                    await held.arrived.wait()
                    await waiting.arrived.wait()
                    if case.nonblocking and first == "rotation":
                        await try_lock_failed.wait()
                        await writer_done.wait()
                        assert cells == []  # The actual compactor skipped the busy family.
                    else:
                        await harness.assert_blocked(waiter.pid, holder.pid)
                        blocking_edge_seen = True
                    held.release.set()

                try:
                    race_started = asyncio.get_running_loop().time()
                    try:
                        async with _lockless_probe_lease(
                            rotation.session,
                            seed.family_id,
                            PRINCIPAL,
                            reason="retiring read",
                        ) as retired:
                            if first == "rotation":
                                # Stage the real change before the timed interleaving.
                                # Retain its transaction/locks through the observed edge;
                                # only that observation releases commit or rollback.
                                await change_key()
                            await harness.run(run_writer, run_rotation, witness)
                    except TimeoutError as exc:
                        raise AssertionError(
                            f"{case.name} {operation} {first}-first race timed out: "
                            f"holder={held.arrived.is_set()}, waiter={waiting.arrived.is_set()}, "
                            f"blocking_edge={blocking_edge_seen}, "
                            f"released={held.release.is_set()}, progress={progress}, "
                            f"phases={phase_times}"
                        ) from exc
                finally:
                    prepared.close()
                async with harness.observer() as observer:
                    observer_pid = await observer.scalar(text("SELECT pg_backend_pid()"))
                    assert isinstance(observer_pid, int)
                    assert len({observer_pid, writer.pid, rotation.pid}) == 3
                    succeeded = not (first == "writer" and outcome == "rollback")
                    expected = {(cell.model, cell.row_id, cell.column): cell for cell in controls}
                    if succeeded:
                        for key, cell in list(expected.items()):
                            if cell.model.__name__ in case.replaced_models:
                                exists = await observer.scalar(
                                    select(cell.model.id).where(cell.model.id == cell.row_id)
                                )
                                if exists is None:
                                    del expected[key]
                        expected.update(
                            {(cell.model, cell.row_id, cell.column): cell for cell in cells}
                        )
                    await assert_cells_current(
                        observer,
                        seed.family_id,
                        list(expected.values()),
                        rag_chunks_dropped=(
                            operation == "rotation" and first == "writer" and outcome == "commit"
                        ),
                    )
                    readable = True
            assert retired_rejected
            return RaceResult(
                writer_pid=writer.pid,
                rotation_pid=rotation.pid,
                observer_pid=observer_pid,
                blocking_edge_seen=blocking_edge_seen,
                readable=readable,
                retired_lease_rejected=retired_rejected,
            )
        finally:
            prepared.close()
            if rewrap_committed[0] or cleanup_seed:
                async with harness.observer() as cleanup:
                    if rewrap_committed[0]:
                        await _rewrap_family(cleanup, seed.family_id, new_kms, old_kms)
                        await cleanup.commit()
                        active_kms[0] = old_kms
                    if cleanup_seed:
                        # Remove only this case's synthetic IDs after all assertions
                        # (independent committed-state observation).
                        # Other callers retain their seeds for post-race assertions.
                        family_ids = {
                            seed.family_id,
                            seed.rows.get("other_family", seed.family_id),
                        }
                        for family_id in sorted(family_ids, key=str):
                            await real_lock(cleanup, family_id, blocking=True)
                        # FamilyKey deliberately has no family FK/cascade.
                        await cleanup.execute(
                            delete(FamilyKey).where(FamilyKey.family_id.in_(family_ids))
                        )
                        await cleanup.execute(delete(Family).where(Family.id.in_(family_ids)))
                    await cleanup.commit()


# This is the implemented subset, deliberately not claimed as the complete inventory.
WRITE_CASES = (
    WriteCase(
        "record",
        ("app.services.records.create_record", "app.services.records.write_record_content"),
        write_record,
    ),
    WriteCase(
        "catalog-repair",
        (
            "app.services.condition_catalog_repair.apply_catalog_record_repair",
            "app.services.records.write_record_content",
        ),
        write_catalog_repair,
        prepare_catalog_repair,
    ),
    WriteCase("measurement", ("app.services.measurement.create_measurement",), write_measurement),
    WriteCase(
        "bulk", ("app.services.measurement.create_measurements_bulk",), write_measurements_bulk
    ),
    WriteCase("dose", ("app.services.measurement.create_dose",), write_dose),
    WriteCase("annotation", ("app.services.measurement.create_annotation",), write_annotation),
    WriteCase("assessment", ("app.services.assessment.create_assessment",), write_assessment),
    WriteCase("provider", ("app.services.care_team.create_provider",), write_provider),
    WriteCase(
        "emergency-contact",
        ("app.services.care_team.create_provider",),
        write_emergency_contact,
    ),
    WriteCase("checkin", ("app.services.checkin.log_checkin",), write_checkin),
    WriteCase("cycle", ("app.services.cycle.log_cycle_day",), write_cycle),
    WriteCase(
        "cycle-merge", ("app.services.cycle.merge_cycle_day",), write_cycle_merge, prepare_cycle
    ),
    WriteCase(
        "intimacy", ("app.services.cycle.set_sexual_activity",), write_intimacy, prepare_cycle
    ),
    WriteCase("variant", ("app.services.genetics.create_variant",), write_variant),
    WriteCase("insurance-policy", ("app.services.insurance.create_policy",), write_policy),
    WriteCase("insurance-claim", ("app.services.insurance.create_claim",), write_claim),
    WriteCase("insurance-expense", ("app.services.insurance.create_expense",), write_expense),
    WriteCase(
        "insurance-claim-edit",
        ("app.services.insurance.update_claim",),
        write_claim_edit,
        prepare_claim,
    ),
    WriteCase(
        "insurance-expense-edit",
        ("app.services.insurance.update_expense",),
        write_expense_edit,
        prepare_expense,
    ),
    WriteCase("intake", ("app.services.intake._store_submission",), write_intake),
    WriteCase("journal", ("app.services.journal.upsert_journal_entry",), write_journal),
    WriteCase(
        "journal-edit",
        ("app.services.journal.upsert_journal_entry",),
        write_journal_edit,
        prepare_journal,
    ),
    WriteCase("newborn", ("app.services.newborn.create_newborn_log",), write_newborn),
    WriteCase("food", ("app.services.nutrition.create_food_entry",), write_food),
    WriteCase("food-bulk", ("app.services.nutrition.create_food_entries_bulk",), write_food_bulk),
    WriteCase(
        "food-preset",
        ("app.services.nutrition.log_preset",),
        write_food_preset,
        prepare_food_preset,
    ),
    WriteCase("pregnancy", ("app.services.pregnancy.create_pregnancy",), write_pregnancy),
    WriteCase(
        "pregnancy-edit",
        ("app.services.pregnancy.update_pregnancy",),
        write_pregnancy_edit,
        prepare_pregnancy,
    ),
    WriteCase(
        "pregnancy-log",
        ("app.services.pregnancy.add_pregnancy_log",),
        write_pregnancy_log,
        prepare_pregnancy,
    ),
    WriteCase("sleep", ("app.services.sleep.create_sleep_entry",), write_sleep),
    WriteCase(
        "sleep-edit", ("app.services.sleep.update_sleep_entry",), write_sleep_edit, prepare_sleep
    ),
    WriteCase("treatment", ("app.services.treatment.create_treatment_cycle",), write_treatment),
    WriteCase(
        "treatment-private-reminder",
        ("app.services.treatment.sync_reminders",),
        write_private_treatment_reminder,
    ),
    WriteCase("stand-test", ("app.services.stand_test.create_stand_test",), write_stand_test),
    WriteCase("episode", ("app.services.episode.create_episode",), write_episode),
    WriteCase(
        "immunization", ("app.services.immunization.create_immunization",), write_immunization
    ),
    WriteCase("member-photo", ("app.services.photo.set_member_photo",), write_member_photo),
    WriteCase(
        "event",
        ("app.services.schedule.create_event", "app.services.schedule._encrypt_into"),
        write_event,
    ),
    WriteCase(
        "event-recurrence",
        ("app.services.schedule.resolve_event",),
        write_recurring_event,
        prepare_recurring_event,
    ),
    WriteCase(
        "meal-photo", ("app.services.meal_photo.apply_prepared_meal_photo",), write_meal_photo
    ),
    WriteCase("lab", ("app.services.lab.create_panel",), write_lab),
    WriteCase(
        "lab-edit",
        ("app.services.lab.update_panel",),
        write_lab_edit,
        prepare_lab,
        replaced_models=("LabResult",),
    ),
    WriteCase(
        "workout",
        (
            "app.services.exercise.create_workout_session",
            "app.services.exercise._build_children",
            "app.services.exercise._apply_route",
        ),
        write_workout,
    ),
    WriteCase(
        "workout-edit",
        (
            "app.services.exercise.replace_workout_session",
            "app.services.exercise._build_children",
            "app.services.exercise._apply_route",
        ),
        write_workout_edit,
        prepare_workout,
        replaced_models=("WorkoutExercise", "WorkoutSet"),
    ),
    WriteCase("supplement", ("app.services.supplement.create_supplement",), write_supplement),
    WriteCase(
        "supplement-private-reminder",
        ("app.services.supplement.set_reminders",),
        write_private_supplement_reminder,
    ),
    WriteCase(
        "supplement-edit",
        ("app.services.supplement.update_supplement",),
        write_supplement_edit,
        prepare_supplement,
    ),
    WriteCase(
        "supplement-intake",
        ("app.services.supplement.log_intake",),
        write_supplement_intake,
        prepare_supplement,
    ),
    WriteCase(
        "supplement-supply",
        ("app.services.supply.apply_supply_settings", "app.services.supply._write_event"),
        write_supplement_supply,
        prepare_supplement,
    ),
    WriteCase(
        "supply-stock-event",
        ("app.services.supply.record_stock_event", "app.services.supply._write_event"),
        write_stock_event,
        prepare_tracked_supplement,
    ),
    WriteCase(
        "private-reminder-repair",
        ("app.services.supplement.repair_private_reminder_title_batch",),
        write_private_reminder_repair,
        prepare_private_reminder,
    ),
)

from tests.crypto_additional_cases import additional_write_cases  # noqa: E402
from tests.crypto_background_cases import background_write_cases  # noqa: E402
from tests.crypto_canonical_cases import canonical_write_cases  # noqa: E402
from tests.crypto_connector_cases import connector_write_cases  # noqa: E402
from tests.crypto_kdf_cases import (  # noqa: E402,F401
    KDF_PREPARATION_CASES,
    KdfPreparationResult,
    run_parked_kdf,
)
from tests.crypto_measurement_cases import measurement_write_cases  # noqa: E402
from tests.crypto_orchestration_cases import (  # noqa: E402,F401
    ORCHESTRATION_CASES,
    OrchestrationCase,
)
from tests.crypto_route_cases import ROUTE_WRITE_CASES  # noqa: E402
from tests.edition import hosted_cases  # noqa: E402

WRITE_CASES += tuple(WriteCase(*case) for case in ROUTE_WRITE_CASES)
WRITE_CASES += connector_write_cases(WriteCase)
WRITE_CASES += background_write_cases(WriteCase)
# The demo seeder's writers live in the hosted extension, and so do their cases.
_demo = hosted_cases("crypto_demo_cases")
if _demo is not None:
    WRITE_CASES += _demo.demo_write_cases(WriteCase)
WRITE_CASES += measurement_write_cases(WriteCase)
WRITE_CASES += additional_write_cases(WriteCase)
WRITE_CASES += canonical_write_cases(WriteCase)


@asynccontextmanager
async def _lockless_probe_lease(session, family_id, principal, *, reason):
    """A read lease on the race's CURRENT key, opened in the rotation's own transaction only to
    prove the key change retires it. A real read lease takes the shared family lock
    (perf/read-locks), which would join the race it observes (the writer would queue behind
    it) and make the rotation's exclusive lock an upgrade. This probe predates that lock and
    keeps its old, lock-free shape; production reads cannot be upgraded at all."""
    from unittest.mock import patch

    from app.security import boundary

    async def no_lock(_session, _family_id):
        return None

    opened = boundary.open_family_cipher(
        session, family_id, principal, reason=reason, for_write=False
    )
    # Only the ENTRY is lock-free; the lease then stays open across the race as before.
    with patch.object(boundary, "acquire_family_crypto_read_lock", no_lock):
        lease = await opened.__aenter__()
    try:
        yield lease
    finally:
        await opened.__aexit__(None, None, None)


async def assert_cells_current(session, family_id, cells, *, rag_chunks_dropped=False):
    from sqlalchemy import select

    from app.models.embedding import DocumentChunk, RecordChunk
    from app.security.principal import Principal

    families = sorted({cell.family_id or family_id for cell in cells}, key=str)
    for current_family in families:
        # An observer: a real read lease would hold each family's SHARED lock to commit and could
        # then acquire out of sorted order (or join the race it checks); the lock-free probe keeps
        # the pre-read-lock shape and keeps the caller's uncommitted cells visible.
        async with _lockless_probe_lease(
            session,
            current_family,
            Principal.worker("crypto-write-test"),
            reason="verify current cells",
        ) as cipher:
            for cell in cells:
                if (cell.family_id or family_id) != current_family:
                    continue
                row = (
                    await session.execute(
                        select(getattr(cell.model, cell.column)).where(cell.model.id == cell.row_id)
                    )
                ).one_or_none()
                # rotation.py's explicit registry exclusion (RecordChunk/DocumentChunk)
                # drops derived caches; the chunk model's ciphertext columns are NOT NULL.
                # Require actual row absence, never excuse a surviving NULL ciphertext.
                if rag_chunks_dropped and cell.model in (RecordChunk, DocumentChunk):
                    assert row is None, "RAG cache survived committed rotation"
                    continue
                assert row is not None, "missing encrypted cell"
                value = row[0]
                if cell.encrypted:
                    assert value is not None, "NULL ciphertext in surviving cell"
                actual = cipher.decrypt(value, context=cell.context) if cell.encrypted else value
                assert actual == cell.expected_plaintext


from tests.crypto_restore_cases import restore_write_cases  # noqa: E402

WRITE_CASES += restore_write_cases(WriteCase)
