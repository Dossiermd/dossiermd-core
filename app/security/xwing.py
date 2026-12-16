"""X-Wing hybrid post-quantum KEM (ML-KEM-768 + X25519).

Implements NIST FIPS 203 ``ML-KEM-768`` (via ``cryptography`` / OpenSSL
``MLKEM768PrivateKey`` & ``MLKEM768PublicKey``) combined with ``X25519`` per
``draft-connolly-cfrg-xwing-kem``:

* Seed (private key storage form): 32 bytes
* Public key: 1,216 bytes = ``pk_m (1,184) || pk_x (32)``
* Ciphertext: 1,120 bytes = ``ct_m (1,088) || ct_x (32)``
* Shared secret: 32 bytes = ``SHA3-256(ss_m || ss_x || ct_x || pk_x || "\\.//^\\")``

Twin implementations (must stay byte-identical on ``tests/fixtures/tno_crypto_vectors_v1.json``):
* Web: ``web/src/lib/tnoCrypto.ts``
* Android: ``android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt``
* iOS: ``ios/DossierMD/Security/TnoCrypto.swift``
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.mlkem import (
    MLKEM768PrivateKey,
    MLKEM768PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

# --- FIPS 203 ML-KEM-768 & X-Wing sizes --------------------------------------
MLKEM768_PK_LEN = 1184
MLKEM768_SK_LEN = 2400
MLKEM768_CT_LEN = 1088

XWING_SEED_LEN = 32
XWING_ENCAPS_SEED_LEN = 64
XWING_PK_LEN = MLKEM768_PK_LEN + 32  # 1,216
XWING_CT_LEN = MLKEM768_CT_LEN + 32  # 1,120
XWING_SS_LEN = 32
_XWING_LABEL = b"\\.//^\\"  # 0x5c2e2f2f5e5c


def _xwing_combiner(ss_m: bytes, ss_x: bytes, ct_x: bytes, pk_x: bytes) -> bytes:
    return hashlib.sha3_256(ss_m + ss_x + ct_x + pk_x + _XWING_LABEL).digest()


@dataclass
class XWingKeyPair:
    """Expanded X-Wing keypair. ``seed`` (32B) is the compact serializable secret key."""

    public_key: bytes
    _seed: bytearray = field(repr=False)
    _mlkem_sk: MLKEM768PrivateKey | None = field(repr=False)
    _sk_x: bytearray = field(repr=False)

    @property
    def seed(self) -> bytes:
        return bytes(self._seed)

    def zeroize(self) -> None:
        self._seed[:] = b"\x00" * len(self._seed)
        self._sk_x[:] = b"\x00" * len(self._sk_x)
        self._mlkem_sk = None


def xwing_keygen_derand(seed: bytes) -> XWingKeyPair:
    """Deterministic X-Wing key generation from a 32-byte seed (IETF X-Wing §5.1)."""
    if len(seed) != XWING_SEED_LEN:
        raise ValueError("X-Wing seed must be 32 bytes")
    expanded = hashlib.shake_256(seed).digest(96)
    mlkem_sk = MLKEM768PrivateKey.from_seed_bytes(expanded[:64])
    pk_m = mlkem_sk.public_key().public_bytes_raw()
    sk_x = expanded[64:96]
    pk_x = (
        X25519PrivateKey.from_private_bytes(sk_x)
        .public_key()
        .public_bytes(Encoding.Raw, PublicFormat.Raw)
    )
    return XWingKeyPair(
        public_key=pk_m + pk_x,
        _seed=bytearray(seed),
        _mlkem_sk=mlkem_sk,
        _sk_x=bytearray(sk_x),
    )


xwing_keygen_from_seed = xwing_keygen_derand


def xwing_keygen() -> XWingKeyPair:
    """Generate a fresh random X-Wing keypair."""
    return xwing_keygen_derand(os.urandom(XWING_SEED_LEN))


_X25519_ORDER_PROBE_SK = X25519PrivateKey.from_private_bytes(b"\x01" + b"\x00" * 31)


def validate_xwing_public_key(pk: bytes) -> None:
    """Validate a 1,216-byte X-Wing public key (FIPS 203 §7.2 modulus + non-trivial X25519)."""
    if len(pk) != XWING_PK_LEN:
        raise ValueError(f"X-Wing public key must be {XWING_PK_LEN} bytes")
    MLKEM768PublicKey.from_public_bytes(pk[:MLKEM768_PK_LEN])
    pk_x = pk[MLKEM768_PK_LEN:]
    pub_x = X25519PublicKey.from_public_bytes(pk_x)
    # Clamped scalar 2^254 annihilates all 2/4/8-torsion low-order Curve25519/twist points.
    _X25519_ORDER_PROBE_SK.exchange(pub_x)


def xwing_encaps_derand(pk: bytes, eseed: bytes) -> tuple[bytes, bytes]:
    """Not supported with OpenSSL/cryptography ML-KEM-768 (encapsulate uses CSPRNG only)."""
    raise NotImplementedError(
        "cryptography MLKEM768PublicKey.encapsulate() does not accept a deterministic seed; "
        "use xwing_encaps() and verify KAT vectors via xwing_keygen_derand() + xwing_decaps()"
    )


def xwing_encaps(pk: bytes) -> tuple[bytes, bytes]:
    """Random X-Wing encapsulation -> ``(ciphertext[1120], shared_secret[32])``."""
    if len(pk) != XWING_PK_LEN:
        raise ValueError(f"X-Wing public key must be {XWING_PK_LEN} bytes")
    pk_m, pk_x = pk[:MLKEM768_PK_LEN], pk[MLKEM768_PK_LEN:]
    # Note: cryptography MLKEM768PublicKey.encapsulate() returns (shared_secret, ciphertext).
    ss_m, ct_m = MLKEM768PublicKey.from_public_bytes(pk_m).encapsulate()
    eph_priv = X25519PrivateKey.generate()
    ct_x = eph_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ss_x = eph_priv.exchange(X25519PublicKey.from_public_bytes(pk_x))
    ss = _xwing_combiner(ss_m, ss_x, ct_x, pk_x)
    return ct_m + ct_x, ss


def xwing_decaps(ct: bytes, keypair: XWingKeyPair | bytes) -> bytes:
    """Decapsulate a 1,120-byte X-Wing ciphertext -> ``shared_secret[32]``."""
    if len(ct) != XWING_CT_LEN:
        raise ValueError(f"X-Wing ciphertext must be {XWING_CT_LEN} bytes")
    owns_kp = isinstance(keypair, bytes)
    kp = xwing_keygen_derand(keypair) if isinstance(keypair, bytes) else keypair
    try:
        if kp._mlkem_sk is None:
            raise ValueError("X-Wing keypair has been zeroized")
        ct_m, ct_x = ct[:MLKEM768_CT_LEN], ct[MLKEM768_CT_LEN:]
        pk_x = kp.public_key[MLKEM768_PK_LEN:]
        ss_m = kp._mlkem_sk.decapsulate(ct_m)
        sk_x_obj = X25519PrivateKey.from_private_bytes(bytes(kp._sk_x))
        try:
            peer_x = X25519PublicKey.from_public_bytes(ct_x)
            ss_x = sk_x_obj.exchange(peer_x)
        except ValueError:
            return hashlib.shake_256(kp.seed + ct).digest(32)
        return _xwing_combiner(ss_m, ss_x, ct_x, pk_x)
    finally:
        if owns_kp:
            kp.zeroize()
