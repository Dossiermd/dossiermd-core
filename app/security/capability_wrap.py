"""HKDF capability-key wrapping for single-token PATs (`dmk_`), MCP tokens (`dmc_`/`dma_`/`dmr_`),
OAuth 2.1 authorization codes, and Teen Graduation (`#token=...&gk=...`).

Security invariants:
* Database rows store ONLY ciphertext wrapped under an HKDF key derived from the high-entropy
  256-bit capability secret that ONLY the caller holds (never stored in SQL — SQL stores only
  SHA-256 `token_hash`). A full database dump yields zero usable keys.
* PATs (`dmk_`) and MCP tokens (`dmc_`, `dma_`, `dmr_`) wrap **ONLY `DK_Standard`** (32 bytes) —
  `DK_Private` (`0x02`) is NEVER wrapped onto an API key or AI assistant grant.
* Write-only PATs (`dmk_wo_`) leave `wrapped_dk_standard = NULL` and write solely via
  `open_public_family_cipher` (`Pub_Vault` `Envelope v3`).
"""

from __future__ import annotations

import os
import struct
import uuid

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.security.vault_grant import VaultKeyBundle


def _hkdf_key(secret: str, info: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=info,
    ).derive(secret.encode("utf-8"))


# --- 1. Personal Access Tokens (dmk_) -----------------------------------------
def _pack_tier1(
    dk_standard: bytes | bytearray, priv_vault_seed: bytes | bytearray | None = None
) -> bytes:
    if len(dk_standard) != 32:
        raise ValueError("dk_standard must be 32 bytes")
    if priv_vault_seed is not None:
        if len(priv_vault_seed) != 32:
            raise ValueError("priv_vault_seed must be 32 bytes")
        return bytes(dk_standard) + bytes(priv_vault_seed)
    return bytes(dk_standard)


def _unpack_tier1(pt: bytes) -> tuple[bytearray, bytearray | None]:
    if len(pt) == 32:
        return bytearray(pt), None
    if len(pt) == 64:
        return bytearray(pt[:32]), bytearray(pt[32:64])
    raise ValueError("invalid wrapped Tier-1 key payload length")


def wrap_dk_for_pat(
    raw_token: str,
    *,
    family_id: uuid.UUID,
    dk_standard: bytes | bytearray,
    priv_vault_seed: bytes | bytearray | None = None,
) -> bytes:
    pt = _pack_tier1(dk_standard, priv_vault_seed)
    aad = f"dm-pat-wrap-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_token, aad)
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, pt, aad)


def unwrap_dk_for_pat(
    raw_token: str, *, family_id: uuid.UUID, wrapped: bytes
) -> tuple[bytearray, bytearray | None]:
    if len(wrapped) not in (12 + 32 + 16, 12 + 64 + 16):
        raise ValueError("invalid wrapped_dk_standard length")
    aad = f"dm-pat-wrap-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_token, aad)
    nonce, ct = wrapped[:12], wrapped[12:]
    return _unpack_tier1(AESGCM(key).decrypt(nonce, ct, aad))


# --- 2. Patient MCP Connector & OAuth 2.1 (dmc_, code -> dma_ / dmr_) ---------
def wrap_dk_for_mcp(
    raw_token: str,
    *,
    family_id: uuid.UUID,
    dk_standard: bytes | bytearray,
    priv_vault_seed: bytes | bytearray | None = None,
) -> bytes:
    pt = _pack_tier1(dk_standard, priv_vault_seed)
    aad = f"dm-mcp-wrap-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_token, aad)
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, pt, aad)


def unwrap_dk_for_mcp(
    raw_token: str, *, family_id: uuid.UUID, wrapped: bytes
) -> tuple[bytearray, bytearray | None]:
    if len(wrapped) not in (12 + 32 + 16, 12 + 64 + 16):
        raise ValueError("invalid MCP wrapped_dk_standard length")
    aad = f"dm-mcp-wrap-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_token, aad)
    nonce, ct = wrapped[:12], wrapped[12:]
    return _unpack_tier1(AESGCM(key).decrypt(nonce, ct, aad))


def wrap_dk_for_mcp_code(
    raw_code: str,
    *,
    family_id: uuid.UUID,
    dk_standard: bytes | bytearray,
    priv_vault_seed: bytes | bytearray | None = None,
) -> bytes:
    pt = _pack_tier1(dk_standard, priv_vault_seed)
    aad = f"dm-mcp-code-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_code, aad)
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, pt, aad)


def unwrap_dk_for_mcp_code(
    raw_code: str, *, family_id: uuid.UUID, wrapped: bytes
) -> tuple[bytearray, bytearray | None]:
    if len(wrapped) not in (12 + 32 + 16, 12 + 64 + 16):
        raise ValueError("invalid MCP code wrapped_dk length")
    aad = f"dm-mcp-code-v1|{family_id}".encode("ascii")
    key = _hkdf_key(raw_code, aad)
    nonce, ct = wrapped[:12], wrapped[12:]
    return _unpack_tier1(AESGCM(key).decrypt(nonce, ct, aad))


# --- 3. Teen Graduation (#token=...&gk=...) -----------------------------------
def seal_graduation_bundle(
    gk_secret: str, *, invitation_id: uuid.UUID, bundle: VaultKeyBundle
) -> bytes:
    flags = 0
    parts = [bytes(bundle.dk_standard)]
    if bundle.dk_private is not None:
        flags |= 0x01
        parts.append(bytes(bundle.dk_private))
    if bundle.priv_vault_seed is not None:
        flags |= 0x02
        parts.append(bytes(bundle.priv_vault_seed))
    if bundle.priv_vault_private_seed is not None:
        flags |= 0x04
        parts.append(bytes(bundle.priv_vault_private_seed))
    if bundle.graduation_seed is not None:
        flags |= 0x08
        parts.append(bytes(bundle.graduation_seed))
    header = bundle.family_id.bytes + struct.pack(">HB", bundle.key_epoch, flags)
    aad = f"dm-grad-wrap-v1|{invitation_id}|{bundle.family_id}".encode("ascii")
    key = _hkdf_key(gk_secret, aad)
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, header + b"".join(parts), aad)


def open_graduation_bundle(
    gk_secret: str,
    *,
    invitation_id: uuid.UUID,
    expected_family_id: uuid.UUID,
    wrapped: bytes,
) -> VaultKeyBundle:
    aad = f"dm-grad-wrap-v1|{invitation_id}|{expected_family_id}".encode("ascii")
    key = _hkdf_key(gk_secret, aad)
    nonce, ct = wrapped[:12], wrapped[12:]
    pt = AESGCM(key).decrypt(nonce, ct, aad)
    fam_id = uuid.UUID(bytes=pt[:16])
    if fam_id != expected_family_id:
        raise ValueError("graduation family mismatch")
    if len(pt) < 19:
        raise ValueError("invalid graduation bundle length")
    key_epoch, flags = struct.unpack(">HB", pt[16:19])
    if flags & ~0x0F or len(pt) != 19 + 32 * (1 + bin(flags).count("1")):
        raise ValueError("invalid graduation bundle")
    off = 19
    dk_std = bytearray(pt[off : off + 32])
    off += 32
    dk_priv = None
    if flags & 0x01:
        dk_priv = bytearray(pt[off : off + 32])
        off += 32
    pv_seed = None
    if flags & 0x02:
        pv_seed = bytearray(pt[off : off + 32])
        off += 32
    pvp_seed = None
    if flags & 0x04:
        pvp_seed = bytearray(pt[off : off + 32])
        off += 32
    grad_seed = None
    if flags & 0x08:
        grad_seed = bytearray(pt[off : off + 32])
        off += 32
    return VaultKeyBundle(
        family_id=fam_id,
        key_epoch=key_epoch,
        dk_standard=dk_std,
        dk_private=dk_priv,
        priv_vault_seed=pv_seed,
        priv_vault_private_seed=pvp_seed,
        graduation_seed=grad_seed,
    )
