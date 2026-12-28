"""Request-bound ephemeral vault grants (``X-Vault-Grant``) and signed epoch keys.

Cluster-safe protocol:
1. ``khs/`` maintains a RAM-only ``(Pub_Grant_Epoch, Priv_Grant_Epoch)`` X-Wing keyring
   (``current`` + ``previous`` ``kid``), signed by ``khs``'s persistent Ed25519
   ``Instance_Identity_Key``.
2. For each authenticated API call that opens a family vault, the client encapsulates to
   ``Pub_Grant_Epoch[kid]`` and binds ``SHA256(Bearer) || METHOD || path`` + client
   timestamp in the AEAD AAD + HKDF info.
3. ASGI middleware stamps ``request.state.received_at`` as soon as HTTP headers arrive
   (before streaming slow 50 MB multipart bodies), and stale ``kid`` / clock skew raises
   :class:`StaleVaultGrantError` -> ``HTTP 428 { "code": "vault_grant_stale" }`` (never
   ``401``/``403``, preserving mobile ``OfflineVault``).

Twin implementations (pinned on ``tests/fixtures/tno_crypto_vectors_v1.json``):
* Web: ``web/src/lib/tnoCrypto.ts``
* Android: ``android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt``
* iOS: ``ios/DossierMD/Security/TnoCrypto.swift``
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct
import time
import uuid
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.security.xwing import (
    XWING_CT_LEN,
    XWING_PK_LEN,
    XWING_SEED_LEN,
    XWingKeyPair,
    xwing_decaps,
    xwing_encaps,
)

GRANT_VERSION = 1
DEFAULT_GRANT_MAX_SKEW_SECONDS = 90
_EPOCH_SIG_PREFIX = b"dm-grant-epoch-v1|"
_GRANT_AAD_PREFIX = b"dm-vault-grant-v1|"
_GRANT_HKDF_PREFIX = b"dm-grant-aead-v1|"

# Bitflags inside the encrypted VaultGrantPayload
_FLAG_HAS_PRIVATE = 0x01
_FLAG_HAS_PRIV_VAULT = 0x02
_FLAG_HAS_PRIV_VAULT_PRIVATE = 0x04
# The device holds no private key at all, so asking for it again cannot help: reads leave
# private entries out instead (``vault_private_key_required`` otherwise).
_FLAG_NO_PRIVATE_KEY = 0x08
_KNOWN_FLAGS = 0x0F


class VaultGrantError(Exception):
    """Base error for malformed or unauthentic vault grants."""


class StaleVaultGrantError(VaultGrantError):
    """Raised when ``kid`` is rotated/unknown or ``grant_ts`` exceeds clock skew.

    Maps to ``HTTP 428 Precondition Required`` with ``detail.code = "vault_grant_stale"``.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class SignedGrantEpoch:
    """Public epoch descriptor distributed via ``X-Vault-Epoch`` and ``/auth/vault-epoch``."""

    kid: str  # 16-char hex ASCII identifier
    issued_at: int
    expires_at: int
    public_key: bytes  # 1,216-byte X-Wing public key
    issuer_public_key: bytes  # 32-byte Ed25519 Instance_Identity_Key
    signature: bytes  # 64-byte Ed25519 signature

    def to_header_dict(self) -> dict[str, str | int]:
        return {
            "kid": self.kid,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "public_key": _b64u_encode(self.public_key),
            "issuer_public_key": _b64u_encode(self.issuer_public_key),
            "signature": _b64u_encode(self.signature),
        }

    @classmethod
    def from_header_dict(cls, data: dict[str, object]) -> SignedGrantEpoch:
        kid = str(data["kid"])
        issued_at = int(str(data["issued_at"]))
        expires_at = int(str(data["expires_at"]))
        return cls(
            kid=kid,
            issued_at=issued_at,
            expires_at=expires_at,
            public_key=_b64u_decode(str(data["public_key"])),
            issuer_public_key=_b64u_decode(str(data["issuer_public_key"])),
            signature=_b64u_decode(str(data["signature"])),
        )


@dataclass
class VaultKeyBundle:
    """Ephemeral per-request unwrapped family key bundle. Zeroized on ``close()``."""

    family_id: uuid.UUID
    key_epoch: int
    dk_standard: bytearray = field(repr=False)
    dk_private: bytearray | None = field(default=None, repr=False)
    priv_vault_seed: bytearray | None = field(default=None, repr=False)
    priv_vault_private_seed: bytearray | None = field(default=None, repr=False)
    # Only in the bundle of a graduation link: opens the batches sealed to that link.
    graduation_seed: bytearray | None = field(default=None, repr=False)
    # The sender says it holds no private key, as opposed to not having sent it yet.
    no_private_key: bool = False

    def zeroize(self) -> None:
        self.dk_standard[:] = b"\x00" * len(self.dk_standard)
        if self.dk_private is not None:
            self.dk_private[:] = b"\x00" * len(self.dk_private)
        if self.priv_vault_seed is not None:
            self.priv_vault_seed[:] = b"\x00" * len(self.priv_vault_seed)
        if self.priv_vault_private_seed is not None:
            self.priv_vault_private_seed[:] = b"\x00" * len(self.priv_vault_private_seed)
        if self.graduation_seed is not None:
            self.graduation_seed[:] = b"\x00" * len(self.graduation_seed)


def server_key_fingerprint(issuer_public_key: bytes, pub_recovery: bytes) -> str:
    """``RFC4648-base32(SHA-256("dm-server-keys-v1|" || issuer_pk || pub_recovery))[:32]`` in
    groups of four: what the web app's "Verify server security keys" dialog shows when the
    server publishes a recovery key. Twin: ``serverKeyFingerprint`` in ``web/src/lib/tnoCrypto.ts``
    (pinned by ``server_key_fingerprint_v1`` in ``tests/fixtures/tno_crypto_vectors_v1.json``)."""
    if len(issuer_public_key) != 32:
        raise ValueError("issuer public key must be 32 bytes")
    if len(pub_recovery) != 1216:
        raise ValueError("pub_recovery must be 1216 bytes")
    digest = hashlib.sha256(b"dm-server-keys-v1|" + issuer_public_key + pub_recovery).digest()
    raw = base64.b32encode(digest).decode("ascii")[:32]
    return "-".join(raw[i : i + 4] for i in range(0, 32, 4))


def server_key_dialog_value(issuer_public_key: bytes, pub_recovery: bytes | None) -> str:
    """The value the web app's dialog shows: the fingerprint with a recovery key, else the
    issuer key in base64url (``web/src/lib/vaultCustody.ts``)."""
    if pub_recovery is None:
        return _b64u_encode(issuer_public_key)
    return server_key_fingerprint(issuer_public_key, pub_recovery)


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - (len(text) % 4)) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _epoch_signing_message(kid: str, issued_at: int, expires_at: int, public_key: bytes) -> bytes:
    kid_bytes = kid.encode("ascii")
    if len(kid_bytes) != 16:
        raise ValueError("epoch kid must be 16 ASCII hex characters")
    if len(public_key) != XWING_PK_LEN:
        raise ValueError(f"epoch public_key must be {XWING_PK_LEN} bytes")
    return _EPOCH_SIG_PREFIX + kid_bytes + struct.pack(">QQ", issued_at, expires_at) + public_key


def sign_grant_epoch(
    *,
    kid: str,
    issued_at: int,
    expires_at: int,
    epoch_public_key: bytes,
    identity_private_key: Ed25519PrivateKey,
) -> SignedGrantEpoch:
    """Sign an ephemeral X-Wing grant public key under ``Instance_Identity_Key``."""
    msg = _epoch_signing_message(kid, issued_at, expires_at, epoch_public_key)
    sig = identity_private_key.sign(msg)
    pub = identity_private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return SignedGrantEpoch(
        kid=kid,
        issued_at=issued_at,
        expires_at=expires_at,
        public_key=epoch_public_key,
        issuer_public_key=pub,
        signature=sig,
    )


def verify_grant_epoch(
    epoch: SignedGrantEpoch,
    *,
    pinned_issuer_public_key: bytes | None = None,
    now: int | None = None,
) -> None:
    """Verify the Ed25519 signature, pinned issuer key, and validity window on an epoch."""
    if pinned_issuer_public_key is not None and epoch.issuer_public_key != pinned_issuer_public_key:
        raise VaultGrantError("grant epoch issuer key mismatch")
    if len(epoch.issuer_public_key) != 32 or len(epoch.signature) != 64:
        raise VaultGrantError("invalid grant epoch signature length")
    if not (0 < epoch.issued_at <= epoch.expires_at) or (
        epoch.expires_at - epoch.issued_at > 86400
    ):
        raise VaultGrantError("invalid grant epoch lifetime")
    msg = _epoch_signing_message(epoch.kid, epoch.issued_at, epoch.expires_at, epoch.public_key)
    try:
        Ed25519PublicKey.from_public_bytes(epoch.issuer_public_key).verify(epoch.signature, msg)
    except InvalidSignature as exc:
        raise VaultGrantError("invalid grant epoch signature") from exc
    ts = now if now is not None else int(time.time())
    if not (epoch.issued_at - 300 <= ts <= epoch.expires_at + 300):
        raise VaultGrantError("grant epoch expired")


def _grant_aad(
    *,
    kid: str,
    timestamp: int,
    bearer_token: str,
    method: str,
    path: str,
) -> bytes:
    token_hash = hashlib.sha256(bearer_token.encode("utf-8")).digest()
    norm_method = method.strip().upper().encode("ascii")
    # Strip query string if present; path binding covers the canonical request path.
    clean_path = path.split("?", 1)[0].encode("utf-8")
    return (
        _GRANT_AAD_PREFIX
        + kid.encode("ascii")
        + struct.pack(">Q", timestamp)
        + token_hash
        + b"|"
        + norm_method
        + b"|"
        + clean_path
    )


def _encode_bundle(bundle: VaultKeyBundle) -> bytes:
    if len(bundle.dk_standard) != 32:
        raise ValueError("dk_standard must be 32 bytes")
    flags = 0
    tail = bytearray(bundle.dk_standard)
    if bundle.dk_private is not None:
        if len(bundle.dk_private) != 32:
            raise ValueError("dk_private must be 32 bytes")
        flags |= _FLAG_HAS_PRIVATE
        tail.extend(bundle.dk_private)
    if bundle.priv_vault_seed is not None:
        if len(bundle.priv_vault_seed) != XWING_SEED_LEN:
            raise ValueError("priv_vault_seed must be 32 bytes")
        flags |= _FLAG_HAS_PRIV_VAULT
        tail.extend(bundle.priv_vault_seed)
    if bundle.priv_vault_private_seed is not None:
        if len(bundle.priv_vault_private_seed) != XWING_SEED_LEN:
            raise ValueError("priv_vault_private_seed must be 32 bytes")
        flags |= _FLAG_HAS_PRIV_VAULT_PRIVATE
        tail.extend(bundle.priv_vault_private_seed)
    if bundle.no_private_key:
        if bundle.dk_private is not None or bundle.priv_vault_private_seed is not None:
            raise ValueError("no_private_key contradicts the private keys in the bundle")
        flags |= _FLAG_NO_PRIVATE_KEY
    header = struct.pack(">B16sHB", GRANT_VERSION, bundle.family_id.bytes, bundle.key_epoch, flags)
    return header + bytes(tail)


def _decode_bundle(plaintext: bytes) -> VaultKeyBundle:
    if len(plaintext) < 20 + 32:
        raise VaultGrantError("truncated vault grant payload")
    ver, fam_bytes, key_epoch, flags = struct.unpack(">B16sHB", plaintext[:20])
    if ver != GRANT_VERSION:
        raise VaultGrantError(f"unsupported vault grant payload version: {ver}")
    if flags & ~_KNOWN_FLAGS:
        raise VaultGrantError("unknown flags in grant payload")
    no_private_key = bool(flags & _FLAG_NO_PRIVATE_KEY)
    if no_private_key and flags & (_FLAG_HAS_PRIVATE | _FLAG_HAS_PRIV_VAULT_PRIVATE):
        raise VaultGrantError("contradictory flags in grant payload")
    pos = 20
    dk_std = bytearray(plaintext[pos : pos + 32])
    pos += 32
    dk_priv: bytearray | None = None
    priv_v: bytearray | None = None
    priv_vp: bytearray | None = None
    if flags & _FLAG_HAS_PRIVATE:
        if pos + 32 > len(plaintext):
            raise VaultGrantError("truncated dk_private in grant")
        dk_priv = bytearray(plaintext[pos : pos + 32])
        pos += 32
    if flags & _FLAG_HAS_PRIV_VAULT:
        if pos + 32 > len(plaintext):
            raise VaultGrantError("truncated priv_vault_seed in grant")
        priv_v = bytearray(plaintext[pos : pos + 32])
        pos += 32
    if flags & _FLAG_HAS_PRIV_VAULT_PRIVATE:
        if pos + 32 > len(plaintext):
            raise VaultGrantError("truncated priv_vault_private_seed in grant")
        priv_vp = bytearray(plaintext[pos : pos + 32])
        pos += 32
    if pos != len(plaintext):
        raise VaultGrantError("unexpected trailing bytes in grant payload")
    return VaultKeyBundle(
        family_id=uuid.UUID(bytes=fam_bytes),
        key_epoch=key_epoch,
        dk_standard=dk_std,
        dk_private=dk_priv,
        priv_vault_seed=priv_v,
        priv_vault_private_seed=priv_vp,
        no_private_key=no_private_key,
    )


def seal_vault_grant(
    *,
    epoch: SignedGrantEpoch,
    bundle: VaultKeyBundle,
    bearer_token: str,
    method: str,
    path: str,
    timestamp: int,
    pinned_issuer_public_key: bytes | None = None,
    _det_nonce: bytes | None = None,
) -> str:
    """Build a base64url ``X-Vault-Grant`` header value bound to this HTTP request.

    Wire layout before base64url encoding:
        version(1B=1) || kid(16B ASCII) || timestamp(8B uint64 BE)
        || xwing_ct(1,120B) || nonce(12B) || aes_gcm_ct_and_tag
    """
    verify_grant_epoch(epoch, pinned_issuer_public_key=pinned_issuer_public_key, now=timestamp)
    kid_bytes = epoch.kid.encode("ascii")
    kem_ct, shared_secret = xwing_encaps(epoch.public_key)
    aad = _grant_aad(
        kid=epoch.kid,
        timestamp=timestamp,
        bearer_token=bearer_token,
        method=method,
        path=path,
    )
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_GRANT_HKDF_PREFIX + aad,
    ).derive(shared_secret)
    nonce = _det_nonce if _det_nonce is not None else os.urandom(12)
    ciphertext = AESGCM(aead_key).encrypt(nonce, _encode_bundle(bundle), aad)
    wire = (
        bytes([GRANT_VERSION])
        + kid_bytes
        + struct.pack(">Q", timestamp)
        + kem_ct
        + nonce
        + ciphertext
    )
    return _b64u_encode(wire)


def open_vault_grant(
    header_value: str,
    *,
    epoch_keyring: dict[str, tuple[SignedGrantEpoch, XWingKeyPair]],
    bearer_token: str,
    method: str,
    path: str,
    received_at: int,
    max_skew_seconds: int = DEFAULT_GRANT_MAX_SKEW_SECONDS,
) -> VaultKeyBundle:
    """Verify and unwrap an ``X-Vault-Grant`` header against the RAM epoch keyring."""
    try:
        wire = _b64u_decode(header_value.strip())
    except Exception as exc:  # noqa: BLE001
        raise VaultGrantError("malformed base64url in X-Vault-Grant") from exc

    min_len = 1 + 16 + 8 + XWING_CT_LEN + 12 + 20 + 32 + 16
    if len(wire) < min_len:
        raise VaultGrantError("truncated X-Vault-Grant wire frame")
    if wire[0] != GRANT_VERSION:
        raise VaultGrantError(f"unsupported X-Vault-Grant version: {wire[0]}")
    try:
        kid = wire[1:17].decode("ascii")
    except UnicodeDecodeError as exc:
        raise VaultGrantError("invalid kid encoding") from exc
    (grant_ts,) = struct.unpack(">Q", wire[17:25])

    entry = epoch_keyring.get(kid)
    if entry is None:
        raise StaleVaultGrantError("unknown_kid")
    epoch_meta, epoch_kp = entry
    if received_at > epoch_meta.expires_at + max_skew_seconds:
        raise StaleVaultGrantError("expired_epoch")
    if abs(received_at - grant_ts) > max_skew_seconds:
        raise StaleVaultGrantError("clock_skew")

    kem_ct = wire[25 : 25 + XWING_CT_LEN]
    nonce = wire[25 + XWING_CT_LEN : 25 + XWING_CT_LEN + 12]
    ciphertext = wire[25 + XWING_CT_LEN + 12 :]

    shared_secret = xwing_decaps(kem_ct, epoch_kp)
    aad = _grant_aad(
        kid=kid,
        timestamp=grant_ts,
        bearer_token=bearer_token,
        method=method,
        path=path,
    )
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_GRANT_HKDF_PREFIX + aad,
    ).derive(shared_secret)
    try:
        plaintext = AESGCM(aead_key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise VaultGrantError("X-Vault-Grant authentication failed") from exc
    return _decode_bundle(plaintext)
