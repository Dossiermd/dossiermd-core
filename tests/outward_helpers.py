"""Shared helpers for the device-sealed outward sharing tests (ADR-0061).

A member of a ``tno_v3`` family whose device sends the family's STANDARD key only (the
prepare routes refuse a grant carrying the private slot), plus the reference seal the
clients implement, so a test can play the device end to end.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

from app.security import outward_seal as seal
from app.security.grant_context import EPOCH_STORE
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_outward_reports import Keyed, _bundle, _member, _review_token

__all__ = ["Device", "device_member", "_review_token"]

PASSWORD = "ABCDEFGHJKMN"


class Device(Keyed):
    """A ``Keyed`` member whose grant can be narrowed to the standard slot."""

    standard_only = True

    def bundle(self) -> VaultKeyBundle:
        full = _bundle(self.reg)
        if not self.standard_only:
            return full
        return VaultKeyBundle(
            family_id=full.family_id,
            key_epoch=full.key_epoch,
            dk_standard=full.dk_standard,
            dk_private=None,
            priv_vault_seed=full.priv_vault_seed,
            priv_vault_private_seed=None,
        )

    def headers(self, method: str, path: str) -> dict[str, str]:
        grant = seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=self.bundle(),
            bearer_token=self.access,
            method=method,
            path=path,
            timestamp=int(time.time()),
        )
        return {"Authorization": f"Bearer {self.access}", "X-Vault-Grant": grant}

    def bare(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"}

    async def put(self, path: str, content: bytes):  # type: ignore[no-untyped-def]
        return await self.client.put(
            path,
            content=content,
            headers={**self.headers("PUT", path), "content-type": "application/octet-stream"},
        )

    async def delete(self, path: str):  # type: ignore[no-untyped-def]
        return await self.client.delete(path, headers=self.headers("DELETE", path))


async def device_member(client: Any, prefix: str) -> tuple[Device, str]:
    keyed, mid = await _member(client, prefix)
    return Device(keyed.client, keyed.reg, keyed.access), mid


def sealed_report(
    blob_id: str, body: bytes, *, password: bool, purpose: str = "report"
) -> tuple[bytes, bytes, seal.PasswordKeys | None, bytes]:
    """``(envelope, k_link, password_keys, auth_salt)`` as a device would build them."""
    k_link = os.urandom(32)
    salt = os.urandom(16)
    keys = seal.password_keys(PASSWORD, salt) if password else None
    plaintext = seal.frame(
        seal.meta_json(
            as_of="2026-12-05T00:00:00Z",
            content_type="application/json",
            filename=None,
            subject_label=None,
        ),
        body,
    )
    envelope = seal.seal(
        purpose=purpose,
        blob_id=uuid.UUID(blob_id),
        plaintext=plaintext,
        k_link=k_link,
        pw_root=keys.pw_root if keys else None,
    )
    return envelope, k_link, keys, salt


async def open_handle(client: Any, purpose: str, token: str) -> dict[str, str]:
    opened = await client.post("/capabilities/open", json={"purpose": purpose, "token": token})
    assert opened.status_code == 200, opened.text
    return {"X-Capability-Handle": opened.json()["handle"]}
