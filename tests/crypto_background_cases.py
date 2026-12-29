"""Bounded synthetic inputs for real inbound-mail and explanation encryption writers."""

import datetime
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.deps import CurrentUser
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundStatus, InboundVia
from app.models.record import RecordType
from app.models.record_explanation import RecordExplanation
from app.models.user import User
from app.schemas.inbound_mail import InboundSummary
from app.schemas.record_explanations import ExplanationCreate, ExplanationResult, SourceSnapshot
from app.security.boundary import open_family_cipher
from app.services.inbound_mail import addresses, process, receive
from app.services.record_explanations import lifecycle
from app.services.records import create_record

RAW_MAIL = (
    b"From: synthetic@example.com\r\nSubject: Synthetic source\r\n\r\nSynthetic mail body\r\n"
)


def _cell(row, column, plaintext):
    from tests.crypto_write_cases import EncryptedCell

    return EncryptedCell(type(row), row.id, column, row.aad_context(column), plaintext)


async def _actor(session, seed):
    from tests.crypto_write_cases import CREATED_AT

    user = User(
        id=uuid4(),
        email=f"background-{uuid4().hex}@example.com",
        password_hash="unused",
        display_name="Synthetic background writer",
        is_active=True,
        country="GB",
        created_at=CREATED_AT,
    )
    session.add(user)
    await session.flush()
    session.add(Membership(family_id=seed.family_id, user_id=user.id, role=Role.owner))
    await session.flush()
    seed.rows["background_actor"] = user.id


def _mail_processor(monkeypatch):
    from tests.test_inbound_foundation import configure_processor_policy

    monkeypatch.setattr(get_settings(), "inbound_address_domain", "crypto.test")
    configure_processor_policy(monkeypatch)


async def prepare_mail_address(session, seed):
    from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
    from tests.crypto_write_cases import CREATED_AT

    await _actor(session, seed)
    with pytest.MonkeyPatch.context() as monkeypatch:
        _mail_processor(monkeypatch)
        policy = processor_policy(get_settings())
        assert policy is not None
        consent_digest = processor_policy_digest(policy)
    address_id = uuid4()
    token = addresses.mint_token()
    address = InboundAddress(
        id=address_id,
        family_id=seed.family_id,
        user_id=seed.rows["background_actor"],
        token_hash=addresses.hash_token(token),
        token_wrapped=await addresses.wrap_token(
            address_id, token, owner_id=seed.rows["background_actor"]
        ),
        slug="synthetic",
        enabled=True,
        created_at=CREATED_AT,
        processor_consent_version=policy.version,
        processor_policy_digest=consent_digest,
        processor_consented_at=CREATED_AT,
    )
    session.add(address)
    await session.flush()
    seed.rows["background_address"] = address_id
    flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
    if flag is None:
        session.add(FeatureFlag(key="email_in", default_enabled=True))
    else:
        flag.default_enabled = True


async def write_inbound_store(session, seed):
    from app.services.blob_codec import compress_blob
    from tests.crypto_write_cases import TAKEN_AT, AbortWriterCommit, writer_commit_fault

    family_id = seed.family_id
    address = await session.get(InboundAddress, seed.rows["background_address"])
    token = await addresses.unwrap_token(address)
    digest = receive.dedup_hash(RAW_MAIL, None, address.id)
    with (
        pytest.MonkeyPatch.context() as monkeypatch,
        writer_commit_fault(session, seed, (InboundMessage,)) as evidence,
    ):
        _mail_processor(monkeypatch)
        recipient = addresses.format_address(address.slug, token)
        try:
            assert await receive.receive_message(
                session, None, RAW_MAIL, [recipient], InboundVia.cli, now=TAKEN_AT
            ) == receive.ReceiveResult(accepted=1)
        except AbortWriterCommit:
            assert evidence.wrote_target and evidence.aborted
            return []
    row = await session.scalar(
        select(InboundMessage).where(
            InboundMessage.family_id == family_id, InboundMessage.dedup_hash == digest
        )
    )
    assert row.raw_storage_backend == "db"
    return [_cell(row, "raw_ciphertext", compress_blob(RAW_MAIL))]


async def prepare_mail_message(session, seed):
    from tests.crypto_write_cases import CREATED_AT, TAKEN_AT

    await prepare_mail_address(session, seed)
    row = InboundMessage(
        id=uuid4(),
        family_id=seed.family_id,
        address_id=seed.rows["background_address"],
        owner_user_id=seed.rows["background_actor"],
        received_at=TAKEN_AT,
        via=InboundVia.cli,
        dedup_hash=uuid4().hex * 2,
        status=InboundStatus.ready,
        expires_at=TAKEN_AT + datetime.timedelta(days=30),
        created_at=CREATED_AT,
    )
    session.add(row)
    await session.flush()
    seed.rows["background_message"] = row.id


async def write_inbound_summary(session, seed):
    from tests.crypto_write_cases import PRINCIPAL

    row = await session.get(InboundMessage, seed.rows["background_message"])
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="synthetic inbound summary"
    ) as cipher:
        row.summary_ciphertext = process.encrypt_summary(
            cipher,
            row,
            InboundSummary(subject="Synthetic summary", body_text="Synthetic mail body"),
        )
    expected = {
        "from_address": None,
        "original_from": None,
        "subject": "Synthetic summary",
        "sent_at": None,
        "body_text": "Synthetic mail body",
        "parts": [],
        "suggestion_member_id": None,
        "suggestion_reason": None,
        "proposals": [],
        "proposal_uid_hashes": {},
        "proposal_visits_on": {},
    }
    return [_cell(row, "summary_ciphertext", json.dumps(expected, separators=(",", ":")).encode())]


async def prepare_explanation_source(session, seed):
    from tests.crypto_write_cases import CREATED_AT, DAY, PRINCIPAL

    await _actor(session, seed)
    row = await create_record(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        record_type=RecordType.condition,
        title="Synthetic explanation source",
        body="Synthetic explanation body",
        occurred_on=DAY,
        principal=PRINCIPAL,
    )
    row.created_at = CREATED_AT
    seed.rows["background_source"] = row.id
    seed.rows["background_origin"] = uuid4()
    seed.controls.extend(
        [
            _cell(row, "title_ciphertext", b"Synthetic explanation source"),
            _cell(row, "body_ciphertext", b"Synthetic explanation body"),
        ]
    )


def _ref(seed):
    return {"kind": "record", "id": str(seed.rows["background_source"])}


def _block(seed):
    return f"record:{seed.rows['background_source']}/body"


def _source_payload(seed):
    return {
        "source": _ref(seed),
        "family_id": str(seed.family_id),
        "member_id": str(seed.member_id),
        "record_type": "condition",
        "title": "Synthetic explanation source",
        "occurred_on": "2026-01-15",
        "canonical": {},
        "revision": "synthetic-revision",
        "blocks": [
            {
                "id": _block(seed),
                "source": _ref(seed),
                "label": "Body",
                "text": "body: Synthetic explanation body",
                "field_path": "/body",
            }
        ],
        "coverage": {
            "scope": "selected_passages",
            "completeness": "partial",
            "method": None,
            "pages_total": None,
            "pages_read": None,
            "text_truncated": False,
            "warnings": [],
        },
    }


def _request_payload(seed, *, historical=False, origin=None):
    return {
        "generation_identity": "a" * 64 if historical else None,
        "portable_origin": origin,
        "request": {
            "source": _ref(seed),
            "related_sources": [],
            "block_ids": [_block(seed)],
            "refresh": False,
            "mode": "auto" if historical else "basic",
            "comparison": False,
        },
        "selected_block_ids": [_block(seed)],
        "revisions": [{"source": _ref(seed), "revision": "synthetic-revision"}],
    }


def _result_payload(seed, *, historical=False, selected=False):
    return {
        "schema_version": 1,
        "mode": "explanation" if historical else "basic",
        "sources": [_source_payload(seed)],
        "statements": [
            {
                "section": "questions",
                "text": "What should I ask about this source?",
                "evidence_ids": [_block(seed)],
            }
        ]
        if historical
        else [],
        "terms": [],
        "references": [],
        "generated_at": "2026-01-15T12:00:00Z",
        "historical": historical,
        "provenance": {
            "model": "synthetic",
            "model_revision": None,
            "prompt_version": "synthetic-v1",
            "profile_version": "synthetic-v1",
            "tokenizer_revision": "synthetic-v1",
            "evidence_builder_version": "1",
            "reference_versions": {},
            "generation_identity": "a" * 64,
        }
        if historical
        else None,
        "comparison": None,
        "saved_question_indices": [0] if selected else [],
    }


def _origin(seed):
    return {
        "schema_version": 1,
        "family_id": str(seed.family_id),
        "artifact_id": str(seed.rows["background_origin"]),
        "member_id": str(seed.member_id),
        "sources": [{"source": _ref(seed), "ordinal": 0}],
        "disposition": "historical_retained",
    }


async def write_explanation_request(session, seed):
    from tests.crypto_write_cases import CREATED_AT, PRINCIPAL

    source = SourceSnapshot.model_validate(_source_payload(seed))
    req = ExplanationCreate.model_validate(_request_payload(seed)["request"])
    row = await lifecycle.create_artifact(
        session,
        seed.family_id,
        req,
        [source],
        source.blocks,
        PRINCIPAL,
        requested_by=seed.rows["background_actor"],
    )
    row.created_at = CREATED_AT
    seed.rows["background_explanation"] = row.id
    return [
        _cell(
            row,
            "request_ciphertext",
            json.dumps(_request_payload(seed), separators=(",", ":")).encode(),
        )
    ]


async def prepare_explanation_request(session, seed):
    await prepare_explanation_source(session, seed)
    # create_artifact freezes the family set first, and that lock refuses pending writes.
    await session.commit()
    seed.controls.extend(await write_explanation_request(session, seed))


async def write_explanation_result(session, seed):
    from tests.crypto_write_cases import PRINCIPAL

    row = await session.get(RecordExplanation, seed.rows["background_explanation"])
    payload = _result_payload(seed)
    await lifecycle.store_result(session, row, ExplanationResult.model_validate(payload), PRINCIPAL)
    return [_cell(row, "payload_ciphertext", json.dumps(payload).encode())]


async def write_explanation_import(session, seed):
    from app.export.record_explanations import PortableExplanationEnvelopeV1, import_explanations
    from tests.crypto_write_cases import PRINCIPAL

    envelope = PortableExplanationEnvelopeV1.model_validate(
        {
            "schema_version": 1,
            "id": str(seed.rows["background_origin"]),
            "family_id": str(seed.family_id),
            "member_id": str(seed.member_id),
            "disposition": "historical_retained",
            "origin": _origin(seed),
            "request": _request_payload(seed, historical=True),
            "links": [{"source": _ref(seed), "ordinal": 0}],
            "result": _result_payload(seed, historical=True),
        }
    )
    maps = {
        "record": {str(seed.rows["background_source"]): seed.rows["background_source"]},
        "member": {str(seed.member_id): seed.member_id},
    }
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="synthetic historical import"
    ) as cipher:
        assert await import_explanations(session, [envelope], seed.family_id, maps, cipher) == 1
    row = await session.scalar(
        select(RecordExplanation).where(RecordExplanation.family_id == seed.family_id)
    )
    seed.rows["background_explanation"] = row.id
    return [
        _cell(
            row,
            "request_ciphertext",
            json.dumps(
                _request_payload(seed, historical=True, origin=_origin(seed)), separators=(",", ":")
            ).encode(),
        ),
        _cell(
            row, "payload_ciphertext", json.dumps(_result_payload(seed, historical=True)).encode()
        ),
    ]


async def prepare_explanation_questions(session, seed):
    await prepare_explanation_source(session, seed)
    flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "record_explanations"))
    if flag is None:
        session.add(FeatureFlag(key="record_explanations", default_enabled=True))
    else:
        flag.default_enabled = True
    seed.controls.extend(await write_explanation_import(session, seed))


async def write_explanation_questions(session, seed):
    from app.security.principal import Principal

    user = await session.get(User, seed.rows["background_actor"])
    current = CurrentUser(user, Principal.user(str(user.id)))
    await lifecycle.save_questions(
        session, seed.family_id, seed.rows["background_explanation"], [0], current
    )
    row = await session.get(RecordExplanation, seed.rows["background_explanation"])
    return [
        _cell(
            row,
            "payload_ciphertext",
            json.dumps(_result_payload(seed, historical=True, selected=True)).encode(),
        )
    ]


def background_write_cases(WriteCase):
    return (
        WriteCase(
            "background-inbound-store",
            ("app.services.inbound_mail.receive._store",),
            write_inbound_store,
            prepare_mail_address,
            owns_commit=True,
        ),
        WriteCase(
            "background-inbound-summary",
            ("app.services.inbound_mail.process.encrypt_summary",),
            write_inbound_summary,
            prepare_mail_message,
        ),
        WriteCase(
            "background-explanation-request",
            ("app.services.record_explanations.lifecycle.create_artifact",),
            write_explanation_request,
            prepare_explanation_source,
        ),
        WriteCase(
            "background-explanation-result",
            ("app.services.record_explanations.lifecycle.store_result",),
            write_explanation_result,
            prepare_explanation_request,
        ),
        WriteCase(
            "background-explanation-import",
            ("app.export.record_explanations.import_explanations",),
            write_explanation_import,
            prepare_explanation_source,
        ),
        WriteCase(
            "background-explanation-questions",
            ("app.services.record_explanations.lifecycle.save_questions",),
            write_explanation_questions,
            prepare_explanation_questions,
        ),
    )
