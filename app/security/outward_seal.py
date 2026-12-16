"""Device-sealed outward sharing: the envelope, its keys and the header parser (ADR-0061).

The member's DEVICE seals every outward copy (doctor link, document link, scheduled run,
emergency snapshot). The server never holds a link key or a password: it stores the envelope,
checks its 40-byte header on upload (``parse_header``) and compares a password proof against a
stored verifier (``verify_auth``). ``seal``/``open_envelope`` exist so the server's tests and the
shared fixture (``tests/fixtures/outward_sharing_v1.json``, written by
``scripts/gen_outward_sharing_vectors.py``) pin the exact bytes every client produces.

The flags byte is part of the content-key ``info`` (ADR-0061).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import struct
import uuid
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"DMOS"
VERSION = 0x01
HEADER_LEN = 40
NONCE_LEN = 12
TAG_LEN = 16
MIN_ENVELOPE_LEN = HEADER_LEN + NONCE_LEN + TAG_LEN
AAD_PREFIX = b"dm-outward-v1"

PURPOSE_CODES: dict[str, int] = {
    "report": 0x01,
    "document": 0x02,
    "schedule": 0x03,
    "emergency": 0x04,
}
PURPOSE_NAMES: dict[int, str] = {code: name for name, code in PURPOSE_CODES.items()}

FLAG_LINK_KEY = 0x01
FLAG_PASSWORD = 0x02

# Which key mixes each purpose may use: a schedule is password-only, an emergency
# snapshot link-key-only, a report/document always carries a link key and maybe a password.
ALLOWED_FLAGS: dict[str, frozenset[int]] = {
    "report": frozenset({FLAG_LINK_KEY, FLAG_LINK_KEY | FLAG_PASSWORD}),
    "document": frozenset({FLAG_LINK_KEY, FLAG_LINK_KEY | FLAG_PASSWORD}),
    "schedule": frozenset({FLAG_PASSWORD}),
    "emergency": frozenset({FLAG_LINK_KEY}),
}

PASSWORD_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # noqa: S105 (an alphabet)
PASSWORD_LENGTH = 12
KDF_PARAMS = "argon2id-19456-2-1"
ARGON2_MEMORY_KIB = 19456
ARGON2_TIME_COST = 2
ARGON2_PARALLELISM = 1
KEY_LEN = 32
SALT_LEN = 16

SLOT_STANDARD = 0x01
SLOT_PRIVATE = 0x02


class EnvelopeError(ValueError):
    """An envelope header or body that must not be stored or opened."""


@dataclass(frozen=True)
class EnvelopeHeader:
    purpose: str
    flags: int
    blob_id: uuid.UUID
    blob_salt: bytes


# --- base64url (no padding) ---------------------------------------------------------------


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    """Strict unpadded (or correctly padded) base64url; raises ``ValueError`` otherwise."""
    if not isinstance(text, str) or not text.isascii():
        raise ValueError("not base64url")
    stripped = text.rstrip("=")
    if any(
        c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for c in stripped
    ):
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(stripped + "=" * (-len(stripped) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("not base64url") from exc


# --- password layer ----------------------------------------------------------


def norm_password(pw: str) -> str | None:
    """Drop ASCII spaces and hyphens, uppercase ASCII; ``None`` for any other character or an
    empty result. The length is not checked here (a wrong length is just a wrong password)."""
    out = []
    for ch in pw:
        if ch in " -":
            continue
        up = ch.upper() if "a" <= ch <= "z" else ch
        if up not in PASSWORD_ALPHABET:
            return None
        out.append(up)
    return "".join(out) or None


def generate_password() -> str:
    """12 symbols from the alphabet, shown as three groups of four (``ABCD-EFGH-JKMN``)."""
    raw = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(PASSWORD_LENGTH))
    return "-".join(raw[i : i + 4] for i in range(0, PASSWORD_LENGTH, 4))


def _hkdf(ikm: bytes, *, salt: bytes | None, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=salt or None, info=info).derive(ikm)


@dataclass(frozen=True)
class PasswordKeys:
    pw_master: bytes
    pw_root: bytes
    auth: bytes
    verifier: bytes


def password_keys(password: str, salt: bytes) -> PasswordKeys:
    from argon2.low_level import Type, hash_secret_raw

    normed = norm_password(password)
    if normed is None:
        raise ValueError("password has characters outside the share alphabet")
    if len(salt) != SALT_LEN:
        raise ValueError("salt must be 16 bytes")
    pw_master = hash_secret_raw(
        secret=normed.encode("utf-8"),
        salt=salt,
        time_cost=ARGON2_TIME_COST,
        memory_cost=ARGON2_MEMORY_KIB,
        parallelism=ARGON2_PARALLELISM,
        hash_len=KEY_LEN,
        type=Type.ID,
        version=19,
    )
    pw_root = _hkdf(pw_master, salt=None, info=b"dm-outward-pw-root-v1")
    auth = _hkdf(pw_master, salt=None, info=b"dm-outward-pw-auth-v1")
    return PasswordKeys(pw_master, pw_root, auth, hashlib.sha256(auth).digest())


def verify_auth(presented: str | None, verifier: bytes | None) -> bool:
    """Constant-time check of an ``x-share-auth`` proof. A missing or malformed header
    is simply ``False``: the caller counts it as a failed attempt."""
    if not presented or not verifier or len(presented) > 64:
        return False
    try:
        auth = b64u_decode(presented)
    except ValueError:
        return False
    if len(auth) != KEY_LEN:
        return False
    return hmac.compare_digest(hashlib.sha256(auth).digest(), bytes(verifier))


# --- content key and envelope -----------------------------------------------


def flags_for(*, link_key: bool, password: bool) -> int:
    return (FLAG_LINK_KEY if link_key else 0) | (FLAG_PASSWORD if password else 0)


def derive_cek(
    *,
    purpose: str,
    blob_id: uuid.UUID,
    blob_salt: bytes,
    k_link: bytes | None = None,
    pw_root: bytes | None = None,
) -> bytes:
    flags = flags_for(link_key=k_link is not None, password=pw_root is not None)
    if purpose not in PURPOSE_CODES or flags not in ALLOWED_FLAGS[purpose]:
        raise EnvelopeError("key mix not allowed for this purpose")
    if (k_link is not None and len(k_link) != KEY_LEN) or (
        pw_root is not None and len(pw_root) != KEY_LEN
    ):
        raise EnvelopeError("keys are 32 bytes")
    if len(blob_salt) != SALT_LEN:
        raise EnvelopeError("blob salt must be 16 bytes")
    ikm = (k_link or b"") + (pw_root or b"")
    info = f"dm-outward-cek-v1|{purpose}|{flags:02x}|{blob_id.hex}".encode("ascii")
    return _hkdf(ikm, salt=blob_salt, info=info)


def build_header(*, purpose: str, flags: int, blob_id: uuid.UUID, blob_salt: bytes) -> bytes:
    return MAGIC + bytes([VERSION, PURPOSE_CODES[purpose], flags, 0x00]) + blob_id.bytes + blob_salt


def parse_header(envelope: bytes) -> EnvelopeHeader:
    """Bytes 0–39 of an envelope, checked; the server reads nothing else."""
    if len(envelope) < MIN_ENVELOPE_LEN:
        raise EnvelopeError("envelope too short")
    if envelope[0:4] != MAGIC:
        raise EnvelopeError("bad magic")
    if envelope[4] != VERSION:
        raise EnvelopeError("unknown version")
    purpose = PURPOSE_NAMES.get(envelope[5])
    if purpose is None:
        raise EnvelopeError("unknown purpose")
    flags = envelope[6]
    if flags not in ALLOWED_FLAGS[purpose]:
        raise EnvelopeError("flags not allowed for this purpose")
    if envelope[7] != 0:
        raise EnvelopeError("reserved byte set")
    return EnvelopeHeader(
        purpose=purpose,
        flags=flags,
        blob_id=uuid.UUID(bytes=bytes(envelope[8:24])),
        blob_salt=bytes(envelope[24:40]),
    )


def meta_json(
    *, as_of: str, content_type: str, filename: str | None, subject_label: str | None
) -> bytes:
    """The frame's meta, serialised the one way every client does: these keys in this order,
    compact separators, non-ASCII kept as UTF-8."""
    meta = {
        "v": 1,
        "as_of": as_of,
        "content_type": content_type,
        "filename": filename,
        "subject_label": subject_label,
    }
    return json.dumps(meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def frame(meta: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(meta)) + meta + body


def unframe(plaintext: bytes) -> tuple[dict[str, Any], bytes]:
    if len(plaintext) < 4:
        raise EnvelopeError("frame too short")
    (meta_len,) = struct.unpack(">I", plaintext[:4])
    if 4 + meta_len > len(plaintext):
        raise EnvelopeError("frame meta overruns")
    meta = json.loads(plaintext[4 : 4 + meta_len].decode("utf-8"))
    if not isinstance(meta, dict) or meta.get("v") != 1:
        raise EnvelopeError("unknown frame meta")
    return meta, plaintext[4 + meta_len :]


def seal(
    *,
    purpose: str,
    blob_id: uuid.UUID,
    plaintext: bytes,
    k_link: bytes | None = None,
    pw_root: bytes | None = None,
    blob_salt: bytes | None = None,
    nonce: bytes | None = None,
) -> bytes:
    """Reference seal (tests and the fixture generator only; clients seal on the device)."""
    salt = blob_salt if blob_salt is not None else os.urandom(SALT_LEN)
    iv = nonce if nonce is not None else os.urandom(NONCE_LEN)
    flags = flags_for(link_key=k_link is not None, password=pw_root is not None)
    cek = derive_cek(
        purpose=purpose, blob_id=blob_id, blob_salt=salt, k_link=k_link, pw_root=pw_root
    )
    header = build_header(purpose=purpose, flags=flags, blob_id=blob_id, blob_salt=salt)
    return header + iv + AESGCM(cek).encrypt(iv, plaintext, AAD_PREFIX + header)


def open_envelope(
    envelope: bytes, *, k_link: bytes | None = None, pw_root: bytes | None = None
) -> bytes:
    """Reference open: the plaintext frame, or ``EnvelopeError``/``InvalidTag``."""
    head = parse_header(envelope)
    if head.flags != flags_for(link_key=k_link is not None, password=pw_root is not None):
        raise EnvelopeError("key mix does not match the envelope")
    cek = derive_cek(
        purpose=head.purpose,
        blob_id=head.blob_id,
        blob_salt=head.blob_salt,
        k_link=k_link,
        pw_root=pw_root,
    )
    iv = envelope[HEADER_LEN : HEADER_LEN + NONCE_LEN]
    return AESGCM(cek).decrypt(
        iv, envelope[HEADER_LEN + NONCE_LEN :], AAD_PREFIX + envelope[:HEADER_LEN]
    )


# --- values sealed under a family key ----------------------------------------------


def schedule_key_aad(family_id: uuid.UUID, schedule_id: uuid.UUID) -> bytes:
    return f"dm-outward-skey-v1|{family_id}|{schedule_id}".encode("ascii")


def emergency_key_aad(grant_id: uuid.UUID, epoch: int) -> bytes:
    return f"dm-outward-ekey-v1|{grant_id}|{epoch}".encode("ascii")


def wrap_under_family_key(
    dk: bytes, *, slot: int, secret: bytes, aad: bytes, nonce: bytes | None = None
) -> bytes:
    subkey = _hkdf(dk, salt=None, info=b"dm-outward-wrap-v1|" + aad)
    iv = nonce if nonce is not None else os.urandom(NONCE_LEN)
    return bytes([slot]) + iv + AESGCM(subkey).encrypt(iv, secret, aad)


def unwrap_under_family_key(dk: bytes, *, value: bytes, aad: bytes) -> tuple[int, bytes]:
    if len(value) < 1 + NONCE_LEN + TAG_LEN or value[0] not in (SLOT_STANDARD, SLOT_PRIVATE):
        raise EnvelopeError("bad wrapped value")
    subkey = _hkdf(dk, salt=None, info=b"dm-outward-wrap-v1|" + aad)
    return value[0], AESGCM(subkey).decrypt(value[1 : 1 + NONCE_LEN], value[1 + NONCE_LEN :], aad)


def wrapped_value_slot(value: bytes | None) -> int | None:
    """The slot byte of a stored sealed value, or ``None`` when it is malformed."""
    if (
        not value
        or len(value) < 1 + NONCE_LEN + TAG_LEN
        or value[0] not in (SLOT_STANDARD, SLOT_PRIVATE)
    ):
        return None
    return value[0]


# --- emergency keys ----------------------------------------------------------------

BREAKGLASS_V5_MAGIC = b"DMBG\x05\x00"
SHARE_B_V5_LEN = 6 + 16 + 16 + 32 + 4 + 4 + 32


def emergency_key(
    share_a: bytes, share_b: bytes, *, family_id: uuid.UUID, grant_id: uuid.UUID, epoch: int
) -> bytes:
    aad = f"dm-bg-2of2-v4|{family_id}|{grant_id}|{epoch}".encode("ascii")
    return _hkdf(share_a + share_b, salt=None, info=b"dm-bg-2of2|" + aad)


def share_a_aad(grant_id: uuid.UUID, epoch: int) -> bytes:
    return f"dm-bg-share-a-v4|{grant_id}|{epoch}".encode("ascii")


def share_b_aad(grant_id: uuid.UUID, epoch: int) -> bytes:
    return f"dm-bg-share-b-v5|{grant_id}|{epoch}".encode("ascii")


def share_b_release_aad(grant_id: uuid.UUID, request_id: uuid.UUID, epoch: int) -> bytes:
    return f"dm-bg-share-b-release-v1|{grant_id}|{request_id}|{epoch}".encode("ascii")


def contact_hash(owner_email: str) -> bytes:
    import unicodedata

    norm = unicodedata.normalize("NFKC", owner_email.strip().lower()).encode("utf-8")
    return hashlib.sha256(b"dm-recovery-contact-v1|" + norm).digest()


def share_b_frame_v5(
    *,
    grant_id: uuid.UUID,
    owner_id: uuid.UUID,
    contact: bytes,
    delay_seconds: int,
    epoch: int,
    share_b: bytes,
) -> bytes:
    if len(contact) != 32 or len(share_b) != 32:
        raise ValueError("contact hash and share are 32 bytes")
    return (
        BREAKGLASS_V5_MAGIC
        + grant_id.bytes
        + owner_id.bytes
        + contact
        + struct.pack(">I", delay_seconds)
        + struct.pack(">I", epoch)
        + share_b
    )


# --- emergency approval and safety code -------------------------------------
# The server stores the approval and never opens it; these are the reference for the
# fixture and the server's tests. Every client checks a grant against its approval before it
# makes emergency keys, and shows safety codes so two families can check a vault key out of
# band.

APPROVAL_MAX_LEN = 1024
SAFETY_CODE_GROUPS = 6


def safety_code(family_id: uuid.UUID, pub_vault: bytes) -> str:
    """Six groups of five digits from SHA-256(``dm-vault-safety-v1|{family_id}|`` ||
    pub_vault): bytes 0-29 read as six 5-byte big-endian integers, each mod 100000."""
    digest = hashlib.sha256(
        f"dm-vault-safety-v1|{str(family_id).lower()}|".encode("ascii") + pub_vault
    ).digest()
    groups = (
        int.from_bytes(digest[i * 5 : i * 5 + 5], "big") % 100000 for i in range(SAFETY_CODE_GROUPS)
    )
    return " ".join(f"{g:05d}" for g in groups)


def approval_aad(family_id: uuid.UUID, grant_id: uuid.UUID) -> bytes:
    return f"dm-outward-eapproval-v1|{family_id}|{grant_id}".encode("ascii")


APPROVAL_SEQ_MAX = 2**31 - 1


def approval_json(
    *,
    seq: int,
    grant_id: uuid.UUID,
    connection_id: uuid.UUID,
    contact_family_id: uuid.UUID,
    contact_pub_vault: bytes,
    member_id: uuid.UUID,
    delay_hours: int,
    include_private: bool,
) -> bytes:
    """The approval record, serialised the one way every client does: these keys in this
    order, compact separators."""
    if not 1 <= seq <= APPROVAL_SEQ_MAX:
        raise ValueError("seq is 1..2^31-1")
    record = {
        "v": 1,
        "seq": seq,
        "grant_id": str(grant_id),
        "connection_id": str(connection_id),
        "contact_family_id": str(contact_family_id),
        "contact_key_sha256": hashlib.sha256(contact_pub_vault).hexdigest(),
        "member_id": str(member_id),
        "delay_hours": delay_hours,
        "include_private": include_private,
    }
    return json.dumps(record, separators=(",", ":")).encode("ascii")


def seal_approval(
    dk: bytes,
    *,
    slot: int,
    family_id: uuid.UUID,
    grant_id: uuid.UUID,
    record: bytes,
    nonce: bytes | None = None,
) -> bytes:
    """Seal an approval record under the family key that wraps K_emergency."""
    return wrap_under_family_key(
        dk, slot=slot, secret=record, aad=approval_aad(family_id, grant_id), nonce=nonce
    )


def open_approval(
    dk: bytes, *, family_id: uuid.UUID, grant_id: uuid.UUID, value: bytes
) -> dict[str, Any]:
    """Reference open: the approval record, or ``EnvelopeError``/``InvalidTag``."""
    _, record = unwrap_under_family_key(dk, value=value, aad=approval_aad(family_id, grant_id))
    parsed = json.loads(record.decode("utf-8"))
    if not isinstance(parsed, dict) or parsed.get("v") != 1:
        raise EnvelopeError("unknown approval record")
    seq = parsed.get("seq")
    if type(seq) is not int or not 1 <= seq <= APPROVAL_SEQ_MAX:
        raise EnvelopeError("approval seq out of range")
    return parsed
