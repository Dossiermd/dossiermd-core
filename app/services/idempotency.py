"""Idempotent replay for the offline write queue and for the
user-facing form creates.

Every keyed create reserves its key BEFORE writing anything, in the resource's own
transaction (see app/api/exercise.py ``log_workout``)::

    reservation = await reserve_idempotent(
        session, request, current.user.id, queue_endpoint("workout", family_id)
    )
    if isinstance(reservation, JSONResponse):
        return reservation  # the replay: {id, idempotent_replay}
    ...create...
    if reservation is not None:
        reservation.resource_id = row.id
    await session.commit()  # the resource and its receipt land together, or neither does

Both are no-ops when the request carries no (valid) ``Idempotency-Key`` header, so
behaviour without the header is unchanged. The unique reservation serializes concurrent
requests. The measurement, dose, sleep and supplement-intake creates used to write their
receipt only AFTER their own commit, and a client that abandoned a slow original (the
Android 6 s quick-log deadline) and replayed it at once created twice while the original
was still running: the replay found no receipt yet. For a per-(person, day) UPSERT the
receipt is also what stops a late replay re-applying a stale body over an edit made in
between. No decrypted request or response content is stored.

A form create (a person, a record, a medication, …) calls ``reserve`` instead, which
hands back ``Replayed`` rather than a response: a form's caller consumes the full
response body (``setQueryData``, ``created.id``), so the endpoint re-reads the resource
through its normal read path and answers with its own ``response_model``. A form whose
re-created row is harmless also passes ``resource``, its model: when the first attempt's row
has since been deleted, the stale receipt is dropped and the create runs again under the same
key. The kinds that keep replaying (a 404 for a deleted row) are listed, each with its reason,
in ``tests/test_idempotency_deleted_resource.py``.

A replay follows two rules:

* **What answers first.** Authorization always comes first: the login, its role, the feature
  flag and access to the family. An offline-queue create (``reserve_idempotent``) then answers
  the replay BEFORE it checks the person, the medication or anything else in the body: the
  entry did land, so the phone must be able to drop it from its queue even when that person
  was deleted since. A form create (``reserve``) checks the person first, because it answers
  with the whole resource. ``supplement`` is in both registries and follows the form rule.
* **Whose create it is.** Every replay compares the person (or the item, such as the
  medication) the request names with the one on the stored row, and a difference is a 409
  that returns nothing of the stored row. A queue row that is gone names nobody, so it is
  acknowledged. An invitation also compares its email and role, and a document upload its
  files' names and sizes. Other edited fields are not compared: the first attempt stands. Kinds
  that skip the person, each with its reason, are in ``tests/test_idempotency_subject.py``.

The patient MCP's writes (``reserve_key``) have their own rule, in ``app/mcp_patient/writes.py``.

Every discriminator is ``queue_endpoint(kind, family_id)`` or ``form_endpoint(kind,
family_id)`` — the kind plus the unit it was written to. The kind decides RETENTION
(``QUEUE_KINDS`` gets the long window, ``QUEUE_RETENTION_DAYS``; form kinds keep the
ordinary seven days); the family makes a key replayed against the wrong unit a 409
instead of a receipt whose id lives somewhere else.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models.base import UUIDPrimaryKey
from app.models.idempotency import IdempotencyKey
from app.models.intake import IntakeSubmitReceipt
from app.security.rls import grant_session_rls_family

# Same grammar as device ids: client-minted opaque tokens (UUIDs pass).
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# How long an offline-queue receipt is kept (see prune_idempotency_keys). A year, against
# seven days for everything else: long enough for the cases the queue has to survive, short
# enough that the table stops growing. The client mints the key BEFORE the first attempt and
# sends it on the ONLINE call too (Android DossierMDRepository.quickLog), so a receipt is
# written for EVERY quick-log — not only the replayed ones — and an unbounded window means a
# row per quick-log forever.
QUEUE_RETENTION_DAYS = 365

# The kinds the mobile offline queue replays. Their receipts keep
# the QUEUE_RETENTION_DAYS window; anything else keeps the seven-day one.
QUEUE_KINDS: frozenset[str] = frozenset(
    {
        "measurement",
        "dose",
        "sleep_entry",
        "supplement_intake",
        "supplement",
        "workout",
        "food_entry",
        "meal_preset_log",
        "daily_checkin",
        "stand_test",
        "episode",
        "newborn_log",
        "pregnancy_log",
        "intimacy_log",
        "cycle_log",
        "journal_entry",
        # The patient MCP's writes: an assistant retries a confirm
        # with the same key, as the offline queue does.
        "mcp_measurement",
        "mcp_dose",
        "mcp_event",
    }
)


def queue_endpoint(kind: str, family_id: uuid.UUID) -> str:
    """The discriminator for one durable-queue write: ``<kind>:<family hex>``.

    Family-scoped so a key replayed against another unit is the 409 a client bug
    deserves. At most 50 characters (``supplement_intake:``), which is what migration
    0158 widened ``IdempotencyKey.endpoint`` to hold. An unregistered kind raises
    rather than quietly writing a receipt the prune would expire in a week.
    """
    if kind not in QUEUE_KINDS:
        raise ValueError(f"{kind!r} is not an offline-queue kind (see QUEUE_KINDS)")
    return f"{kind}:{family_id.hex}"


# User-facing form creates. Supplement intentionally belongs to both registries: the
# original form key also survives native queue replay. Other forms keep seven days.
FORM_KINDS: frozenset[str] = frozenset(
    {
        "member",
        "record",
        "supplement",
        "relationship",
        "event",
        "event_resolve",
        "treatment_cycle",
        "lab_panel",
        "immunization",
        "document",
        "hub",
        "intake_local",
        "voice_apply",
        "voice_apply_batch",
        "invitation",
        "report_schedule",
        "assessment",
        "care_provider",
        "insurance_policy",
        "insurance_claim",
        "medical_expense",
        "genetic_variant",
        "pregnancy",
        "annotation",
        "food_catalog",
        "food_entry_batch",
        "meal_preset",
        "exercise_catalog",
        "routine",
        "workout_plan",
        "supp_catalog",
        "report_template",
        "routine_copy",
        "collection",
        "meal_photo",
        "route_import",
        "supply_stock",
        "supplement_edit",
        "mcp_token",
    }
)


def form_endpoint(kind: str, family_id: uuid.UUID) -> str:
    """The discriminator for one form create: ``<kind>:<family hex>``, like
    ``queue_endpoint``. At most 48 characters (``treatment_cycle:``). An unregistered kind
    raises, so a new form cannot quietly share a kind — and a key — with another."""
    if kind not in FORM_KINDS:
        raise ValueError(f"{kind!r} is not a form kind (see FORM_KINDS)")
    return f"{kind}:{family_id.hex}"


def has_idempotency_key(request: Request) -> bool:
    """A well-formed ``Idempotency-Key`` is present (a keyed intake submit may be a
    replay of the submit that exhausted its link)."""
    return _header_key(request) is not None


def _header_key(request: Request) -> str | None:
    raw = request.headers.get("idempotency-key", "").strip()
    return raw if _KEY_RE.fullmatch(raw) else None


@dataclass(frozen=True)
class Replayed:
    """A key that was already used for this create: what the first attempt made."""

    resource_id: uuid.UUID
    status_code: int


# The created row's columns that say whose entry it is, and the value this request names for each:
# ``{DoseLog.member_id: req.member_id}``.
Subject = Mapping[InstrumentedAttribute[Any], object]


async def _refuse_other_subject(
    session: AsyncSession, replayed: Replayed, endpoint: str, subject: Subject
) -> None:
    """409 when a replayed key names another person (or item) than the row it made. A row that
    is gone names nobody, so there is nothing to refuse."""
    # A row hidden by row-level security would read as gone (see ``_resource_deleted``).
    await grant_session_rls_family(session, uuid.UUID(endpoint.rsplit(":", 1)[1]))
    columns = list(subject)
    stored = (
        await session.execute(select(*columns).where(columns[0].class_.id == replayed.resource_id))
    ).one_or_none()
    if stored is not None and tuple(stored) != tuple(subject.values()):
        what = "person" if all(c.key.endswith("member_id") for c in columns) else "item"
        raise HTTPException(status.HTTP_409_CONFLICT, f"Idempotency-Key reused for another {what}")


async def _receipt(
    session: AsyncSession, request: Request, user_id: uuid.UUID, endpoint: str
) -> IdempotencyKey | None:
    """The receipt a replayed key left behind, or None to proceed with the create.

    Receipts are body-free — the response shapes carry decrypted values that must not be
    stored (module doc) — so a replay can say only which resource the key made."""
    key = _header_key(request)
    if key is None:
        return None
    return await receipt_for(session, key, user_id, endpoint)


async def receipt_for(
    session: AsyncSession, key: str, user_id: uuid.UUID, endpoint: str
) -> IdempotencyKey | None:
    """The receipt this key already left for ``endpoint``, or None. A key that made something
    else is 409."""
    row = (
        await session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.endpoint != endpoint and row.endpoint != endpoint.split(":", 1)[0]:
        # Transitional: a receipt written before the discriminator became
        # family-scoped stores the BARE kind, and 0158 could only scope the ones whose
        # resource row still existed — one whose reading was deleted, or compacted into a
        # MeasurementChunk (which removes it from `measurements`), keeps its bare name. A
        # queue entry replayed after the deploy would otherwise meet a 409, which the
        # Android client turns into a permanent "Needs review" row for an entry that
        # already landed. The comparison is against the kind part EXACTLY, never a prefix,
        # or a `dose` receipt would answer for a future `dose_something`. A bare row cannot
        # say which unit it was written to, so this trades that check away for exactly the
        # pre-0158 rows — which expire on the ordinary seven-day window below.
        raise HTTPException(
            status.HTTP_409_CONFLICT, "idempotency key already used for a different request"
        )
    return row


async def _resource_deleted(
    session: AsyncSession, row: IdempotencyKey, endpoint: str, resource: type[UUIDPrimaryKey] | None
) -> bool:
    """Whether the row a receipt names no longer exists at all. A row the caller may not see
    (another person's, one under erasure) still exists, so it keeps replaying."""
    if resource is None:
        return False
    # A row hidden by row-level security would read as deleted. The caller is already
    # authorized for this endpoint's family (see ``reserve``).
    await grant_session_rls_family(session, uuid.UUID(endpoint.rsplit(":", 1)[1]))
    found = await session.scalar(select(resource.id).where(resource.id == row.resource_id))
    return found is None


async def reserve(
    session: AsyncSession,
    request: Request,
    user_id: uuid.UUID,
    endpoint: str,
    *,
    status_code: int = status.HTTP_201_CREATED,
    resource: type[UUIDPrimaryKey] | None = None,
    subject: Subject | None = None,
) -> IdempotencyKey | Replayed | None:
    """Reserve a key BEFORE creating anything, in the resource's own transaction.

    None: no key, create as usual. ``Replayed``: the key already made something, so answer
    with that and create nothing. An ``IdempotencyKey``: the reservation; set its
    ``resource_id`` to the new row's id, then commit the resource and receipt together.

    The caller must check authorization first and call this before any writes.
    PostgreSQL's unique constraint serializes concurrent callers across API workers. The
    losing PostgreSQL reservation rolls back its savepoint before creating a resource and
    reads the winner's receipt. The outer transaction and authorization locks stay intact,
    but every ORM object the request loaded is expired, as a rollback would, so a caller
    that builds its replay answer afterwards reads the user id it needs BEFORE calling.
    A failed create rolls back its uncommitted reservation too. ``status_code`` is what the replay
    answers with — a PUT upsert passes 200. ``resource`` is the created row's model: a
    receipt whose row was deleted since is dropped, and the key reserved afresh. ``subject``
    names whose create this is: a replay for another person is a 409.
    """
    key = _header_key(request)
    if key is None:
        return None
    reservation = await _reserve(session, key, user_id, endpoint, status_code, resource)
    if subject is not None and isinstance(reservation, Replayed):
        await _refuse_other_subject(session, reservation, endpoint, subject)
    return reservation


async def reserve_key(
    session: AsyncSession,
    user_id: uuid.UUID,
    endpoint: str,
    key: str,
    *,
    status_code: int = status.HTTP_201_CREATED,
) -> IdempotencyKey | Replayed:
    """``reserve`` for a caller whose key arrives outside the ``Idempotency-Key`` header (an
    MCP tool argument). Same receipt, same replay and conflict rules; a malformed key is a
    caller bug, so it raises ``ValueError`` rather than creating without one."""
    if not _KEY_RE.fullmatch(key):
        raise ValueError("idempotency key must match [A-Za-z0-9_-]{8,64}")
    return await _reserve(session, key, user_id, endpoint, status_code)


async def _reserve(
    session: AsyncSession,
    key: str,
    user_id: uuid.UUID,
    endpoint: str,
    status_code: int,
    resource: type[UUIDPrimaryKey] | None = None,
) -> IdempotencyKey | Replayed:
    row = await receipt_for(session, key, user_id, endpoint)
    if row is not None:
        if not await _resource_deleted(session, row, endpoint, resource):
            return Replayed(row.resource_id, row.response_status)
        # By its own id: a concurrent retry that already replaced it keeps its new receipt,
        # and the insert below then replays that one.
        await session.execute(delete(IdempotencyKey).where(IdempotencyKey.id == row.id))
    reservation = IdempotencyKey(
        user_id=user_id,
        key=key,
        endpoint=endpoint,
        resource_id=uuid.uuid4(),
        response_status=status_code,
    )
    use_savepoint = session.bind is not None and session.bind.dialect.name == "postgresql"
    try:
        # Authorization may already hold a family advisory transaction lock. A full
        # rollback would release it and let a stale replay mutate a schedule after a cut.
        if use_savepoint:
            async with session.begin_nested():
                session.add(reservation)
                await session.flush()
        else:
            # SQLite's legacy driver can RELEASE an outermost savepoint as a commit.
            # It has no advisory locks, so retain its original reservation transaction.
            session.add(reservation)
            await session.flush()
    except IntegrityError:
        if use_savepoint:
            # A savepoint rollback, unlike the full one, leaves the rows this request loaded
            # before the winner committed unexpired, so the replay would answer with that
            # stale state (a living reminder's pre-roll day). Expire them like a rollback does.
            session.expire_all()
        else:
            await session.rollback()
        row = await receipt_for(session, key, user_id, endpoint)
        if row is None:
            raise  # A different integrity failure must not be mistaken for a replay.
        return Replayed(row.resource_id, row.response_status)
    return reservation


async def reserve_idempotent(
    session: AsyncSession,
    request: Request,
    user_id: uuid.UUID,
    endpoint: str,
    *,
    subject: Subject,
    status_code: int = status.HTTP_201_CREATED,
) -> IdempotencyKey | JSONResponse | None:
    """``reserve`` for the offline-queue kinds: a replay answers with the minimal
    ``{id, idempotent_replay}`` body the replay worker reads — it needs "applied, here's
    the id", nothing more.

    Call it straight after the authorization checks and before every check on the body: a
    refusal after it rolls the reservation back. The caller must already hold the family lock
    (``require_locked_family_member``): the receipt locks the login's row, which a family cut
    also locks while it holds the family lock."""
    reservation = await reserve(
        session, request, user_id, endpoint, status_code=status_code, subject=subject
    )
    if isinstance(reservation, Replayed):
        return JSONResponse(
            {"id": str(reservation.resource_id), "idempotent_replay": True},
            status_code=reservation.status_code,
        )
    return reservation


async def receipt_exists(
    session: AsyncSession,
    request: Request,
    user_id: uuid.UUID,
    endpoint: str,
    *,
    resource: type[UUIDPrimaryKey] | None = None,
) -> bool:
    """Whether this request's key already left a receipt for ``endpoint`` (a replay), read
    without reserving. A route that spends a budget before ``reserve`` uses it to skip that
    spend on a replay; ``reserve`` still decides, under the route's own locks. A receipt is
    the caller's own, so this grants nothing to anyone else. Pass the ``resource`` the route
    passes to ``reserve``, so a create that runs again spends its budget again."""
    row = await _receipt(session, request, user_id, endpoint)
    return row is not None and not await _resource_deleted(session, row, endpoint, resource)


async def public_intake_receipt_exists(
    session: AsyncSession, request: Request, link_id: uuid.UUID
) -> bool:
    """Whether this request's key already has a receipt on this link. Read before any
    password, KDF or rate-limit work, so an exhausted link with an unknown key answers
    exactly like an unknown token."""
    key = _header_key(request)
    return key is not None and await session.get(IntakeSubmitReceipt, (link_id, key)) is not None


async def reserve_public_intake(
    session: AsyncSession, request: Request, link_id: uuid.UUID
) -> bool | None:
    """Reserve under the validated link's row lock, after its family's crypto lock.

    The transaction owner commits this body-free receipt with the pending submission.
    """
    key = _header_key(request)
    if key is None:
        return None
    if await session.get(IntakeSubmitReceipt, (link_id, key)) is not None:
        return False
    session.add(IntakeSubmitReceipt(link_id=link_id, key=key))
    await session.flush()
    return True


async def prune_idempotency_keys(session: AsyncSession, *, older_than_days: int = 7) -> int:
    """Expire receipts on two windows: ``QUEUE_RETENTION_DAYS`` for the durable-queue
    kinds, ``older_than_days`` for everything else.

    The mobile queue has no expiry — a holiday, a hospital stay or travel with no data
    can leave an entry queued for months — so a queue receipt that expires first IS the
    duplicate row it exists to prevent, and for a per-day upsert it is worse: the late
    replay re-applies a stale body over an edit made in between. Hence a year rather
    than a week. It is a BOUND, not free retention: every quick-log writes a receipt
    (see QUEUE_RETENTION_DAYS), so "keep them until account deletion" was an unbounded
    row per quick-log — thousands a year for one active tracker — to protect a queue
    entry that in practice replays within hours.

    The short window covers the form creates (``FORM_KINDS`` — a form's key lives only as long
    as the open form) and receipts that carry a BARE kind, written before an earlier migration
    made the discriminators family-scoped. A kind in both registries keeps the long window.

    One statement per window, each on an index of its own (``IdempotencyKey.__table_args__``).
    The first has no kind in it, because nothing outlives a year: a receipt of a kind that is
    no longer registered goes then too, not after a week.
    """
    import datetime

    now = datetime.datetime.now(tz=datetime.UTC)
    cutoff = now - datetime.timedelta(days=older_than_days)
    queue_cutoff = now - datetime.timedelta(days=QUEUE_RETENTION_DAYS)
    # LIKE reads "_" as a wildcard, so the kind's own underscores are escaped.
    is_form = or_(
        *[
            IdempotencyKey.endpoint.like(kind.replace("_", r"\_") + ":%", escape="\\")
            for kind in sorted(FORM_KINDS - QUEUE_KINDS)
        ]
    )
    pruned = 0
    for expired in (
        delete(IdempotencyKey).where(IdempotencyKey.created_at < queue_cutoff),
        delete(IdempotencyKey).where(is_form, IdempotencyKey.created_at < cutoff),
        # Literal SQL: a bound pattern would not match the partial index's predicate.
        delete(IdempotencyKey).where(
            text("endpoint NOT LIKE '%:%'"), IdempotencyKey.created_at < cutoff
        ),
        delete(IntakeSubmitReceipt).where(IntakeSubmitReceipt.created_at < cutoff),
    ):
        result = await session.execute(expired)
        pruned += int(getattr(result, "rowcount", 0) or 0)
    await session.commit()
    return pruned
