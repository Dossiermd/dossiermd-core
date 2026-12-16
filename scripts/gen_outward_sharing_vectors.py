"""Write ``tests/fixtures/outward_sharing_v1.json`` from ``app/security/outward_seal.py``.

The fixture pins device-sealed outward sharing (ADR-0061) byte for byte on the server, web,
Android and iOS. Every input is fixed, so a rerun writes identical bytes; ``--check`` fails
when the committed file differs (CI and ``tests/test_outward_seal.py`` use it).

    python scripts/gen_outward_sharing_vectors.py          # rewrite the fixture
    python scripts/gen_outward_sharing_vectors.py --check  # verify it is current
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.security import outward_seal as s  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "outward_sharing_v1.json"


def _h(data: bytes | None) -> str | None:
    return None if data is None else data.hex()


def _pattern(byte: int, n: int = 32) -> bytes:
    return bytes((byte + i) % 256 for i in range(n))


BLOB_ID = uuid.UUID("0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")
FAMILY_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
SCHEDULE_ID = uuid.UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")
GRANT_ID = uuid.UUID("bbbbbbbb-cccc-4ddd-8eee-ffffffffffff")
OWNER_ID = uuid.UUID("12345678-9abc-4def-8123-456789abcdef")
REQUEST_ID = uuid.UUID("fedcba98-7654-4321-8fed-cba987654321")
K_LINK = _pattern(0x10)
SALT = _pattern(0xA0, 16)
NONCE = _pattern(0xC0, 12)
PASSWORD = "ABCD-EFGH-JKMN"  # noqa: S105 (a public test vector)
PW_SALT = _pattern(0x30, 16)

COPY: dict[str, Any] = {
    "PREPARING": "Preparing a sealed copy on this device…",
    "AS_OF": "As of {datetime}",
    "SNAPSHOT_NOTE": "This is a copy made on {date}. Changes made after that are not in it.",
    "EMAIL_KEY_NOTE": (
        "Emailing the link sends its key through this server's mail service once. To keep the key "
        "off the server, copy the link and send it yourself."
    ),
    "PASSWORD_ONCE": (
        "Give this password to the recipient separately. DossierMD can't show it again or "
        "recover it."
    ),
    "LINK_KEY_MISSING": "This link is missing part of its key. Ask the sender for the full link.",
    "ENTER_PASSWORD": "Enter the password you were given.",
    "SCHEDULE_NOT_PREPARED": (
        "Your scheduled report to {recipient} wasn't sent. Open DossierMD on a signed-in device "
        "to prepare it."
    ),
    "SCHEDULE_SKIPPED": (
        "Your scheduled report to {recipient} was skipped because no device prepared it in time."
    ),
    "RESEAL_REQUIRED": "This schedule needs a new password before it can send again.",
    "EMERGENCY_NONE_OWNER": (
        "No emergency copy has been prepared yet. Open DossierMD on this device to prepare one."
    ),
    "EMERGENCY_STALE": "Your emergency copy was last updated {date}.",
    "EMERGENCY_NONE_CONTACT": (
        "{owner} hadn't prepared an emergency copy, so there is nothing to show."
    ),
    "EMERGENCY_RELEASED_NOTE": "This copy was released to you on {date} and won't change.",
    "EMERGENCY_OPEN_FAILED": (
        "Couldn't open this copy on this device. Sign in to DossierMD on this device and try again."
    ),
    "COLLECTION_CHANGED": (
        "The files in this study changed. Check the list and press Create link again."
    ),
    "FILES_CHECKING": "Checking the files…",
    "FILES_NONE": "No files can be shared from here.",
    "FILES_LIST_FAILED": "Couldn't list these files. Close and try again.",
    "FILES_HEADING_ONE": "1 file will be shared:",
    "FILES_HEADING_MANY": "{count} files will be shared:",
    "SAFETY_CODE_LABEL": "Safety code",
    "SAFETY_CODE_OWN_HINT": (
        "Your family's safety code. Read it to a family you set up emergency access with, so "
        "they can check it matches what they see."
    ),
    "SAFETY_CODE_CONTACT_HINT": (
        "{family}'s safety code. Ask them to read you theirs. If it doesn't match, don't save."
    ),
    "EMERGENCY_REVIEW_REQUIRED": (
        "Emergency access for {person} needs your review before a copy can be prepared."
    ),
    "EMERGENCY_REVIEW_ACTION": "Review",
    "EMERGENCY_SETTINGS_MISMATCH": (
        "The saved settings don't match what you entered. Nothing was prepared. Try again."
    ),
    "EMERGENCY_COPY_NOT_PREPARED": (
        "Emergency access was saved, but its emergency copy isn't prepared yet. "
        "It will be tried again while you're signed in."
    ),
    "server_key_prompt": {
        "title": "Verify server security keys",
        "first_use": (
            "DossierMD hasn't confirmed the security keys of {origin} on this device yet. "
            "Check them before it sends your encrypted vault keys."
        ),
        "recovery_key_added": (
            "{origin} has added a recovery key since you last confirmed its security keys on "
            "this device. Check them again before it sends your encrypted vault keys."
        ),
    },
}

NORM_CASES = [
    "ABCD-EFGH-JKMN",
    "abcd efgh jkmn",
    " ab-cd-ef ",
    "ABCDEFGHJKMN",
    "abcd-efgh-jkm0",
    "ABCD-EFGH-JKMI",
    "ABCD_EFGH",
    "ABCD\tEFGH",
    "ÀBCD",
    "---",
    "",
    "23456789zzzz",
]


def _password_kdf() -> list[dict[str, Any]]:
    out = []
    for pw, salt in ((PASSWORD, PW_SALT), ("q7rs tuvw xyz2", _pattern(0x55, 16))):
        k = s.password_keys(pw, salt)
        out.append(
            {
                "password": pw,
                "normalised": s.norm_password(pw),
                "salt": salt.hex(),
                "kdf_params": s.KDF_PARAMS,
                "pw_master": k.pw_master.hex(),
                "pw_root": k.pw_root.hex(),
                "auth": k.auth.hex(),
                "auth_b64u": s.b64u(k.auth),
                "verifier": k.verifier.hex(),
            }
        )
    return out


def _cek(pw_root: bytes) -> list[dict[str, Any]]:
    out = []
    for purpose in ("report", "document", "schedule", "emergency"):
        for flags in sorted(s.ALLOWED_FLAGS[purpose]):
            k_link = K_LINK if flags & s.FLAG_LINK_KEY else None
            root = pw_root if flags & s.FLAG_PASSWORD else None
            out.append(
                {
                    "purpose": purpose,
                    "flags": flags,
                    "blob_id": str(BLOB_ID),
                    "blob_salt": SALT.hex(),
                    "k_link": _h(k_link),
                    "pw_root": _h(root),
                    "info": f"dm-outward-cek-v1|{purpose}|{flags:02x}|{BLOB_ID.hex}",
                    "cek": s.derive_cek(
                        purpose=purpose,
                        blob_id=BLOB_ID,
                        blob_salt=SALT,
                        k_link=k_link,
                        pw_root=root,
                    ).hex(),
                }
            )
    return out


def _envelope(pw_root: bytes) -> list[dict[str, Any]]:
    report_body = json.dumps({"member": {"display_name": "Alex"}, "sections": []}).encode()
    cases = [
        ("report_link_only", "report", K_LINK, None, "application/json", None, "Alex", report_body),
        (
            "report_link_and_password",
            "report",
            K_LINK,
            pw_root,
            "application/json",
            None,
            "Zoë",
            report_body,
        ),
        (
            "document_link_only",
            "document",
            K_LINK,
            None,
            "application/pdf",
            "labs.pdf",
            None,
            b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n",
        ),
        (
            "schedule_password_only",
            "schedule",
            None,
            pw_root,
            "application/json",
            None,
            None,
            b"{}",
        ),
        ("emergency_link_only", "emergency", K_LINK, None, "application/json", None, "Sam", b"{}"),
    ]
    out = []
    for name, purpose, k_link, root, ctype, filename, label, body in cases:
        meta = s.meta_json(
            as_of="2026-12-05T09:30:00Z",
            content_type=ctype,
            filename=filename,
            subject_label=label,
        )
        plaintext = s.frame(meta, body)
        env = s.seal(
            purpose=purpose,
            blob_id=BLOB_ID,
            plaintext=plaintext,
            k_link=k_link,
            pw_root=root,
            blob_salt=SALT,
            nonce=NONCE,
        )
        if s.open_envelope(env, k_link=k_link, pw_root=root) != plaintext:
            raise SystemExit(f"{name}: does not round-trip")
        out.append(
            {
                "name": name,
                "purpose": purpose,
                "blob_id": str(BLOB_ID),
                "blob_salt": SALT.hex(),
                "nonce": NONCE.hex(),
                "k_link": _h(k_link),
                "k_link_b64u": None if k_link is None else s.b64u(k_link),
                "pw_root": _h(root),
                "meta_json": meta.decode("utf-8"),
                "body": body.hex(),
                "frame": plaintext.hex(),
                "header": env[: s.HEADER_LEN].hex(),
                "envelope": env.hex(),
            }
        )
    return out


def _negative(pw_root: bytes) -> list[dict[str, Any]]:
    base = s.seal(
        purpose="report",
        blob_id=BLOB_ID,
        plaintext=s.frame(
            s.meta_json(
                as_of="2026-12-05T09:30:00Z",
                content_type="application/json",
                filename=None,
                subject_label=None,
            ),
            b"{}",
        ),
        k_link=K_LINK,
        blob_salt=SALT,
        nonce=NONCE,
    )

    def flip(offset: int, value: int | None = None) -> bytes:
        b = bytearray(base)
        b[offset] = value if value is not None else b[offset] ^ 0x01
        return bytes(b)

    other_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    cases = [
        ("flipped_magic", flip(0), "header"),
        ("unknown_version", flip(4, 0x02), "header"),
        ("wrong_purpose", flip(5, s.PURPOSE_CODES["document"]), "open"),
        ("unknown_purpose", flip(5, 0x09), "header"),
        ("flag_reserved_bit", flip(6, 0x05), "header"),
        ("flags_mismatch_password_added", flip(6, 0x03), "open"),
        ("reserved_byte_nonzero", flip(7, 0x01), "header"),
        ("wrong_blob_id", base[:8] + other_id.bytes + base[24:], "open"),
        ("flipped_salt_byte", flip(30), "open"),
        ("flipped_nonce_byte", flip(45), "open"),
        ("flipped_ciphertext_byte", flip(60), "open"),
        ("truncated_tag", base[:-1], "open"),
        ("too_short", base[: s.MIN_ENVELOPE_LEN - 1], "header"),
    ]
    out = []
    for name, env, stage in cases:
        out.append(
            {
                "name": name,
                "envelope": env.hex(),
                "k_link": K_LINK.hex(),
                "pw_root": None,
                "fails_at": stage,
            }
        )
    out.append(
        {
            "name": "wrong_link_key",
            "envelope": base.hex(),
            "k_link": _pattern(0x11).hex(),
            "pw_root": None,
            "fails_at": "open",
        }
    )
    out.append(
        {
            "name": "missing_password_key",
            "envelope": s.seal(
                purpose="report",
                blob_id=BLOB_ID,
                plaintext=b"\x00\x00\x00\x00",
                k_link=K_LINK,
                pw_root=pw_root,
                blob_salt=SALT,
                nonce=NONCE,
            ).hex(),
            "k_link": K_LINK.hex(),
            "pw_root": None,
            "fails_at": "open",
        }
    )
    return out


def _wrap() -> list[dict[str, Any]]:
    dk = _pattern(0x70)
    secret = _pattern(0x90)
    rows = [
        ("schedule", s.SLOT_STANDARD, s.schedule_key_aad(FAMILY_ID, SCHEDULE_ID)),
        ("emergency_standard", s.SLOT_STANDARD, s.emergency_key_aad(GRANT_ID, 3)),
        ("emergency_private", s.SLOT_PRIVATE, s.emergency_key_aad(GRANT_ID, 3)),
    ]
    out = []
    for name, slot, aad in rows:
        value = s.wrap_under_family_key(dk, slot=slot, secret=secret, aad=aad, nonce=NONCE)
        if s.unwrap_under_family_key(dk, value=value, aad=aad) != (slot, secret):
            raise SystemExit(f"{name}: does not round-trip")
        out.append(
            {
                "name": name,
                "dk": dk.hex(),
                "slot": slot,
                "aad": aad.decode("ascii"),
                "secret": secret.hex(),
                "nonce": NONCE.hex(),
                "value": value.hex(),
            }
        )
    return out


def _emergency() -> dict[str, Any]:
    share_a, share_b = _pattern(0x21), _pattern(0x42)
    epoch = 3
    contact = s.contact_hash("Owner@Example.com ")
    frame_b = s.share_b_frame_v5(
        grant_id=GRANT_ID,
        owner_id=OWNER_ID,
        contact=contact,
        delay_seconds=24 * 3600,
        epoch=epoch,
        share_b=share_b,
    )
    return {
        "family_id": str(FAMILY_ID),
        "grant_id": str(GRANT_ID),
        "owner_id": str(OWNER_ID),
        "request_id": str(REQUEST_ID),
        "epoch": epoch,
        "share_a": share_a.hex(),
        "share_b": share_b.hex(),
        "k_emergency_info": f"dm-bg-2of2|dm-bg-2of2-v4|{FAMILY_ID}|{GRANT_ID}|{epoch}",
        "k_emergency": s.emergency_key(
            share_a, share_b, family_id=FAMILY_ID, grant_id=GRANT_ID, epoch=epoch
        ).hex(),
        "share_a_aad": s.share_a_aad(GRANT_ID, epoch).decode("ascii"),
        "share_b_aad": s.share_b_aad(GRANT_ID, epoch).decode("ascii"),
        "share_b_release_aad": s.share_b_release_aad(GRANT_ID, REQUEST_ID, epoch).decode("ascii"),
        "owner_email": "Owner@Example.com ",
        "contact_hash": contact.hex(),
        "delay_seconds": 24 * 3600,
        "share_b_frame_v5": frame_b.hex(),
    }


CONTACT_FAMILY_ID = uuid.UUID("21436587-a9cb-4fed-8a1b-2c3d4e5f6a7b")
CONNECTION_ID = uuid.UUID("31323334-3536-4738-b93a-3b3c3d3e3f40")
MEMBER_ID = uuid.UUID("41424344-4546-4748-894a-4b4c4d4e4f50")


def _safety_code() -> list[dict[str, Any]]:
    """Three family id / vault key pairs: an X-Wing-sized key (1216 bytes), a short key, and an
    uppercase family id (the id is lowercased before hashing)."""
    cases = [
        (str(FAMILY_ID), _pattern(0x05, 1216)),
        (str(CONTACT_FAMILY_ID), _pattern(0xF0, 32)),
        ("ABCDEF01-2345-4678-89AB-CDEF01234567", _pattern(0x7F, 1216)),
    ]
    out = []
    for fid, key in cases:
        code = s.safety_code(uuid.UUID(fid), key)
        out.append(
            {
                "family_id": fid,
                "pub_vault": key.hex(),
                "hash_input_prefix": f"dm-vault-safety-v1|{fid.lower()}|",
                "code": code,
            }
        )
    return out


def _approval() -> dict[str, Any]:
    dk = _pattern(0x70)
    contact_key = _pattern(0xF0, 32)
    record = s.approval_json(
        seq=3,
        grant_id=GRANT_ID,
        connection_id=CONNECTION_ID,
        contact_family_id=CONTACT_FAMILY_ID,
        contact_pub_vault=contact_key,
        member_id=MEMBER_ID,
        delay_hours=24,
        include_private=False,
    )
    value = s.seal_approval(
        dk,
        slot=s.SLOT_STANDARD,
        family_id=FAMILY_ID,
        grant_id=GRANT_ID,
        record=record,
        nonce=NONCE,
    )
    opened = s.open_approval(dk, family_id=FAMILY_ID, grant_id=GRANT_ID, value=value)
    if opened["contact_key_sha256"] != hashlib.sha256(contact_key).hexdigest():
        raise SystemExit("approval: does not round-trip")
    return {
        "dk": dk.hex(),
        "slot": s.SLOT_STANDARD,
        "family_id": str(FAMILY_ID),
        "grant_id": str(GRANT_ID),
        "connection_id": str(CONNECTION_ID),
        "contact_family_id": str(CONTACT_FAMILY_ID),
        "contact_pub_vault": contact_key.hex(),
        "seq": 3,
        "member_id": str(MEMBER_ID),
        "delay_hours": 24,
        "include_private": False,
        "aad": s.approval_aad(FAMILY_ID, GRANT_ID).decode("ascii"),
        "plaintext": record.decode("ascii"),
        "nonce": NONCE.hex(),
        "value": value.hex(),
        "value_b64u": s.b64u(value),
        "max_len": s.APPROVAL_MAX_LEN,
    }


WEB_BASE = "https://app.example.com"
# A real token is URL-safe base64, which encodes to itself; the second pins the encoding rule.
URL_TOKENS = ("q0Zx-_9aB2cD3eF4gH5iJ6kL7mN8oP9qR0sT1uV2wX3", "a+b/c=d~e", "x!y*z'(w)")


def _url() -> dict[str, Any]:
    """The public page URL the server returns (``SealedLinkCreated.url`` and
    ``EmergencySnapshotLink.url``): the web base, the landing the live links use, and the token
    in the fragment with every byte outside RFC 3986's unreserved set percent-encoded. The
    client appends ``&k={b64u(key)}`` and never builds the origin itself."""
    from urllib.parse import quote

    key = s.b64u(K_LINK)
    cases = []
    for purpose, landing in (
        ("report", "/report"),
        ("document", "/share"),
        ("emergency", "/report"),
    ):
        for token in URL_TOKENS:
            url = f"{WEB_BASE}{landing}#token={quote(token, safe='')}"
            cases.append(
                {
                    "purpose": purpose,
                    "token": token,
                    "url": url,
                    "k": key,
                    "url_with_key": f"{url}&k={key}",
                }
            )
    return {
        "web_base": WEB_BASE,
        "landings": {"report": "/report", "document": "/share", "emergency": "/report"},
        "cases": cases,
    }


def build() -> dict[str, Any]:
    pw_root = s.password_keys(PASSWORD, PW_SALT).pw_root
    return {
        "version": 1,
        "constants": {
            "magic": s.MAGIC.decode("ascii"),
            "envelope_version": s.VERSION,
            "header_len": s.HEADER_LEN,
            "purposes": s.PURPOSE_CODES,
            "flags": {"link_key": s.FLAG_LINK_KEY, "password": s.FLAG_PASSWORD},
            "allowed_flags": {k: sorted(v) for k, v in s.ALLOWED_FLAGS.items()},
            "aad_prefix": s.AAD_PREFIX.decode("ascii"),
            "password_alphabet": s.PASSWORD_ALPHABET,
            "password_length": s.PASSWORD_LENGTH,
            "kdf_params": s.KDF_PARAMS,
            "argon2": {
                "memory_kib": s.ARGON2_MEMORY_KIB,
                "time_cost": s.ARGON2_TIME_COST,
                "parallelism": s.ARGON2_PARALLELISM,
                "hash_len": s.KEY_LEN,
                "salt_len": s.SALT_LEN,
            },
            "url_fragment": "#token={token}&k={k_link_b64u}",
        },
        "password_norm": [{"input": c, "normalised": s.norm_password(c)} for c in NORM_CASES],
        "password_kdf": _password_kdf(),
        "cek": _cek(pw_root),
        "envelope": _envelope(pw_root),
        "negative": _negative(pw_root),
        "wrap": _wrap(),
        "emergency": _emergency(),
        "url": _url(),
        "safety_code": _safety_code(),
        "approval": _approval(),
        "copy": COPY,
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    text = render()
    if "--check" in sys.argv[1:]:
        if not FIXTURE.exists() or FIXTURE.read_text(encoding="utf-8") != text:
            print(f"{FIXTURE.relative_to(ROOT)} is stale; rerun this script", file=sys.stderr)
            return 1
        return 0
    FIXTURE.write_text(text, encoding="utf-8")
    print(f"wrote {FIXTURE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
