"""TNO v3 Tier-0 clinical metadata blinding and encrypted filename / display_name helpers.

Critical invariant:
* Every hydrator restores decrypted values in memory via SQLAlchemy's
  :func:`sqlalchemy.orm.attributes.set_committed_value`, NEVER via plain attribute assignment,
  so subsequent ``await session.commit()`` calls NEVER flush decrypted plaintext back to SQL!
* On ``tno_v3`` vaults (``cipher.strict_versioned is True``), SQL stores only:
  - ``"h1:" + 32-hex HMAC`` (35 chars) for indexed clinical discriminators
    (``LabPanel.panel_type``, ``LabResult.analyte``, ``Immunization.vaccine_code``,
    ``Assessment.questionnaire_key``, ``CalendarEvent.questionnaire_key``,
    ``Measurement.custom_metric``)
  - ``""`` for ``FamilyMember.display_name`` (real name in ``display_name_ciphertext``)
  - ``"redacted.bin"`` / ``None`` for ``Document.filename`` / ``Document.display_name``
    (real JSON ``{"filename", "display_name"}`` in ``filename_ciphertext``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from collections.abc import Iterable
from typing import Any

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.models.audit import ActorType
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.security.envelope import (
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
)
from app.security.grant_context import (
    current_request_bearer,
    keyless_write_permitted,
    resolve_vault_bundle_for_family,
    vault_private_key_required_exception,
)
from app.security.principal import Principal

logger = logging.getLogger(__name__)

BLIND_PREFIX = "h1:"
REDACTED_FILENAME = "redacted.bin"


def is_blinded(value: str | None) -> bool:
    return bool(value and value.startswith(BLIND_PREFIX))


def _index_input(domain: str, value: str) -> str:
    """What the blind index is computed over. The index folds case, which is right for a code but
    not for a custom series name: "Ketones" and "ketones" can be two series (a device's name is
    kept as sent), and one token would mix them in charts, packed days and ranges. The hex form
    keeps the exact spelling through the folding."""
    if domain == "custom_metric":
        return value.strip().encode().hex()
    return value.strip().lower()


def blind_if_strict(cipher: FamilyCipher, domain: str, value: str) -> str:
    """Return a 35-char keyed HMAC blind index on ``tno_v3`` vaults, or ``value`` in compat."""
    if is_blinded(value):
        return value
    if not cipher.strict_versioned:
        return value
    norm = _index_input(domain, value)
    return f"{BLIND_PREFIX}{cipher.blind_index(domain, norm)[:32]}"


def candidate_index_tokens(cipher: FamilyCipher, domain: str, value: str) -> list[str]:
    """Return both raw and blinded lookup tokens so queries match across v3 and compat rows."""
    norm = _index_input(domain, value)
    blinded = f"{BLIND_PREFIX}{cipher.blind_index(domain, norm)[:32]}"
    out = [blinded]
    if value not in out:
        out.append(value)
    return out


async def is_tno_v3_family(session: AsyncSession, family_id: uuid.UUID) -> bool:
    mode = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
    )
    return mode == "tno_v3"


async def open_tno_grant_cipher(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal | None = None,
) -> FamilyCipher:
    """The family cipher for a metadata helper that cannot hold an ``async with`` block.

    A thin wrapper over the crypto boundary (``boundary.open_family_cipher_unscoped``, which
    states its lock rule): the same key resolution, transaction-bound lease and ``key_unwrap``
    audit row as ``open_family_cipher`` — there is no second path to a cipher. The caller must
    ``close()`` it and must not use it after a commit. Performs ZERO KMS network calls on a
    ``tno_v3`` family (safe inside ``bounded-db`` metadata routes) and raises ``HTTP 428``
    ``vault_locked`` / ``vault_grant_stale`` / ``vault_key_epoch_mismatch`` if the client has
    not unlocked or holds a stale key epoch.

    ``principal`` defaults to the request's own login (see :func:`_request_principal`); pass
    the route's principal where one is held.
    """
    from app.security.boundary import open_family_cipher_unscoped

    return await open_family_cipher_unscoped(
        session,
        family_id,
        principal if principal is not None else _request_principal(),
        reason="tno metadata",
    )


def _request_principal() -> Principal:
    """Who to attribute a metadata open to when the caller holds no principal: the login of the
    request's own access token, else a fixed system actor (API tokens, cookie sessions)."""
    import jwt

    from app.security.tokens import decode_token

    bearer = current_request_bearer()
    if bearer:
        with contextlib.suppress(jwt.PyJWTError):
            return Principal.user(str(decode_token(bearer, expected_type="access")["sub"]))
    return Principal(ActorType.system, "tno-metadata")


# --- Latching rows private ------------------------------------------------------
def private_latch_needs_key(family_id: uuid.UUID) -> bool:
    """Check BEFORE flagging rows of a ``tno_v3`` family private; raises when the key is missing.

    A row flagged ``exclude_from_processing`` must also sit in the private slot, or it stays
    readable with the standard key. So a request that can be asked for the private key is
    refused with 428 ``vault_private_key_required`` (or ``vault_locked`` with no keys at all)
    before the flag is written — the client retries with the private key, and the flag and
    the re-encryption land together or not at all. Returns True then.

    Returns False where no key can be asked for (a worker, the erasure sweep, a write-only
    token): the flag alone is written, as before, and
    :func:`open_private_latch_cipher` re-encrypts only if a private key happens to be bound.
    """
    if keyless_write_permitted():
        return False
    bundle = resolve_vault_bundle_for_family(family_id)
    try:
        if bundle.dk_private is None:
            raise vault_private_key_required_exception(family_id=family_id)
    finally:
        bundle.zeroize()
    return True


async def open_private_latch_cipher(
    session: AsyncSession, family_id: uuid.UUID, *, required: bool
) -> FamilyCipher | None:
    """The cipher that moves latched rows into the private slot (caller closes it).

    ``required`` is :func:`private_latch_needs_key`'s answer. When True a missing key raises
    its 428. When False a context without the private key gets None (flags only).
    """
    try:
        cipher = await open_tno_grant_cipher(session, family_id)
    except HTTPException:
        if required:
            raise
        return None
    if cipher._dk_private is None:
        cipher.close()
        if required:
            raise vault_private_key_required_exception(family_id=family_id)
        return None
    return cipher


# --- FamilyMember.display_name ------------------------------------------------
async def persist_and_mask_member_name(
    session: AsyncSession, cipher: FamilyCipher, member: FamilyMember, display_name: str
) -> None:
    """Flush redacted ``display_name = ''`` + ciphertext to SQL, then hydrate RAM."""
    clean = display_name.strip()
    if not cipher.strict_versioned:
        member.display_name = clean
        return
    member.display_name = ""
    await session.flush()
    member.display_name_ciphertext = cipher.encrypt_str(
        clean, context=member.aad_context("display_name_ciphertext")
    )
    await session.flush()
    set_committed_value(member, "display_name", clean)


def hydrate_member_names_with_cipher(cipher: FamilyCipher, member: FamilyMember) -> None:
    if not member.display_name_ciphertext:
        return
    with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
        name = cipher.decrypt_str(
            member.display_name_ciphertext, context=member.aad_context("display_name_ciphertext")
        )
        set_committed_value(member, "display_name", name)


async def hydrate_member_display_names(
    session: AsyncSession,
    family_id: uuid.UUID,
    members: Iterable[FamilyMember],
    *,
    skip_damaged: bool = False,
) -> None:
    """Decrypt ``display_name_ciphertext`` in-memory without dirtying ORM rows.

    ``skip_damaged`` leaves a name that fails its integrity check empty, for an answer that only
    labels something with it; a caller that copies the name on must let that fail."""
    from app.security.grant_context import is_blind_ingest_request

    if is_blind_ingest_request():
        return
    member_list = list(members)
    encrypted = [m for m in member_list if m.display_name_ciphertext]
    if not encrypted:
        return
    cipher = await open_tno_grant_cipher(session, family_id)
    try:
        for m in encrypted:
            assert m.display_name_ciphertext is not None  # noqa: S101
            try:
                name = cipher.decrypt_str(
                    m.display_name_ciphertext, context=m.aad_context("display_name_ciphertext")
                )
            except (PrivateSlotUnavailableError, KeyError):
                continue
            except InvalidTag:
                if not skip_damaged:
                    raise
                logger.warning("a person's name could not be opened: member=%s", m.id)
                continue
            set_committed_value(m, "display_name", name)
    finally:
        cipher.close()


# --- Document.filename & Document.display_name --------------------------------
async def persist_and_mask_document_names(
    session: AsyncSession,
    cipher: FamilyCipher,
    doc: Document,
    *,
    filename: str,
    display_name: str | None = None,
) -> None:
    """Encrypt ``filename`` + ``display_name`` on ``tno_v3`` vaults and redact SQL columns."""
    if not cipher.strict_versioned:
        doc.filename = filename
        doc.display_name = display_name
        return
    doc.filename = REDACTED_FILENAME
    doc.display_name = None
    await session.flush()
    blob = json.dumps({"filename": filename, "display_name": display_name}, separators=(",", ":"))
    doc.filename_ciphertext = cipher.encrypt_str(
        blob,
        context=doc.aad_context("filename_ciphertext"),
        private=bool(doc.exclude_from_processing),
    )
    await session.flush()
    set_committed_value(doc, "filename", filename)
    set_committed_value(doc, "display_name", display_name)


def hydrate_document_names_with_cipher(cipher: FamilyCipher, doc: Document) -> None:
    if not doc.filename_ciphertext:
        return
    raw = json.loads(
        cipher.decrypt_str(doc.filename_ciphertext, context=doc.aad_context("filename_ciphertext"))
    )
    set_committed_value(doc, "filename", str(raw.get("filename") or doc.filename))
    set_committed_value(doc, "display_name", raw.get("display_name"))


def hydrate_documents_with_cipher(cipher: FamilyCipher, docs: Iterable[Document]) -> list[Document]:
    """Restore each file's name in memory. Returns the files without the private ones this
    reader has no key for, which keep their stand-in name; a list shows only what is returned.

    A file sealed to an older private key stays, under its stand-in name: the reader holds the
    current private key, and could otherwise never open or delete it."""
    readable = []
    for doc in docs:
        with contextlib.suppress(PrivateSlotUnavailableError):
            with contextlib.suppress(LockedPrivateEpochError, KeyError):
                hydrate_document_names_with_cipher(cipher, doc)
            readable.append(doc)
    return readable


async def hydrate_document_names(
    session: AsyncSession, family_id: uuid.UUID, docs: Iterable[Document]
) -> list[Document]:
    """:func:`hydrate_documents_with_cipher` for a caller without an open cipher."""
    from app.models.document import ScanStatus
    from app.security.envelope import PrivateSlotUnavailableError
    from app.security.worker_ticket import (
        WorkerEpochUnavailable,
        ensure_sealing_key,
        seal_file_dek_ticket,
        stash_scan_ticket,
    )

    doc_list = list(docs)
    encrypted = [d for d in doc_list if d.filename_ciphertext]
    pending_scans = [
        d for d in doc_list if d.scan_status is ScanStatus.pending and d.wrapped_file_dek
    ]
    if pending_scans:
        # Re-arming a pending scan is opportunistic: with no worker epoch key there is nothing
        # to seal to, and the read itself must not fail for it.
        try:
            await ensure_sealing_key()
        except WorkerEpochUnavailable:
            pending_scans = []
    if not encrypted and not pending_scans:
        return doc_list
    cipher = await open_tno_grant_cipher(session, family_id)
    try:
        readable = hydrate_documents_with_cipher(cipher, doc_list)
        for d in pending_scans:
            assert d.wrapped_file_dek is not None  # noqa: S101
            with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
                fdek = cipher.unwrap_file_dek(d.wrapped_file_dek, doc_id=d.id)
                ticket = seal_file_dek_ticket(
                    family_id=family_id, file_id=d.id, kind="document", file_dek=fdek
                )
                await stash_scan_ticket(None, "document", d.id, ticket)
        return readable
    finally:
        cipher.close()


# --- custom_metric on ranges, favourites and chart notes ------------------------
# ``MetricRange`` and ``MeasurementAnnotation`` name their series by the custom metric name,
# which can be as revealing as a diagnosis ("HIV viral load"). On a ``tno_v3`` vault the
# column holds the same keyed blind index as ``Measurement.custom_metric`` (so uniqueness and
# lookups by name still work without a key) and the name itself rides
# ``custom_metric_ciphertext``; reads hydrate the column in memory, so the rest of the code
# sees the name.
def seal_custom_metric_with_cipher(cipher: FamilyCipher, row: Any, name: str | None) -> None:
    """Set ``row``'s series name: blinded + encrypted on a v3 vault, plain otherwise. The
    caller flushes, then :func:`show_custom_metric` puts the name back in memory."""
    row.custom_metric_ciphertext = None
    if name is None or not cipher.strict_versioned:
        row.custom_metric = name
        return
    if row.id is None:
        row.id = uuid.uuid4()
    row.custom_metric = blind_if_strict(cipher, "custom_metric", name)
    row.custom_metric_ciphertext = cipher.encrypt_str(
        name, context=row.aad_context("custom_metric_ciphertext")
    )


def show_custom_metric(row: Any, name: str | None) -> None:
    """Put the series name back in memory after a flush, without dirtying the row."""
    set_committed_value(row, "custom_metric", name)


def hydrate_custom_metric_with_cipher(cipher: FamilyCipher, row: Any) -> None:
    blob = row.custom_metric_ciphertext
    if not blob:
        return
    with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
        name = cipher.decrypt_str(blob, context=row.aad_context("custom_metric_ciphertext"))
        set_committed_value(row, "custom_metric", name)


async def hydrate_custom_metrics(
    session: AsyncSession, family_id: uuid.UUID, rows: Iterable[Any]
) -> None:
    """Decrypt each row's ``custom_metric_ciphertext`` into ``custom_metric`` in memory."""
    encrypted = [r for r in rows if r.custom_metric_ciphertext]
    if not encrypted:
        return
    cipher = await open_tno_grant_cipher(session, family_id)
    try:
        for r in encrypted:
            hydrate_custom_metric_with_cipher(cipher, r)
    finally:
        cipher.close()


def custom_metric_values_with_cipher(cipher: FamilyCipher, name: str) -> list[str]:
    """:func:`custom_metric_lookup_values` for a caller that holds the family cipher."""
    return index_values_with_cipher(cipher, "custom_metric", name)


def index_values_with_cipher(cipher: FamilyCipher, domain: str, value: str) -> list[str]:
    """:func:`index_lookup_values` for a caller that holds the family cipher."""
    if not cipher.strict_versioned:
        return [value]
    return candidate_index_tokens(cipher, domain, value)


async def custom_metric_lookup_values(
    session: AsyncSession, family_id: uuid.UUID, name: str
) -> list[str]:
    """The stored values that mean ``name``: the blind index on a v3 vault, else the name."""
    return await index_lookup_values(session, family_id, "custom_metric", name)


async def index_lookup_values(
    session: AsyncSession, family_id: uuid.UUID, domain: str, value: str
) -> list[str]:
    """The stored values of a blinded column that mean ``value``: its blind index (and the
    value itself) on a v3 vault, else the value. A query on a blinded column with the plain
    value finds nothing."""
    if not await is_tno_v3_family(session, family_id):
        return [value]
    cipher = await open_tno_grant_cipher(session, family_id)
    try:
        return candidate_index_tokens(cipher, domain, value)
    finally:
        cipher.close()


async def seal_custom_metric(
    session: AsyncSession, family_id: uuid.UUID, row: Any, name: str | None
) -> None:
    """:func:`seal_custom_metric_with_cipher` for a route that holds no cipher."""
    if name is None or not await is_tno_v3_family(session, family_id):
        row.custom_metric_ciphertext = None
        row.custom_metric = name
        return
    cipher = await open_tno_grant_cipher(session, family_id)
    try:
        seal_custom_metric_with_cipher(cipher, row, name)
    finally:
        cipher.close()
