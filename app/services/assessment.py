"""Assessment creation — score + encrypt + store a completed questionnaire.

Extracted from the create endpoint so worker-side callers (e.g. the demo seeder) log
assessments through the same audited path. Scoring stays authoritative in
``questionnaire_catalog`` (one definition). MUST keep using
``Assessment.aad_context()``: introducing a new AAD string would make every existing
assessment's ciphertext undecryptable. Publishing stays with the callers.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.audit.log import record_audit
from app.models.assessment import Assessment
from app.models.audit import AuditAction
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import blind_if_strict, index_lookup_values, is_blinded
from app.services import questionnaire_catalog as qcatalog


async def create_assessment(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    questionnaire_key: str,
    taken_on: datetime.date,
    answers: dict[str, int],
    principal: Principal,
    notes: str | None = None,
    recorded_at: datetime.datetime | None = None,
) -> tuple[Assessment, dict]:
    """Validate the answers against the catalog, compute score/band, and store the
    encrypted payload. Raises ``ValueError`` for an unknown questionnaire or invalid
    answers (the endpoint maps those to 422). Returns the row plus the plaintext
    payload so the caller can build the response without re-decrypting. ``recorded_at`` is the
    original time of a deleted assessment that is put back."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    questionnaire = qcatalog.get(questionnaire_key)
    if questionnaire is None:
        raise ValueError("unknown questionnaire")
    if not questionnaire.available_for_new:
        raise ValueError("This questionnaire isn't available for new assessments.")
    score, max_score, band = qcatalog.score_answers(questionnaire, answers)
    flags = qcatalog.fired_flags(questionnaire, answers)

    payload = {
        "questionnaire_key": questionnaire_key,
        "answers": {k: int(v) for k, v in answers.items()},
        "score": score,
        "max_score": max_score,
        "interpretation": band.label if band else None,
        # `severity` is the ESCALATED value the clients colour by; the raw band severity is
        # kept beside it so nothing has to re-score to show the band on its own.
        "severity": qcatalog.severity_with_flags(band.severity if band else None, flags),
        "band_severity": band.severity if band else None,
        "flags": [
            {
                "question_id": f.question_id,
                "severity": f.severity,
                "label": f.label,
                "advice": f.advice,
                "crisis": f.crisis,
            }
            for f in flags
        ],
        "notes": notes,
    }
    async with open_family_cipher(session, family_id, principal, reason="log assessment") as c:
        # The id is set here (the AAD binds to it) and the key blinded BEFORE the row is added:
        # a self-keyed family's first INSERT must never carry the plaintext key.
        assessment = Assessment(
            id=uuid.uuid4(),
            family_id=family_id,
            member_id=member_id,
            questionnaire_key=blind_if_strict(c, "questionnaire_key", questionnaire_key),
            taken_on=taken_on,
            payload_ciphertext=b"",
        )
        assessment.payload_ciphertext = c.encrypt_str(
            json.dumps(payload), context=assessment.aad_context("payload_ciphertext")
        )
        if recorded_at is not None:
            assessment.created_at = min(recorded_at, datetime.datetime.now(datetime.UTC))
        session.add(assessment)
        await session.flush()
        if c.strict_versioned:
            set_committed_value(assessment, "questionnaire_key", questionnaire_key)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.assessment_create,
        family_id=family_id,
        resource=str(assessment.id),
    )
    return assessment, payload


def stored_questionnaire_key(assessment: Assessment, data: dict[str, Any]) -> str:
    """The real questionnaire key of a stored take: a self-keyed family's column holds only
    a blind index, and the key itself rides the decrypted payload."""
    if is_blinded(assessment.questionnaire_key) and "questionnaire_key" in data:
        return str(data["questionnaire_key"])
    return assessment.questionnaire_key


def resolve_stored(questionnaire_key: str, data: dict) -> tuple[str | None, str | None, list[dict]]:
    """``(severity, band_severity, flags)`` for a decrypted assessment payload.

    THE one place that reads a stored payload's risk fields, so every reader — the list
    endpoint, the physician report, any future egress — agrees. Rows written before item
    flags existed carry no ``flags`` key; **absent means "recompute", never "empty because
    safe"**. The answers are already in hand after
    decrypt, so recomputing costs nothing, and the alternative is a clinician reading a calm
    "none" for a take the app itself shows as "high".
    """
    flags = data.get("flags")
    band_severity = data.get("band_severity")
    severity = data.get("severity")
    if flags is not None:
        return severity, band_severity, list(flags)

    answers = {k: int(v) for k, v in (data.get("answers") or {}).items()}
    q = qcatalog.get(questionnaire_key)
    fired = qcatalog.fired_flags(q, answers) if q else ()
    # A pre-flag row's stored `severity` IS the band severity — no escalation existed.
    band_severity = band_severity if band_severity is not None else severity
    return (
        qcatalog.severity_with_flags(severity or band_severity, fired),  # never below the stored
        band_severity,
        [
            {
                "question_id": f.question_id,
                "severity": f.severity,
                "label": f.label,
                "advice": f.advice,
                "crisis": f.crisis,
            }
            for f in fired
        ],
    )


async def satisfied_assessment_days(
    session: AsyncSession,
    triples: set[tuple[uuid.UUID, str, datetime.date]],
    *,
    family_id: uuid.UUID | None = None,
) -> set[tuple[uuid.UUID, str, datetime.date]]:
    """Of the given ``(member_id, questionnaire_key, date)`` triples, the subset where an
    Assessment of that questionnaire already exists for that member with ``taken_on`` ==
    that date — i.e. the "re-take this questionnaire" reminder is "done" for the day
    (decoupled model; mirrors ``satisfied_sleep_days``). Keyed on the questionnaire so
    taking one instrument never satisfies a different one's reminder."""
    if not triples:
        return set()
    members = {m for m, _, _ in triples}
    days = {d for _, _, d in triples}
    # The stored values that mean each key: a self-keyed family's column holds a blind index,
    # so a caller holding the plain key (``family_id`` given) is matched through it. A key
    # that is already a blind index stands for itself.
    stored: dict[str, set[str]] = {}
    for key in {k for _, k, _ in triples}:
        values = (
            await index_lookup_values(session, family_id, "questionnaire_key", key)
            if family_id is not None and not is_blinded(key)
            else [key]
        )
        for value in values:
            stored.setdefault(value, set()).add(key)
    rows = (
        await session.execute(
            select(Assessment.member_id, Assessment.questionnaire_key, Assessment.taken_on)
            .where(
                Assessment.member_id.in_(members),
                Assessment.questionnaire_key.in_(stored),
                Assessment.taken_on.in_(days),
            )
            .distinct()
        )
    ).all()
    have = {(mid, key, day) for mid, value, day in rows for key in stored.get(value, ())}
    return {t for t in triples if t in have}
