"""ASGI request context and RAM epoch keyring for ``X-Vault-Grant`` and worker tickets.

Stamps ``received_at`` as soon as HTTP headers arrive (before streaming slow multipart
uploads) and exposes task-local key bundles to :func:`app.security.boundary.open_family_cipher`
without modifying the signatures of the 293 service call sites.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, status
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.security.vault_grant import (
    SignedGrantEpoch,
    StaleVaultGrantError,
    VaultGrantError,
    open_vault_grant,
    sign_grant_epoch,
)
from app.security.vault_grant import (
    VaultKeyBundle as VaultKeyBundle,
)
from app.security.xwing import XWingKeyPair, xwing_keygen_derand

GRANT_EPOCH_TTL_SECONDS = 3600
GRANT_EPOCH_GRACE_SECONDS = 600
_MIN_KHS_SYNC_INTERVAL_S = 5.0


@dataclass
class GrantRequestContext:
    bearer_token: str = ""
    grant_header: str = ""
    method: str = ""
    path: str = ""
    raw_path: str = ""
    received_at: int = 0
    redis: Any = None
    blind_ingest_only: bool = False
    # The session request carried ``X-DossierMD-Background-Write: 1`` (a deliberate keyless
    # background upload). Only the endpoints that call ``accept_background_write`` honour it.
    background_write: bool = False
    # Cached unwrapped bundles within a single request/task so multiple open_family_cipher
    # calls in one endpoint decapsulate X-Vault-Grant only once.
    bundles: dict[uuid.UUID, VaultKeyBundle] = field(default_factory=dict)
    # The family the request's X-Vault-Grant targets, once the header has been opened.
    grant_family_id: uuid.UUID | None = None
    # Families whose bundle passed the key-commitment check. A bundle that has
    # not is never handed out by ``resolve_vault_bundle_for_family``.
    checked: set[uuid.UUID] = field(default_factory=set)
    # Families whose bundle the check refused, with the error each later use raises.
    rejected: dict[uuid.UUID, HTTPException] = field(default_factory=dict)
    # Families whose bundle the server unwrapped itself (PAT, MCP, worker ticket, emergency
    # release, CLI): readable before the check, which still runs at every cipher open.
    installed: set[uuid.UUID] = field(default_factory=set)
    # Checked families whose stored key commitments are not all recorded yet: their keys may
    # read but never write (``vault_keys_not_recorded``).
    unrecorded: set[uuid.UUID] = field(default_factory=set)
    # Families whose keys the sign-in pre-check refused as unrecognised without raising the
    # security signal: the caller may not even belong to that family, so the signal waits for a
    # handler that opens the family's cipher (after its membership check).
    unsignalled: set[uuid.UUID] = field(default_factory=set)
    # A private entry was left out because the device holds no key for it: the answer says so in
    # ``PRIVATE_OMITTED_HEADER``.
    private_omitted: bool = False
    # The signed-in user, for attributing the key-commitment signal.
    user_id: uuid.UUID | None = None
    # An API token request's owner. Only the audit trail reads it: unlike ``user_id``, it does
    # not say that the sign-in check of the grant has run.
    token_owner_id: uuid.UUID | None = None

    def clear(self) -> None:
        for b in self.bundles.values():
            b.zeroize()
        self.bundles.clear()
        self.checked.clear()
        self.rejected.clear()
        self.installed.clear()
        self.unrecorded.clear()
        self.unsignalled.clear()


def _normalize_grant_path(raw: str, root_path: str = "") -> str:
    path = raw.split("?", 1)[0]
    if root_path and path.startswith(root_path):
        stripped = path[len(root_path) :]
        if not stripped or stripped.startswith("/"):
            path = stripped or "/"
    if path.startswith("/api/") and not path.startswith("/api/v1/"):
        path = path[4:]
    return path


def _peek_grant_header_kid(header_value: str) -> str | None:
    if not header_value:
        return None
    try:
        pad = "=" * ((4 - (len(header_value) % 4)) % 4)
        wire = base64.urlsafe_b64decode((header_value + pad).encode("ascii"))
        if len(wire) < 17:
            return None
        return wire[1:17].decode("ascii")
    except Exception:  # noqa: BLE001
        return None


_grant_ctx: ContextVar[GrantRequestContext | None] = ContextVar("vault_grant_context", default=None)


def current_request_redis() -> Any:
    """Return the active HTTP request's Redis pool if one is attached to ASGI state."""
    ctx = _grant_ctx.get()
    return ctx.redis if ctx is not None else None


def current_request_method() -> str:
    """The active HTTP request's method, or ``""`` outside a request (worker, cron, CLI)."""
    ctx = _grant_ctx.get()
    return ctx.method if ctx is not None else ""


def current_request_bearer() -> str:
    """The active HTTP request's bearer token, or ``""``."""
    ctx = _grant_ctx.get()
    return ctx.bearer_token if ctx is not None else ""


def current_token_owner() -> uuid.UUID | None:
    """The owner of the API token that the active HTTP request authenticated with."""
    ctx = _grant_ctx.get()
    return ctx.token_owner_id if ctx is not None else None


def note_token_owner(user_id: uuid.UUID) -> None:
    ctx = _grant_ctx.get()
    if ctx is not None:
        ctx.token_owner_id = user_id


def install_request_vault_bundle(bundle: VaultKeyBundle) -> None:
    """Attach a capability-unwrapped ``VaultKeyBundle`` (PAT/MCP) to the current ASGI request."""
    ctx = _grant_ctx.get()
    if ctx is None:
        bundle.zeroize()
        return
    old = ctx.bundles.get(bundle.family_id)
    if old is not None and old is not bundle:
        old.zeroize()
    ctx.bundles[bundle.family_id] = bundle
    # A new bundle is checked again at the next cipher open.
    ctx.checked.discard(bundle.family_id)
    ctx.rejected.pop(bundle.family_id, None)
    ctx.unrecorded.discard(bundle.family_id)
    ctx.unsignalled.discard(bundle.family_id)
    ctx.installed.add(bundle.family_id)


def mark_request_blind_ingest_only() -> None:
    """Mark the current request as authenticated by a write-only ``dmk_wo_`` PAT."""
    ctx = _grant_ctx.get()
    if ctx is not None:
        ctx.blind_ingest_only = True


def is_blind_ingest_request() -> bool:
    """True when the request is authenticated by a write-only ``dmk_wo_`` PAT or blind ingest."""
    ctx = _grant_ctx.get()
    return bool(ctx is not None and ctx.blind_ingest_only)


def is_grant_header_request() -> bool:
    """True when the active HTTP request carried an ``X-Vault-Grant`` header."""
    ctx = _grant_ctx.get()
    return bool(ctx is not None and ctx.grant_header)


def request_grant_family_id() -> uuid.UUID | None:
    """The family whose keys this request's ``X-Vault-Grant`` carried, once opened."""
    ctx = _grant_ctx.get()
    return ctx.grant_family_id if ctx is not None and ctx.grant_header else None


BACKGROUND_WRITE_HEADER = "X-DossierMD-Background-Write"
PRIVATE_OMITTED_HEADER = "X-Vault-Private-Omitted"


def note_private_omitted() -> None:
    """Remember that this request met a private entry its device holds no key for."""
    ctx = _grant_ctx.get()
    if ctx is not None:
        ctx.private_omitted = True


def has_active_vault_bundle_or_grant(family_id: uuid.UUID) -> bool:
    """True when THIS family's keys are present: a cached bundle for ``family_id``, or an
    ``X-Vault-Grant`` that targets ``family_id``.

    A grant for another family says nothing about this one: a person in two families writes
    with the first family's grant while their reading is mirrored into the second, which must
    stay on the one-way path. A grant that cannot be opened (stale epoch, malformed) counts as
    present, so the keyed path raises its typed error instead of silently downgrading.
    """
    ctx = _grant_ctx.get()
    if ctx is None:
        return False
    if family_id in ctx.bundles:
        return True
    if not ctx.grant_header:
        return False
    if ctx.grant_family_id is None:
        # Opening the header records the family it targets (and caches its bundle).
        with contextlib.suppress(HTTPException, VaultGrantError):
            _resolve_raw_bundle(family_id).zeroize()
    if ctx.grant_family_id is None:
        return True
    return ctx.grant_family_id == family_id


def accept_background_write(family_id: uuid.UUID) -> bool:
    """Honour the background-write marker for the calling endpoint.

    Only the measurement write endpoints call this. A session request that carried
    ``X-DossierMD-Background-Write: 1`` and no keys for ``family_id`` becomes a deliberate
    keyless write (one-way ``Pub_Vault`` path, no hydration). Without the marker nothing
    changes, so an ordinary interactive request with no keys gets the usual 428
    ``vault_locked``. Role and family authorisation are the caller's and are unchanged.
    """
    ctx = _grant_ctx.get()
    if ctx is None or not ctx.background_write:
        return False
    if has_active_vault_bundle_or_grant(family_id):
        return False
    ctx.blind_ingest_only = True
    return True


def keyless_write_permitted() -> bool:
    """True when a write with no family keys may take the one-way ``Pub_Vault`` path.

    That is: work outside an HTTP request (worker, cron, CLI), a write-only ``dmk_wo_`` API
    token, or a session request an endpoint accepted as a background write. An ordinary
    interactive request is never one, so it reaches the keyed path and its 428.
    """
    ctx = _grant_ctx.get()
    if ctx is None or not ctx.method:
        return True
    return ctx.blind_ingest_only


class GrantEpochStore:
    """Process-RAM keyring holding ``current`` + ``previous`` ``Pub_Grant_Epoch`` keys.

    In single-node / ``ram-auto`` mode, signs epochs under the instance's persistent
    ``Ed25519`` identity key; when ``khs`` cluster sync is active, installs the cluster's
    shared epoch seeds so ``--workers N`` and rolling deploys never split-brain.
    """

    def __init__(self) -> None:
        self._identity_priv: Ed25519PrivateKey | None = None
        self._identity_master: bytes | None = None
        self._current_kid: str | None = None
        self._keyring: dict[str, tuple[SignedGrantEpoch, XWingKeyPair]] = {}
        self._last_khs_sync_mono: float | None = None

    def _ensure_identity_key(self) -> Ed25519PrivateKey:
        from app.config import get_settings

        settings = get_settings()
        if settings.kms_backend.strip().lower() == "service":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="key service temporarily unavailable",
            )
        master = settings.khs_seed_bytes()
        if self._identity_priv is not None and self._identity_master == master:
            return self._identity_priv
        seed32 = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"dossiermd-khs-identity-ed25519-v1",
        ).derive(master)
        self._identity_priv = Ed25519PrivateKey.from_private_bytes(seed32)
        self._identity_master = master
        return self._identity_priv

    def install_epoch_seed(
        self,
        *,
        kid: str,
        seed32: bytes,
        issued_at: int,
        expires_at: int,
        identity_priv: Ed25519PrivateKey | None = None,
    ) -> SignedGrantEpoch:
        signer = identity_priv or self._ensure_identity_key()
        kp = xwing_keygen_derand(seed32)
        signed = sign_grant_epoch(
            kid=kid,
            issued_at=issued_at,
            expires_at=expires_at,
            epoch_public_key=kp.public_key,
            identity_private_key=signer,
        )
        prev = self._keyring.get(kid)
        if prev is not None and prev[1] is not kp:
            prev[1].zeroize()
        self._keyring[kid] = (signed, kp)
        self._current_kid = kid
        # Prune expired epochs beyond grace window
        now = int(time.time())
        stale = [
            k
            for k, (meta, _) in self._keyring.items()
            if k != kid and meta.expires_at + GRANT_EPOCH_GRACE_SECONDS < now
        ]
        for k in stale:
            _, old_kp = self._keyring.pop(k)
            old_kp.zeroize()
        return signed

    def _apply_khs_synced(
        self,
        synced: tuple[
            tuple[XWingKeyPair | bytes, SignedGrantEpoch],
            tuple[XWingKeyPair | bytes, SignedGrantEpoch],
        ]
        | None,
        *,
        now: int | None = None,
    ) -> bool:
        if synced is None:
            return False
        (cur_key, cur_ep), (prev_key, prev_ep) = synced
        for key_or_seed, ep in ((prev_key, prev_ep), (cur_key, cur_ep)):
            existing = self._keyring.get(ep.kid)
            if isinstance(key_or_seed, (bytes, bytearray)):
                if existing is not None and existing[1].public_key == ep.public_key:
                    self._keyring[ep.kid] = (ep, existing[1])
                else:
                    kp = xwing_keygen_derand(bytes(key_or_seed))
                    if kp.public_key != ep.public_key:
                        kp.zeroize()
                        return False
                    if existing is not None:
                        existing[1].zeroize()
                    self._keyring[ep.kid] = (ep, kp)
            else:
                if existing is not None and existing[1] is not key_or_seed:
                    existing[1].zeroize()
                self._keyring[ep.kid] = (ep, key_or_seed)
        self._current_kid = cur_ep.kid
        ts = now if now is not None else int(time.time())
        stale = [
            k
            for k, (meta, _) in self._keyring.items()
            if k != cur_ep.kid and meta.expires_at + GRANT_EPOCH_GRACE_SECONDS < ts
        ]
        for k in stale:
            _, old_kp = self._keyring.pop(k)
            old_kp.zeroize()
        return True

    def _needs_khs_sync(self, *, kid: str | None = None, now: int | None = None) -> bool:
        from app.config import get_settings

        if get_settings().kms_backend.strip().lower() != "service":
            return False
        ts = now if now is not None else int(time.time())
        if self._current_kid is None or self._current_kid not in self._keyring:
            return True
        meta, _ = self._keyring[self._current_kid]
        if ts >= meta.expires_at - 300:
            return True
        if kid is not None and kid not in self._keyring:
            return (
                self._last_khs_sync_mono is None
                or time.monotonic() - self._last_khs_sync_mono >= _MIN_KHS_SYNC_INTERVAL_S
            )
        return False

    async def sync_from_khs_if_needed(
        self, *, grant_header: str = "", now: int | None = None
    ) -> bool:
        kid = _peek_grant_header_kid(grant_header)
        if not self._needs_khs_sync(kid=kid, now=now):
            return False
        from app.security.khs_client import KhsClient, get_khs_client

        if kid is not None:
            self._last_khs_sync_mono = time.monotonic()
        khs = get_khs_client()
        unpatched = (
            type(khs).sync_cluster_grant_epochs is KhsClient.sync_cluster_grant_epochs
            and "sync_cluster_grant_epochs" not in khs.__dict__
        )
        try:
            synced: Any = (
                await khs.fetch_cluster_grant_epoch_seeds(now=now)
                if unpatched
                else await khs.sync_cluster_grant_epochs()
            )
        except Exception:  # noqa: BLE001
            self._last_khs_sync_mono = time.monotonic()
            return False
        return self._apply_khs_synced(synced, now=now)

    def current_epoch(self, now: int | None = None) -> SignedGrantEpoch:
        from app.config import get_settings

        ts = now if now is not None else int(time.time())
        is_service = get_settings().kms_backend.strip().lower() == "service"
        if self._current_kid is not None and self._current_kid in self._keyring:
            meta, _ = self._keyring[self._current_kid]
            if ts < meta.expires_at - 300:
                return meta
        if is_service:
            if self._current_kid is not None and self._current_kid in self._keyring:
                meta, _ = self._keyring[self._current_kid]
                if ts < meta.expires_at:
                    return meta
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="key service temporarily unavailable",
            )
        seed = os.urandom(32)
        kid = hashlib.sha256(seed + str(ts).encode()).hexdigest()[:16]
        return self.install_epoch_seed(
            kid=kid,
            seed32=seed,
            issued_at=ts,
            expires_at=ts + GRANT_EPOCH_TTL_SECONDS,
        )

    def keyring(self, now: int | None = None) -> dict[str, tuple[SignedGrantEpoch, XWingKeyPair]]:
        self.current_epoch(now=now)
        return self._keyring

    def reset_for_tests(self) -> None:
        for _, kp in self._keyring.values():
            kp.zeroize()
        self._keyring.clear()
        self._current_kid = None
        self._identity_priv = None
        self._identity_master = None
        self._last_khs_sync_mono = None


EPOCH_STORE = GrantEpochStore()


def _vault_428(detail: dict[str, Any]) -> HTTPException:
    """A typed 428, with the current grant epoch for the client's retry.

    Outside a request (worker, cron) no client retries and the process holds no grant epoch, so
    the 428 goes out without one: a job must end as locked, not as a key service outage."""
    try:
        epoch = EPOCH_STORE.current_epoch().to_header_dict()
    except HTTPException:
        if current_request_method():
            raise
        return HTTPException(status_code=status.HTTP_428_PRECONDITION_REQUIRED, detail=detail)
    return HTTPException(
        status_code=status.HTTP_428_PRECONDITION_REQUIRED,
        detail={**detail, "vault_epoch": epoch},
        headers={"X-Vault-Epoch": json.dumps(epoch, separators=(",", ":"))},
    )


def vault_locked_exception(
    *, message: str = "Vault unlock required.", family_id: uuid.UUID | None = None
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": "vault_locked",
        "message": message,
    }
    if family_id is not None:
        detail["family_id"] = str(family_id)
    return _vault_428(detail)


def vault_grant_stale_exception(
    reason: str, *, family_id: uuid.UUID | None = None
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": "vault_grant_stale",
        "reason": reason,
        "message": "Vault grant epoch expired or clock skewed; retry with current epoch.",
    }
    if family_id is not None:
        detail["family_id"] = str(family_id)
    return _vault_428(detail)


def vault_key_epoch_mismatch_exception(
    *,
    family_id: uuid.UUID,
    expected_key_epoch: int,
    actual_key_epoch: int,
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": "vault_key_epoch_mismatch",
        "message": "Vault key epoch mismatch; refresh family key material and retry.",
        "family_id": str(family_id),
        "expected_key_epoch": expected_key_epoch,
        "actual_key_epoch": actual_key_epoch,
    }
    return _vault_428(detail)


def vault_keys_unrecognised_exception(*, family_id: uuid.UUID) -> HTTPException:
    """403: the bundle's keys fail this family's stored key commitments.

    Never 428, which would make the client re-send the same keys."""
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "vault_keys_unrecognised",
            "message": "These keys don't match this family's. Unlock again.",
            "family_id": str(family_id),
        },
    )


def vault_keys_not_recorded_exception(*, family_id: uuid.UUID) -> HTTPException:
    """409: the family has no stored commitment for these keys, so they may not write.

    Every ``tno_v3`` family gets its commitments when its keys are made, so this is
    an anomaly (a row edited in the database, a broken restore), never a step a user can take."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "vault_keys_not_recorded",
            "message": (
                "This family's keys can't be confirmed, so nothing can be saved. "
                "Contact your server's operator."
            ),
            "family_id": str(family_id),
        },
    )


def vault_keys_unrecorded(family_id: uuid.UUID) -> bool:
    """True when this request checked ``family_id``'s bundle and the family's commitments for
    its keys are not all recorded: those keys may read, never write."""
    ctx = _grant_ctx.get()
    return ctx is not None and family_id in ctx.unrecorded


def vault_private_key_required_exception(
    *,
    family_id: uuid.UUID,
    message: str = "This needs the key for private entries, and this device doesn't have it.",
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": "vault_private_key_required",
        "message": message,
        "family_id": str(family_id),
    }
    return _vault_428(detail)


def vault_pending_batches_exception(
    *,
    family_id: uuid.UUID,
    slot: int | None = None,
    message: str = "Pending one-way vault batches require blind-ingest seed; retry with seed.",
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": "vault_pending_batches",
        "message": message,
        "family_id": str(family_id),
    }
    if slot is not None:
        detail["slot"] = slot
    return _vault_428(detail)


@contextmanager
def with_vault_bundle(bundle: VaultKeyBundle) -> Iterator[None]:
    """Bind a pre-unwrapped ``VaultKeyBundle`` (worker ticket, PAT, MCP, Demo) to this task."""
    existing = _grant_ctx.get()
    if existing is not None:
        fid = bundle.family_id
        prev = existing.bundles.get(fid)
        prev_checked = fid in existing.checked
        prev_installed = fid in existing.installed
        prev_unrecorded = fid in existing.unrecorded
        prev_rejected = existing.rejected.pop(fid, None)
        prev_unsignalled = fid in existing.unsignalled
        existing.unsignalled.discard(fid)
        existing.bundles[fid] = bundle
        existing.checked.discard(fid)
        existing.unrecorded.discard(fid)
        existing.installed.add(fid)
        try:
            yield
        finally:
            bundle.zeroize()
            existing.checked.discard(fid)
            existing.installed.discard(fid)
            existing.unrecorded.discard(fid)
            existing.rejected.pop(fid, None)
            existing.unsignalled.discard(fid)
            if prev is not None:
                existing.bundles[fid] = prev
                if prev_checked:
                    existing.checked.add(fid)
                if prev_installed:
                    existing.installed.add(fid)
                if prev_unrecorded:
                    existing.unrecorded.add(fid)
            else:
                existing.bundles.pop(fid, None)
            if prev_rejected is not None:
                existing.rejected[fid] = prev_rejected
                if prev_unsignalled:
                    existing.unsignalled.add(fid)
        return

    ctx = GrantRequestContext(
        received_at=int(time.time()),
        bundles={bundle.family_id: bundle},
        installed={bundle.family_id},
    )
    tok = _grant_ctx.set(ctx)
    try:
        yield
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)


def _open_grant_with_path_fallback(
    ctx: GrantRequestContext, header: str | None = None
) -> VaultKeyBundle:
    header = ctx.grant_header if header is None else header
    keyring = EPOCH_STORE.keyring(now=ctx.received_at)
    try:
        return open_vault_grant(
            header,
            epoch_keyring=keyring,
            bearer_token=ctx.bearer_token,
            method=ctx.method,
            path=ctx.path,
            received_at=ctx.received_at,
        )
    except StaleVaultGrantError:
        raise
    except VaultGrantError:
        if ctx.raw_path and ctx.raw_path != ctx.path:
            return open_vault_grant(
                header,
                epoch_keyring=keyring,
                bearer_token=ctx.bearer_token,
                method=ctx.method,
                path=ctx.raw_path,
                received_at=ctx.received_at,
            )
        raise


def open_new_keys_grant(value: str, *, family_id: uuid.UUID) -> VaultKeyBundle:
    """Open a second grant that rides a request body: a family's new keys, sealed exactly like
    the ``X-Vault-Grant`` header (same bearer, method, path and time). The caller owns the bundle
    and zeroizes it. It is never put in the request's context, where it would stand for the keys
    the family uses now."""
    ctx = _grant_ctx.get()
    if ctx is None or not ctx.bearer_token:
        raise vault_locked_exception(family_id=family_id)
    try:
        return _open_grant_with_path_fallback(ctx, value)
    except StaleVaultGrantError as exc:
        raise vault_grant_stale_exception(exc.reason, family_id=family_id) from exc
    except VaultGrantError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "vault_grant_invalid", "message": str(exc)},
        ) from exc


def _clone_bundle(b: VaultKeyBundle) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=b.family_id,
        key_epoch=b.key_epoch,
        dk_standard=bytearray(b.dk_standard),
        dk_private=bytearray(b.dk_private) if b.dk_private is not None else None,
        priv_vault_seed=bytearray(b.priv_vault_seed) if b.priv_vault_seed is not None else None,
        priv_vault_private_seed=(
            bytearray(b.priv_vault_private_seed) if b.priv_vault_private_seed is not None else None
        ),
        graduation_seed=bytearray(b.graduation_seed) if b.graduation_seed is not None else None,
        no_private_key=b.no_private_key,
    )


class UncheckedVaultBundleError(RuntimeError):
    """A family's bundle was read before :func:`ensure_vault_bundle_checked` ran for it.

    A programming error, never a client's: every place that brings keys into a request or job
    runs the check first."""


def resolve_vault_bundle_for_family(family_id: uuid.UUID) -> VaultKeyBundle:
    """Return a caller-owned clone of the active, CHECKED ``VaultKeyBundle`` for ``family_id``.

    The request-scoped original stays cached in the grant context (zeroized when the request
    ends), so callers may — and should — ``zeroize()`` the returned copy as soon as they are done
    without breaking later opens in the same request.

    A refused bundle raises the error the check recorded. A bundle from the request's own
    ``X-Vault-Grant`` must have been checked (:func:`check_request_grant`, or
    :func:`ensure_vault_bundle_checked`), else :class:`UncheckedVaultBundleError`; one the server
    installed itself is checked at the next cipher open. A request with no signed-in user (a
    public capability route, which never runs the sign-in check) gets no keys from an unchecked
    grant: ``vault_locked``, as if it had sent none.
    """
    ctx = _grant_ctx.get()
    if ctx is not None:
        refused = ctx.rejected.get(family_id)
        if refused is not None:
            raise HTTPException(
                status_code=refused.status_code,
                detail=refused.detail,
                headers=refused.headers,
            )
    bundle = _resolve_raw_bundle(family_id)
    if ctx is not None and family_id not in ctx.checked and family_id not in ctx.installed:
        bundle.zeroize()
        if ctx.user_id is None:
            raise vault_locked_exception(family_id=family_id)
        raise UncheckedVaultBundleError(f"vault bundle for family {family_id} was not checked")
    return bundle


def _resolve_raw_bundle(family_id: uuid.UUID) -> VaultKeyBundle:
    """The bundle as it arrived, before any key-commitment check. Only this module and
    :func:`ensure_vault_bundle_checked` may read it (``tests/test_vault_bundle_callers.py``)."""
    ctx = _grant_ctx.get()
    if ctx is None:
        raise vault_locked_exception(family_id=family_id)
    cached = ctx.bundles.get(family_id)
    if cached is not None:
        return _clone_bundle(cached)
    if not ctx.grant_header:
        raise vault_locked_exception(family_id=family_id)
    if not ctx.bearer_token:
        # Nothing maps a bare VaultGrantError, so it would surface as a 500: answer the same
        # typed 400 as any other grant that cannot be opened.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "vault_grant_invalid",
                "message": "missing bearer token for X-Vault-Grant AAD",
            },
        )
    try:
        bundle = _open_grant_with_path_fallback(ctx)
    except StaleVaultGrantError as exc:
        raise vault_grant_stale_exception(exc.reason, family_id=family_id) from exc
    except VaultGrantError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "vault_grant_invalid", "message": str(exc)},
        ) from exc

    ctx.grant_family_id = bundle.family_id
    if bundle.family_id != family_id:
        # Keep the opened bundle for its own family: a later open of that family in this
        # request must not decapsulate the header again.
        if bundle.family_id not in ctx.bundles:
            ctx.bundles[bundle.family_id] = bundle
        else:
            bundle.zeroize()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "vault_grant_family_mismatch",
                "message": "grant targets a different family",
            },
        )
    ctx.bundles[family_id] = bundle
    return _clone_bundle(bundle)


_CLEAN_POINT_INFO_KEYS = (
    "family_crypto_locks",
    "family_crypto_read_locks",
    "family_crypto_leases",
    "crypto_target_locked",
    "crypto_followups",
    "committed_crypto_followups",
)


def _at_clean_point(session: Any) -> bool:
    """No staged writes, crypto locks, leases or follow-ups: committing here changes nothing
    the request has done, and taking a family's exclusive lock cannot break the sorted order."""
    sync = session.sync_session
    if sync.new or sync.dirty or sync.deleted or sync.get_nested_transaction() is not None:
        return False
    return not any(sync.info.get(key) for key in _CLEAN_POINT_INFO_KEYS)


def _refuse(ctx: GrantRequestContext, family_id: uuid.UUID, exc: HTTPException) -> HTTPException:
    ctx.rejected[family_id] = exc
    refused = ctx.bundles.pop(family_id, None)
    if refused is not None:
        refused.zeroize()
    ctx.checked.discard(family_id)
    ctx.unrecorded.discard(family_id)
    return HTTPException(status_code=exc.status_code, detail=exc.detail, headers=exc.headers)


async def _signal_unrecognised(
    session: Any, ctx: GrantRequestContext, family_id: uuid.UUID
) -> None:
    """Raise ``vault.key_commitment_mismatch`` for keys that failed the family's commitments.

    Only where the failure says something about the family: a bundle the server unwrapped itself
    (worker ticket, API key, MCP token, release), or a grant sent by a signed-in member of that
    family. Anyone else (a public-link holder, a member naming another family) could otherwise
    raise an unmutable alert against a family at will; their request is still refused.
    """
    from sqlalchemy import select

    from app.models.family import Membership
    from app.services.secops.collector import emit
    from app.services.secops.signals import SignalKind

    ctx.unsignalled.discard(family_id)
    if family_id not in ctx.installed:
        if ctx.user_id is None:
            return
        with session.no_autoflush:
            member = await session.scalar(
                select(Membership.id).where(
                    Membership.user_id == ctx.user_id, Membership.family_id == family_id
                )
            )
        if member is None:
            return
    emit(
        SignalKind.VAULT_KEY_COMMITMENT_MISMATCH,
        user_id=ctx.user_id,
        target_ref=str(family_id),
    )


async def ensure_vault_bundle_checked(
    session: Any, family_id: uuid.UUID, *, signal: bool = True
) -> None:
    """Check this request's bundle for ``family_id`` against the family's stored keys, once.

    Runs before anything may read the bundle (:func:`resolve_vault_bundle_for_family` refuses one
    that has not been checked). No bundle, or one that cannot be opened, is left alone: the reader
    raises the same error itself. A refusal is remembered for the rest of the request.

    The check never writes. A family's commitments are stored when its keys are made (sign-up,
    where the device sends them; or by the server where it builds the keys), so a ``tno_v3``
    family missing one is anomalous: it is marked unrecorded and its keys may read but never
    write (``vault_keys_not_recorded``).

    Keys that fail the commitments raise the ``vault.key_commitment_mismatch`` signal, attributed
    to the signed-in user, when they came from the server or from a member of the family
    (:func:`_signal_unrecognised`). With ``signal=False`` (the sign-in pre-check) the signal
    waits for the first call that may raise it.
    """
    from sqlalchemy import select

    from app.models.family_key import FamilyKey
    from app.security.key_commitment import KeysUnrecognisedError, check_bundle

    ctx = _grant_ctx.get()
    if ctx is None or family_id in ctx.checked:
        return
    refused = ctx.rejected.get(family_id)
    if refused is not None:
        if signal and family_id in ctx.unsignalled:
            await _signal_unrecognised(session, ctx, family_id)
        raise HTTPException(
            status_code=refused.status_code, detail=refused.detail, headers=refused.headers
        )
    try:
        bundle = _resolve_raw_bundle(family_id)
    except HTTPException:
        return

    try:
        with session.no_autoflush:
            row = await session.scalar(
                select(FamilyKey)
                .where(FamilyKey.family_id == family_id)
                .execution_options(populate_existing=_at_clean_point(session))
            )
        if row is None:
            return  # nothing provisioned: the opener raises its own LookupError
        if bundle.key_epoch != row.key_epoch:
            raise _refuse(
                ctx,
                family_id,
                vault_key_epoch_mismatch_exception(
                    family_id=family_id,
                    expected_key_epoch=row.key_epoch,
                    actual_key_epoch=bundle.key_epoch,
                ),
            )
        try:
            gaps = check_bundle(row, bundle)
        except KeysUnrecognisedError:
            refusal = _refuse(
                ctx, family_id, vault_keys_unrecognised_exception(family_id=family_id)
            )
            if signal:
                await _signal_unrecognised(session, ctx, family_id)
            else:
                ctx.unsignalled.add(family_id)
            raise refusal from None
        if gaps:
            ctx.unrecorded.add(family_id)
        else:
            ctx.unrecorded.discard(family_id)
        ctx.checked.add(family_id)
    finally:
        bundle.zeroize()


async def check_request_grant(session: Any, user_id: uuid.UUID) -> None:
    """Open this request's ``X-Vault-Grant`` (if any) and check its bundle. Called once, while
    the request authenticates, before any membership check.

    Never raises for the grant itself: a header that cannot be opened, or keys the check
    refuses, fail later and only where a handler actually needs the keys. For the same reason
    it raises no security signal: that waits for a handler that opens the family's cipher.
    """
    ctx = _grant_ctx.get()
    if ctx is None:
        return
    ctx.user_id = user_id
    if not ctx.grant_header or not ctx.bearer_token or ctx.grant_family_id:
        return
    try:
        bundle = _open_grant_with_path_fallback(ctx)
    except (VaultGrantError, StaleVaultGrantError):
        return
    family_id = bundle.family_id
    ctx.grant_family_id = family_id
    if family_id in ctx.bundles:
        bundle.zeroize()
    else:
        ctx.bundles[family_id] = bundle
    with contextlib.suppress(HTTPException):
        await ensure_vault_bundle_checked(session, family_id, signal=False)


def peek_vault_bundle_for_family(family_id: uuid.UUID) -> VaultKeyBundle | None:
    """Return a cloned ``VaultKeyBundle`` if unlocked in this request, else ``None``.

    A stale grant is raised (428 ``vault_grant_stale``), never read as "no keys": the client
    meant to unlock and retries with the current epoch, where ``None`` would have the caller
    queue keyless work (a job with no ticket) that then fails as locked.
    """
    try:
        return resolve_vault_bundle_for_family(family_id)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict) and detail.get("code") in (
            "vault_grant_stale",
            "vault_keys_unrecognised",
        ):
            raise
        return None
    except UncheckedVaultBundleError:
        raise
    except Exception:  # noqa: BLE001 — legacy compat requests have no X-Vault-Grant
        return None


class VaultGrantMiddleware:
    """Pure ASGI middleware: stamps ``received_at`` at header arrival before body streaming."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req = Request(scope)
        auth = req.headers.get("authorization", "")
        scheme, _, bearer = auth.partition(" ")
        token_str = bearer.strip() if scheme.lower() == "bearer" else ""
        grant_hdr = req.headers.get("x-vault-grant", "").strip()
        received_at = int(time.time())
        root_path = str(scope.get("root_path", "") or "")
        norm_path = _normalize_grant_path(req.url.path, root_path)
        raw_scope_path = scope.get("raw_path")
        norm_raw_path = ""
        if isinstance(raw_scope_path, (bytes, bytearray)) and raw_scope_path:
            try:
                norm_raw_path = _normalize_grant_path(raw_scope_path.decode("utf-8"), root_path)
            except UnicodeDecodeError:
                norm_raw_path = ""
        await EPOCH_STORE.sync_from_khs_if_needed(grant_header=grant_hdr, now=received_at)
        # A request may seal worker tickets: keep the published worker epoch key current, so a
        # ticket is never sealed to a key no worker holds (no network unless it went stale).
        from app.security.worker_ticket import WORKER_EPOCH_STORE

        await WORKER_EPOCH_STORE.ensure_synced(for_worker=False, now=received_at)
        ctx = GrantRequestContext(
            bearer_token=token_str,
            grant_header=grant_hdr,
            method=req.method,
            path=norm_path,
            raw_path=norm_raw_path,
            received_at=received_at,
            redis=getattr(req.app.state, "redis", None),
            background_write=req.headers.get(BACKGROUND_WRITE_HEADER, "").strip() == "1",
        )

        async def send_noting_omissions(message: Message) -> None:
            if message["type"] == "http.response.start" and ctx.private_omitted:
                if message["status"] < 400:
                    MutableHeaders(scope=message)[PRIVATE_OMITTED_HEADER] = "1"
            await send(message)

        tok = _grant_ctx.set(ctx)
        try:
            await self.app(scope, receive, send_noting_omissions)
        finally:
            ctx.clear()
            _grant_ctx.reset(tok)
