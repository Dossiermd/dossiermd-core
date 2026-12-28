"""The test device's half of emergency access: make a grant's keys, keep its sealed copy, and
join the shares of a released one (ADR-0061). A test that posts a grant or polls a request the
older way gets each step from here, and a released row carries its link in ``url`` again."""

from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any

import httpx

from app.security import outward_seal as seal
from app.security.envelope import unwrap_key_from_xwing, wrap_key_to_xwing
from app.security.xwing import xwing_keygen_derand

_GRANTS = re.compile(r"/families/([^/]+)/break-glass-grants(?:/([^/]+))?")
_REQUESTS = re.compile(r"/connections/[^/]+/break-glass(?:/[^/]+/reissue)?")


def emergency_keys(
    grant: dict[str, Any],
    epoch: int,
    *,
    dk: bytes,
    family_id: uuid.UUID,
    owner_id: uuid.UUID,
    owner_email: str,
    contact_family_id: uuid.UUID,
    contact_pub_vault: bytes,
    pub_recovery: bytes,
    approval: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """One key epoch for a grant, as its creator's device makes it: K_emergency, and the
    ``emergency_keys`` body. ``dk`` is the family key its private setting asks for."""
    grant_id = uuid.UUID(grant["id"])
    slot = seal.SLOT_PRIVATE if grant["include_private"] else seal.SLOT_STANDARD
    share_a, share_b = os.urandom(32), os.urandom(32)
    k = seal.emergency_key(share_a, share_b, family_id=family_id, grant_id=grant_id, epoch=epoch)
    frame = seal.share_b_frame_v5(
        grant_id=grant_id,
        owner_id=owner_id,
        contact=seal.contact_hash(owner_email),
        delay_seconds=grant["delay_hours"] * 3600,
        epoch=epoch,
        share_b=share_b,
    )
    if approval is None:
        # The settings the person approved, sealed under the same family key.
        approval = seal.seal_approval(
            dk,
            slot=slot,
            family_id=family_id,
            grant_id=grant_id,
            record=seal.approval_json(
                seq=epoch,
                grant_id=grant_id,
                connection_id=uuid.UUID(grant["connection_id"]),
                contact_family_id=contact_family_id,
                contact_pub_vault=contact_pub_vault,
                member_id=uuid.UUID(grant["member_id"]),
                delay_hours=grant["delay_hours"],
                include_private=grant["include_private"],
            ),
        )
    wrapped = {
        "wrapped_share_a": wrap_key_to_xwing(
            contact_pub_vault, share_a, aad=seal.share_a_aad(grant_id, epoch)
        ),
        "wrapped_share_b": wrap_key_to_xwing(
            pub_recovery, frame, aad=seal.share_b_aad(grant_id, epoch)
        ),
        "wrapped_emergency_key": seal.wrap_under_family_key(
            dk, slot=slot, secret=k, aad=seal.emergency_key_aad(grant_id, epoch)
        ),
        "approval": approval,
    }
    return k, {"epoch": epoch, **{name: seal.b64u(value) for name, value in wrapped.items()}}


class EmergencyDevice:
    """Part of ``SharingDevice``, which supplies ``_signed_in``."""

    async def _grant_saved(
        self, request: httpx.Request, answer: httpx.Response, device: Any
    ) -> httpx.Response:
        """After a grant is saved, give it the keys and the sealed copy it needs."""
        match = _GRANTS.fullmatch(request.url.path)
        if match is None or request.method not in ("POST", "PATCH") or answer.is_server_error:
            return answer
        await answer.aread()
        sent = json.loads(request.content or b"{}")
        if "emergency_keys" in sent:
            return answer  # a test that makes its own keys
        family_id = uuid.UUID(match[1])
        path = f"/families/{family_id}/break-glass-grants"
        if answer.status_code == 409 and "emergency_keys_required" in answer.text:
            # The new settings need a new key epoch, bound to them, in the same request.
            listed = await self._signed_in(request, "GET", path)  # type: ignore[attr-defined]
            row = next(
                g
                for g in listed.json()
                if g["id"] == match[2]
                or (g["member_id"], g["connection_id"])
                == (sent.get("member_id"), sent.get("connection_id"))
            )
            changed = {k: v for k, v in sent.items() if k in row and v is not None}
            keys = await self._keys_for({**row, **changed}, device, family_id)
            answer = await self._signed_in(  # type: ignore[attr-defined]
                request, request.method, request.url.path, json={**sent, "emergency_keys": keys}
            )
        if not answer.is_success:
            return answer
        grant = answer.json()
        if not grant["active"] or not grant["can_set_keys"]:
            return answer
        if grant["key_epoch"] == 0:  # a released epoch is replaced only when the server asks
            keys = await self._keys_for(grant, device, family_id)
            keyed = await self._signed_in(  # type: ignore[attr-defined]
                request, "PATCH", f"{path}/{grant['id']}", json={"emergency_keys": keys}
            )
            if not keyed.is_success:
                return answer  # as in the app: the grant stands, its keys follow later
            grant = keyed.json()
        if grant["snapshot_as_of"] is None and not grant["rekey_required"]:
            await self._keep_copy(request, device, family_id, grant)
        return httpx.Response(answer.status_code, json=grant, request=request)

    @staticmethod
    async def _keys_for(grant: dict[str, Any], device: Any, family_id: uuid.UUID) -> dict[str, Any]:
        from sqlalchemy import select

        from app import db
        from app.models.connection import UnitConnection
        from app.models.family_key import FamilyKey
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        async with db.SessionLocal() as session:
            connection = await session.get(UnitConnection, uuid.UUID(grant["connection_id"]))
            assert connection is not None
            contact_id = connection.other_family(family_id)
            contact = await session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == contact_id)
            )
            assert contact is not None and contact.pub_vault is not None
        bundle = device.bundle(family_id)
        return emergency_keys(
            grant,
            grant["key_epoch"] + 1,
            dk=bytes(bundle.dk_private if grant["include_private"] else bundle.dk_standard),
            family_id=family_id,
            owner_id=device.user_id,
            owner_email=device.email,
            contact_family_id=contact_id,
            contact_pub_vault=bytes(contact.pub_vault),
            pub_recovery=await get_recovery_hsm_client().get_pub_recovery(),
        )[1]

    async def _keep_copy(
        self, request: httpx.Request, device: Any, family_id: uuid.UUID, grant: dict[str, Any]
    ) -> None:
        """Seal the report the grant covers under K_emergency, ready for a release."""
        grant_id = grant["id"]
        base = f"/families/{family_id}/breakglass/grants/{grant_id}/snapshot"
        signed_in = self._signed_in  # type: ignore[attr-defined]
        prepared = await signed_in(
            request,
            "POST",
            f"{base}/prepare",
            extensions={"private_records": grant["include_private"]},
        )
        if prepared.status_code != 201:
            return
        copy = prepared.json()
        bundle = device.bundle(family_id)
        value = seal.b64u_decode(copy["wrapped_key"])
        dk = bundle.dk_private if value[0] == seal.SLOT_PRIVATE else bundle.dk_standard
        _, k = seal.unwrap_under_family_key(
            bytes(dk), value=value, aad=seal.emergency_key_aad(uuid.UUID(grant_id), copy["epoch"])
        )
        envelope = seal.seal(
            purpose="emergency",
            blob_id=uuid.UUID(copy["blob_id"]),
            plaintext=seal.frame(
                seal.meta_json(
                    as_of=copy["as_of"],
                    content_type="application/json",
                    filename=None,
                    subject_label=None,
                ),
                json.dumps(copy["report"]).encode(),
            ),
            k_link=k,
        )
        blob = f"/families/{family_id}/outward-blobs/{copy['blob_id']}"
        stored = await signed_in(request, "PUT", blob, content=envelope)
        assert stored.status_code == 204, stored.text
        done = await signed_in(
            request,
            "POST",
            f"{base}/activate",
            json={"blob_id": copy["blob_id"], "epoch": copy["epoch"]},
        )
        assert done.status_code == 204, done.text

    async def _released(
        self, request: httpx.Request, answer: httpx.Response, device: Any
    ) -> httpx.Response:
        """The contact's device joins both shares of a release and can open its copy."""
        from tests.device_sharing import SealedCopy

        if not _REQUESTS.fullmatch(request.url.path) or not answer.is_success:
            return answer
        await answer.aread()
        acting = request.url.params.get("family_id")
        if acting and uuid.UUID(acting) not in device.families:
            await self._find_keys(device, uuid.UUID(acting))  # type: ignore[attr-defined]
        rows = answer.json()
        for row in rows if isinstance(rows, list) else [rows]:
            release = row.get("emergency")
            if not release or not release["snapshot"]:
                continue
            grant_id, epoch = uuid.UUID(row["grant_id"]), release["epoch"]
            aads = {
                "wrapped_share_a": seal.share_a_aad(grant_id, epoch),
                "wrapped_share_b_release": seal.share_b_release_aad(
                    grant_id, uuid.UUID(release["request_id"]), epoch
                ),
            }
            for family_id in device.families:
                pair = xwing_keygen_derand(bytes(device.bundle(family_id).priv_vault_seed))
                try:
                    shares = [
                        unwrap_key_from_xwing(pair, seal.b64u_decode(release[name]), aad=aad)
                        for name, aad in aads.items()
                    ]
                except Exception:  # noqa: BLE001, S112 - wrapped to another family of this login
                    continue
                k = seal.emergency_key(
                    *shares,
                    family_id=uuid.UUID(release["owner_family_id"]),
                    grant_id=grant_id,
                    epoch=epoch,
                )
                token = release["snapshot"]["token"]
                self.copies[token] = SealedCopy(k, b"", None)  # type: ignore[attr-defined]
                row["url"] = release["snapshot"]["url"]
        return httpx.Response(answer.status_code, json=rows, request=request)
