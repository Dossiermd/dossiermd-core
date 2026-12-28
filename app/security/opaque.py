"""OPAQUE zero-knowledge password authentication and MUK derivation, following the
structure of RFC 9807 but NOT byte-compatible with it or with other RFC 9807 implementations.

Suite: ``OPAQUE-P256-SHA256`` shape (RFC 9497 ``OPRF(P-256, SHA-256)`` with RFC 9380
``P256_XMD:SHA-256_SSWU_RO_`` hash-to-curve + 3DH AKE over NIST P-256 + client-side
``Argon2id`` key stretching as in RFC 9807 §7.2). One deliberate departure: the OPRF Finalize
hash ends with the non-standard ``_OPRF_FINALIZE_DST`` (``Finalize-OPRFV1-\x00-P256-SHA256``)
where RFC 9497 §3.3.1 appends the bare string ``"Finalize"``, so OPRF outputs (and everything
derived from them) differ from the RFC test vectors. Interoperability is only with our own
twins, pinned on ``tests/fixtures/tno_crypto_vectors_v1.json``.

Security properties:
* The user's password (and optional 31-char Client Secret Key) never leaves the device.
* Postgres stores only ``opaque_record`` (``130 bytes``, version prefix ``0x02``); per-user OPRF
  scalar ``k_u`` is derived inside ``khs/`` from ``KHS_Master_Seed`` and never stored in SQL, so
  a stolen Postgres dump gets **0 offline guesses/sec**.
* Unknown logins run a full dummy OPRF + masked ``KE2`` (``259 bytes``) using a deterministic
  HMAC-derived scalar + static public key so ``KE1 -> KE2`` leaks no account-existence oracle.
  The dummy record is keyed by a server secret (``opaque_dummy_seed``, derived from
  ``DM_JWT_SECRET``), never a constant: with the seed, a dummy ``KE2`` can be unmasked.
* The account-failure budget (``ratelimit.py``) is charged when a login ceremony STARTS
  (``/auth/opaque/login/start``, ``KE1 -> KE2``) and refunded by a valid ``KE3``; a failed
  ``KE3`` adds no second charge. A ceremony that is started and never finished therefore
  counts as a failed attempt against that account.

Twin implementations (pinned on ``tests/fixtures/tno_crypto_vectors_v1.json``):
* Web: ``web/src/lib/tnoCrypto.ts``
* Android: ``android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt``
* iOS: ``ios/DossierMD/Security/TnoCrypto.swift``
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import string
import struct
import unicodedata
from dataclasses import dataclass, field
from uuid import UUID

from argon2.low_level import Type as Argon2Type
from argon2.low_level import hash_secret_raw
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF, HKDFExpand

# --- NIST P-256 (secp256r1) curve constants ----------------------------------
P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
P256_A = P256_P - 3
P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
P256_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
P256_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_SSWU_Z = (P256_P - 10) % P256_P
_SQRT_EXP = (P256_P + 1) // 4

_OPRF_HASH_DST = b"HashToGroup-OPRFV1-\x00-P256-SHA256"
_OPRF_SCALAR_DST = b"HashToScalar-OPRFV1-\x00-P256-SHA256"
_OPRF_DERIVE_KEY_PAIR_DST = b"DeriveKeyPairOPRFV1-\x00-P256-SHA256"
_OPRF_FINALIZE_DST = b"Finalize-OPRFV1-\x00-P256-SHA256"

# --- RFC 9807 OPAQUE-P256-SHA256 & Argon2id constants ------------------------
ARGON2_TIME_COST = 2
ARGON2_MEMORY_COST = 19456  # KiB (19 MiB)
ARGON2_PARALLELISM = 1
ARGON2_HASH_LEN = 32

OPAQUE_CONTEXT = b"dossiermd-opaque-v2"
OPAQUE_SERVER_IDENTITY = b"dossiermd-server"
OPAQUE_RECORD_VERSION = 0x02
OPAQUE_ENVELOPE_LEN = 64  # envelope_nonce(32) || auth_tag(32)
OPAQUE_RECORD_LEN = 1 + 33 + 32 + OPAQUE_ENVELOPE_LEN  # 130 bytes
OPAQUE_KE1_LEN = 33 + 32 + 33  # 98 bytes
OPAQUE_MASKED_RESPONSE_LEN = 33 + OPAQUE_ENVELOPE_LEN  # 97 bytes
OPAQUE_KE2_BODY_LEN = 33 + 32 + OPAQUE_MASKED_RESPONSE_LEN + 32 + 33  # 227 bytes
OPAQUE_KE2_LEN = OPAQUE_KE2_BODY_LEN + 32  # 259 bytes
OPAQUE_KE3_LEN = 32

RECOVERY_WRAP_V4_VERSION = 0x04
RECOVERY_WRAP_V4_LEN = 1 + 16 + 12 + 128 + 16  # 173 bytes

SECRET_KEY_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # noqa: S105 — unambiguous 32-symbol alphabet

Point = tuple[int, int] | None  # None represents point at infinity


class OpaqueProtocolError(Exception):
    """Raised when an OPAQUE message is malformed or MAC verification fails."""


# --- NIST P-256 curve helpers (OpenSSL constant-time ECDH scalar mul) --------
def _mod_inv(x: int, m: int) -> int:
    if x % m == 0:
        raise OpaqueProtocolError("modular inverse of zero")
    return pow(x, m - 2, m)


def _mod_sqrt(a: int) -> int | None:
    a %= P256_P
    if a == 0:
        return 0
    r = pow(a, _SQRT_EXP, P256_P)
    if (r * r) % P256_P != a:
        return None
    return r


def _is_on_curve(pt: Point) -> bool:
    if pt is None:
        return False
    x, y = pt
    if not (0 <= x < P256_P and 0 <= y < P256_P):
        return False
    lhs = (y * y) % P256_P
    rhs = (pow(x, 3, P256_P) + P256_A * x + P256_B) % P256_P
    return lhs == rhs


def _point_add(p1: Point, p2: Point) -> Point:
    """Affine P-256 point addition (used solely for public RFC 9380 hash_to_curve q0 + q1)."""
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % P256_P == 0:
            return None
        lam = ((3 * x1 * x1 + P256_A) * _mod_inv((2 * y1) % P256_P, P256_P)) % P256_P
    else:
        lam = ((y2 - y1) * _mod_inv((x2 - x1) % P256_P, P256_P)) % P256_P
    x3 = (lam * lam - x1 - x2) % P256_P
    y3 = (lam * (x1 - x3) - y1) % P256_P
    return (x3, y3)


def compress_p256_point(pt: Point) -> bytes:
    """SEC1 compressed encoding (33 bytes)."""
    if pt is None or not _is_on_curve(pt):
        raise OpaqueProtocolError("cannot serialize point at infinity or off-curve point")
    x, y = pt
    prefix = 0x03 if (y & 1) else 0x02
    return bytes([prefix]) + x.to_bytes(32, "big")


def decompress_p256_point(raw: bytes) -> tuple[int, int]:
    """Decode and validate a 33-byte SEC1 compressed non-identity P-256 point."""
    if len(raw) != 33 or raw[0] not in (0x02, 0x03):
        raise OpaqueProtocolError("invalid P-256 compressed point encoding")
    x = int.from_bytes(raw[1:], "big")
    if x >= P256_P:
        raise OpaqueProtocolError("P-256 x coordinate out of range")
    rhs = (pow(x, 3, P256_P) + P256_A * x + P256_B) % P256_P
    y = _mod_sqrt(rhs)
    if y is None:
        raise OpaqueProtocolError("point is not on P-256 curve")
    if (y & 1) != (raw[0] & 1):
        y = P256_P - y
    pt = (x, y)
    if not _is_on_curve(pt):
        raise OpaqueProtocolError("point validation failed")
    return pt


def p256_public_from_scalar(scalar: int) -> bytes:
    """Constant-time ``scalar * G`` -> 33-byte SEC1 compressed P-256 point."""
    k = scalar % P256_N
    if k == 0:
        raise OpaqueProtocolError("cannot derive public key from zero scalar")
    return (
        ec.derive_private_key(k, ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint)
    )


def p256_ecdh_x(scalar: int, peer_sec1: bytes) -> bytes:
    """Constant-time P-256 ECDH -> 32-byte shared X-coordinate (RFC 9807 3DH)."""
    k = scalar % P256_N
    if k == 0:
        raise OpaqueProtocolError("invalid zero ECDH scalar")
    decompress_p256_point(peer_sec1)
    try:
        peer_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_sec1)
    except ValueError as exc:
        raise OpaqueProtocolError("invalid P-256 peer point") from exc
    return ec.derive_private_key(k, ec.SECP256R1()).exchange(ec.ECDH(), peer_pub)


def p256_const_time_mul(k: int, raw_sec1: bytes) -> bytes:
    """Constant-time P-256 scalar multiplication via OpenSSL ``ec.ECDH()`` -> 33-byte SEC1 point.

    Recovers the compressed point ``Q = k*P`` from two constant-time ECDH X-coordinates
    ``x(k*P)`` and ``x((k+1)*P)`` via the unique chord equation on prime-order P-256.
    Zero variable-time Python scalar multiplication and zero ``ctypes`` fallbacks.
    """
    scalar = k % P256_N
    if scalar == 0:
        raise OpaqueProtocolError("cannot multiply by zero scalar")
    x1, y1 = decompress_p256_point(raw_sec1)
    if (x1, y1) == (P256_GX, P256_GY):
        return p256_public_from_scalar(scalar)
    try:
        peer_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw_sec1)
    except ValueError as exc:
        raise OpaqueProtocolError("invalid P-256 peer point") from exc
    if scalar == 1:
        return raw_sec1
    if scalar == P256_N - 1:
        return bytes([raw_sec1[0] ^ 1]) + raw_sec1[1:]
    x_q_bytes = ec.derive_private_key(scalar, ec.SECP256R1()).exchange(ec.ECDH(), peer_pub)
    x_r_bytes = ec.derive_private_key(scalar + 1, ec.SECP256R1()).exchange(ec.ECDH(), peer_pub)
    x_q = int.from_bytes(x_q_bytes, "big")
    x_r = int.from_bytes(x_r_bytes, "big")
    rhs = (pow(x_q, 3, P256_P) + P256_A * x_q + P256_B) % P256_P
    y_cand = pow(rhs, _SQRT_EXP, P256_P)
    dx_inv = _mod_inv((x_q - x1) % P256_P, P256_P)
    lam = ((y_cand - y1) * dx_inv) % P256_P
    y_q = y_cand if (lam * lam - x_q - x1) % P256_P == x_r else (P256_P - y_cand) % P256_P
    return bytes([0x03 if (y_q & 1) else 0x02]) + x_q_bytes


def _scalar_mul_compressed(k: int, pt: Point) -> bytes:
    """Constant-time P-256 scalar multiplication -> 33-byte SEC1 compressed point."""
    k %= P256_N
    if k == 0 or pt is None or not _is_on_curve(pt):
        raise OpaqueProtocolError("cannot serialize point at infinity or off-curve point")
    if pt == (P256_GX, P256_GY):
        return p256_public_from_scalar(k)
    return p256_const_time_mul(k, compress_p256_point(pt))


def _scalar_mul(k: int, pt: Point) -> Point:
    k %= P256_N
    if k == 0 or pt is None:
        return None
    return decompress_p256_point(_scalar_mul_compressed(k, pt))


# --- RFC 9380 expand_message_xmd + Simplified SWU for P-256 ------------------
def _expand_message_xmd_sha256(msg: bytes, dst: bytes, len_in_bytes: int) -> bytes:
    ell = (len_in_bytes + 31) // 32
    if ell > 255 or len(dst) > 255:
        raise ValueError("invalid XMD parameters")
    dst_prime = dst + bytes([len(dst)])
    z_pad = b"\x00" * 64
    l_i_b_str = struct.pack(">H", len_in_bytes)
    b0 = hashlib.sha256(z_pad + msg + l_i_b_str + b"\x00" + dst_prime).digest()
    b_vals = [hashlib.sha256(b0 + b"\x01" + dst_prime).digest()]
    for i in range(2, ell + 1):
        xored = bytes(a ^ b for a, b in zip(b0, b_vals[-1], strict=True))
        b_vals.append(hashlib.sha256(xored + bytes([i]) + dst_prime).digest())
    return b"".join(b_vals)[:len_in_bytes]


def _map_to_curve_sswu_p256(u: int) -> tuple[int, int]:
    """RFC 9380 §6.6.2 Simplified SWU for P-256 (A != 0, B != 0, p == 3 mod 4)."""
    u %= P256_P
    u2 = (u * u) % P256_P
    tv1 = (_SSWU_Z * u2) % P256_P
    tv2 = (tv1 * tv1 + tv1) % P256_P
    if tv2 == 0:
        x1 = (P256_B * _mod_inv((_SSWU_Z * P256_A) % P256_P, P256_P)) % P256_P
    else:
        inv_tv2 = _mod_inv(tv2, P256_P)
        x1 = ((-P256_B * _mod_inv(P256_A, P256_P)) * (1 + inv_tv2)) % P256_P
    gx1 = (pow(x1, 3, P256_P) + P256_A * x1 + P256_B) % P256_P
    x2 = (tv1 * x1) % P256_P
    gx2 = (pow(x2, 3, P256_P) + P256_A * x2 + P256_B) % P256_P
    y1 = _mod_sqrt(gx1)
    if y1 is not None:
        x, y = x1, y1
    else:
        y2 = _mod_sqrt(gx2)
        if y2 is None:
            raise OpaqueProtocolError("SSWU failed to find quadratic residue")
        x, y = x2, y2
    if (u & 1) != (y & 1):
        y = (P256_P - y) % P256_P
    return (x, y)


def hash_to_p256_group(msg: bytes) -> tuple[int, int]:
    """RFC 9380 ``hash_to_curve`` for ``P256_XMD:SHA-256_SSWU_RO_``."""
    uniform = _expand_message_xmd_sha256(msg, _OPRF_HASH_DST, 96)
    u0 = int.from_bytes(uniform[:48], "big") % P256_P
    u1 = int.from_bytes(uniform[48:], "big") % P256_P
    q0 = _map_to_curve_sswu_p256(u0)
    q1 = _map_to_curve_sswu_p256(u1)
    res = _point_add(q0, q1)
    if res is None:
        raise OpaqueProtocolError("hash_to_group produced identity")
    return res


def hash_to_p256_scalar(seed: bytes, info: bytes = b"", *, dst: bytes = _OPRF_SCALAR_DST) -> int:
    """Derive a non-zero scalar in ``[1, n - 1]`` per RFC 9497 §3.2.1 / §4.3."""
    counter = 0
    while True:
        if counter > 255:
            raise OpaqueProtocolError("hash_to_p256_scalar exceeded 256 iterations")
        uniform = _expand_message_xmd_sha256(
            seed + struct.pack(">H", len(info)) + info + bytes([counter]),
            dst,
            48,
        )
        s = int.from_bytes(uniform, "big") % P256_N
        if s != 0:
            return s
        counter += 1


def _random_scalar() -> int:
    return secrets.randbelow(P256_N - 1) + 1


# --- HKDF / RFC 9807 ExpandLabel & Argon2id KSF helpers ----------------------
def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    eff_salt = salt if salt else b"\x00" * 32
    return hmac.new(eff_salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    return HKDFExpand(algorithm=hashes.SHA256(), length=length, info=info).derive(prk)


def _expand_label(secret: bytes, label: bytes, context: bytes, length: int) -> bytes:
    """RFC 9807 §3.1 ``ExpandLabel`` with ``"OPAQUE-"`` prefix."""
    full_label = b"OPAQUE-" + label
    hkdf_label = (
        struct.pack(">H", length)
        + bytes([len(full_label)])
        + full_label
        + bytes([len(context)])
        + context
    )
    return _hkdf_expand(secret, hkdf_label, length)


def _ksf_stretch(oprf_output: bytes, *, ksf: str = "argon2id") -> bytes:
    """RFC 9807 §7.2 KSF: Argon2id(t=2, m=19456 KiB, p=1, len=32, salt=0^16) or identity (KAT)."""
    if ksf == "identity":
        return oprf_output
    if ksf != "argon2id":
        raise ValueError(f"unsupported OPAQUE KSF: {ksf!r}")
    return hash_secret_raw(
        secret=oprf_output,
        salt=b"\x00" * 16,
        time_cost=ARGON2_TIME_COST,
        memory_cost=ARGON2_MEMORY_COST,
        parallelism=ARGON2_PARALLELISM,
        hash_len=ARGON2_HASH_LEN,
        type=Argon2Type.ID,
    )


def _normalize_identity(user_identity: str) -> bytes:
    return unicodedata.normalize("NFKC", user_identity.strip().lower()).encode("utf-8")


# --- Client Secret Key formatting (optional Strict TNO add-on) ---------------
def generate_client_secret_key() -> str:
    """Mint a 31-char formatted Secret Key (``DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX`` = ~120 bits)."""
    groups = ["".join(secrets.choice(SECRET_KEY_CHARS) for _ in range(6)) for _ in range(4)]
    return "DM3-" + "-".join(groups)


def normalize_client_secret_key(secret_key: str | None) -> bytes:
    if not secret_key:
        return b""
    cleaned = "".join(ch for ch in secret_key.upper() if ch.isascii() and ch.isalnum())
    return cleaned.encode("ascii")


def _password_input(password: str, secret_key: str | None = None) -> bytes:
    pw_bytes = unicodedata.normalize("NFKC", password).encode("utf-8")
    sk_bytes = normalize_client_secret_key(secret_key)
    if not sk_bytes:
        return pw_bytes
    if len(pw_bytes) > 0xFFFF:
        raise ValueError("password exceeds 65535 UTF-8 bytes")
    return struct.pack(">H", len(pw_bytes)) + pw_bytes + sk_bytes


# --- OPRF (RFC 9497) client & server primitives ------------------------------
def oprf_blind(
    password: str, *, secret_key: str | None = None, blind_scalar: int | None = None
) -> tuple[int, bytes]:
    """Blind password -> ``(blind_scalar, blinded_element[33B])``."""
    b = blind_scalar if blind_scalar is not None else _random_scalar()
    if not (1 <= b < P256_N):
        raise ValueError("blind scalar out of range")
    pt = hash_to_p256_group(_password_input(password, secret_key))
    return b, _scalar_mul_compressed(b, pt)


def oprf_evaluate(oprf_scalar: int, blinded_element: bytes) -> bytes:
    """Server-side OPRF evaluation (runs inside ``khs/``): ``k_u * BlindedElement``."""
    if not (1 <= oprf_scalar < P256_N):
        raise ValueError("invalid OPRF scalar")
    return p256_const_time_mul(oprf_scalar, blinded_element)


def oprf_finalize(
    password: str,
    blind_scalar: int,
    evaluated_element: bytes,
    *,
    secret_key: str | None = None,
) -> bytes:
    """Unblind ``evaluated_element`` and finalize -> 32-byte ``oprf_output``."""
    inv_blind = _mod_inv(blind_scalar, P256_N)
    unblinded = p256_const_time_mul(inv_blind, evaluated_element)
    pw_in = _password_input(password, secret_key)
    transcript = (
        struct.pack(">H", len(pw_in))
        + pw_in
        + struct.pack(">H", len(unblinded))
        + unblinded
        + _OPRF_FINALIZE_DST
    )
    return hashlib.sha256(transcript).digest()


# --- RFC 9807 §4.1 Key Schedule & Envelope -----------------------------------
def _derive_randomized_pwd(oprf_output: bytes, *, ksf: str = "argon2id") -> bytes:
    stretched = _ksf_stretch(oprf_output, ksf=ksf)
    return _hkdf_extract(b"", oprf_output + stretched)


def _cleartext_credentials(server_pub: bytes, server_id: bytes, client_id: bytes) -> bytes:
    return (
        server_pub
        + struct.pack(">H", len(server_id))
        + server_id
        + struct.pack(">H", len(client_id))
        + client_id
    )


def _derive_envelope_keys(
    randomized_pwd: bytes, envelope_nonce: bytes
) -> tuple[bytes, bytes, int, bytes]:
    """Derive ``(auth_key[32], export_key[32], client_priv, client_pub[33])`` per RFC 9807 §4.1."""
    auth_key = _hkdf_expand(randomized_pwd, envelope_nonce + b"AuthKey", 32)
    export_key = _hkdf_expand(randomized_pwd, envelope_nonce + b"ExportKey", 32)
    seed = _hkdf_expand(randomized_pwd, envelope_nonce + b"PrivateKey", 32)
    client_priv = hash_to_p256_scalar(
        seed, b"OPAQUE-DeriveDiffieHellmanKeyPair", dst=_OPRF_DERIVE_KEY_PAIR_DST
    )
    client_pub = p256_public_from_scalar(client_priv)
    return auth_key, export_key, client_priv, client_pub


def derive_muk_from_export_key(export_key: bytes) -> bytes:
    """Derive 32-byte ``MUK`` from RFC 9807 ``export_key``."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-muk-from-opaque-export-v2",
    ).derive(export_key)


# --- OPAQUE Registration & 3DH Key Exchange (RFC 9807) -----------------------
@dataclass(frozen=True)
class OpaqueRegistrationRecord:
    """130-byte server-stored registration record (``0x02 || pk(33) || mask(32) || env(64)``)."""

    client_public_key: bytes  # 33B compressed P-256
    masking_key: bytes  # 32B
    envelope: bytes  # 64B = envelope_nonce(32) || auth_tag(32)

    def to_bytes(self) -> bytes:
        raw = (
            bytes([OPAQUE_RECORD_VERSION])
            + self.client_public_key
            + self.masking_key
            + self.envelope
        )
        if len(raw) != OPAQUE_RECORD_LEN:
            raise ValueError(f"invalid registration record length: {len(raw)}")
        return raw

    @classmethod
    def from_bytes(cls, raw: bytes) -> OpaqueRegistrationRecord:
        if len(raw) != OPAQUE_RECORD_LEN or raw[0] != OPAQUE_RECORD_VERSION:
            raise OpaqueProtocolError("invalid OPAQUE registration record length or version")
        return cls(
            client_public_key=raw[1:34],
            masking_key=raw[34:66],
            envelope=raw[66:130],
        )


@dataclass
class OpaqueServerAuthState:
    """Short-lived server state held between ``KE1`` and ``KE3`` (120s Redis TTL)."""

    expected_client_mac: bytes = field(repr=False)
    session_key: bytes = field(repr=False)
    is_dummy: bool = False


def opaque_client_finish_registration(
    password: str,
    blind_scalar: int,
    evaluated_element: bytes,
    server_public_key: bytes,
    *,
    user_identity: str,
    secret_key: str | None = None,
    ksf: str = "argon2id",
    server_identity: bytes = OPAQUE_SERVER_IDENTITY,
    _det_env_nonce: bytes | None = None,
) -> tuple[OpaqueRegistrationRecord, bytes]:
    """Client registration step 2 -> ``(OpaqueRegistrationRecord[130B], muk[32B])``."""
    if len(server_public_key) != 33:
        raise OpaqueProtocolError("invalid server P-256 public key")
    decompress_p256_point(server_public_key)
    oprf_out = oprf_finalize(password, blind_scalar, evaluated_element, secret_key=secret_key)
    randomized_pwd = _derive_randomized_pwd(oprf_out, ksf=ksf)
    masking_key = _hkdf_expand(randomized_pwd, b"MaskingKey", 32)

    env_nonce = _det_env_nonce if _det_env_nonce is not None else os.urandom(32)
    if len(env_nonce) != 32:
        raise ValueError("envelope_nonce must be 32 bytes")
    auth_key, export_key, _, client_pub = _derive_envelope_keys(randomized_pwd, env_nonce)
    client_id = _normalize_identity(user_identity)
    cleartext = _cleartext_credentials(server_public_key, server_identity, client_id)
    auth_tag = hmac.new(auth_key, env_nonce + cleartext, hashlib.sha256).digest()
    envelope = env_nonce + auth_tag
    muk = derive_muk_from_export_key(export_key)
    return (
        OpaqueRegistrationRecord(
            client_public_key=client_pub,
            masking_key=masking_key,
            envelope=envelope,
        ),
        muk,
    )


def _ake_preamble(
    *,
    context: bytes,
    client_identity: bytes,
    ke1: bytes,
    server_identity: bytes,
    ke2_without_mac: bytes,
) -> bytes:
    return (
        b"OPAQUEv1-"
        + struct.pack(">H", len(context))
        + context
        + struct.pack(">H", len(client_identity))
        + client_identity
        + ke1
        + struct.pack(">H", len(server_identity))
        + server_identity
        + ke2_without_mac
    )


def _triple_dh_keys(
    dh1: bytes, dh2: bytes, dh3: bytes, preamble: bytes
) -> tuple[bytes, bytes, bytes, bytes]:
    """RFC 9807 §6.4.2 3DH key schedule -> ``(km2, km3, session_key, preamble_hash)``."""
    prk = _hkdf_extract(b"", dh1 + dh2 + dh3)
    preamble_hash = hashlib.sha256(preamble).digest()
    handshake_secret = _expand_label(prk, b"HandshakeSecret", preamble_hash, 32)
    session_key = _expand_label(prk, b"SessionKey", preamble_hash, 32)
    km2 = _expand_label(handshake_secret, b"ServerMAC", b"", 32)
    km3 = _expand_label(handshake_secret, b"ClientMAC", b"", 32)
    return km2, km3, session_key, preamble_hash


@dataclass
class OpaqueClientLoginState:
    password: str = field(repr=False)
    secret_key: str | None = field(repr=False)
    user_identity: str
    blind_scalar: int = field(repr=False)
    client_nonce: bytes
    client_eph_priv: int = field(repr=False)
    ke1: bytes
    ksf: str = "argon2id"
    context: bytes = OPAQUE_CONTEXT
    server_identity: bytes = OPAQUE_SERVER_IDENTITY


def opaque_client_start_login(
    password: str,
    *,
    user_identity: str,
    secret_key: str | None = None,
    ksf: str = "argon2id",
    context: bytes = OPAQUE_CONTEXT,
    server_identity: bytes = OPAQUE_SERVER_IDENTITY,
    _det_blind: int | None = None,
    _det_nonce: bytes | None = None,
    _det_eph_priv: int | None = None,
) -> OpaqueClientLoginState:
    """Build ``KE1 = blinded_message(33B) || client_nonce(32B) || client_eph_pub(33B)`` (98B)."""
    blind, blinded = oprf_blind(password, secret_key=secret_key, blind_scalar=_det_blind)
    c_nonce = _det_nonce if _det_nonce is not None else os.urandom(32)
    c_eph_priv = _det_eph_priv if _det_eph_priv is not None else _random_scalar()
    c_eph_pub = p256_public_from_scalar(c_eph_priv)
    ke1 = blinded + c_nonce + c_eph_pub
    return OpaqueClientLoginState(
        password=password,
        secret_key=secret_key,
        user_identity=user_identity,
        blind_scalar=blind,
        client_nonce=c_nonce,
        client_eph_priv=c_eph_priv,
        ke1=ke1,
        ksf=ksf,
        context=context,
        server_identity=server_identity,
    )


def opaque_server_respond_login(
    ke1: bytes,
    *,
    oprf_scalar: int | None = None,
    server_static_priv: int | None = None,
    server_static_pub: bytes,
    record: OpaqueRegistrationRecord | None,
    user_identity: str,
    context: bytes = OPAQUE_CONTEXT,
    server_identity: bytes = OPAQUE_SERVER_IDENTITY,
    dummy_seed: bytes | None = None,
    precomputed_evaluated: bytes | None = None,
    precomputed_dh2: bytes | None = None,
    _det_masking_nonce: bytes | None = None,
    _det_server_nonce: bytes | None = None,
    _det_eph_priv: int | None = None,
) -> tuple[bytes, OpaqueServerAuthState]:
    """Process ``KE1`` -> ``(KE2[259B], OpaqueServerAuthState)``.

    When ``precomputed_evaluated`` and ``precomputed_dh2`` (32B ECDH X-coordinate) are supplied
    by the remote ``khs`` coordinator, neither ``oprf_scalar`` nor ``server_static_priv`` enters
    the API process. When ``record is None`` (unknown email), synthesizes a deterministic dummy
    record so timing and wire sizes are indistinguishable from a real account. The dummy record
    is derived from ``dummy_seed``, which must be a server secret (``opaque_dummy_seed``): anyone
    who knows the seed can unmask a dummy ``KE2`` and tell an unknown address from a real one.
    """
    if len(ke1) != OPAQUE_KE1_LEN:
        raise OpaqueProtocolError("invalid KE1 length")
    blinded = ke1[:33]
    client_eph_pub_bytes = ke1[65:98]
    decompress_p256_point(client_eph_pub_bytes)
    if precomputed_evaluated is not None:
        decompress_p256_point(precomputed_evaluated)
        evaluated = precomputed_evaluated
    else:
        if oprf_scalar is None:
            raise ValueError("oprf_scalar or precomputed_evaluated is required")
        evaluated = oprf_evaluate(oprf_scalar, blinded)

    client_id = _normalize_identity(user_identity)
    is_dummy = record is None
    if record is None:
        if dummy_seed is None or len(dummy_seed) < 32:
            raise ValueError("a secret dummy_seed of at least 32 bytes is required for record=None")
        d_priv = hash_to_p256_scalar(dummy_seed, b"dummy-client|" + client_id)
        d_pub = p256_public_from_scalar(d_priv)
        d_mask = hmac.new(dummy_seed, b"dummy-mask|" + client_id, hashlib.sha256).digest()
        d_env = hmac.new(dummy_seed, b"dummy-env|" + client_id, hashlib.sha512).digest()
        eff_record = OpaqueRegistrationRecord(
            client_public_key=d_pub,
            masking_key=d_mask,
            envelope=d_env,
        )
    else:
        eff_record = record

    decompress_p256_point(eff_record.client_public_key)
    masking_nonce = _det_masking_nonce if _det_masking_nonce is not None else os.urandom(32)
    pad = _hkdf_expand(
        eff_record.masking_key,
        masking_nonce + b"CredentialResponsePad",
        OPAQUE_MASKED_RESPONSE_LEN,
    )
    cleartext_resp = server_static_pub + eff_record.envelope
    masked_response = bytes(a ^ b for a, b in zip(cleartext_resp, pad, strict=True))

    server_nonce = _det_server_nonce if _det_server_nonce is not None else os.urandom(32)
    s_eph_priv = _det_eph_priv if _det_eph_priv is not None else _random_scalar()
    s_eph_pub = p256_public_from_scalar(s_eph_priv)

    # 3DH (32-byte ECDH X-coordinates):
    # DH1 = ECDH_X(s_eph, c_eph), DH2 = ECDH_X(s_static, c_eph), DH3 = ECDH_X(s_eph, c_static)
    dh1 = p256_ecdh_x(s_eph_priv, client_eph_pub_bytes)
    if precomputed_dh2 is not None:
        if len(precomputed_dh2) != 32:
            raise OpaqueProtocolError("invalid precomputed dh2 length")
        dh2 = precomputed_dh2
    else:
        if server_static_priv is None:
            raise ValueError("server_static_priv or precomputed_dh2 is required")
        dh2 = p256_ecdh_x(server_static_priv, client_eph_pub_bytes)
    dh3 = p256_ecdh_x(s_eph_priv, eff_record.client_public_key)

    ke2_body = evaluated + masking_nonce + masked_response + server_nonce + s_eph_pub
    preamble = _ake_preamble(
        context=context,
        client_identity=client_id,
        ke1=ke1,
        server_identity=server_identity,
        ke2_without_mac=ke2_body,
    )
    km2, km3, session_key, preamble_hash = _triple_dh_keys(dh1, dh2, dh3, preamble)
    server_mac = hmac.new(km2, preamble_hash, hashlib.sha256).digest()
    expected_client_mac = hmac.new(
        km3, hashlib.sha256(preamble + server_mac).digest(), hashlib.sha256
    ).digest()
    ke2 = ke2_body + server_mac  # 227 + 32 = 259 bytes
    return ke2, OpaqueServerAuthState(
        expected_client_mac=expected_client_mac,
        session_key=session_key,
        is_dummy=is_dummy,
    )


def opaque_client_finish_login(
    state: OpaqueClientLoginState,
    ke2: bytes,
) -> tuple[bytes, bytes, bytes]:
    """Verify ``KE2[259B]`` -> ``(KE3[32B], muk[32B], session_key[32B])``."""
    if len(ke2) != OPAQUE_KE2_LEN:
        raise OpaqueProtocolError("invalid KE2 length")
    evaluated = ke2[:33]
    masking_nonce = ke2[33:65]
    masked_response = ke2[65 : 65 + OPAQUE_MASKED_RESPONSE_LEN]  # 65:162
    server_eph_pub_bytes = ke2[194:227]
    server_mac = ke2[227:259]
    ke2_body = ke2[:227]

    oprf_out = oprf_finalize(
        state.password, state.blind_scalar, evaluated, secret_key=state.secret_key
    )
    randomized_pwd = _derive_randomized_pwd(oprf_out, ksf=state.ksf)
    masking_key = _hkdf_expand(randomized_pwd, b"MaskingKey", 32)
    pad = _hkdf_expand(
        masking_key,
        masking_nonce + b"CredentialResponsePad",
        OPAQUE_MASKED_RESPONSE_LEN,
    )
    unmasked = bytes(a ^ b for a, b in zip(masked_response, pad, strict=True))
    server_static_pub_bytes, envelope = unmasked[:33], unmasked[33:]
    env_nonce, auth_tag = envelope[:32], envelope[32:64]

    auth_key, export_key, client_static_priv, _ = _derive_envelope_keys(randomized_pwd, env_nonce)
    client_id = _normalize_identity(state.user_identity)
    cleartext = _cleartext_credentials(server_static_pub_bytes, state.server_identity, client_id)
    expected_tag = hmac.new(auth_key, env_nonce + cleartext, hashlib.sha256).digest()
    if not hmac.compare_digest(auth_tag, expected_tag):
        raise OpaqueProtocolError("invalid password or tampered credential envelope")

    decompress_p256_point(server_eph_pub_bytes)
    decompress_p256_point(server_static_pub_bytes)

    dh1 = p256_ecdh_x(state.client_eph_priv, server_eph_pub_bytes)
    dh2 = p256_ecdh_x(state.client_eph_priv, server_static_pub_bytes)
    dh3 = p256_ecdh_x(client_static_priv, server_eph_pub_bytes)

    preamble = _ake_preamble(
        context=state.context,
        client_identity=client_id,
        ke1=state.ke1,
        server_identity=state.server_identity,
        ke2_without_mac=ke2_body,
    )
    km2, km3, session_key, preamble_hash = _triple_dh_keys(dh1, dh2, dh3, preamble)
    expected_server_mac = hmac.new(km2, preamble_hash, hashlib.sha256).digest()
    if not hmac.compare_digest(server_mac, expected_server_mac):
        raise OpaqueProtocolError("OPAQUE server MAC verification failed")
    client_mac = hmac.new(
        km3, hashlib.sha256(preamble + server_mac).digest(), hashlib.sha256
    ).digest()
    muk = derive_muk_from_export_key(export_key)
    return client_mac, muk, session_key


def opaque_server_finish_login(state: OpaqueServerAuthState, ke3: bytes) -> bytes:
    """Verify ``KE3`` -> ``session_key[32B]``. Dummy states ALWAYS reject."""
    if len(ke3) != OPAQUE_KE3_LEN:
        raise OpaqueProtocolError("invalid KE3 length")
    mac_ok = hmac.compare_digest(ke3, state.expected_client_mac)
    if not mac_ok or state.is_dummy:
        raise OpaqueProtocolError("OPAQUE client MAC verification failed")
    return state.session_key


# --- Recovery Key Wrap 0x04 (Argon2id + AES-256-GCM) ------------------------
# One rule for a typed or pasted recovery phrase on every platform (server, CLI, web,
# Android, iOS; vectors in `recovery_phrase_normalization` of
# tests/fixtures/tno_crypto_vectors_v1.json): NFKC, then split on this explicit separator
# set and drop empty words, then lowercase ASCII A-Z only, words joined by one space.
# The separators are Unicode White_Space plus the zero-width space and the byte-order mark
# that pastes from files and web pages carry. The set is spelled out because each
# language's own "whitespace" differs (Python's str.split takes U+001C-U+001F, JavaScript's
# \s takes U+FEFF). The word lists are ASCII, so lowercasing only A-Z changes nothing for a
# real phrase and keeps the rule byte-identical where Unicode case tables disagree.
_RECOVERY_PHRASE_SEPARATORS = re.compile(
    "[\t\n\v\f\r \u0085\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff]+"
)
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def normalize_recovery_key(phrase: str) -> str:
    """The canonical form of a recovery phrase (the rule above)."""
    words = _RECOVERY_PHRASE_SEPARATORS.split(unicodedata.normalize("NFKC", phrase))
    return " ".join(word for word in words if word).translate(_ASCII_LOWER)


def derive_recovery_key(recovery_key: str, salt: bytes) -> bytes:
    """The ``0x04`` wrapping key for a recovery phrase (Argon2id: run it off the event loop)."""
    return hash_secret_raw(
        secret=normalize_recovery_key(recovery_key).encode("utf-8"),
        salt=salt,
        time_cost=ARGON2_TIME_COST,
        memory_cost=ARGON2_MEMORY_COST,
        parallelism=ARGON2_PARALLELISM,
        hash_len=ARGON2_HASH_LEN,
        type=Argon2Type.ID,
    )


def seal_recovery_v4(
    family_id: UUID | str, kdf_key: bytes, salt: bytes, nonce: bytes, raw_128: bytes
) -> bytes:
    """Seal the 128-byte vault bundle under a derived recovery key -> ``blob[173]``."""
    if len(raw_128) != 128:
        raise ValueError("v4 recovery payload must be 128 bytes")
    if len(salt) != 16 or len(nonce) != 12:
        raise ValueError("recovery wrap requires 16-byte salt and 12-byte nonce")
    aad = f"dm-recovery-v4:{family_id}".encode("ascii")
    ct = AESGCM(kdf_key).encrypt(nonce, raw_128, aad)
    return bytes([RECOVERY_WRAP_V4_VERSION]) + salt + nonce + ct


def wrap_recovery_v4(
    family_id: UUID | str,
    recovery_key: str,
    raw_128: bytes,
    *,
    _det_salt: bytes | None = None,
    _det_nonce: bytes | None = None,
) -> tuple[bytes, bytes]:
    """Wrap 128-byte TNO vault bundle under Argon2id ``0x04`` -> ``(salt[16], blob[173])``."""
    salt = _det_salt if _det_salt is not None else os.urandom(16)
    nonce = _det_nonce if _det_nonce is not None else os.urandom(12)
    kdf_key = derive_recovery_key(recovery_key, salt)
    return salt, seal_recovery_v4(family_id, kdf_key, salt, nonce, raw_128)


def unwrap_recovery_v4(
    family_id: UUID | str,
    recovery_key: str,
    wrapped: bytes,
) -> bytes:
    """Unwrap 173-byte Argon2id ``0x04`` recovery blob -> 128-byte vault bundle."""
    if len(wrapped) != RECOVERY_WRAP_V4_LEN or wrapped[0] != RECOVERY_WRAP_V4_VERSION:
        raise ValueError("invalid v4 recovery wrap length or version")
    salt = wrapped[1:17]
    nonce = wrapped[17:29]
    ct = wrapped[29:]
    kdf_key = derive_recovery_key(recovery_key, salt)
    aad = f"dm-recovery-v4:{family_id}".encode("ascii")
    raw_128 = AESGCM(kdf_key).decrypt(nonce, ct, aad)
    if len(raw_128) != 128:
        raise ValueError("invalid v4 recovery payload length")
    return raw_128


def wrap_user_private_bundle(
    muk: bytes,
    *,
    xwing_seed: bytes,
    ed25519_seed: bytes,
    user_id_str: str,
    nonce: bytes | None = None,
) -> bytes:
    """Wrap the user's 32B X-Wing seed + 32B Ed25519 seed under ``MUK``."""
    if len(muk) != 32 or len(xwing_seed) != 32 or len(ed25519_seed) != 32:
        raise ValueError("expected 32-byte MUK and key seeds")
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-user-bundle-v1|" + user_id_str.encode("utf-8"),
    ).derive(muk)
    n = nonce if nonce is not None else os.urandom(12)
    aad = b"user_keys:" + user_id_str.encode("utf-8")
    return b"\x01" + n + AESGCM(aead_key).encrypt(n, xwing_seed + ed25519_seed, aad)


def unwrap_user_private_bundle(
    muk: bytes, wrapped: bytes, *, user_id_str: str
) -> tuple[bytes, bytes]:
    """Unwrap ``(xwing_seed[32], ed25519_seed[32])`` under ``MUK``."""
    if len(wrapped) != 1 + 12 + 64 + 16 or wrapped[0] != 1:
        raise OpaqueProtocolError("invalid wrapped user key bundle")
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-user-bundle-v1|" + user_id_str.encode("utf-8"),
    ).derive(muk)
    aad = b"user_keys:" + user_id_str.encode("utf-8")
    pt = AESGCM(aead_key).decrypt(wrapped[1:13], wrapped[13:], aad)
    return pt[:32], pt[32:]


def wrap_vk_journal(
    muk: bytes,
    *,
    vk_journal: bytes,
    user_id_str: str,
    nonce: bytes | None = None,
) -> bytes:
    """Wrap the user's client-only 32B ``VK_Journal`` under ``MUK`` (61 bytes)."""
    if len(muk) != 32 or len(vk_journal) != 32:
        raise ValueError("expected 32-byte MUK and vk_journal")
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-vk-journal-wrap-v1|" + user_id_str.encode("utf-8"),
    ).derive(muk)
    n = nonce if nonce is not None else os.urandom(12)
    aad = b"vk_journal:" + user_id_str.encode("utf-8")
    return b"\x01" + n + AESGCM(aead_key).encrypt(n, vk_journal, aad)


def unwrap_vk_journal(muk: bytes, wrapped: bytes, *, user_id_str: str) -> bytes:
    """Unwrap the user's 32B ``VK_Journal`` from its 61-byte ``MUK`` envelope."""
    if len(wrapped) != 1 + 12 + 32 + 16 or wrapped[0] != 1:
        raise OpaqueProtocolError("invalid wrapped vk_journal")
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-vk-journal-wrap-v1|" + user_id_str.encode("utf-8"),
    ).derive(muk)
    aad = b"vk_journal:" + user_id_str.encode("utf-8")
    return AESGCM(aead_key).decrypt(wrapped[1:13], wrapped[13:], aad)


def derive_fallback_vk_journal(xwing_seed: bytes, *, user_id_str: str) -> bytes:
    """Deterministic fallback ``VK_Journal`` for accounts created before ``wrapped_vk_journal``."""
    if len(xwing_seed) != 32:
        raise ValueError("expected 32-byte xwing_seed")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-vk-journal-v1|" + user_id_str.lower().encode("utf-8"),
    ).derive(xwing_seed)


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - (len(text) % 4)) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))
