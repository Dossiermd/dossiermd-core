"""Client for the isolated 72-hour ``recovery-hsm`` service.

* When enabled, the 72h ``recovery-hsm`` covers Tier-1 ``DK_Standard`` + ``Priv_Vault``
  only; users can opt out into Strict Zero-Knowledge Mode in 1 click.
* ``docker compose up`` auto-disables ``recovery-hsm`` when either
  ``DM_RECOVERY_HSM_URL`` or SMTP email delivery is unconfigured, relying cleanly on
  the 24-word Recovery Phrase, Passkeys, Co-Owner Recovery, and Enrolled Phone.
"""

from __future__ import annotations

import base64
import logging
from typing import Any
from uuid import UUID

import httpx
from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.services.email import email_delivery_configured

logger = logging.getLogger("dossiermd.recovery_hsm_client")


class WrappedFamilyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: str = Field(max_length=36)
    recovery_hsm_wrapped: str = Field(max_length=2400)


class ReleaseHoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_user_id: str = Field(min_length=1, max_length=64)


def _path_uuid(value: UUID | str, name: str) -> str:
    """A caller-supplied identifier as a canonical UUID path segment, or ``ValueError``.

    Every identifier placed in a recovery-service URL goes through this, so a value carrying
    ``/``, ``..``, ``?`` or ``#`` can never address another endpoint with the service token.
    """
    try:
        return str(value if isinstance(value, UUID) else UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"invalid {name}") from None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _hold_refusal(response: httpx.Response) -> HTTPException | None:
    """The recovery service's refusal of a release as a fixed error, never its own text."""
    code = response.status_code
    if code == 425:
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        detail = detail if isinstance(detail, dict) else {}
        return HTTPException(
            status.HTTP_425_TOO_EARLY,
            {
                "code": "recovery_hold_pending",
                "release_at": _int_or_none(detail.get("release_at")),
                "remaining_seconds": _int_or_none(detail.get("remaining_seconds")),
            },
        )
    if code in (403, 404):
        # One answer for "no such hold" and "another login's hold".
        return HTTPException(
            status.HTTP_404_NOT_FOUND,
            {"code": "recovery_hold_not_found", "message": "No recovery hold was found."},
        )
    if code == 409:
        return HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "recovery_hold_closed",
                "message": "This recovery hold was cancelled or has already been used.",
            },
        )
    return None


def _detail_code(response: httpx.Response) -> str | None:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return None
    code = detail.get("code") if isinstance(detail, dict) else None
    return code if isinstance(code, str) else None


def _breakglass_start_refusal(response: httpx.Response) -> HTTPException | None:
    """Fixed errors for the two refusals a grantee can cause or must hear about."""
    code = _detail_code(response)
    if response.status_code == 409 and code == "breakglass_grant_vetoed":
        # The owner vetoed a request under this sealed grant; it stays blocked until the
        # owner switches emergency access off and on again, which seals a new Share B.
        return HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "breakglass_grant_vetoed",
                "message": "The owner declined emergency access. They must turn it on again "
                "before a new request can be made.",
            },
        )
    if response.status_code == 503 and code == "recovery_warning_undeliverable":
        return HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {
                "code": "recovery_warning_undeliverable",
                "message": "The owner could not be notified, so nothing was started. "
                "Try again later.",
            },
        )
    return None


def recovery_hsm_enabled() -> bool:
    """True only when both ``DM_RECOVERY_HSM_URL`` and outbound email are configured."""
    s = get_settings()
    return bool(
        s.recovery_hsm_url.strip()
        and s.recovery_hsm_token.get_secret_value().strip()
        and email_delivery_configured()
    )


def recovery_escrow_unavailable_error() -> HTTPException:
    """The recovery service could not be reached or answered badly: a JSON 503, never a 500."""
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        {
            "code": "recovery_escrow_unavailable",
            "message": "The account recovery service is unavailable. Try again shortly.",
        },
    )


def recovery_cancel_failed_error() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        {
            "code": "recovery_cancel_failed",
            "message": "Could not cancel the recovery hold; please try again.",
        },
    )


class RecoveryHsmClient:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._cached_pub_recovery: bytes | None = None

    def _headers(self) -> dict[str, str]:
        token = get_settings().recovery_hsm_token.get_secret_value().strip()
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _active(self) -> bool:
        return self._transport is not None or recovery_hsm_enabled()

    def active(self) -> bool:
        """True when calls to the recovery service would be made at all."""
        return self._active()

    def _base_url(self) -> str:
        raw = get_settings().recovery_hsm_url.rstrip("/")
        return raw if raw else "http://recovery-hsm"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=5.0, transport=self._transport)

    async def get_pub_recovery(self) -> bytes | None:
        if not self._active():
            return None
        if self._cached_pub_recovery is not None:
            return self._cached_pub_recovery
        try:
            async with self._client() as client:
                resp = await client.get(f"{self._base_url()}/public-key", headers=self._headers())
                resp.raise_for_status()
                raw = base64.b64decode(resp.json()["pub_recovery"], validate=True)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            logger.warning("recovery_hsm.public_key_unavailable")
            raise recovery_escrow_unavailable_error() from None
        self._cached_pub_recovery = raw
        return raw

    async def validate_escrow(
        self, *, user_id: UUID, email: str, families: list[tuple[UUID, bytes]]
    ) -> None:
        """Validate v4 escrow blob(s) against ``recovery-hsm`` without side effects."""
        if not self._active():
            return
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/escrow/validate",
                json={
                    "user_id": str(user_id),
                    "email": email,
                    "families": [
                        {
                            "family_id": str(fid),
                            "recovery_hsm_wrapped": base64.b64encode(blob).decode("ascii"),
                        }
                        for fid, blob in families
                    ],
                },
                headers=self._headers(),
            )
            resp.raise_for_status()

    async def create_hold(
        self,
        *,
        user_id: UUID,
        email: str,
        pub_client_rec: bytes,
        families: list[tuple[UUID, bytes]],
        supersede_released_hold_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Open a hold. The service replaces the login's waiting hold, but an already
        RELEASED one only when it is the one named here (else 409, checked under the
        service's own lock): the api names a released hold only when no live grant from it
        is left."""
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/holds",
                json={
                    "supersede_released_hold_id": (
                        str(supersede_released_hold_id)
                        if supersede_released_hold_id is not None
                        else None
                    ),
                    "user_id": str(user_id),
                    "email": email,
                    "pub_client_rec": base64.b64encode(pub_client_rec).decode("ascii"),
                    "families": [
                        {
                            "family_id": str(fid),
                            "recovery_hsm_wrapped": base64.b64encode(blob).decode("ascii"),
                        }
                        for fid, blob in families
                    ],
                },
                headers=self._headers(),
            )
            resp.raise_for_status()
            return dict(resp.json())

    async def hold_status(self, *, hold_id: UUID | str, expected_user_id: UUID | str) -> str:
        """``"waiting"`` or ``"released"`` for an open hold, touching no key material. A
        missing, foreign or cancelled hold raises the same fixed errors a release does."""
        hold = _path_uuid(hold_id, "hold_id")
        uid = _path_uuid(expected_user_id, "expected_user_id")
        async with self._client() as client:
            resp = await client.get(
                f"{self._base_url()}/holds/{hold}/status",
                params={"expected_user_id": uid},
                headers=self._headers(),
            )
            refusal = _hold_refusal(resp)
            if refusal is not None:
                raise refusal
            resp.raise_for_status()
            state = resp.json().get("status")
        if state not in ("waiting", "released"):
            raise httpx.HTTPError("unexpected hold status")
        return str(state)

    async def complete_hold(self, hold_id: UUID | str) -> None:
        """The reset this hold released for is done: delete the row. Propagates failures."""
        hold = _path_uuid(hold_id, "hold_id")
        async with self._client() as client:
            resp = await client.delete(f"{self._base_url()}/holds/{hold}", headers=self._headers())
            resp.raise_for_status()

    async def purge_family_holds(self, family_id: UUID | str) -> int:
        """Remove an erased family's wrapped bundle from every hold. Propagates failures."""
        if not self._active():
            return 0
        fid = _path_uuid(family_id, "family_id")
        async with self._client() as client:
            resp = await client.delete(
                f"{self._base_url()}/holds/by-family/{fid}", headers=self._headers()
            )
            resp.raise_for_status()
            return int(resp.json().get("purged_count", 0))

    async def cancel_hold(self, hold_id: UUID | str, *, reason: str) -> None:
        """Cancel ONE hold by id (released or not). Propagates failures."""
        hold = _path_uuid(hold_id, "hold_id")
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/holds/{hold}/cancel",
                json={"reason": reason},
                headers=self._headers(),
            )
            resp.raise_for_status()

    async def cancel_user_holds(self, user_id: UUID, *, reason: str) -> None:
        """Cancel any waiting ``recovery-hsm`` hold. Propagates failures (never swallowed)."""
        if not self._active():
            return
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/holds/cancel-by-user/{_path_uuid(user_id, 'user_id')}",
                json={"reason": reason},
                headers=self._headers(),
            )
            resp.raise_for_status()

    async def purge_user_holds(self, user_id: UUID | str) -> int:
        """Hard-delete all ``recovery-hsm`` hold rows (including email) on account erasure."""
        if not self._active():
            return 0
        uid = _path_uuid(user_id, "user_id")
        async with self._client() as client:
            resp = await client.delete(
                f"{self._base_url()}/holds/by-user/{uid}",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return int(resp.json().get("purged_count", 0))

    async def start_breakglass_hold(
        self,
        *,
        request_id: UUID,
        grant_id: UUID,
        wrapped_share_b: bytes,
        owner_email: str,
        epoch: int | None = None,
        owner_user_id: UUID | None = None,
    ) -> None:
        if not self._active():
            return
        body: dict[str, Any] = {
            "request_id": str(request_id),
            "grant_id": str(grant_id),
            "wrapped_share_b": base64.b64encode(wrapped_share_b).decode("ascii"),
            "owner_email": owner_email,
        }
        if epoch is not None:  # a v5 Share B (ADR-0061)
            body["epoch"] = epoch
        if owner_user_id is not None:  # the v5 frame's owner id is checked against it
            body["owner_user_id"] = str(owner_user_id)
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/start",
                json=body,
                headers=self._headers(),
            )
            refusal = _breakglass_start_refusal(resp)
            if refusal is not None:
                raise refusal
            resp.raise_for_status()

    async def veto_breakglass_hold(self, *, request_id: UUID) -> bool:
        if not self._active():
            return False
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/{_path_uuid(request_id, 'request_id')}/veto",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return bool(resp.json().get("vetoed", False))

    async def breakglass_holds(self) -> list[UUID]:
        """The emergency requests whose key share the service still keeps, without new ones."""
        if not self._active():
            return []
        async with self._client() as client:
            resp = await client.get(f"{self._base_url()}/breakglass/holds", headers=self._headers())
            resp.raise_for_status()
            return [UUID(rid) for rid in resp.json()["request_ids"]]

    async def end_breakglass_hold(self, *, request_id: UUID) -> None:
        """Drop the key share of a request that is over without a decline."""
        if not self._active():
            return
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/{_path_uuid(request_id, 'request_id')}/end",
                headers=self._headers(),
            )
            resp.raise_for_status()

    async def end_breakglass_grant(self, *, grant_id: UUID) -> None:
        """The same for every request of the grant that was neither released nor declined."""
        if not self._active():
            return
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/grants/{_path_uuid(grant_id, 'grant_id')}/end",
                headers=self._headers(),
            )
            resp.raise_for_status()

    async def veto_breakglass_grant(self, *, grant_id: UUID) -> bool:
        if not self._active():
            return False
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/grants/{_path_uuid(grant_id, 'grant_id')}/veto",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return bool(resp.json().get("vetoed", False))

    async def release_breakglass_share_b(self, *, request_id: UUID, grant_id: UUID) -> bytes:
        rid = _path_uuid(request_id, "request_id")
        gid = _path_uuid(grant_id, "grant_id")
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/breakglass/{rid}/release",
                json={"grant_id": gid},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return base64.b64decode(resp.json()["share_b"])

    async def release_hold(
        self,
        *,
        hold_id: str,
        expected_user_id: UUID | str | None = None,
        user_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """``{"families": [{family_id, sealed_bundle}], "pub_client_rec": bytes | None}``.
        Repeatable for the same hold until it is cancelled: each call re-seals to the
        ``pub_client_rec`` the hold was started with, which it also returns so the caller can
        seal its own answer to the same key."""
        raw_uid = expected_user_id if expected_user_id is not None else user_id
        if raw_uid is None:
            raise ValueError("expected_user_id is required")
        hold = _path_uuid(hold_id, "hold_id")
        payload = ReleaseHoldIn(expected_user_id=_path_uuid(raw_uid, "expected_user_id"))
        async with self._client() as client:
            resp = await client.post(
                f"{self._base_url()}/holds/{hold}/release",
                json=payload.model_dump(),
                headers=self._headers(),
            )
            refusal = _hold_refusal(resp)
            if refusal is not None:
                raise refusal
            resp.raise_for_status()
            body = resp.json()
            pub = body.get("pub_client_rec")
            return {
                "families": list(body["families"]),
                "pub_client_rec": base64.b64decode(pub, validate=True) if pub else None,
            }


_RECOVERY_HSM_CLIENT = RecoveryHsmClient()


def get_recovery_hsm_client() -> RecoveryHsmClient:
    return _RECOVERY_HSM_CLIENT


def set_recovery_hsm_client_for_tests(client: RecoveryHsmClient) -> None:
    global _RECOVERY_HSM_CLIENT
    _RECOVERY_HSM_CLIENT = client


async def cancel_user_holds_or_503(user_id: UUID, *, reason: str) -> None:
    """Cancel user holds in ``recovery-hsm`` or raise HTTP 503 ``recovery_cancel_failed``."""
    hsm = get_recovery_hsm_client()
    try:
        await hsm.cancel_user_holds(user_id, reason=reason)
    except Exception as exc:  # noqa: BLE001
        logger.warning("recovery_hsm.cancel_user_holds_failed user_id=%s", user_id)
        raise recovery_cancel_failed_error() from exc
