"""The device-sealed outward envelope (ADR-0061) against its shared fixture.

``tests/fixtures/outward_sharing_v1.json`` is read by web, Android and iOS too; these tests keep
the reference implementation and the committed fixture in step.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app.security import outward_seal as s

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/outward_sharing_v1.json").read_text("utf-8"))


def _b(hexstr: str | None) -> bytes | None:
    return None if hexstr is None else bytes.fromhex(hexstr)


def test_fixture_is_current():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_outward_sharing_vectors", ROOT / "scripts/gen_outward_sharing_vectors.py"
    )
    assert spec is not None and spec.loader is not None
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert gen.render() == (ROOT / "tests/fixtures/outward_sharing_v1.json").read_text("utf-8")


@pytest.mark.parametrize("case", FIXTURE["password_norm"], ids=lambda c: repr(c["input"]))
def test_password_norm(case):
    assert s.norm_password(case["input"]) == case["normalised"]


@pytest.mark.parametrize("case", FIXTURE["password_kdf"], ids=lambda c: c["password"])
def test_password_kdf(case):
    keys = s.password_keys(case["password"], bytes.fromhex(case["salt"]))
    assert keys.pw_master.hex() == case["pw_master"]
    assert keys.pw_root.hex() == case["pw_root"]
    assert keys.auth.hex() == case["auth"]
    assert keys.verifier.hex() == case["verifier"]
    assert keys.verifier == hashlib.sha256(keys.auth).digest()
    assert s.verify_auth(case["auth_b64u"], keys.verifier)


def test_generated_password_is_twelve_symbols_in_three_groups():
    pw = s.generate_password()
    groups = pw.split("-")
    assert [len(g) for g in groups] == [4, 4, 4]
    assert s.norm_password(pw) == "".join(groups)
    assert all(c in s.PASSWORD_ALPHABET for c in "".join(groups))


@pytest.mark.parametrize(
    "presented",
    [None, "", "!!!", "A" * 65, s.b64u(b"\x00" * 31), s.b64u(b"\x00" * 32)],
)
def test_verify_auth_refuses_missing_malformed_or_wrong(presented):
    verifier = hashlib.sha256(b"\x01" * 32).digest()
    assert s.verify_auth(presented, verifier) is False


def test_verify_auth_without_a_verifier_is_false():
    assert s.verify_auth(s.b64u(b"\x01" * 32), None) is False


@pytest.mark.parametrize("case", FIXTURE["cek"], ids=lambda c: f"{c['purpose']}-{c['flags']}")
def test_cek(case):
    got = s.derive_cek(
        purpose=case["purpose"],
        blob_id=uuid.UUID(case["blob_id"]),
        blob_salt=bytes.fromhex(case["blob_salt"]),
        k_link=_b(case["k_link"]),
        pw_root=_b(case["pw_root"]),
    )
    assert got.hex() == case["cek"]


def test_cek_info_carries_the_flags_byte():
    """The same 32 bytes as a link key or as a password root never give one key."""
    key = b"\x07" * 32
    salt = b"\x01" * 16
    blob = uuid.uuid4()
    as_link = s.derive_cek(purpose="report", blob_id=blob, blob_salt=salt, k_link=key)
    # Rebuild the password-only derivation directly (no purpose allows it for a report).
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    as_pw = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=f"dm-outward-cek-v1|report|02|{blob.hex}".encode(),
    ).derive(key)
    assert as_link != as_pw


def test_disallowed_key_mixes_are_refused():
    blob, salt = uuid.uuid4(), b"\x00" * 16
    with pytest.raises(s.EnvelopeError):
        s.derive_cek(purpose="schedule", blob_id=blob, blob_salt=salt, k_link=b"\x01" * 32)
    with pytest.raises(s.EnvelopeError):
        s.derive_cek(purpose="emergency", blob_id=blob, blob_salt=salt, pw_root=b"\x01" * 32)
    with pytest.raises(s.EnvelopeError):
        s.derive_cek(purpose="report", blob_id=blob, blob_salt=salt)


@pytest.mark.parametrize("case", FIXTURE["envelope"], ids=lambda c: c["name"])
def test_envelope_both_ways(case):
    k_link, pw_root = _b(case["k_link"]), _b(case["pw_root"])
    meta = json.loads(case["meta_json"])
    rebuilt_meta = s.meta_json(
        as_of=meta["as_of"],
        content_type=meta["content_type"],
        filename=meta["filename"],
        subject_label=meta["subject_label"],
    )
    assert rebuilt_meta.decode() == case["meta_json"]
    plaintext = s.frame(rebuilt_meta, bytes.fromhex(case["body"]))
    assert plaintext.hex() == case["frame"]
    env = s.seal(
        purpose=case["purpose"],
        blob_id=uuid.UUID(case["blob_id"]),
        plaintext=plaintext,
        k_link=k_link,
        pw_root=pw_root,
        blob_salt=bytes.fromhex(case["blob_salt"]),
        nonce=bytes.fromhex(case["nonce"]),
    )
    assert env.hex() == case["envelope"]
    assert env[: s.HEADER_LEN].hex() == case["header"]
    opened = s.open_envelope(bytes.fromhex(case["envelope"]), k_link=k_link, pw_root=pw_root)
    got_meta, body = s.unframe(opened)
    assert got_meta == meta and body.hex() == case["body"]
    head = s.parse_header(env)
    assert head.purpose == case["purpose"] and head.blob_id == uuid.UUID(case["blob_id"])


@pytest.mark.parametrize("case", FIXTURE["negative"], ids=lambda c: c["name"])
def test_negative_envelopes_never_open(case):
    env = bytes.fromhex(case["envelope"])
    if case["fails_at"] == "header":
        with pytest.raises(s.EnvelopeError):
            s.parse_header(env)
    with pytest.raises((s.EnvelopeError, InvalidTag)):
        s.open_envelope(env, k_link=_b(case["k_link"]), pw_root=_b(case["pw_root"]))


@pytest.mark.parametrize("case", FIXTURE["wrap"], ids=lambda c: c["name"])
def test_family_key_wrap(case):
    value = s.wrap_under_family_key(
        bytes.fromhex(case["dk"]),
        slot=case["slot"],
        secret=bytes.fromhex(case["secret"]),
        aad=case["aad"].encode(),
        nonce=bytes.fromhex(case["nonce"]),
    )
    assert value.hex() == case["value"]
    assert s.wrapped_value_slot(value) == case["slot"]
    slot, secret = s.unwrap_under_family_key(
        bytes.fromhex(case["dk"]), value=value, aad=case["aad"].encode()
    )
    assert (slot, secret.hex()) == (case["slot"], case["secret"])
    with pytest.raises(InvalidTag):
        s.unwrap_under_family_key(bytes.fromhex(case["dk"]), value=value, aad=b"other")


def test_emergency_vectors():
    e = FIXTURE["emergency"]
    fid, gid, rid = uuid.UUID(e["family_id"]), uuid.UUID(e["grant_id"]), uuid.UUID(e["request_id"])
    key = s.emergency_key(
        bytes.fromhex(e["share_a"]),
        bytes.fromhex(e["share_b"]),
        family_id=fid,
        grant_id=gid,
        epoch=e["epoch"],
    )
    assert key.hex() == e["k_emergency"]
    assert s.contact_hash(e["owner_email"]).hex() == e["contact_hash"]
    frame_b = s.share_b_frame_v5(
        grant_id=gid,
        owner_id=uuid.UUID(e["owner_id"]),
        contact=bytes.fromhex(e["contact_hash"]),
        delay_seconds=e["delay_seconds"],
        epoch=e["epoch"],
        share_b=bytes.fromhex(e["share_b"]),
    )
    assert frame_b.hex() == e["share_b_frame_v5"] and len(frame_b) == s.SHARE_B_V5_LEN
    assert s.share_a_aad(gid, e["epoch"]).decode() == e["share_a_aad"]
    assert s.share_b_aad(gid, e["epoch"]).decode() == e["share_b_aad"]
    assert s.share_b_release_aad(gid, rid, e["epoch"]).decode() == e["share_b_release_aad"]


@pytest.mark.parametrize("case", FIXTURE["safety_code"], ids=lambda c: c["code"])
def test_safety_code(case):
    key = bytes.fromhex(case["pub_vault"])
    code = s.safety_code(uuid.UUID(case["family_id"]), key)
    assert code == case["code"]
    # The spec's definition, spelled out independently of the helper.
    digest = hashlib.sha256(case["hash_input_prefix"].encode("ascii") + key).digest()
    groups = [int.from_bytes(digest[i : i + 5], "big") % 100000 for i in range(0, 30, 5)]
    assert code == " ".join(f"{g:05d}" for g in groups)
    assert len(code) == 35 and case["hash_input_prefix"] == case["hash_input_prefix"].lower()


def test_safety_code_depends_on_family_and_key():
    case = FIXTURE["safety_code"][0]
    fid, key = uuid.UUID(case["family_id"]), bytes.fromhex(case["pub_vault"])
    assert s.safety_code(fid, key[:-1] + bytes([key[-1] ^ 1])) != case["code"]
    assert s.safety_code(uuid.UUID(FIXTURE["safety_code"][1]["family_id"]), key) != case["code"]


def test_approval_vector():
    a = FIXTURE["approval"]
    dk, fid, gid = bytes.fromhex(a["dk"]), uuid.UUID(a["family_id"]), uuid.UUID(a["grant_id"])
    assert s.approval_aad(fid, gid).decode() == a["aad"]
    record = s.approval_json(
        seq=a["seq"],
        grant_id=gid,
        connection_id=uuid.UUID(a["connection_id"]),
        contact_family_id=uuid.UUID(a["contact_family_id"]),
        contact_pub_vault=bytes.fromhex(a["contact_pub_vault"]),
        member_id=uuid.UUID(a["member_id"]),
        delay_hours=a["delay_hours"],
        include_private=a["include_private"],
    )
    assert record.decode() == a["plaintext"]
    assert list(json.loads(record)) == [
        "v",
        "seq",
        "grant_id",
        "connection_id",
        "contact_family_id",
        "contact_key_sha256",
        "member_id",
        "delay_hours",
        "include_private",
    ]
    value = s.seal_approval(
        dk,
        slot=a["slot"],
        family_id=fid,
        grant_id=gid,
        record=record,
        nonce=bytes.fromhex(a["nonce"]),
    )
    assert value.hex() == a["value"] and s.b64u(value) == a["value_b64u"]
    assert len(value) <= a["max_len"] == s.APPROVAL_MAX_LEN
    opened = s.open_approval(dk, family_id=fid, grant_id=gid, value=value)
    assert (
        opened["contact_key_sha256"]
        == hashlib.sha256(bytes.fromhex(a["contact_pub_vault"])).hexdigest()
    )


@pytest.mark.parametrize("seq", [0, -1, 2**31])
def test_approval_seq_is_bounded(seq):
    a = FIXTURE["approval"]
    with pytest.raises(ValueError):
        s.approval_json(
            seq=seq,
            grant_id=uuid.UUID(a["grant_id"]),
            connection_id=uuid.UUID(a["connection_id"]),
            contact_family_id=uuid.UUID(a["contact_family_id"]),
            contact_pub_vault=bytes.fromhex(a["contact_pub_vault"]),
            member_id=uuid.UUID(a["member_id"]),
            delay_hours=a["delay_hours"],
            include_private=a["include_private"],
        )


def test_approval_is_bound_to_its_family_and_grant():
    a = FIXTURE["approval"]
    dk, value = bytes.fromhex(a["dk"]), bytes.fromhex(a["value"])
    other = uuid.UUID("00000000-0000-4000-8000-000000000001")
    with pytest.raises(InvalidTag):
        s.open_approval(dk, family_id=other, grant_id=uuid.UUID(a["grant_id"]), value=value)
    with pytest.raises(InvalidTag):
        s.open_approval(dk, family_id=uuid.UUID(a["family_id"]), grant_id=other, value=value)
    # Not interchangeable with the emergency key wrap under the same family key.
    with pytest.raises(InvalidTag):
        s.unwrap_under_family_key(
            dk, value=value, aad=s.emergency_key_aad(uuid.UUID(a["grant_id"]), 3)
        )


def test_copy_block_is_complete_and_says_nothing_it_must_not():
    copy = FIXTURE["copy"]
    expected = {
        "PREPARING",
        "AS_OF",
        "SNAPSHOT_NOTE",
        "EMAIL_KEY_NOTE",
        "PASSWORD_ONCE",
        "LINK_KEY_MISSING",
        "ENTER_PASSWORD",
        "SCHEDULE_NOT_PREPARED",
        "SCHEDULE_SKIPPED",
        "RESEAL_REQUIRED",
        "EMERGENCY_NONE_OWNER",
        "EMERGENCY_STALE",
        "EMERGENCY_NONE_CONTACT",
        "EMERGENCY_RELEASED_NOTE",
        "EMERGENCY_OPEN_FAILED",
        "COLLECTION_CHANGED",
        "FILES_CHECKING",
        "FILES_NONE",
        "FILES_LIST_FAILED",
        "FILES_HEADING_ONE",
        "FILES_HEADING_MANY",
        "SAFETY_CODE_LABEL",
        "SAFETY_CODE_OWN_HINT",
        "SAFETY_CODE_CONTACT_HINT",
        "EMERGENCY_REVIEW_REQUIRED",
        "EMERGENCY_REVIEW_ACTION",
        "EMERGENCY_SETTINGS_MISMATCH",
        "EMERGENCY_COPY_NOT_PREPARED",
        "server_key_prompt",
    }
    assert set(copy) == expected
    assert set(copy["server_key_prompt"]) == {"title", "first_use", "recovery_key_added"}
    text = json.dumps(copy).lower()
    assert "zero-knowledge" not in text and "end-to-end" not in text


def test_b64u_decode_is_strict():
    assert s.b64u_decode(s.b64u(b"\xff\xfe")) == b"\xff\xfe"
    for bad in ("a+b", "a/b", "é", "a b"):
        with pytest.raises(ValueError):
            s.b64u_decode(bad)


@pytest.mark.parametrize("case", FIXTURE["url"]["cases"], ids=lambda c: f"{c['purpose']}")
def test_the_returned_page_url_matches_the_fixture(case, monkeypatch):
    """``SealedLinkCreated.url`` / ``EmergencySnapshotLink.url`` come from the one capability
    builder; the clients only append ``&k=``."""
    from app.config import get_settings
    from app.services.email import capability_link

    monkeypatch.setenv("DM_WEB_BASE_URL", FIXTURE["url"]["web_base"])
    get_settings.cache_clear()
    try:
        landing = "report" if case["purpose"] in ("report", "emergency") else "document"
        assert capability_link(landing, case["token"]) == case["url"]
        assert case["url_with_key"] == f"{case['url']}&k={case['k']}"
    finally:
        get_settings.cache_clear()


def test_the_url_cases_pin_a_token_with_the_characters_js_leaves_unescaped():
    """``encodeURIComponent`` leaves ``!*'()`` as they are; the server escapes them. The fixture
    must carry a token with each, so a client twin built on it cannot drift."""
    cases = [c for c in FIXTURE["url"]["cases"] if set("!*'()") <= set(c["token"])]
    assert cases
    for case in cases:
        fragment = case["url"].split("#", 1)[1]
        assert not set("!*'()") & set(fragment)
        assert "%21" in fragment and "%2A" in fragment and "%27" in fragment
        assert "%28" in fragment and "%29" in fragment
