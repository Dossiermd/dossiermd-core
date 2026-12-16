"""Client adapter for the TNO v3 Key-Hierarchy Coordinator (``khs`` / ``kms/``).

Supports two seamless execution backends matching :mod:`app.security.kms`:
* ``local`` — derives ``OPRF_Master_Seed`` and ``Instance_Identity_Key`` in-process from
  ``Settings.master_key_bytes`` (used by zero-config self-host ``docker compose`` local mode
  and SQLite unit tests).
* ``service`` — calls the isolated ``kms`` sidecar over ``DM_KMS_SERVICE_URL``
  (``http://kms:8002``), so neither ``OPRF_Master_Seed``, ``OPAQUE_Static_Seed``, nor
  ``Instance_Identity_Key`` ever enters the internet-facing ``api`` process.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import HTTPException

from app.config import get_settings
from app.security.opaque import (
    hash_to_p256_scalar,
    oprf_evaluate,
    p256_ecdh_x,
    p256_public_from_scalar,
)
from app.security.vault_grant import (
    SignedGrantEpoch,
    VaultGrantError,
    sign_grant_epoch,
    verify_grant_epoch,
)
from app.security.xwing import XWingKeyPair, xwing_keygen_derand


def _hkdf32(ikm: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(ikm)


def parse_grant_epochs_payload(
    data: dict[str, Any], *, now: int | None = None
) -> tuple[tuple[bytes, SignedGrantEpoch], tuple[bytes, SignedGrantEpoch]]:
    """Parse and verify Ed25519 signatures on ``/grant-epochs`` JSON before expanding keys."""
    out: list[tuple[bytes, SignedGrantEpoch]] = []
    for slot_name in ("current", "previous"):
        slot = data[slot_name]
        seed = base64.b64decode(slot["seed"])
        if slot.get("public_key"):
            pub_bytes = base64.b64decode(slot["public_key"])
        else:
            kp = xwing_keygen_derand(seed)
            try:
                pub_bytes = kp.public_key
            finally:
                kp.zeroize()
        issuer_b64 = slot.get("issuer_public_key") or data["issuer_public_key"]
        signed = SignedGrantEpoch(
            kid=str(slot["kid"]),
            issued_at=int(slot["issued_at"]),
            expires_at=int(slot["expires_at"]),
            public_key=pub_bytes,
            issuer_public_key=base64.b64decode(issuer_b64),
            signature=base64.b64decode(slot["signature"]),
        )
        verify_grant_epoch(signed, now=now)
        out.append((seed, signed))
    return out[0], out[1]


@dataclass(frozen=True)
class OprfEvaluation:
    evaluated_element: bytes  # 33-byte SEC1 P-256 point
    server_public_key: bytes  # 33-byte SEC1 P-256 point
    dh2: bytes | None = None  # 32-byte ECDH X-coordinate (when client_eph_pub provided)


class KhsClient:
    """Unified local / remote coordinator client."""

    def __init__(self) -> None:
        self._aclient: httpx.AsyncClient | None = None
        self._aclient_loop: object | None = None

    def _is_service(self) -> bool:
        return get_settings().kms_backend == "service"

    async def _http(self) -> httpx.AsyncClient:
        import asyncio

        loop = asyncio.get_running_loop()
        if self._aclient is None or self._aclient_loop is not loop:
            self._aclient = httpx.AsyncClient(timeout=5.0)
            self._aclient_loop = loop
        return self._aclient

    def _headers(self) -> dict[str, str]:
        s = get_settings()
        tok = s.kms_service_token.get_secret_value()
        return {
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
        }

    def _base_url(self) -> str:
        return get_settings().kms_service_url.rstrip("/")

    async def evaluate_oprf(
        self,
        *,
        user_ref: str,
        cred_version: int = 1,
        blinded_element: bytes,
        client_eph_pub: bytes | None = None,
        is_dummy: bool = False,
    ) -> OprfEvaluation:
        if self._is_service():
            client = await self._http()
            payload: dict[str, object] = {
                "user_ref": user_ref,
                "cred_version": cred_version,
                "blinded_element": base64.b64encode(blinded_element).decode("ascii"),
                "is_dummy": is_dummy,
            }
            if client_eph_pub is not None:
                payload["client_eph_pub"] = base64.b64encode(client_eph_pub).decode("ascii")
            try:
                resp = await client.post(
                    f"{self._base_url()}/oprf/evaluate",
                    json=payload,
                    headers=self._headers(),
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise HTTPException(503, "key service temporarily unavailable") from exc
            data = resp.json()
            return OprfEvaluation(
                evaluated_element=base64.b64decode(data["evaluated_element"]),
                server_public_key=base64.b64decode(data["server_public_key"]),
                dh2=base64.b64decode(data["dh2"]) if data.get("dh2") else None,
            )

        master = get_settings().khs_seed_bytes()
        oprf_seed = _hkdf32(master, b"dossiermd-khs-oprf-v1")
        static_seed = _hkdf32(master, b"dossiermd-khs-opaque-static-v1")
        domain = b"dummy:" if is_dummy else b"user:"
        info = domain + user_ref.encode("utf-8") + f"|v={cred_version}".encode("ascii")
        oprf_scalar = hash_to_p256_scalar(oprf_seed, info)
        static_scalar = hash_to_p256_scalar(static_seed, info)
        evaluated = oprf_evaluate(oprf_scalar, blinded_element)
        server_pub = p256_public_from_scalar(static_scalar)
        dh2: bytes | None = None
        if client_eph_pub is not None:
            dh2 = p256_ecdh_x(static_scalar, client_eph_pub)
        return OprfEvaluation(
            evaluated_element=evaluated,
            server_public_key=server_pub,
            dh2=dh2,
        )

    async def compute_pub_vault_mac(
        self,
        family_id: UUID,
        key_epoch_or_pub: int | bytes = 1,
        slot: int = 1,
        pub_key: bytes | None = None,
        *,
        key_epoch: int | None = None,
        pub_vault: bytes | None = None,
    ) -> bytes:
        if isinstance(key_epoch_or_pub, (bytes, bytearray)):
            eff_epoch = key_epoch if key_epoch is not None else 1
            eff_pub = bytes(key_epoch_or_pub)
        else:
            eff_epoch = key_epoch if key_epoch is not None else int(key_epoch_or_pub)
            raw_pk = pub_key if pub_key is not None else pub_vault
            if raw_pk is None:
                raise ValueError("pub_key is required")
            eff_pub = bytes(raw_pk)

        if self._is_service():
            client = await self._http()
            try:
                resp = await client.post(
                    f"{self._base_url()}/pub-vault/mac",
                    json={
                        "family_id": str(family_id),
                        "key_epoch": eff_epoch,
                        "slot": int(slot),
                        "pub_key": base64.b64encode(eff_pub).decode("ascii"),
                    },
                    headers=self._headers(),
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise HTTPException(503, "key service temporarily unavailable") from exc
            return base64.b64decode(resp.json()["mac"])

        master = get_settings().khs_seed_bytes()
        mac_key = _hkdf32(master, b"dossiermd-khs-pub-vault-mac-v1")
        msg = (
            b"pub_vault|"
            + family_id.bytes
            + int(eff_epoch).to_bytes(2, "big")
            + bytes([int(slot)])
            + eff_pub
        )
        return hmac.new(mac_key, msg, hashlib.sha256).digest()

    async def verify_pub_vault_mac(
        self,
        family_id: UUID,
        key_epoch_or_pub: int | bytes,
        expected_mac_or_slot: bytes | int,
        pub_key: bytes | None = None,
        expected_mac: bytes | None = None,
    ) -> bool:
        if isinstance(key_epoch_or_pub, (bytes, bytearray)) and isinstance(
            expected_mac_or_slot, (bytes, bytearray)
        ):
            eff_epoch = 1
            eff_slot = 1
            eff_pub = bytes(key_epoch_or_pub)
            eff_expected = bytes(expected_mac_or_slot)
        else:
            if pub_key is None or expected_mac is None or not isinstance(expected_mac_or_slot, int):
                raise ValueError("pub_key and expected_mac are required")
            eff_epoch = int(key_epoch_or_pub)
            eff_slot = int(expected_mac_or_slot)
            eff_pub = bytes(pub_key)
            eff_expected = bytes(expected_mac)

        if len(eff_expected) != 32:
            return False
        if self._is_service():
            client = await self._http()
            try:
                resp = await client.post(
                    f"{self._base_url()}/pub-vault/mac",
                    json={
                        "family_id": str(family_id),
                        "key_epoch": eff_epoch,
                        "slot": eff_slot,
                        "pub_key": base64.b64encode(eff_pub).decode("ascii"),
                        "expected_mac": base64.b64encode(eff_expected).decode("ascii"),
                    },
                    headers=self._headers(),
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise HTTPException(503, "key service temporarily unavailable") from exc
            return bool(resp.json()["valid"])

        actual = await self.compute_pub_vault_mac(family_id, eff_epoch, eff_slot, eff_pub)
        return hmac.compare_digest(actual, eff_expected)

    async def fetch_cluster_grant_epoch_seeds(
        self, *, now: int | None = None
    ) -> tuple[tuple[bytes, SignedGrantEpoch], tuple[bytes, SignedGrantEpoch]] | None:
        """Fetch and verify cluster-shared grant epoch seeds without expanding known keys."""
        if not self._is_service():
            return None
        client = await self._http()
        try:
            resp = await client.get(f"{self._base_url()}/grant-epochs", headers=self._headers())
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "key service temporarily unavailable") from exc
        return parse_grant_epochs_payload(resp.json(), now=now)

    async def sync_cluster_grant_epochs(
        self,
    ) -> tuple[tuple[XWingKeyPair, SignedGrantEpoch], tuple[XWingKeyPair, SignedGrantEpoch]] | None:
        """Fetch cluster-shared pre-signed grant epochs from ``kms`` in ``service`` mode."""
        raw = await self.fetch_cluster_grant_epoch_seeds()
        if raw is None:
            return None
        out: list[tuple[XWingKeyPair, SignedGrantEpoch]] = []
        try:
            for seed, signed in raw:
                kp = xwing_keygen_derand(seed)
                if kp.public_key != signed.public_key:
                    kp.zeroize()
                    raise VaultGrantError("grant epoch seed does not match signed public key")
                out.append((kp, signed))
        except Exception:
            for existing_kp, _ in out:
                existing_kp.zeroize()
            raise
        return out[0], out[1]

    async def sync_worker_epochs(
        self,
    ) -> tuple[tuple[str, int, XWingKeyPair], tuple[str, int, XWingKeyPair]] | None:
        """Fetch cluster-shared ``Priv_Worker_Epoch`` seeds for the background worker."""
        if not self._is_service():
            return None
        client = await self._http()
        try:
            resp = await client.get(f"{self._base_url()}/worker-epochs", headers=self._headers())
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "key service temporarily unavailable") from exc
        data = resp.json()
        out: list[tuple[str, int, XWingKeyPair]] = []
        for slot_name in ("current", "previous"):
            slot = data[slot_name]
            kp = xwing_keygen_derand(base64.b64decode(slot["seed"]))
            out.append((str(slot["kid"]), int(slot["expires_at"]), kp))
        return out[0], out[1]

    async def fetch_worker_public_epoch(self) -> tuple[str, int, bytes] | None:
        """Fetch ``Pub_Worker_Epoch`` for ``api`` sealing without exposing worker private seeds."""
        if not self._is_service():
            return None
        client = await self._http()
        try:
            resp = await client.get(
                f"{self._base_url()}/worker-epochs/public", headers=self._headers()
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "key service temporarily unavailable") from exc
        data = resp.json()
        if not data.get("public_key"):
            return None
        return (
            str(data["kid"]),
            int(data["expires_at"]),
            base64.b64decode(str(data["public_key"])),
        )

    def local_identity_public_key(self) -> bytes:
        master = get_settings().khs_seed_bytes()
        sk = Ed25519PrivateKey.from_private_bytes(
            _hkdf32(master, b"dossiermd-khs-identity-ed25519-v1")
        )
        return sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def sign_local_epoch(
        self, *, kid: str, issued_at: int, expires_at: int, epoch_public_key: bytes
    ) -> SignedGrantEpoch:
        master = get_settings().khs_seed_bytes()
        sk = Ed25519PrivateKey.from_private_bytes(
            _hkdf32(master, b"dossiermd-khs-identity-ed25519-v1")
        )
        return sign_grant_epoch(
            kid=kid,
            issued_at=issued_at,
            expires_at=expires_at,
            epoch_public_key=epoch_public_key,
            identity_private_key=sk,
        )


_KHS_CLIENT = KhsClient()


def get_khs_client() -> KhsClient:
    return _KHS_CLIENT
