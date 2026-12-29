"""Per-family envelope encryption (v2, v2.1 slot-tagged, and v3 one-way PQ batches).

Key hierarchy:
    member's key or recovery phrase --opens--> family key --HKDF--> per-record subkey --> field

Each family has its own 32-byte data-encryption key(s). Keys are stored only in wrapped
form (see ``models.family_key``); they are unwrapped via the crypto boundary into a
short-lived :class:`FamilyCipher` for a single unit of work and are never logged or
persisted in the clear.

Encryption is AES-256-GCM. **From version 2**, the DEK is not used to encrypt fields
directly: each write derives a **per-record subkey** via HKDF-SHA256 keyed by the DEK with
the field's context (``family_id | record:<id>``) and the version as ``info``. This gives:

* **Cryptographic domain separation** — a blob written for one context can only be read
  under that context's subkey, so a ciphertext moved between rows/fields/families fails
  even before the GCM AAD check (defence in depth on top of the AAD, which is still applied).
* **A per-subkey nonce budget** — random 96-bit nonces are now counted per (record, field),
  not across the whole family DEK, so the NIST SP 800-38D invocation limit is never a concern
  at any realistic scale.

The 1-byte version prefix keeps this crypto-agile: v1 (DEK-direct) and pre-version legacy
blobs still decrypt via the dual-read below, so this is a localized change, never a big-bang
re-encrypt. A key change re-encrypts old blobs to the current version.

Key slots:

* **Slot ``0x01`` (``SLOT_STANDARD`` — ``DK_Standard``):** Standard Tier-1 medical data.
* **Slot ``0x02`` (``SLOT_PRIVATE`` — ``DK_Private``):** ``exclude_from_processing=True``
  models and unclaimed child journals. Omitted from PATs, MCP grants, non-private workers,
  and 72-hour ``recovery-hsm`` escrow.
* **Slot ``0x04`` (``SLOT_JOURNAL`` — ``VK_Journal``):** Client-only claimed diary prose
  (opaque to the server).
* **Envelope v2.1 (``0x21``):**
  ``0x21 || slot(1B) || epoch(2B BE) || nonce(12B) || AES-256-GCM(subkey, pt, full_aad)``
  Authenticates ``slot`` and ``epoch`` in both HKDF ``info`` and GCM AAD, so PostgreSQL
  sticky-privacy triggers never cause ``InvalidTag`` crashes while
  preventing slot-confusion or epoch-downgrade attacks.
* **Envelope v3 (``0x03`` — One-Way PQ ``vault_batches``):**
  One 1,120-byte X-Wing KEM encapsulation per ingest batch in ``vault_batches`` (with a
  32-byte HKDF ``commit_tag``); row framing is
  ``0x03 || slot(1B) || batch_id(16B UUID) || nonce(12B) || AES-256-GCM(subkey, pt, full_aad)``
  (46 bytes total overhead). ``open_family_cipher`` pre-loads active batches into
  ``FamilyCipher._batch_deks`` so :meth:`FamilyCipher.decrypt` remains 100% synchronous.
* **Per-Document ``File_DEK``:**
  Raw document bytes encrypt under a random 32-byte ``File_DEK``, while
  ``Document.wrapped_file_dek`` wraps those 32 bytes under ``SLOT_STANDARD`` or
  ``SLOT_PRIVATE`` (allowing <1 ms privacy toggles on 500 MB DICOM studies and single-file
  ``malware-scan`` worker tickets that carry zero family keys).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import struct
import uuid
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.security.field_aad import field_aad
from app.security.xwing import (
    XWING_CT_LEN,
    XWingKeyPair,
    xwing_decaps,
    xwing_encaps,
)

_NONCE_LEN = 12

SLOT_STANDARD = 1
SLOT_PRIVATE = 2
SLOT_JOURNAL = 4
_VALID_SERVER_SLOTS = frozenset({SLOT_STANDARD, SLOT_PRIVATE})

ENVELOPE_VERSION = 2
ENVELOPE_V2_1 = 0x21
# Header, nonce and tag.
MIN_V2_1_LEN = 4 + _NONCE_LEN + 16
ENVELOPE_V3 = 0x03


def envelope_version(blob: bytes) -> int:
    return blob[0] if blob else 0


# Crypto-agility: new writes prefix a 1-byte version tag so an algorithm change is a
# localized change here, never a big-bang re-encrypt.
#   version 1    = AES-256-GCM under the DEK directly (nonce prefixed with the version byte).
#   version 2    = AES-256-GCM under an HKDF(DEK, info=version|aad) per-record SUBKEY.
#   version 0x21 = Envelope v2.1 slot- and epoch-tagged HKDF per-record SUBKEY (tno_v3).
#   version 0x03 = Envelope v3 one-way PQ batch-DEK per-record SUBKEY (tno_v3).
# Blobs written before any tag existed have NO version byte — ``decrypt`` reads all framings
# (unless ``strict_versioned=True``).
# Maximum framing overhead added to compressed/raw plaintext across Envelope v2 (29B),
# Envelope v2.1 (32B), and Envelope v3 batch rows (46B = 18B header + 12B nonce + 16B tag).
MAX_ENVELOPE_OVERHEAD = 46
_KNOWN_LEGACY_VERSIONS = frozenset({1, 2})

_HKDF_LABEL_V2 = b"dossiermd/envelope/v2|"
_HKDF_LABEL_V2_1 = b"dossiermd/envelope/v2.1|"
_HKDF_LABEL_V3_ROW = b"dossiermd/envelope/v3/row|"
_HKDF_LABEL_V3_BATCH = b"dossiermd/envelope/v3/batch-dek|"
_HKDF_LABEL_V3_COMMIT = b"dossiermd/envelope/v3/batch-commit|"
_HKDF_LABEL_FILE_CONTENT = b"dossiermd/file-dek/v1|"


class PrivateSlotUnavailableError(PermissionError):
    """Raised when a ``DK_Standard``-only principal attempts to read or write ``SLOT_PRIVATE``."""


class LockedPrivateEpochError(PermissionError):
    """Raised when a pre-recovery ``SLOT_PRIVATE`` epoch key was unescrowed and is unavailable."""


# A private entry the keys at hand cannot open, for either reason: readers leave it out.
PRIVATE_UNREADABLE = (PrivateSlotUnavailableError, LockedPrivateEpochError)


@dataclass
class _CipherLease:
    session: Any = field(repr=False)
    transaction: Any = field(repr=False)
    scopes: tuple[Any, ...] = field(repr=False)
    key_id: Any
    for_write: bool
    active: bool = True


def generate_dek() -> bytes:
    """Generate a fresh 256-bit data-encryption key."""
    return os.urandom(32)


def derive_blind_index_key(dk_standard: bytes | bytearray, domain: str) -> bytes:
    """Derive a per-family, per-domain HMAC key for blind-indexed SQL columns."""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dossiermd/blind-index/v1|" + domain.encode("utf-8"),
    ).derive(bytes(dk_standard))


def compute_blind_index(dk_standard: bytes | bytearray, domain: str, value: str) -> str:
    """Compute a 64-char hex HMAC-SHA256 blind index for a normalized clinical code."""
    key = derive_blind_index_key(dk_standard, domain)
    norm = value.strip().lower().encode("utf-8")
    return hmac.new(key, norm, hashlib.sha256).hexdigest()


def derive_batch_keys(
    shared_secret: bytes,
    *,
    family_id: str,
    batch_id: uuid.UUID,
    slot: int = SLOT_STANDARD,
) -> tuple[bytes, bytes]:
    """Derive ``(batch_dek[32], commit_tag[32])`` from an X-Wing shared secret."""
    if slot not in _VALID_SERVER_SLOTS:
        raise ValueError(f"invalid envelope slot: {slot}")
    binding = family_id.encode("utf-8") + b"|" + bytes([slot]) + batch_id.bytes
    batch_dek = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_HKDF_LABEL_V3_BATCH + binding,
    ).derive(shared_secret)
    commit_tag = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_HKDF_LABEL_V3_COMMIT + binding,
    ).derive(shared_secret)
    return batch_dek, commit_tag


def decapsulate_batch_dek(
    *,
    kem_ciphertext: bytes,
    commit_tag: bytes,
    keypair: XWingKeyPair | bytes,
    family_id: str,
    batch_id: uuid.UUID,
    slot: int = SLOT_STANDARD,
) -> bytearray:
    """Decapsulate a ``vault_batches`` row and verify its HKDF key-commitment tag."""
    return _open_batch_dek(
        xwing_decaps(kem_ciphertext, keypair),
        commit_tag=commit_tag,
        family_id=family_id,
        batch_id=batch_id,
        slot=slot,
    )


def _graduation_wrap_aad(family_id: str, batch_id: uuid.UUID, slot: int) -> bytes:
    return f"dm-graduation-batch-v1|{family_id}|{slot}|{batch_id}".encode("ascii")


def open_graduation_batch_dek(
    *,
    graduation_wrap: bytes,
    commit_tag: bytes,
    keypair: XWingKeyPair,
    family_id: str,
    batch_id: uuid.UUID,
    slot: int = SLOT_STANDARD,
) -> bytearray:
    """Open a batch through its copy sealed to a graduation link (``graduation_wrap``)."""
    return _open_batch_dek(
        unwrap_key_from_xwing(
            keypair, graduation_wrap, aad=_graduation_wrap_aad(family_id, batch_id, slot)
        ),
        commit_tag=commit_tag,
        family_id=family_id,
        batch_id=batch_id,
        slot=slot,
    )


def _open_batch_dek(
    shared_secret: bytes, *, commit_tag: bytes, family_id: str, batch_id: uuid.UUID, slot: int
) -> bytearray:
    batch_dek, expected_commit = derive_batch_keys(
        shared_secret, family_id=family_id, batch_id=batch_id, slot=slot
    )
    if not hmac.compare_digest(commit_tag, expected_commit):
        raise InvalidTag("Envelope v3 batch key-commitment check failed")
    return bytearray(batch_dek)


@dataclass
class PublicFamilyCipher:
    """Write-only one-way PQ cipher sealing an ingest batch to ``Pub_Vault`` (``Envelope v3``).

    Used by headless background writers (Email-in ``receive.py``/``process.py``, OAuth
    wearables, intake submissions, sibling mirrors, ``dmk_wo_`` PATs) with **zero read keys**.
    """

    family_id: str
    batch_id: uuid.UUID
    kem_ciphertext: bytes
    commit_tag: bytes
    slot: int = SLOT_STANDARD
    strict_versioned: bool = True
    graduation_wrap: bytes | None = None
    _batch_dek: bytearray = field(repr=False, default_factory=bytearray)
    _closed: bool = field(default=False, init=False, repr=False)

    def assert_usable(self, *, for_write: bool = True) -> None:
        if self._closed:
            raise RuntimeError("public batch cipher is closed")

    @classmethod
    def open_batch(
        cls,
        *,
        family_id: str,
        pub_vault: bytes,
        slot: int = SLOT_STANDARD,
        batch_id: uuid.UUID | None = None,
        graduation_pub: bytes | None = None,
    ) -> PublicFamilyCipher:
        """``graduation_pub``: seal the batch to a pending graduation link's key as well."""
        bid = batch_id or uuid.uuid4()
        kem_ct, ss = xwing_encaps(pub_vault)
        batch_dek, commit_tag = derive_batch_keys(ss, family_id=family_id, batch_id=bid, slot=slot)
        return cls(
            family_id=family_id,
            batch_id=bid,
            kem_ciphertext=kem_ct,
            commit_tag=commit_tag,
            slot=slot,
            graduation_wrap=(
                wrap_key_to_xwing(
                    graduation_pub, ss, aad=_graduation_wrap_aad(family_id, bid, slot)
                )
                if graduation_pub is not None
                else None
            ),
            _batch_dek=bytearray(batch_dek),
        )

    def close(self) -> None:
        self._closed = True
        if self._batch_dek:
            self._batch_dek[:] = b"\x00" * len(self._batch_dek)

    def encrypt(
        self,
        plaintext: bytes,
        *,
        context: bytes = b"",
        _det_nonce: bytes | None = None,
    ) -> bytes:
        if self._closed:
            raise RuntimeError("public batch cipher is closed")
        base_aad = self.family_id.encode("utf-8") + b"|" + context
        header = bytes([ENVELOPE_V3, self.slot]) + self.batch_id.bytes
        full_aad = header + b"|" + base_aad
        subkey = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=_HKDF_LABEL_V3_ROW + full_aad,
        ).derive(bytes(self._batch_dek))
        nonce = _det_nonce if _det_nonce is not None else os.urandom(_NONCE_LEN)
        return header + nonce + AESGCM(subkey).encrypt(nonce, plaintext, full_aad)

    def encrypt_str(self, text: str, *, context: bytes = b"") -> bytes:
        return self.encrypt(text.encode("utf-8"), context=context)


@dataclass
class FamilyCipher:
    """Holds UNWRAPPED family keys in memory for a single unit of work. Treat as a secret.

    Obtain one through :func:`app.security.boundary.open_family_cipher`, which
    records an audit entry for every unwrap. Do not construct directly outside
    the crypto boundary.
    """

    family_id: str
    # repr-suppressed: the raw DEK must never render into a log line, f-string, or an
    # exception frame that captures locals (the "never logged in the clear" guarantee above).
    #
    # Held as a MUTABLE bytearray specifically so :meth:`close` can overwrite it in place.
    # A ``bytes`` is immutable: dropping the reference (the old ``_dek = b""``) only makes the
    # key eligible for GC — the plaintext DEK stays in the heap until that memory happens to be
    # reused, so a core dump or a /proc/<pid>/mem read after the request still finds it. With a
    # bytearray we can zero the actual buffer the moment the unit of work ends.
    _dek: bytearray = field(repr=False)
    key_version: int | None = None
    _lease: _CipherLease | None = field(default=None, repr=False)
    _dk_private: bytearray | None = field(default=None, repr=False)
    key_epoch: int = 1
    _batch_deks: dict[bytes, tuple[int, bytearray]] = field(default_factory=dict, repr=False)
    strict_versioned: bool = False
    _closed: bool = field(default=False, init=False, repr=False)
    # On a device's request: a missing private key asks the device for it (428) instead of
    # raising the error a list answers by leaving the row out.
    _can_retry_private: bool = field(default=False, init=False, repr=False)

    @property
    def has_private_key(self) -> bool:
        return self._dk_private is not None

    def register_batch_dek(
        self, batch_id: uuid.UUID, batch_dek: bytes | bytearray, *, slot: int = SLOT_STANDARD
    ) -> None:
        self._batch_deks[batch_id.bytes] = (slot, bytearray(batch_dek))

    def assert_usable(self, *, for_write: bool = False) -> None:
        # This check also runs in bulk-encryption threads: no ORM/network access.
        if self._closed or (self._lease is not None and not self._lease.active):
            raise RuntimeError("cipher is no longer active")
        if for_write and self._lease is not None and not self._lease.for_write:
            raise PermissionError("read-only cipher")

    def close(self) -> None:
        """Zero all held key buffers in place. Idempotent; the cipher is unusable afterwards.

        Python cannot guarantee no copy survives — ``cryptography`` hands the key to OpenSSL,
        which keeps its own copy for the lifetime of each AESGCM object, and every derived
        subkey is a short-lived immutable ``bytes``. What this *does* remove is the long-lived
        copy: the one that would otherwise sit in the heap for as long as the process runs.
        """
        self._closed = True
        if self._lease is not None:
            self._lease.active = False
        if isinstance(self._dek, bytearray) and self._dek:
            self._dek[:] = b"\x00" * len(self._dek)
        if isinstance(self._dk_private, bytearray) and self._dk_private:
            self._dk_private[:] = b"\x00" * len(self._dk_private)
        for _, buf in self._batch_deks.values():
            buf[:] = b"\x00" * len(buf)
        self._batch_deks.clear()

    def _resolve_slot_key(self, slot: int, epoch: int) -> bytes:
        if slot == SLOT_STANDARD:
            return bytes(self._dek)
        if slot == SLOT_PRIVATE:
            if self._dk_private is None:
                if not self.strict_versioned:
                    return bytes(self._dek)
                raise PrivateSlotUnavailableError("DK_Private is not granted in this context")
            if epoch == self.key_epoch:
                return bytes(self._dk_private)
            # A historical private epoch unavailable after a 72h Tier-1 recovery.
            raise LockedPrivateEpochError(
                f"private key epoch {epoch} is locked (not included in Tier-1 recovery)"
            )
        raise ValueError(f"unsupported envelope key slot: {slot}")

    def encrypt(
        self,
        plaintext: bytes,
        *,
        context: bytes = b"",
        private: bool = False,
        _det_nonce: bytes | None = None,
    ) -> bytes:
        self.assert_usable(for_write=True)
        base_aad = self._aad(context)
        nonce = _det_nonce if _det_nonce is not None else os.urandom(_NONCE_LEN)
        if not self.strict_versioned and not private and self._dk_private is None:
            # v2: derive a per-record subkey bound to the version + this field's context, so the
            # blob is decryptable only under the same context (domain separation) and the nonce
            # budget is per-subkey. Framing: version(2) || nonce(12) || ciphertext.
            aes = AESGCM(self._subkey(base_aad))
            return bytes([ENVELOPE_VERSION]) + nonce + aes.encrypt(nonce, plaintext, base_aad)
        slot = SLOT_PRIVATE if private else SLOT_STANDARD
        key_bytes = self._resolve_slot_key(slot, self.key_epoch)
        header = struct.pack(">BBH", ENVELOPE_V2_1, slot, self.key_epoch)
        full_aad = header + b"|" + base_aad
        subkey = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=_HKDF_LABEL_V2_1 + full_aad,
        ).derive(key_bytes)
        return header + nonce + AESGCM(subkey).encrypt(nonce, plaintext, full_aad)

    def decrypt(self, blob: bytes, *, context: bytes = b"", expected: bool = False) -> bytes:
        self.assert_usable()
        base_aad = self._aad(context)

        # 1. Envelope v2.1: 0x21 || slot(1B) || epoch(2B BE) || nonce(12B) || ct+tag
        if (
            len(blob) >= MIN_V2_1_LEN
            and blob[0] == ENVELOPE_V2_1
            and blob[1] in _VALID_SERVER_SLOTS
        ):
            slot = blob[1]
            (epoch,) = struct.unpack(">H", blob[2:4])
            key_bytes = self._resolve_slot_key(slot, epoch)
            header = blob[:4]
            full_aad = header + b"|" + base_aad
            subkey = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=_HKDF_LABEL_V2_1 + full_aad,
            ).derive(key_bytes)
            nonce, ct = blob[4 : 4 + _NONCE_LEN], blob[4 + _NONCE_LEN :]
            try:
                return AESGCM(subkey).decrypt(nonce, ct, full_aad)
            except InvalidTag:
                if self.strict_versioned or slot == SLOT_PRIVATE:
                    if not expected:
                        self._report_auth_failure()
                    raise

        # 2. Envelope v3 (one-way PQ batch): 0x03 || slot(1B) || batch_id(16B) || nonce(12B) || ct
        if (
            len(blob) >= 18 + _NONCE_LEN + 16
            and blob[0] == ENVELOPE_V3
            and blob[1] in _VALID_SERVER_SLOTS
        ):
            slot = blob[1]
            if slot == SLOT_PRIVATE and self._dk_private is None:
                raise PrivateSlotUnavailableError("DK_Private is not granted in this context")
            batch_id_bytes = blob[2:18]
            batch_entry = self._batch_deks.get(batch_id_bytes)
            if batch_entry is None:
                if not expected:
                    self._report_auth_failure()
                raise InvalidTag("Envelope v3 batch DEK not loaded")
            batch_slot, batch_dek = batch_entry
            if batch_slot != slot:
                if not expected:
                    self._report_auth_failure()
                raise InvalidTag("Envelope v3 batch slot mismatch")
            header = blob[:18]
            full_aad = header + b"|" + base_aad
            subkey = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=_HKDF_LABEL_V3_ROW + full_aad,
            ).derive(bytes(batch_dek))
            nonce, ct = blob[18 : 18 + _NONCE_LEN], blob[18 + _NONCE_LEN :]
            try:
                return AESGCM(subkey).decrypt(nonce, ct, full_aad)
            except InvalidTag:
                if not expected:
                    self._report_auth_failure()
                raise

        # 3. Envelope v1 / v2 dual-read compatibility
        # Read the versioned framing first: if the leading byte is a known version, strip it
        # and decrypt with that version's key (v2 -> the HKDF subkey; v1 -> the DEK directly). If
        # GCM authentication FAILS (and strict_versioned is off), fall back to the LEGACY framing
        # (whole blob = nonce || ciphertext under the DEK) and decrypt that.
        #
        # This is safe because GCM's tag makes a mis-framing detectable: a legacy (untagged)
        # blob whose first byte happens to equal a known version and is mis-read as versioned
        # fails authentication with overwhelming probability (~2**-128, the tag-forgery bound),
        # so the fallback catches it. A genuine v1/v2 blob always authenticates on its branch.
        # Different versions use DIFFERENT keys, so flipping the version byte is not a downgrade
        # (the wrong key simply fails auth) — net effect: old data reads unchanged, new data is
        # v2/v2.1, and the version is effectively authenticated by key separation.
        if blob and blob[0] in _KNOWN_LEGACY_VERSIONS:
            try:
                key = bytes(self._dek) if blob[0] == 1 else self._subkey_v2(base_aad)
                nonce, ciphertext = blob[1 : 1 + _NONCE_LEN], blob[1 + _NONCE_LEN :]
                return AESGCM(key).decrypt(nonce, ciphertext, base_aad)
            except InvalidTag:
                if self.strict_versioned:
                    if not expected:
                        self._report_auth_failure()
                    raise

        if self.strict_versioned:
            if not expected:
                self._report_auth_failure()
            raise InvalidTag("unversioned ciphertext refused in strict mode")

        # 4. Pre-version legacy framing fallback
        nonce, ciphertext = blob[:_NONCE_LEN], blob[_NONCE_LEN:]
        try:
            return AESGCM(bytes(self._dek)).decrypt(nonce, ciphertext, base_aad)
        except InvalidTag:
            if not expected:
                self._report_auth_failure()
            raise

    def encrypt_str(self, text: str, *, context: bytes = b"", private: bool = False) -> bytes:
        return self.encrypt(text.encode("utf-8"), context=context, private=private)

    def decrypt_str(self, blob: bytes, *, context: bytes = b"", expected: bool = False) -> str:
        return self.decrypt(blob, context=context, expected=expected).decode("utf-8")

    # --- Per-Document File_DEK helpers (<1 ms 500 MB privacy toggle) ----------
    def wrap_file_dek(self, file_dek: bytes, *, doc_id: uuid.UUID, private: bool = False) -> bytes:
        if len(file_dek) != 32:
            raise ValueError("file_dek must be 32 bytes")
        return self.encrypt(
            file_dek, context=field_aad("file_dek", doc_id, "wrapped_file_dek"), private=private
        )

    def unwrap_file_dek(self, wrapped_file_dek: bytes, *, doc_id: uuid.UUID) -> bytes:
        raw = self.decrypt(
            wrapped_file_dek, context=field_aad("file_dek", doc_id, "wrapped_file_dek")
        )
        if len(raw) != 32:
            raise InvalidTag("unwrapped file_dek is not 32 bytes")
        return raw

    def rewrap_file_dek(
        self, wrapped_file_dek: bytes, *, doc_id: uuid.UUID, private: bool
    ) -> bytes:
        """Toggle ``SLOT_STANDARD <-> SLOT_PRIVATE`` on a document without touching S3 bytes."""
        file_dek = self.unwrap_file_dek(wrapped_file_dek, doc_id=doc_id)
        return self.wrap_file_dek(file_dek, doc_id=doc_id, private=private)

    def blind_index(self, domain: str, value: str) -> str:
        self.assert_usable()
        return compute_blind_index(self._dek, domain, value)

    def _report_auth_failure(self) -> None:
        # Imported late so crypto stays import-light, and guarded because every caller branches on
        # the InvalidTag this runs beside: a broken sensor must not replace it.
        try:
            from app.services.secops import SignalKind, emit

            emit(SignalKind.CIPHER_AUTH_FAILED, target_ref=str(self.family_id))
        except Exception:  # noqa: BLE001, S110
            pass

    def _aad(self, context: bytes) -> bytes:
        return self.family_id.encode("utf-8") + b"|" + context

    def _subkey(self, aad: bytes) -> bytes:
        """HKDF-SHA256 per-record subkey: DEK keyed, ``version-label || aad`` as info (so the
        subkey is bound to both the envelope version and the field's family/record context).
        Deterministic — the same (DEK, context) always yields the same subkey, so a decrypt
        re-derives exactly what encrypt used. HKDF is a few microseconds; negligible vs GCM."""
        return HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_LABEL_V2 + aad
        ).derive(bytes(self._dek))

    _subkey_v2 = _subkey


def encrypt_with_file_dek(
    file_dek: bytes,
    plaintext: bytes,
    *,
    family_id: str,
    doc_id: uuid.UUID,
    _det_nonce: bytes | None = None,
) -> bytes:
    """Encrypt raw document bytes under ``file_dek`` (used at upload time)."""
    if len(file_dek) != 32:
        raise ValueError("file_dek must be 32 bytes")
    aad = f"{family_id}|doc_file:{doc_id}".encode()
    subkey = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_HKDF_LABEL_FILE_CONTENT + aad,
    ).derive(file_dek)
    nonce = _det_nonce if _det_nonce is not None else os.urandom(_NONCE_LEN)
    return b"\x01" + nonce + AESGCM(subkey).encrypt(nonce, plaintext, aad)


def decrypt_with_file_dek(
    file_dek: bytes,
    blob: bytes,
    *,
    family_id: str,
    doc_id: uuid.UUID,
) -> bytes:
    """Decrypt raw document bytes using ``file_dek`` (e.g. download or ``malware-scan`` ticket)."""
    if len(file_dek) != 32 or len(blob) < 1 + _NONCE_LEN + 16 or blob[0] != 1:
        raise InvalidTag("invalid file_dek blob framing")
    aad = f"{family_id}|doc_file:{doc_id}".encode()
    subkey = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_HKDF_LABEL_FILE_CONTENT + aad,
    ).derive(file_dek)
    return AESGCM(subkey).decrypt(blob[1 : 1 + _NONCE_LEN], blob[1 + _NONCE_LEN :], aad)


def wrap_key_to_xwing(
    recipient_pub_key: bytes,
    secret_bytes: bytes,
    *,
    aad: bytes,
    _det_nonce: bytes | None = None,
) -> bytes:
    """Seal a key or bundle (32..256B) to an X-Wing public key -> ``ct(1120) || nonce || ct``."""
    if not (32 <= len(secret_bytes) <= 256):
        raise ValueError("secret_bytes must be between 32 and 256 bytes")
    ct, ss = xwing_encaps(recipient_pub_key)
    wrap_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-xwing-keywrap-v3|" + aad
    ).derive(ss)
    nonce = _det_nonce if _det_nonce is not None else os.urandom(_NONCE_LEN)
    return ct + nonce + AESGCM(wrap_key).encrypt(nonce, secret_bytes, aad)


def unwrap_key_from_xwing(
    recipient_kp: XWingKeyPair,
    wrapped: bytes,
    *,
    aad: bytes,
) -> bytes:
    """Unseal an X-Wing-wrapped key or bundle."""
    if len(wrapped) < XWING_CT_LEN + _NONCE_LEN + 32 + 16:
        raise InvalidTag("invalid X-Wing wrapped bundle length")
    ct = wrapped[:XWING_CT_LEN]
    nonce = wrapped[XWING_CT_LEN : XWING_CT_LEN + _NONCE_LEN]
    body = wrapped[XWING_CT_LEN + _NONCE_LEN :]
    ss = xwing_decaps(ct, recipient_kp)
    wrap_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-xwing-keywrap-v3|" + aad
    ).derive(ss)
    return AESGCM(wrap_key).decrypt(nonce, body, aad)


def _journal_key_and_aad(
    vk_journal: bytes | bytearray, version: str, author_user_id: uuid.UUID | str, entry_date: str
) -> tuple[bytes, bytes]:
    if len(vk_journal) != 32:
        raise ValueError("vk_journal must be 32 bytes")
    uid = str(author_user_id).strip().lower()
    aad = f"dossiermd/journal/{version}|user:{uid}|date:{entry_date.strip()}".encode("ascii")
    info = f"dossiermd/envelope/{version}/journal|".encode("ascii") + aad
    subkey = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info)
    return subkey.derive(bytes(vk_journal)), aad


def encrypt_journal_prose(
    vk_journal: bytes | bytearray,
    text: str,
    *,
    author_user_id: uuid.UUID | str,
    entry_date_iso: str,
    place: tuple[uuid.UUID | str, uuid.UUID | str] | None = None,
    _det_nonce: bytes | None = None,
) -> str:
    """Client-side reference: seal diary prose under ``VK_Journal`` (``0x04`` base64url).

    ``place`` is the family and the person whose journal it is, written inside the seal, as every
    app does. None makes the form before that, which the apps still open."""
    import base64

    subkey, aad = _journal_key_and_aad(
        vk_journal, "v5" if place else "v4", author_user_id, entry_date_iso
    )
    if place:
        text = f"family:{place[0]}|member:{place[1]}\n".lower() + text
    nonce = _det_nonce if _det_nonce is not None else os.urandom(_NONCE_LEN)
    raw = bytes([SLOT_JOURNAL]) + nonce + AESGCM(subkey).encrypt(nonce, text.encode("utf-8"), aad)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decrypt_journal_prose(
    vk_journal: bytes | bytearray,
    encrypted_text_b64: str,
    *,
    author_user_id: uuid.UUID | str,
    entry_date_iso: str,
) -> str:
    """Client-side reference: unseal ``0x04`` diary prose under ``VK_Journal``."""
    import base64

    pad = "=" * ((4 - (len(encrypted_text_b64) % 4)) % 4)
    raw = base64.urlsafe_b64decode((encrypted_text_b64 + pad).encode("ascii"))
    if len(raw) < 1 + _NONCE_LEN + 16 or raw[0] != SLOT_JOURNAL:
        raise InvalidTag("invalid 0x04 journal ciphertext")
    nonce, body = raw[1 : 1 + _NONCE_LEN], raw[1 + _NONCE_LEN :]
    subkey, aad = _journal_key_and_aad(vk_journal, "v5", author_user_id, entry_date_iso)
    try:
        return AESGCM(subkey).decrypt(nonce, body, aad).decode("utf-8").split("\n", 1)[1]
    except InvalidTag:
        subkey, aad = _journal_key_and_aad(vk_journal, "v4", author_user_id, entry_date_iso)
        return AESGCM(subkey).decrypt(nonce, body, aad).decode("utf-8")


def validate_journal_ciphertext(encrypted_text_b64: str) -> None:
    """Server-side structural validation of a client-sealed ``0x04`` journal ciphertext."""
    import base64

    try:
        pad = "=" * ((4 - (len(encrypted_text_b64) % 4)) % 4)
        raw = base64.urlsafe_b64decode((encrypted_text_b64 + pad).encode("ascii"))
    except Exception as exc:
        raise ValueError("invalid base64url encrypted_text") from exc
    if len(raw) < 1 + _NONCE_LEN + 16 or len(raw) > 24_576 or raw[0] != SLOT_JOURNAL:
        raise ValueError("encrypted_text must be a valid 0x04 journal envelope")
