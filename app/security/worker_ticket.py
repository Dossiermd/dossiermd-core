"""TNO v3 Scoped Worker Seal Tickets (`Pub_Worker_Epoch` X-Wing envelopes).

Eliminates standing vault unwrap authority in background workers (`malware-scan`, `doc-parse`,
`explain_record`, `export`, `propagation`, `share_refresh`, `reindex`):

1. **Per-File `FileDekTicket` (`malware-scan`, 15m TTL):**
   Carries ONLY the 32-byte `File_DEK` for ONE specific uploaded `Document` (`file_id` +
   `family_id` bound in X-Wing/AES-GCM AAD) — NEVER `DK_Standard` and NEVER `DK_Private`.
   Even `exclude_from_processing=True` private uploads pass post-storage ClamAV scanning
   (`scan_gate.py`) without ever exposing the family's private key to the worker!

2. **Least-Privilege `VaultBundleTicket` (`doc-parse`, `explain_record`, etc., 30m TTL):**
   Strips `dk_private = None` and `priv_vault_private_seed = None` for every AI/parse/share/RAG
   worker job (`allow_private=True` is permitted ONLY for `_PRIVATE_PURPOSES`:
   portable archives and a change of the family's keys).
   Tickets enforce a strict TTL, bounded retry count (`max_opens=3`), and explicit nonce burn
   on completion (`burn_worker_ticket`) so replayed queue payloads fail closed.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import struct
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.security.grant_context import current_request_redis, with_vault_bundle
from app.security.khs_client import get_khs_client
from app.security.opaque import b64u_decode, b64u_encode
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import (
    XWING_CT_LEN,
    XWingKeyPair,
    xwing_decaps,
    xwing_encaps,
    xwing_keygen_derand,
)

logger = logging.getLogger(__name__)

WORKER_EPOCH_TTL_SECONDS = 7200
FILE_SCAN_TICKET_TTL_SECONDS = 900  # 15 minutes
VAULT_TICKET_TTL_SECONDS = 1800  # 30 minutes
# A staged email is sealed to the CURRENT worker epoch key, which lives for two to four hours
# (``WORKER_EPOCH_TTL_SECONDS`` after the end of its bucket). The envelope must not outlive the
# only key that opens it, so it expires with the shortest life that key can have.
INBOUND_STAGING_TTL_SECONDS = WORKER_EPOCH_TTL_SECONDS
MAX_TICKET_OPENS = 3
_MIN_KHS_SYNC_INTERVAL_S = 5.0

_TICKET_VER_FILE_DEK = 0x11
_TICKET_VER_VAULT_BUNDLE = 0x12
_TICKET_VER_STAGING_BLOB = 0x13


class WorkerTicketError(Exception):
    """Invalid, expired, scope-mismatched, or burned worker seal ticket."""


class WorkerTicketStoreUnavailable(WorkerTicketError):
    """The ticket ledger (Redis) could not be reached. The ticket itself may be fine: a caller
    with a durable copy of it retries later instead of treating the job as unrunnable."""


class WorkerEpochUnavailable(WorkerTicketError):
    """No worker epoch key that a worker could open is available to seal to."""


def _service_backend() -> bool:
    from app.config import get_settings

    return get_settings().kms_backend.strip().lower() == "service"


def _unknown_kid_error() -> WorkerTicketError:
    if _service_backend():
        return WorkerTicketError("unknown or rotated worker epoch kid")
    return WorkerTicketError(
        "worker ticket was sealed by another process: with DM_KMS_BACKEND=local the worker "
        "epoch key never leaves the process that made it, so scoped worker tickets need "
        "DM_KMS_BACKEND=service (or one process running both the api and its jobs)"
    )


class WorkerEpochStore:
    """In-RAM `Pub_Worker_Epoch` / `Priv_Worker_Epoch` keyring (zero disk persistence)."""

    def __init__(self) -> None:
        self._root = os.urandom(32)
        self._keyring: dict[str, tuple[int, XWingKeyPair]] = {}
        self._pub_only: tuple[str, int, bytes] | None = None
        self._current_kid: str | None = None
        self._synced_bucket: int | None = None
        self._last_khs_sync_mono: float | None = None

    def _cooldown_active(self) -> bool:
        return (
            self._last_khs_sync_mono is not None
            and time.monotonic() - self._last_khs_sync_mono < _MIN_KHS_SYNC_INTERVAL_S
        )

    def _ensure_local(self, now: int) -> None:
        bucket = int(now // WORKER_EPOCH_TTL_SECONDS)
        for b in (bucket - 1, bucket):
            seed = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=f"local-worker-epoch:{b}".encode("ascii"),
            ).derive(self._root)
            kid = hashlib.sha256(b"worker-kid:" + seed).hexdigest()[:16]
            exp = (b + 2) * WORKER_EPOCH_TTL_SECONDS
            if kid not in self._keyring:
                self._keyring[kid] = (exp, xwing_keygen_derand(seed))
            if b == bucket:
                self._current_kid = kid
        for stale in [k for k, (exp, _) in self._keyring.items() if exp <= now]:
            _, kp = self._keyring.pop(stale)
            kp.zeroize()

    def current_public_key(self, *, now: int | None = None) -> tuple[str, bytes]:
        """The ``Pub_Worker_Epoch`` key to seal to.

        With the key service (``DM_KMS_BACKEND=service``) this is ONLY ever the key the key
        service published: a ticket sealed to a key made up in this process could be opened by
        no worker, and its job would be lost. With no current key it raises, so the caller
        fails and nothing is enqueued; call :func:`ensure_sealing_key` first to re-sync.

        With the ``local`` backend the key is this process's own (see ``_ensure_local``): a
        ticket can be opened only by the process that sealed it. That is what a single-process
        deployment and the test suite run (the inline dispatcher executes the job in the
        sealing process); a separate worker process cannot open such a ticket and says so.
        """
        ts = int(time.time()) if now is None else now
        if _service_backend():
            if self._pub_only is not None and self._pub_only[1] > ts + 60:
                return self._pub_only[0], self._pub_only[2]
            raise WorkerEpochUnavailable(
                "no current worker epoch key from the key service; nothing was sealed"
            )
        self._ensure_local(ts)
        assert self._current_kid is not None  # noqa: S101
        _, kp = self._keyring[self._current_kid]
        return self._current_kid, kp.public_key

    def keyring(
        self, *, now: int | None = None, required_kid: str | None = None
    ) -> dict[str, XWingKeyPair]:
        ts = int(time.time()) if now is None else now
        if not _service_backend():
            self._ensure_local(ts)
        return {kid: kp for kid, (exp, kp) in self._keyring.items() if exp > ts}

    async def sync_from_khs_for_worker(self, *, now: int | None = None) -> None:
        try:
            synced = await get_khs_client().sync_worker_epochs()
        except Exception:  # noqa: BLE001
            self._last_khs_sync_mono = time.monotonic()
            return
        if synced is None:
            return
        ts = int(time.time()) if now is None else now
        for kid, exp, kp in synced:
            prev = self._keyring.get(kid)
            if prev is not None and prev[1] is not kp:
                prev[1].zeroize()
            self._keyring[kid] = (exp, kp)
        for stale in [k for k, (exp, _) in self._keyring.items() if exp <= ts]:
            _, old_kp = self._keyring.pop(stale)
            old_kp.zeroize()
        self._current_kid = synced[0][0]
        self._pub_only = (synced[0][0], synced[0][1], synced[0][2].public_key)
        self._synced_bucket = int(ts // WORKER_EPOCH_TTL_SECONDS)

    async def sync_from_khs_for_api(self, *, now: int | None = None) -> None:
        try:
            pub = await get_khs_client().fetch_worker_public_epoch()
        except Exception:  # noqa: BLE001
            self._last_khs_sync_mono = time.monotonic()
            return
        if pub is not None:
            ts = int(time.time()) if now is None else now
            self._pub_only = pub
            self._synced_bucket = int(ts // WORKER_EPOCH_TTL_SECONDS)
        else:
            # Nothing published (yet): do not ask again on every request.
            self._last_khs_sync_mono = time.monotonic()

    async def ensure_synced(
        self,
        *,
        for_worker: bool | None = None,
        kid: str | None = None,
        now: int | None = None,
    ) -> None:
        """Refresh worker epoch keys from ``khs`` when ``kms_backend == 'service'`` and either
        the 2-hour bucket rotated or ``kid`` is unknown."""
        from app.config import get_settings

        s = get_settings()
        if s.kms_backend != "service":
            return
        ts = int(time.time()) if now is None else now
        bucket = int(ts // WORKER_EPOCH_TTL_SECONDS)
        is_worker = (
            for_worker if for_worker is not None else (s.db_role == "worker" or kid is not None)
        )
        if is_worker:
            kid_unknown = kid is not None and (
                kid not in self._keyring or self._keyring[kid][0] <= ts
            )
            if (self._synced_bucket != bucket or kid_unknown) and not self._cooldown_active():
                if kid_unknown:
                    self._last_khs_sync_mono = time.monotonic()
                await self.sync_from_khs_for_worker(now=ts)
        elif (
            self._pub_only is None or self._synced_bucket != bucket or self._pub_only[1] <= ts + 60
        ) and not self._cooldown_active():
            await self.sync_from_khs_for_api(now=ts)


WORKER_EPOCH_STORE = WorkerEpochStore()


async def ensure_synced(
    *,
    for_worker: bool | None = None,
    kid: str | None = None,
    now: int | None = None,
) -> None:
    await WORKER_EPOCH_STORE.ensure_synced(for_worker=for_worker, kid=kid, now=now)


def worker_process_ticket_problem() -> str | None:
    """What a freshly started WORKER process should say about its ability to open tickets.

    None when all is well. Called once at worker start-up, after the first key-service sync.
    """
    from app.config import get_settings

    if _service_backend():
        if WORKER_EPOCH_STORE._keyring:
            return None
        return (
            "worker epoch keys could not be fetched from the key service at start-up: no "
            "worker ticket can be opened until a sync succeeds (retried before each open)"
        )
    if get_settings().tno_mode != "enforce":
        return None
    return (
        "DM_KMS_BACKEND=local with a separate worker process: worker tickets are sealed to a "
        "key that exists only inside the api process, so this worker can open none of them "
        "and every keyed background job of a zero-standing-key family will end "
        "'ticket_unusable'. Run DM_KMS_BACKEND=service."
    )


async def ensure_sealing_key(*, now: int | None = None) -> None:
    """Make sure there is a worker epoch key to seal to BEFORE sealing.

    Re-syncs from the key service when the cached public epoch is missing, from an earlier
    bucket or about to expire, then raises :class:`WorkerEpochUnavailable` if there is still
    none, so the caller's request fails and no job is enqueued with an unopenable ticket.
    A no-op with the ``local`` backend.
    """
    await WORKER_EPOCH_STORE.ensure_synced(now=now)
    WORKER_EPOCH_STORE.current_public_key(now=now)


def _wire_kid(wire: bytes) -> str | None:
    try:
        return wire[1:17].decode("ascii", errors="strict") if len(wire) >= 17 else None
    except UnicodeDecodeError:
        return None


async def ensure_opening_key(ticket: str | bytes | None, *, now: int | None = None) -> None:
    """Before opening a ticket or staging envelope in a worker: fetch its epoch key from the
    key service if this process does not hold it yet (the api may have sealed to an epoch
    newer than the worker's last sync). A no-op with the ``local`` backend."""
    if not ticket or not _service_backend():
        return
    try:
        wire = b64u_decode(ticket) if isinstance(ticket, str) else bytes(ticket)
    except Exception:  # noqa: BLE001 - the open itself reports a malformed ticket
        return
    kid = _wire_kid(wire)
    if kid is not None:
        await WORKER_EPOCH_STORE.ensure_synced(for_worker=True, kid=kid, now=now)


_MAX_LEDGER_ENTRIES = 4096

# Process-local ticket consumption + burn ledger (paired with Redis INCR/DEL when Redis is present).
_LOCAL_TICKET_OPENS: dict[uuid.UUID, tuple[int, int]] = {}  # ticket_id -> (expires_at, count)
_BURNED_TICKETS: dict[uuid.UUID, int] = {}


def _prune_ledgers(now: int) -> None:
    for tid in [k for k, (exp, _) in _LOCAL_TICKET_OPENS.items() if exp <= now]:
        _LOCAL_TICKET_OPENS.pop(tid, None)
    while len(_LOCAL_TICKET_OPENS) >= _MAX_LEDGER_ENTRIES:
        _LOCAL_TICKET_OPENS.pop(next(iter(_LOCAL_TICKET_OPENS)), None)

    for tid in [k for k, exp in _BURNED_TICKETS.items() if exp <= now]:
        _BURNED_TICKETS.pop(tid, None)
    while len(_BURNED_TICKETS) >= _MAX_LEDGER_ENTRIES:
        _BURNED_TICKETS.pop(next(iter(_BURNED_TICKETS)), None)


def _consume_ticket_slot(
    ticket_id: uuid.UUID, expires_at: int, *, max_opens: int, now: int
) -> None:
    _prune_ledgers(now)
    if ticket_id in _BURNED_TICKETS:
        raise WorkerTicketError("worker ticket already burned")
    _, prev = _LOCAL_TICKET_OPENS.get(ticket_id, (expires_at, 0))
    if prev >= max_opens:
        raise WorkerTicketError("worker ticket retry budget exhausted")
    _LOCAL_TICKET_OPENS[ticket_id] = (expires_at, prev + 1)


async def consume_ticket_slot_async(
    redis: Any | None,
    ticket_id: uuid.UUID,
    max_opens: int = MAX_TICKET_OPENS,
    ttl: int = VAULT_TICKET_TTL_SECONDS,
    *,
    now: int | None = None,
    require_redis: bool = False,
) -> None:
    """Cluster-wide Redis-backed ticket slot admission (fails closed when Redis is unavailable)."""
    from app.config import get_settings

    ts = int(time.time()) if now is None else now
    eff_ttl = max(1, int(ttl))
    _prune_ledgers(ts)
    if ticket_id in _BURNED_TICKETS:
        raise WorkerTicketError("worker ticket already burned")
    r = redis if redis is not None else current_request_redis()
    must_use_redis = require_redis or get_settings().environment.lower() in (
        "production",
        "staging",
    )
    if r is None:
        if must_use_redis:
            raise WorkerTicketStoreUnavailable("redis unavailable for worker ticket admission")
        _consume_ticket_slot(ticket_id, ts + eff_ttl, max_opens=max_opens, now=ts)
        return
    if not (hasattr(r, "incr") and hasattr(r, "get")):
        raise WorkerTicketError("redis client missing required ticket operations")
    try:
        async with asyncio.timeout(1.5):
            if await r.get(f"wt_burned:{ticket_id}") is not None:
                raise WorkerTicketError("worker ticket already burned")
            count = int(await r.incr(f"wt_opens:{ticket_id}"))
            if count == 1 and hasattr(r, "expire"):
                await r.expire(f"wt_opens:{ticket_id}", eff_ttl)
            if count > max_opens:
                raise WorkerTicketError("worker ticket retry budget exhausted")
            return
    except WorkerTicketError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise WorkerTicketStoreUnavailable("redis unavailable for worker ticket admission") from exc


def burn_worker_ticket_id(ticket_id: uuid.UUID, *, expires_at: int | None = None) -> None:
    now = int(time.time())
    _prune_ledgers(now)
    _LOCAL_TICKET_OPENS.pop(ticket_id, None)
    _BURNED_TICKETS[ticket_id] = expires_at if expires_at is not None else now + 3600


async def burn_worker_ticket_id_async(
    redis: Any | None,
    ticket_id: uuid.UUID,
    *,
    ttl: int = 3600,
    expires_at: int | None = None,
    require_redis: bool = False,
) -> None:
    """Burn ``ticket_id`` via Redis ``SET NX`` (fails closed when Redis is unavailable)."""
    from app.config import get_settings

    now = int(time.time())
    burn_worker_ticket_id(ticket_id, expires_at=expires_at)
    eff_ttl = max(1, (expires_at - now) if expires_at is not None else int(ttl))
    r = redis if redis is not None else current_request_redis()
    must_use_redis = require_redis or get_settings().environment.lower() in (
        "production",
        "staging",
    )
    if r is None:
        if must_use_redis:
            raise WorkerTicketStoreUnavailable("redis unavailable for worker ticket burn")
        return
    if not hasattr(r, "set"):
        raise WorkerTicketError("redis client missing required ticket burn operation")
    try:
        async with asyncio.timeout(1.5):
            await r.set(f"wt_burned:{ticket_id}", "1", ex=eff_ttl, nx=True)
            if hasattr(r, "delete"):
                await r.delete(f"wt_opens:{ticket_id}")
    except WorkerTicketError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise WorkerTicketStoreUnavailable("redis unavailable for worker ticket burn") from exc


@dataclass
class OpenedFileDekTicket:
    ticket_id: uuid.UUID
    family_id: uuid.UUID
    file_id: uuid.UUID
    kind: str
    expires_at: int
    file_dek: bytearray

    def zeroize(self) -> None:
        for i in range(len(self.file_dek)):
            self.file_dek[i] = 0


def seal_file_dek_ticket(
    *,
    family_id: uuid.UUID,
    file_id: uuid.UUID,
    kind: str,
    file_dek: bytes | bytearray,
    ttl_seconds: int = FILE_SCAN_TICKET_TTL_SECONDS,
    now: int | None = None,
) -> str:
    """Seal ONLY a single file's 32-byte ``File_DEK`` for ``malware-scan`` (never vault keys)."""
    if len(file_dek) != 32:
        raise ValueError("file_dek must be 32 bytes")
    ts = int(time.time()) if now is None else now
    expires_at = ts + ttl_seconds
    ticket_id = uuid.uuid4()
    kid, pub_pk = WORKER_EPOCH_STORE.current_public_key(now=ts)
    ct, ss = xwing_encaps(pub_pk)
    aad = f"dm-worker-fdek-v1|{kid}|{ticket_id}|{kind}|{family_id}|{file_id}|{expires_at}".encode(
        "ascii"
    )
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-fdek-aead|" + aad
    ).derive(ss)
    nonce = os.urandom(12)
    enc = AESGCM(aead_key).encrypt(nonce, bytes(file_dek), aad)
    wire = (
        bytes([_TICKET_VER_FILE_DEK])
        + kid.encode("ascii")
        + ticket_id.bytes
        + struct.pack(">Q", expires_at)
        + ct
        + nonce
        + enc
    )
    return b64u_encode(wire)


def open_file_dek_ticket(
    ticket: str,
    *,
    expected_family_id: uuid.UUID,
    expected_file_id: uuid.UUID,
    expected_kind: str,
    max_opens: int = MAX_TICKET_OPENS,
    now: int | None = None,
) -> OpenedFileDekTicket:
    """Open and authenticate a per-file ``FileDekTicket`` inside the ``malware-scan`` worker."""
    ts = int(time.time()) if now is None else now
    try:
        raw = b64u_decode(ticket)
    except Exception as exc:  # noqa: BLE001
        raise WorkerTicketError("malformed file-dek ticket encoding") from exc
    min_len = 1 + 16 + 16 + 8 + XWING_CT_LEN + 12 + 32 + 16
    if len(raw) != min_len or raw[0] != _TICKET_VER_FILE_DEK:
        raise WorkerTicketError("invalid file-dek ticket framing")
    try:
        kid = raw[1:17].decode("ascii", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkerTicketError("invalid file-dek ticket kid") from exc
    ticket_id = uuid.UUID(bytes=raw[17:33])
    (expires_at,) = struct.unpack(">Q", raw[33:41])
    if ts > expires_at:
        raise WorkerTicketError("file-dek ticket expired")
    kp = WORKER_EPOCH_STORE.keyring(now=ts, required_kid=kid).get(kid)
    if kp is None:
        raise _unknown_kid_error()
    ct = raw[41 : 41 + XWING_CT_LEN]
    nonce = raw[41 + XWING_CT_LEN : 41 + XWING_CT_LEN + 12]
    enc = raw[41 + XWING_CT_LEN + 12 :]
    aad = (
        f"dm-worker-fdek-v1|{kid}|{ticket_id}|{expected_kind}|"
        f"{expected_family_id}|{expected_file_id}|{expires_at}"
    ).encode("ascii")
    ss = xwing_decaps(ct, kp)
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-fdek-aead|" + aad
    ).derive(ss)
    try:
        pt_buf = bytearray(AESGCM(aead_key).decrypt(nonce, enc, aad))
    except InvalidTag as exc:
        raise WorkerTicketError("file-dek ticket authentication failed") from exc
    try:
        _consume_ticket_slot(ticket_id, expires_at, max_opens=max_opens, now=ts)
    except Exception:
        pt_buf[:] = b"\x00" * len(pt_buf)
        raise
    return OpenedFileDekTicket(
        ticket_id=ticket_id,
        family_id=expected_family_id,
        file_id=expected_file_id,
        kind=expected_kind,
        expires_at=expires_at,
        file_dek=pt_buf,
    )


#: The jobs whose ticket may carry the private slot: an archive holds private entries, and a key
#: change re-encrypts them (one ticket for the keys in use, one for the new ones).
KEY_CHANGE_OLD = "key_change_old"
KEY_CHANGE_NEW = "key_change_new"
_PRIVATE_PURPOSES = frozenset({"export", KEY_CHANGE_OLD, KEY_CHANGE_NEW})


def seal_vault_ticket(
    bundle: VaultKeyBundle,
    *,
    purpose: str,
    resource_id: uuid.UUID | None = None,
    allow_private: bool = False,
    ttl_seconds: int = VAULT_TICKET_TTL_SECONDS,
    now: int | None = None,
) -> str:
    """Seal a scoped ``VaultKeyBundle`` for a background worker job.

    Enforces least-privilege by stripping ``dk_private`` and ``priv_vault_private_seed``
    unless ``allow_private=True`` AND the purpose is in ``_PRIVATE_PURPOSES``.
    """
    if allow_private and purpose not in _PRIVATE_PURPOSES:
        raise ValueError("allow_private is restricted to exports and key changes")
    ts = int(time.time()) if now is None else now
    expires_at = ts + ttl_seconds
    ticket_id = uuid.uuid4()
    kid, pub_pk = WORKER_EPOCH_STORE.current_public_key(now=ts)
    ct, ss = xwing_encaps(pub_pk)

    res_str = str(resource_id) if resource_id is not None else "*"
    aad_str = (
        f"dm-worker-vault-v1|{kid}|{ticket_id}|{purpose}|{bundle.family_id}|{res_str}|{expires_at}"
    )
    aad = aad_str.encode("ascii")
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-vault-aead|" + aad
    ).derive(ss)

    flags = 0
    parts = [bytes(bundle.dk_standard)]
    if allow_private and bundle.dk_private is not None:
        flags |= 0x01
        parts.append(bytes(bundle.dk_private))
    if bundle.priv_vault_seed is not None:
        flags |= 0x02
        parts.append(bytes(bundle.priv_vault_seed))
    if allow_private and bundle.priv_vault_private_seed is not None:
        flags |= 0x04
        parts.append(bytes(bundle.priv_vault_private_seed))

    header = bundle.family_id.bytes + struct.pack(">HB", bundle.key_epoch, flags)
    nonce = os.urandom(12)
    enc = AESGCM(aead_key).encrypt(nonce, header + b"".join(parts), aad)
    wire = (
        bytes([_TICKET_VER_VAULT_BUNDLE])
        + kid.encode("ascii")
        + ticket_id.bytes
        + struct.pack(">Q", expires_at)
        + ct
        + nonce
        + enc
    )
    return b64u_encode(wire)


def open_vault_ticket(
    ticket: str,
    *,
    expected_purpose: str,
    expected_family_id: uuid.UUID,
    expected_resource_id: uuid.UUID | None = None,
    max_opens: int = MAX_TICKET_OPENS,
    now: int | None = None,
    admit: bool = True,
) -> tuple[uuid.UUID, int, VaultKeyBundle]:
    """Open and authenticate a ``VaultBundleTicket`` -> ``(ticket_id, expires_at, bundle)``.

    ``admit=False`` leaves the open count to the caller (:func:`worker_vault_ticket` counts it
    in Redis, cluster-wide); otherwise it is counted in this process's ledger.
    """
    ts = int(time.time()) if now is None else now
    try:
        raw = b64u_decode(ticket)
    except Exception as exc:  # noqa: BLE001
        raise WorkerTicketError("malformed vault ticket encoding") from exc
    min_len = 1 + 16 + 16 + 8 + XWING_CT_LEN + 12 + 19 + 32 + 16
    if len(raw) < min_len or raw[0] != _TICKET_VER_VAULT_BUNDLE:
        raise WorkerTicketError("invalid vault ticket framing")
    try:
        kid = raw[1:17].decode("ascii", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkerTicketError("invalid vault ticket kid") from exc
    ticket_id = uuid.UUID(bytes=raw[17:33])
    (expires_at,) = struct.unpack(">Q", raw[33:41])
    if ts > expires_at:
        raise WorkerTicketError("vault ticket expired")
    kp = WORKER_EPOCH_STORE.keyring(now=ts, required_kid=kid).get(kid)
    if kp is None:
        raise _unknown_kid_error()
    ct = raw[41 : 41 + XWING_CT_LEN]
    nonce = raw[41 + XWING_CT_LEN : 41 + XWING_CT_LEN + 12]
    enc = raw[41 + XWING_CT_LEN + 12 :]

    res_str = str(expected_resource_id) if expected_resource_id is not None else "*"
    aad = (
        f"dm-worker-vault-v1|{kid}|{ticket_id}|{expected_purpose}|"
        f"{expected_family_id}|{res_str}|{expires_at}"
    ).encode("ascii")
    ss = xwing_decaps(ct, kp)
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-vault-aead|" + aad
    ).derive(ss)
    try:
        pt = AESGCM(aead_key).decrypt(nonce, enc, aad)
    except InvalidTag as exc:
        raise WorkerTicketError("vault ticket authentication failed") from exc

    if len(pt) < 19 + 32:
        raise WorkerTicketError("truncated vault ticket payload")
    fam_id = uuid.UUID(bytes=pt[:16])
    key_epoch, flags = struct.unpack(">HB", pt[16:19])
    if fam_id != expected_family_id:
        raise WorkerTicketError("vault ticket family mismatch")
    if flags & ~0x07:
        raise WorkerTicketError("unsupported vault ticket flags")
    if (flags & 0x05) and expected_purpose not in _PRIVATE_PURPOSES:
        raise WorkerTicketError("private keys restricted to exports and key changes")

    dk_std: bytearray | None = None
    dk_priv: bytearray | None = None
    pv_seed: bytearray | None = None
    pvp_seed: bytearray | None = None
    try:
        offset = 19
        if offset + 32 > len(pt):
            raise WorkerTicketError("truncated dk_standard in vault ticket")
        dk_std = bytearray(pt[offset : offset + 32])
        offset += 32
        if flags & 0x01:
            if offset + 32 > len(pt):
                raise WorkerTicketError("truncated dk_private in vault ticket")
            dk_priv = bytearray(pt[offset : offset + 32])
            offset += 32
        if flags & 0x02:
            if offset + 32 > len(pt):
                raise WorkerTicketError("truncated priv_vault_seed in vault ticket")
            pv_seed = bytearray(pt[offset : offset + 32])
            offset += 32
        if flags & 0x04:
            if offset + 32 > len(pt):
                raise WorkerTicketError("truncated priv_vault_private_seed in vault ticket")
            pvp_seed = bytearray(pt[offset : offset + 32])
            offset += 32
        if offset != len(pt):
            raise WorkerTicketError("unexpected trailing bytes in vault ticket")

        if admit:
            _consume_ticket_slot(ticket_id, expires_at, max_opens=max_opens, now=ts)
    except Exception:
        for buf in (dk_std, dk_priv, pv_seed, pvp_seed):
            if buf is not None:
                buf[:] = b"\x00" * len(buf)
        raise

    return (
        ticket_id,
        expires_at,
        VaultKeyBundle(
            family_id=fam_id,
            key_epoch=key_epoch,
            dk_standard=dk_std,
            dk_private=dk_priv,
            priv_vault_seed=pv_seed,
            priv_vault_private_seed=pvp_seed,
        ),
    )


@contextmanager
def with_worker_vault_ticket(
    ticket: str | None,
    *,
    purpose: str,
    family_id: uuid.UUID,
    resource_id: uuid.UUID | None = None,
    burn_on_success: bool = True,
) -> Iterator[bool]:
    """Bind ``ticket`` to ``GrantRequestContext`` for a worker job; zeroize after."""
    if not ticket:
        yield False
        return
    tid, exp, bundle = open_vault_ticket(
        ticket,
        expected_purpose=purpose,
        expected_family_id=family_id,
        expected_resource_id=resource_id,
    )
    succeeded = False
    with with_vault_bundle(bundle):
        yield True
        succeeded = True
    if succeeded and burn_on_success:
        burn_worker_ticket_id(tid, expires_at=exp)


@asynccontextmanager
async def worker_vault_ticket(
    ticket: str | None,
    *,
    purpose: str,
    family_id: uuid.UUID,
    resource_id: uuid.UUID | None = None,
    burn_on_success: bool = True,
    redis: Any | None = None,
    in_process: bool = False,
) -> AsyncIterator[bool]:
    """Bind ``ticket`` to the task for a worker job, counting and burning it cluster-wide.

    The open path for every job that receives its ticket through Redis or the database: the
    open is counted in Redis (``wt_opens:<id>``, at most ``MAX_TICKET_OPENS``) and a finished
    job burns the ticket there (``wt_burned:<id>``), so a second worker replaying the stored
    payload is refused. In production and staging a missing or failing Redis refuses the open
    (``consume_ticket_slot_async``); elsewhere the process ledger stands in.
    A Redis failure at the burn is logged, not raised: the open count and expiry then bound
    the ticket in other processes.

    ``in_process=True`` is for a ticket that never left this process (an inline follow-up run
    by the dispatcher that sealed it): its process ledger is the whole ledger.
    """
    if not ticket:
        yield False
        return
    await ensure_opening_key(ticket)
    tid, exp, bundle = open_vault_ticket(
        ticket,
        expected_purpose=purpose,
        expected_family_id=family_id,
        expected_resource_id=resource_id,
        admit=in_process,
    )
    if not in_process:
        try:
            await consume_ticket_slot_async(
                redis, tid, ttl=max(1, exp - int(time.time())), now=None
            )
        except BaseException:
            bundle.zeroize()
            raise
    with with_vault_bundle(bundle):
        yield True
    if burn_on_success:
        if in_process:
            burn_worker_ticket_id(tid, expires_at=exp)
        else:
            try:
                await burn_worker_ticket_id_async(redis, tid, expires_at=exp)
            except WorkerTicketError:
                # The work is done, so raising here would make the job run it again. This
                # process already refuses the ticket; elsewhere its open count and expiry
                # still bound it.
                logger.warning(
                    "worker ticket not burned after a finished job: purpose=%s family=%s",
                    purpose,
                    family_id,
                )


async def take_vault_ticket(
    ticket: str,
    *,
    purpose: str,
    family_id: uuid.UUID,
    resource_id: uuid.UUID,
    redis: Any | None,
    in_process: bool,
) -> VaultKeyBundle:
    """Open ``ticket`` and burn it at once, for a job that never runs twice. The caller owns the
    bundle and zeroizes it. ``redis`` and ``in_process`` are :func:`worker_vault_ticket`'s."""
    await ensure_opening_key(ticket)
    tid, exp, bundle = open_vault_ticket(
        ticket,
        expected_purpose=purpose,
        expected_family_id=family_id,
        expected_resource_id=resource_id,
        admit=in_process,
    )
    try:
        if in_process:
            burn_worker_ticket_id(tid, expires_at=exp)
        else:
            await consume_ticket_slot_async(
                redis, tid, ttl=max(1, exp - int(time.time())), now=None
            )
            await burn_worker_ticket_id_async(redis, tid, expires_at=exp)
    except BaseException:
        bundle.zeroize()
        raise
    return bundle


# Ephemeral Redis / in-RAM cache for pending scan, deferred-parse, and reindex tickets.
_LOCAL_SCAN_TICKETS: dict[str, tuple[int, str]] = {}


def _put_local_scan_ticket(key: str, expires_at: int, ticket: str, *, now: int) -> None:
    for k in [k for k, (exp, _) in _LOCAL_SCAN_TICKETS.items() if exp <= now]:
        _LOCAL_SCAN_TICKETS.pop(k, None)
    while len(_LOCAL_SCAN_TICKETS) >= _MAX_LEDGER_ENTRIES:
        _LOCAL_SCAN_TICKETS.pop(next(iter(_LOCAL_SCAN_TICKETS)), None)
    _LOCAL_SCAN_TICKETS[key] = (expires_at, ticket)


def stash_scan_ticket_sync(kind: str, file_id: uuid.UUID, ticket: str) -> None:
    now = int(time.time())
    _put_local_scan_ticket(
        f"scan_ticket:{kind}:{file_id}", now + FILE_SCAN_TICKET_TTL_SECONDS, ticket, now=now
    )


async def stash_scan_ticket(redis: Any | None, kind: str, file_id: uuid.UUID, ticket: str) -> None:
    stash_scan_ticket_sync(kind, file_id, ticket)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "set"):
        try:
            async with asyncio.timeout(1.5):
                await r.set(
                    f"scan_ticket:{kind}:{file_id}", ticket, ex=FILE_SCAN_TICKET_TTL_SECONDS
                )
        except Exception:  # noqa: BLE001, S110
            pass


async def fetch_scan_ticket(redis: Any | None, kind: str, file_id: uuid.UUID) -> str | None:
    key = f"scan_ticket:{kind}:{file_id}"
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "get"):
        try:
            async with asyncio.timeout(1.5):
                val = await r.get(key)
                if val is not None:
                    return val.decode("utf-8") if isinstance(val, bytes) else str(val)
        except Exception:  # noqa: BLE001, S110
            pass
    entry = _LOCAL_SCAN_TICKETS.get(key)
    if entry is None or entry[0] <= int(time.time()):
        _LOCAL_SCAN_TICKETS.pop(key, None)
        return None
    return entry[1]


async def clear_scan_ticket(redis: Any | None, kind: str, file_id: uuid.UUID) -> None:
    key = f"scan_ticket:{kind}:{file_id}"
    _LOCAL_SCAN_TICKETS.pop(key, None)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "delete"):
        try:
            async with asyncio.timeout(1.5):
                await r.delete(key)
        except Exception:  # noqa: BLE001, S110
            pass


async def stash_deferred_parse_ticket(
    redis: Any | None, document_id: uuid.UUID, ticket: str
) -> None:
    key = f"parse_ticket:{document_id}"
    now = int(time.time())
    _put_local_scan_ticket(key, now + VAULT_TICKET_TTL_SECONDS, ticket, now=now)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "set"):
        try:
            async with asyncio.timeout(1.5):
                await r.set(key, ticket, ex=VAULT_TICKET_TTL_SECONDS)
        except Exception:  # noqa: BLE001, S110
            pass


async def _pop_cached_ticket(redis: Any | None, key: str) -> str | None:
    r = redis if redis is not None else current_request_redis()
    if r is not None:
        try:
            async with asyncio.timeout(1.5):
                val = None
                if hasattr(r, "getdel"):
                    val = await r.getdel(key)
                elif hasattr(r, "get"):
                    val = await r.get(key)
                    if val is not None and hasattr(r, "delete"):
                        await r.delete(key)
                if val is not None:
                    _LOCAL_SCAN_TICKETS.pop(key, None)
                    return val.decode("utf-8") if isinstance(val, bytes) else str(val)
        except Exception as exc:  # noqa: BLE001
            raise WorkerTicketError("redis unavailable for single-use worker ticket pop") from exc
    entry = _LOCAL_SCAN_TICKETS.pop(key, None)
    if entry is None or entry[0] <= int(time.time()):
        return None
    return entry[1]


async def pop_deferred_parse_ticket(redis: Any | None, document_id: uuid.UUID) -> str | None:
    return await _pop_cached_ticket(redis, f"parse_ticket:{document_id}")


async def stash_reindex_ticket(redis: Any | None, family_id: uuid.UUID, ticket: str) -> None:
    key = f"reindex_ticket:{family_id}"
    now = int(time.time())
    _put_local_scan_ticket(key, now + VAULT_TICKET_TTL_SECONDS, ticket, now=now)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "set"):
        try:
            async with asyncio.timeout(1.5):
                await r.set(key, ticket, ex=VAULT_TICKET_TTL_SECONDS)
        except Exception:  # noqa: BLE001, S110
            pass


async def pop_reindex_ticket(redis: Any | None, family_id: uuid.UUID) -> str | None:
    return await _pop_cached_ticket(redis, f"reindex_ticket:{family_id}")


async def stash_job_ticket(
    redis: Any | None, purpose: str, resource_id: uuid.UUID, ticket: str
) -> None:
    key = f"worker_ticket:{purpose}:{resource_id}"
    now = int(time.time())
    _put_local_scan_ticket(key, now + VAULT_TICKET_TTL_SECONDS, ticket, now=now)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "set"):
        try:
            async with asyncio.timeout(1.5):
                await r.set(key, ticket, ex=VAULT_TICKET_TTL_SECONDS)
        except Exception:  # noqa: BLE001, S110
            pass


async def fetch_job_ticket(redis: Any | None, purpose: str, resource_id: uuid.UUID) -> str | None:
    key = f"worker_ticket:{purpose}:{resource_id}"
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "get"):
        try:
            async with asyncio.timeout(1.5):
                val = await r.get(key)
                if val is not None:
                    return val.decode("utf-8") if isinstance(val, bytes) else str(val)
        except Exception:  # noqa: BLE001, S110
            pass
    entry = _LOCAL_SCAN_TICKETS.get(key)
    if entry is None or entry[0] <= int(time.time()):
        _LOCAL_SCAN_TICKETS.pop(key, None)
        return None
    return entry[1]


async def clear_job_ticket(redis: Any | None, purpose: str, resource_id: uuid.UUID) -> None:
    key = f"worker_ticket:{purpose}:{resource_id}"
    _LOCAL_SCAN_TICKETS.pop(key, None)
    r = redis if redis is not None else current_request_redis()
    if r is not None and hasattr(r, "delete"):
        try:
            async with asyncio.timeout(1.5):
                await r.delete(key)
        except Exception:  # noqa: BLE001, S110
            pass


def seal_worker_staging_blob(
    *,
    family_id: uuid.UUID,
    message_id: uuid.UUID,
    data: bytes,
    ttl_seconds: int = INBOUND_STAGING_TTL_SECONDS,
    now: int | None = None,
) -> bytes:
    """Seal compressed inbound mail bytes under ``Pub_Worker_Epoch`` for transient processing."""
    ts = int(time.time()) if now is None else now
    expires_at = ts + ttl_seconds
    kid, pub_pk = WORKER_EPOCH_STORE.current_public_key(now=ts)
    ct, ss = xwing_encaps(pub_pk)
    aad = f"dm-worker-staging-v1|{kid}|{family_id}|{message_id}|{expires_at}".encode("ascii")
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-staging|" + aad
    ).derive(ss)
    nonce = os.urandom(12)
    enc = AESGCM(aead_key).encrypt(nonce, data, aad)
    return (
        bytes([_TICKET_VER_STAGING_BLOB])
        + kid.encode("ascii")
        + struct.pack(">Q", expires_at)
        + ct
        + nonce
        + enc
    )


def open_worker_staging_blob(
    blob: bytes,
    *,
    expected_family_id: uuid.UUID,
    expected_message_id: uuid.UUID,
    now: int | None = None,
) -> bytes:
    """Open a transient ``Pub_Worker_Epoch`` inbound mail staging envelope inside the worker."""
    ts = int(time.time()) if now is None else now
    min_len = 1 + 16 + 8 + XWING_CT_LEN + 12 + 16
    if len(blob) < min_len or blob[0] != _TICKET_VER_STAGING_BLOB:
        raise WorkerTicketError("invalid worker staging envelope")
    try:
        kid = blob[1:17].decode("ascii", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkerTicketError("invalid worker staging kid") from exc
    (expires_at,) = struct.unpack(">Q", blob[17:25])
    if ts > expires_at:
        raise WorkerTicketError("worker staging envelope expired")
    kp = WORKER_EPOCH_STORE.keyring(now=ts, required_kid=kid).get(kid)
    if kp is None:
        raise _unknown_kid_error()
    ct = blob[25 : 25 + XWING_CT_LEN]
    nonce = blob[25 + XWING_CT_LEN : 25 + XWING_CT_LEN + 12]
    enc = blob[25 + XWING_CT_LEN + 12 :]
    aad_str = f"dm-worker-staging-v1|{kid}|{expected_family_id}|{expected_message_id}|{expires_at}"
    aad = aad_str.encode("ascii")
    ss = xwing_decaps(ct, kp)
    aead_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-wt-staging|" + aad
    ).derive(ss)
    try:
        return AESGCM(aead_key).decrypt(nonce, enc, aad)
    except InvalidTag as exc:
        raise WorkerTicketError("worker staging envelope authentication failed") from exc


def reset_worker_tickets_for_tests() -> None:
    _LOCAL_TICKET_OPENS.clear()
    _BURNED_TICKETS.clear()
    _LOCAL_SCAN_TICKETS.clear()
    WORKER_EPOCH_STORE._last_khs_sync_mono = None
