"""Health-history intake service — the ONE place that turns submitted answers into
structured chart data, plus the capability-link lifecycle.

``apply_intake`` routes each answered domain to its **canonical creator** (one
concept, one home): demographics → the FamilyMember; conditions / procedures /
immunizations / family history → ``records.create_record``; medications → a
``Supplement`` with ``kind="medication"``; allergies/intolerances →
``create_record`` allergy/intolerance; an embedded scored screener → an
``Assessment`` via the assessment service. It never reimplements record creation,
supplement handling, or questionnaire scoring.

The link helpers mirror ``share_link`` / ``report_share``: tokens are stored hashed
(``hash_token``), passwords are a default-on Argon2id second factor
(``generate_share_password`` / ``hash_share_password_async`` / ``check_share_password``), and a
link is inert once revoked or past ``expires_at`` (cap ``MAX_DAYS``).
"""

from __future__ import annotations

import datetime
import json
import secrets
import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.family import BiologicalSex, FamilyMember
from app.models.intake import (
    INTAKE_LINK_DEFAULT_MAX_USES,
    INTAKE_LINK_MAX_USES_CEILING,
    INTAKE_PENDING_CAP,
    IntakeLink,
    IntakeSubmission,
)
from app.models.record import InheritancePattern, RecordType
from app.models.supplement import FREQUENCIES
from app.models.user import User
from app.schemas import SupplementCreate
from app.schemas.intake_admission import (
    INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE,
    INTAKE_PENDING_LIMIT_MESSAGE,
    IntakeAdmissionDetail,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.assessment import create_assessment
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.integration_authority import subject_live
from app.services.life_dates import life_date_errors
from app.services.records import (
    active_duplicate_condition_id,
    create_record,
    normalise_record_code_system,
)
from app.services.share_link import (
    current_capability,
    hash_token,
    link_unavailable,
    prepared_hash,
)
from app.services.supplement import (
    RegimenDoseInvalid,
    account_day,
    create_supplement,
    validate_regimen_dose,
)

# The unauthenticated public write path attributes its crypto-boundary access to THIS
# worker principal — never a user (the submitter has no account).
INTAKE_LINK_PRINCIPAL = Principal.worker("intake-link")
MAX_DAYS = 365


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


class IntakeAdmissionRefusal(Exception):
    """A typed, source-free refusal. Deliberately NOT a ``ValueError``: the apply
    adapter maps ``ValueError`` to 409 "already processed", which must stay distinct."""

    def __init__(self, *, status_code: int, detail: IntakeAdmissionDetail) -> None:
        super().__init__(detail.code)
        self.status_code = status_code
        self.detail = detail


def pending_limit_refusal() -> IntakeAdmissionRefusal:
    return IntakeAdmissionRefusal(
        status_code=409,
        detail=IntakeAdmissionDetail(
            code="intake_pending_limit", message=INTAKE_PENDING_LIMIT_MESSAGE
        ),
    )


def answers_unprocessable() -> IntakeAdmissionRefusal:
    return IntakeAdmissionRefusal(
        status_code=422,
        detail=IntakeAdmissionDetail(
            code="intake_answers_unprocessable", message=INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE
        ),
    )


def link_exhausted(link: IntakeLink) -> bool:
    return link.use_count >= link.max_uses


# --- capability link lifecycle (mint / resolve / list) ----------------------------


async def mint_intake_link(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    expires_in_days: int,
    created_by_user_id: uuid.UUID,
    principal: Principal,
    password: str | None = None,
    password_hash: str | None = None,
    max_uses: int = INTAKE_LINK_DEFAULT_MAX_USES,
) -> tuple[IntakeLink, str]:
    """Mint an intake link for one person. Returns ``(link, raw_token)`` — only the
    token *hash* is stored; the raw token is shown to the creator once. When a password
    is given, its Argon2id hash is stored as a required second factor. A locked
    caller passes a prepared ``password_hash``; a raw ``password`` is hashed here only
    from an unlocked transaction, never both. ``max_uses`` (1..100) is checked first, before
    any password work, token or write — direct callers included."""
    if type(max_uses) is not int or not 1 <= max_uses <= INTAKE_LINK_MAX_USES_CEILING:
        raise ValueError("max_uses must be an integer from 1 to 100")
    password_hash = await prepared_hash(
        session, family_id=family_id, password=password, password_hash=password_hash
    )
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await require_target_policy(
        session,
        PolicyActor(created_by_user_id),
        family_id,
        None,
        PolicyAction("mint", "intake_link"),
    )
    if not await subject_live(session, family_id=family_id, member_id=member_id):
        raise link_unavailable()
    days = max(1, min(expires_in_days, MAX_DAYS))
    raw_token = secrets.token_urlsafe(32)
    link = IntakeLink(
        family_id=family_id,
        member_id=member_id,
        token_hash=hash_token(raw_token),  # store the hash; raw returned once
        password_hash=password_hash,
        expires_at=_now() + datetime.timedelta(days=days),
        created_by_user_id=created_by_user_id,
        max_uses=max_uses,
        use_count=0,
    )
    session.add(link)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.intake_link_create,
        family_id=family_id,
        resource=str(member_id),
        reason=f"intake link, {days}d",
    )
    return link, raw_token


async def resolve_active_intake(
    session: AsyncSession, token: str, *, for_update: bool = False, allow_exhausted: bool = False
) -> IntakeLink | None:
    """Return the link iff it exists, isn't revoked, and hasn't expired. The lookup
    hashes the presented token to match the stored hash (never a raw-token compare).
    ``allow_exhausted`` is for the keyed submit only: its replay receipt is looked up
    before an exhausted link is refused (``intake_submit_action``)."""
    link = await _unexpired_intake_row(
        session, IntakeLink.token_hash == hash_token(token), for_update=for_update
    )
    if link is None:
        return None
    return await current_intake_link(session, link, allow_exhausted=allow_exhausted)


async def resolve_active_intake_by_reference(
    session: AsyncSession,
    *,
    link_id: uuid.UUID,
    token_hash: str,
    for_update: bool = False,
    allow_exhausted: bool = False,
) -> IntakeLink | None:
    """A capability handle's twin: the stored row must still carry the opened hash."""
    link = await _unexpired_intake_row(
        session,
        IntakeLink.id == link_id,
        IntakeLink.token_hash == token_hash,
        for_update=for_update,
    )
    if link is None:
        return None
    return await current_intake_link(session, link, allow_exhausted=allow_exhausted)


async def _unexpired_intake_row(
    session: AsyncSession, *conditions: ColumnElement[bool], for_update: bool
) -> IntakeLink | None:
    stmt = (
        select(IntakeLink)
        .where(*conditions)
        .execution_options(autoflush=False, populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    link = (await session.execute(stmt)).scalar_one_or_none()
    if link is None or link.revoked_at is not None:
        return None
    expires = link.expires_at
    # SQLite (tests) drops tzinfo; normalise to UTC before comparing.
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.UTC)
    if expires <= _now():
        return None
    return link


async def current_intake_link(
    session: AsyncSession, link: IntakeLink, *, allow_exhausted: bool = False
) -> IntakeLink | None:
    """The link's fresh row iff it can still accept a submission. An exhausted link reads
    exactly like an unknown, expired or revoked one (meta, form and submit), while the
    authenticated link list still shows it so it can be replaced deliberately."""
    current = await current_capability(session, link, feature=None, dataset="intake_link")
    if (
        current is None
        or (link_exhausted(current) and not allow_exhausted)
        or not await subject_live(session, family_id=current.family_id, member_id=current.member_id)
    ):
        return None
    return current


async def list_intake_links(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> list[IntakeLink]:
    return list(
        (
            await session.execute(
                select(IntakeLink)
                .where(IntakeLink.family_id == family_id, IntakeLink.member_id == member_id)
                .order_by(IntakeLink.created_at.desc())
            )
        ).scalars()
    )


# --- submissions (create / summarise / apply) -------------------------------------


async def assert_pending_intake_capacity(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Refuse a new pending submission once the family already has ``INTAKE_PENDING_CAP``.
    Call it under the family transaction lock: the probe reads at most 100 pending ids
    through ``ix_intake_submissions_pending_admission`` (no count of the whole table, no
    counter column). Only people still reviewable hold a slot."""
    held = (
        await session.execute(
            select(IntakeSubmission.id)
            .where(
                IntakeSubmission.family_id == family_id,
                IntakeSubmission.status == "pending",
                IntakeSubmission.member_id.in_(live_intake_members(family_id)),
            )
            .limit(INTAKE_PENDING_CAP)
        )
    ).all()
    if len(held) >= INTAKE_PENDING_CAP:
        raise pending_limit_refusal()


async def _store_submission(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    answers: dict[str, Any],
    source: str,
    principal: Principal,
) -> IntakeSubmission:
    """Encrypt and add one PENDING row (AAD-bound to its id). Admission only — call it from
    an admitted service function holding the family lock, never directly. The lock is taken
    again here (re-entrant) so the row is never flushed outside it."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    sub = IntakeSubmission(
        family_id=family_id,
        member_id=member_id,
        status="pending",
        source=source,
        answers_ciphertext=b"",
    )
    session.add(sub)
    await session.flush()  # assign id for AAD binding
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, open_public_family_cipher
    from app.security.grant_context import peek_vault_bundle_for_family

    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
    )
    unlocked = peek_vault_bundle_for_family(family_id)
    if unlocked is not None:
        unlocked.zeroize()
    if custody == CUSTODY_TNO_V3 and unlocked is None:
        # A public-link submitter is an outsider: its own small pending-batch allowance, so
        # submissions can never use up the one the family's devices and connectors sync with.
        async with open_public_family_cipher(
            session, family_id, member_id=member_id, outsider=source == "link"
        ) as pub_cipher:
            sub.answers_ciphertext = pub_cipher.encrypt_str(
                json.dumps(answers), context=sub.aad_context("answers_ciphertext")
            )
    else:
        async with open_family_cipher(
            session, family_id, principal, reason="store intake submission"
        ) as cipher:
            sub.answers_ciphertext = cipher.encrypt_str(
                json.dumps(answers), context=sub.aad_context("answers_ciphertext")
            )
    await session.flush()
    return sub


def _user_actor(principal: Principal) -> PolicyActor:
    if principal.actor_type != ActorType.user:
        raise PermissionError("intake submissions need an authenticated user")
    return PolicyActor(uuid.UUID(principal.actor_id))


async def create_and_apply_submission(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    answers: dict[str, Any],
    principal: Principal,
) -> IntakeSubmission:
    """The local wizard: store and apply in ONE locked transaction. No pending row is ever
    committed, so this path takes no pending slot and is not refused at the cap."""
    actor = _user_actor(principal)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await require_target_policy(
        session, actor, family_id, None, PolicyAction("read", "intake_submissions")
    )
    sub = await _store_submission(
        session,
        family_id=family_id,
        member_id=member_id,
        answers=answers,
        source="local",
        principal=principal,
    )
    await apply_submission(session, submission=sub, principal=principal)
    return sub


async def submit_intake_link(
    session: AsyncSession,
    *,
    link_id: uuid.UUID,
    family_id: uuid.UUID,
    expected_password_hash: str | None,
    answers: dict[str, Any],
    principal: Principal,
) -> IntakeSubmission:
    """Admit one public submission. Order, all in the caller's transaction:
    family lock -> the link row ``FOR UPDATE`` (fresh) -> current creator/person authority,
    expiry, revocation, use limit and the password the caller verified -> pending cap ->
    charge one use -> store -> audit. Commits nothing: a failure anywhere after the charge
    rolls back the use, the row and the audit together. An unusable link (including one
    exhausted while this request waited) is the ordinary unavailable 404; the KDF never runs
    here."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    row = await session.scalar(
        select(IntakeLink)
        .where(IntakeLink.id == link_id, IntakeLink.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True, autoflush=False)
    )
    link = await current_intake_link(session, row) if row is not None else None
    if link is None or link.password_hash != expected_password_hash:
        raise link_unavailable()
    await assert_pending_intake_capacity(session, family_id)
    link.use_count += 1
    link.last_used_at = _now()
    sub = await _store_submission(
        session,
        family_id=family_id,
        member_id=link.member_id,
        answers=answers,
        source="link",
        principal=principal,
    )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.intake_link_submit,
        family_id=family_id,
        resource=str(link.member_id),
        reason=str(link.id),
    )
    return sub


async def load_reviewable_submission(
    session: AsyncSession, family_id: uuid.UUID, submission_id: uuid.UUID
) -> IntakeSubmission | None:
    """The submission's fresh row, locked, scoped to the path family. Callers hold the
    family lock first, so apply/reject/admission serialize on one order."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    return await session.scalar(
        select(IntakeSubmission)
        .where(IntakeSubmission.id == submission_id, IntakeSubmission.family_id == family_id)
        # The answers are selected only after the caller's size preflight.
        .options(defer(IntakeSubmission.answers_ciphertext))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def decrypt_answers(cipher: FamilyCipher, sub: IntakeSubmission) -> dict:
    if not sub.answers_ciphertext:
        return {}
    data = json.loads(
        cipher.decrypt_str(sub.answers_ciphertext, context=sub.aad_context("answers_ciphertext"))
    )
    return data if isinstance(data, dict) else {}


def live_intake_members(family_id: uuid.UUID) -> Select[uuid.UUID]:
    """Metadata filter shared by live and archive reads, before answer materialization."""
    from app.models.erasure import ErasureRequest

    return select(FamilyMember.id).where(
        FamilyMember.family_id == family_id,
        FamilyMember.erasure_requested_at.is_(None),
        ~select(ErasureRequest.id)
        .where(
            ErasureRequest.scope == "person",
            ErasureRequest.target_member_id == FamilyMember.id,
            ErasureRequest.completed_at.is_(None),
        )
        .exists(),
    )


def summarize_answers(answers: dict) -> dict[str, int]:
    """Non-decrypting counts for the review UI (how many of each domain were submitted)."""
    demo = answers.get("demographics") or {}
    return {
        "demographics": 1 if any(v not in (None, "") for v in demo.values()) else 0,
        "conditions": len(answers.get("conditions") or []),
        "medications": len(answers.get("medications") or []),
        "allergies": len(answers.get("allergies") or []),
        "procedures": len(answers.get("procedures") or []),
        "family_history": len(answers.get("family_history") or []),
        "immunizations": len(answers.get("immunizations") or []),
        "screeners": len(answers.get("screeners") or []),
    }


# (answers key, label keys, list cap) for the three coded domains. The caps are the
# request schema's; a legacy payload beyond them cannot be applied without dropping data.
_CODED_DOMAINS: tuple[tuple[str, tuple[str, ...], int], ...] = (
    ("conditions", ("label", "display"), 200),
    ("allergies", ("substance", "label", "display", "reaction", "severity", "type"), 100),
    ("family_history", ("condition", "label", "display", "relative"), 200),
)
_TEXT_MAX = 200
_CODE_MAX = 40


def _bounded_text(value: object, limit: int = _TEXT_MAX) -> bool:
    return value is None or (isinstance(value, str) and len(value) <= limit)


def normalise_intake_answers_for_application(answers: dict[str, Any]) -> dict[str, Any]:
    """Bounded, in-memory normalisation of the three coded domains before ``apply_intake``
    builds records. An unknown, non-string or over-long ``code_system`` becomes
    uncoded (system and code dropped) while the submitted label/display stay. A list or item
    that cannot be applied without silently losing data (over the list cap, a non-object
    item, an over-long or non-text label) refuses with ``intake_answers_unprocessable`` —
    never sliced or coerced, and never quoting the value. The saved ciphertext is untouched;
    detail and export keep the original answers."""
    out = dict(answers)
    for key, text_keys, cap in _CODED_DOMAINS:
        items = answers.get(key)
        if items is None:
            continue
        if not isinstance(items, list) or len(items) > cap:
            raise answers_unprocessable()
        normalised: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                raise answers_unprocessable()
            if not all(_bounded_text(item.get(k)) for k in text_keys):
                raise answers_unprocessable()
            copy = dict(item)
            system = normalise_record_code_system(item.get("code_system"))
            if system is None:
                copy["code_system"] = None
                copy["code"] = None
            elif not _bounded_text(item.get("code"), _CODE_MAX):
                raise answers_unprocessable()
            normalised.append(copy)
        out[key] = normalised
    return out


def _parse_date(value: object) -> datetime.date | None:
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _parse_record_year(value: object) -> int | None:
    """A questionnaire year (1850–2200) as a YEAR, never a fabricated January 1.
    Anything else is no date, as before: an intake is never refused for a stray year."""
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is not int or not 1850 <= value <= 2200:
        return None
    return value


def _coding(item: dict[str, Any], fallback: str) -> tuple[str | None, str | None, str | None]:
    """The answer's coded concept for the shared writer: both a system and a code, else the
    explicit free-text triad. A public answer's partial coding stays free text, as it always
    did, rather than refusing the whole submission."""
    from app.services.records import CODE_MAX_LENGTH, CODE_SYSTEMS, DISPLAY_MAX_LENGTH

    system, code = item.get("code_system"), item.get("code")
    # An unknown system, or a code too long to re-import, from a public answer is free text.
    if (
        system in CODE_SYSTEMS
        and isinstance(code, str)
        and code.strip()
        and len(code) <= CODE_MAX_LENGTH
    ):
        display = item.get("display")
        shown = display if isinstance(display, str) and display.strip() else fallback
        return system, code, shown[:DISPLAY_MAX_LENGTH]
    return None, None, None


def _uncoded_display(
    coding: tuple[str | None, str | None, str | None], item: dict[str, Any]
) -> str | None:
    """An answer that ends up uncoded keeps its submitted display (when it differs
    from the title, the shared writer stores it encrypted with no code)."""
    if coding[0] is not None:
        return None
    display = item.get("display")
    return display if isinstance(display, str) and display.strip() else None


def _clean_details(*pairs: tuple[str, object]) -> dict[str, str]:
    """A Tier-1 details dict from (key, value) pairs, dropping blanks + coercing to str."""
    out: dict[str, str] = {}
    for key, value in pairs:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            out[key] = text
    return out


async def apply_intake(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    answers: dict,
    principal: Principal,
    now: datetime.datetime | None = None,
) -> dict[str, int]:
    """Turn a submission's answers into structured chart data, routing each domain to
    its canonical creator. Returns per-domain counts of what was created. Best-effort
    per item: a malformed screener/date is skipped rather than failing the whole apply.
    The caller owns the status guard (idempotency) — see ``apply_submission``."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    now = now or datetime.datetime.now(datetime.UTC)
    member = await session.get(FamilyMember, member_id, populate_existing=True)
    if member is None or member.family_id != family_id:
        raise LookupError("member no longer exists")

    created: dict[str, int] = {
        "demographics": 0,
        "conditions": 0,
        "medications": 0,
        "allergies": 0,
        "procedures": 0,
        "family_history": 0,
        "immunizations": 0,
        "screeners": 0,
    }

    # --- demographics → the FamilyMember (Tier-0; no boundary needed) ---
    demo = answers.get("demographics") or {}
    previous_age = (member.birth_date, member.birth_year)
    changed = False
    sex = demo.get("sex")
    if isinstance(sex, str) and sex in {s.value for s in BiologicalSex}:
        member.sex = BiologicalSex(sex)
        changed = True
    bdate = _parse_date(demo.get("birth_date"))
    byear = demo.get("birth_year")
    new_year: int | None = None
    if bdate is not None:
        new_year = bdate.year
    elif isinstance(byear, int) and byear >= 1850:
        new_year = byear
    # An impossible birth is left out like any other malformed answer. Only the answer itself
    # is judged: a bad date already on the person is not its fault.
    if new_year is not None and not any(
        error["loc"][1] != "deceased_on"
        for error in life_date_errors(
            birth_year=new_year,
            birth_date=bdate,
            is_deceased=member.is_deceased,
            deceased_on=member.deceased_on,
            deceased_on_approximate=member.deceased_on_approximate,
            changed={"birth_date", "birth_year"},
        )
    ):
        member.birth_date = bdate or member.birth_date
        member.birth_year = new_year
        changed = True
    blood = demo.get("blood_type")
    if isinstance(blood, str) and blood.strip():
        member.blood_type = blood.strip()[:8]
        changed = True
    from app.services.claim_grants import revoke_claim_grants_after_age_change

    await revoke_claim_grants_after_age_change(session, member, previous_age)
    if changed:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.member_update,
            family_id=family_id,
            resource=str(member_id),
            reason="intake demographics",
        )
        created["demographics"] = 1

    # --- conditions → create_record(condition) with coded concept ---
    for cond in answers.get("conditions") or []:
        if not isinstance(cond, dict):
            continue
        label = (cond.get("label") or cond.get("display") or "").strip()
        if not label:
            continue
        # A condition the person already has active is merged into, not added again.
        if await active_duplicate_condition_id(
            session,
            family_id=family_id,
            member_id=member_id,
            principal=principal,
            title=label,
            code_system=cond.get("code_system"),
            code=cond.get("code"),
        ):
            continue
        await create_record(
            session,
            family_id=family_id,
            member_id=member_id,
            record_type=RecordType.condition,
            title=label,
            principal=principal,
            code_system=(coding := _coding(cond, label))[0],
            code=coding[1],
            code_display=coding[2],
            uncoded_display=_uncoded_display(coding, cond),
        )
        created["conditions"] += 1

    # --- allergies/intolerances → create_record(allergy|intolerance) + details ---
    for allergy in answers.get("allergies") or []:
        if not isinstance(allergy, dict):
            continue
        substance = (allergy.get("substance") or allergy.get("label") or "").strip()
        if not substance:
            continue
        rtype = (
            RecordType.intolerance if allergy.get("type") == "intolerance" else RecordType.allergy
        )
        await create_record(
            session,
            family_id=family_id,
            member_id=member_id,
            record_type=rtype,
            title=substance,
            principal=principal,
            code_system=(coding := _coding(allergy, substance))[0],
            code=coding[1],
            code_display=coding[2],
            uncoded_display=_uncoded_display(coding, allergy),
            details=_clean_details(
                ("reaction", allergy.get("reaction")), ("severity", allergy.get("severity"))
            ),
        )
        created["allergies"] += 1

    # --- surgeries/procedures → create_record(procedure) + approx year + facility ---
    for proc in answers.get("procedures") or []:
        if not isinstance(proc, dict):
            continue
        name = (proc.get("name") or "").strip()
        if not name:
            continue
        year = _parse_record_year(proc.get("year"))
        await create_record(
            session,
            family_id=family_id,
            member_id=member_id,
            record_type=RecordType.procedure,
            title=name,
            principal=principal,
            # A year is a year, not an approximate January 1.
            date_precision="year" if year is not None else "unknown",
            occurred_year=year,
            details=_clean_details(("facility", proc.get("facility"))),
        )
        created["procedures"] += 1

    # --- immunizations → create_record(immunization) + date ---
    for imm in answers.get("immunizations") or []:
        if not isinstance(imm, dict):
            continue
        vaccine = (imm.get("vaccine") or imm.get("name") or "").strip()
        if not vaccine:
            continue
        await create_record(
            session,
            family_id=family_id,
            member_id=member_id,
            record_type=RecordType.immunization,
            title=vaccine,
            principal=principal,
            occurred_on=_parse_date(imm.get("date")),
        )
        created["immunizations"] += 1

    # --- family history → create_record(family_history) + hereditary flag ---
    for fh in answers.get("family_history") or []:
        if not isinstance(fh, dict):
            continue
        condition = (fh.get("condition") or fh.get("label") or "").strip()
        if not condition:
            continue
        pattern_val = fh.get("inheritance_pattern")
        pattern = (
            InheritancePattern(pattern_val)
            if isinstance(pattern_val, str) and pattern_val in {p.value for p in InheritancePattern}
            else None
        )
        relative = (fh.get("relative") or "").strip()
        await create_record(
            session,
            family_id=family_id,
            member_id=member_id,
            record_type=RecordType.family_history,
            title=condition,
            body=f"Reported in: {relative}" if relative else None,
            principal=principal,
            is_hereditary=bool(fh.get("hereditary")),
            inheritance_pattern=pattern,
            code_system=(coding := _coding(fh, condition))[0],
            code=coding[1],
            code_display=coding[2],
            uncoded_display=_uncoded_display(coding, fh),
            details=_clean_details(("relative", relative)),
        )
        created["family_history"] += 1

    # --- medications → Supplement(kind="medication") ---
    applier = (
        await session.get(User, uuid.UUID(principal.actor_id))
        if principal.actor_type == ActorType.user
        else None
    )
    today = account_day(applier.timezone if applier else None, now)
    for med in answers.get("medications") or []:
        if not isinstance(med, dict):
            continue
        name = (med.get("name") or "").strip()
        if not name:
            continue
        freq = med.get("frequency")
        frequency = freq if isinstance(freq, str) and freq in FREQUENCIES else "as_needed"
        dose = med.get("dose")
        try:
            dose_val = float(dose) if dose is not None else None
        except (TypeError, ValueError, OverflowError):
            raise RegimenDoseInvalid() from None
        dose_val, dose_unit = validate_regimen_dose(dose_val, med.get("dose_unit"))
        req = SupplementCreate(
            member_id=member_id,
            kind="medication",
            name=name[:160],
            dose=dose_val,
            dose_unit=dose_unit,
            route=(med.get("route") or None),
            frequency=frequency,
        )
        await create_supplement(
            session,
            family_id=family_id,
            req=req,
            principal=principal,
            today=today,
            now=now,
            disclosure="automated",
        )
        created["medications"] += 1

    # --- embedded scored screeners → Assessment (scoring stays server-side) ---
    for sc in answers.get("screeners") or []:
        if not isinstance(sc, dict):
            continue
        key = sc.get("key")
        sc_answers = sc.get("answers")
        if not isinstance(key, str) or not isinstance(sc_answers, dict) or not sc_answers:
            continue
        try:
            await create_assessment(
                session,
                family_id=family_id,
                member_id=member_id,
                questionnaire_key=key,
                taken_on=datetime.date.today(),
                answers={k: int(v) for k, v in sc_answers.items()},
                principal=principal,
            )
        except (ValueError, TypeError):
            # Unknown/incomplete/invalid screener answers — skip it, don't fail the
            # whole intake (scoring is validated in the assessment service).
            continue
        created["screeners"] += 1

    return created


async def apply_submission(
    session: AsyncSession, *, submission: IntakeSubmission, principal: Principal
) -> dict[str, int]:
    """Idempotently apply a PENDING submission: decrypt its answers through one boundary
    open, route them via ``apply_intake``, then mark it applied. Raises ``ValueError`` if
    it isn't pending (already applied/rejected) and ``LookupError`` if the person is gone."""
    await acquire_family_crypto_lock(session, submission.family_id, blocking=True)
    await require_target_policy(
        session,
        PolicyActor(
            uuid.UUID(principal.actor_id) if principal.actor_type == ActorType.user else None
        ),
        submission.family_id,
        None,
        PolicyAction("read", "intake_submissions"),
    )
    if (
        await session.scalar(
            live_intake_members(submission.family_id).where(FamilyMember.id == submission.member_id)
        )
        is None
    ):
        raise LookupError("member no longer exists")
    if submission.status != "pending":
        raise ValueError("submission already processed")
    async with open_family_cipher(
        session, submission.family_id, principal, reason="apply intake submission"
    ) as cipher:
        answers = decrypt_answers(cipher, submission)
    # The saved answers stay exactly as submitted; only this in-memory copy is normalised.
    answers = normalise_intake_answers_for_application(answers)
    summary = await apply_intake(
        session,
        family_id=submission.family_id,
        member_id=submission.member_id,
        answers=answers,
        principal=principal,
    )
    submission.status = "applied"
    submission.applied_at = _now()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.intake_submission_apply,
        family_id=submission.family_id,
        resource=str(submission.id),
        reason=str(submission.member_id),
    )
    return summary
