"""Self-service recovery + archive passphrase."""

from __future__ import annotations

import io
from urllib.parse import quote

import pytest
from sqlalchemy import select

import app.db
from app.export import archive_crypto
from app.models.user import User
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


def _auth(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


async def _register(client, email="alice@example.com"):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Alice",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# --- archive-crypto unit round-trip -------------------------------------------------------


def test_archive_crypto_roundtrip_multichunk():
    plain = b"".join(bytes([i % 251]) for i in range(3_000_000))  # ~3 MiB → several chunks
    src, dst = io.BytesIO(plain), io.BytesIO()
    archive_crypto.wrap_stream(src, dst, "correct horse battery")
    blob = dst.getvalue()
    assert archive_crypto.looks_encrypted(blob[:8])
    out = io.BytesIO()
    archive_crypto.unwrap_stream(io.BytesIO(blob), out, "correct horse battery")
    assert out.getvalue() == plain


def test_archive_crypto_wrong_passphrase_and_tamper():
    src, dst = io.BytesIO(b"hello world" * 1000), io.BytesIO()
    archive_crypto.wrap_stream(src, dst, "right")
    blob = dst.getvalue()
    with pytest.raises(archive_crypto.ArchivePassphraseError):
        archive_crypto.unwrap_stream(io.BytesIO(blob), io.BytesIO(), "wrong")
    # Flip a ciphertext byte → GCM auth fails.
    tampered = bytearray(blob)
    tampered[-5] ^= 0x01
    with pytest.raises(archive_crypto.ArchivePassphraseError):
        archive_crypto.unwrap_stream(io.BytesIO(bytes(tampered)), io.BytesIO(), "right")


# --- self-service recovery ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_recover_account_with_phrase(client):
    reg = await _register(client)
    phrase = reg["recovery_code"]

    # Wrong phrase (a valid but different mnemonic) → uniform 400, no reset.
    wrong = await client.post(
        "/auth/recover-account",
        json={
            "email": "alice@example.com",
            "recovery_code": "abandon " * 23 + "art",  # valid BIP39 checksum, not hers
            "new_password": "a new strong password 1",
        },
    )
    assert wrong.status_code == 400

    # Correct phrase → new password; sign-in is a separate step.
    ok = await client.post(
        "/auth/recover-account",
        json={
            "email": "alice@example.com",
            "recovery_code": phrase,
            "new_password": "a new strong password 1",
        },
    )
    assert ok.status_code == 204, ok.text
    assert ok.content == b""

    # The new password logs in; the old one no longer does.
    good = await client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "a new strong password 1"},
    )
    assert good.status_code == 200
    old = await client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "correct horse battery staple"},
    )
    assert old.status_code == 401


@pytest.mark.asyncio
async def test_recover_unknown_email_uniform_error(client):
    r = await client.post(
        "/auth/recover-account",
        json={
            "email": "nobody@example.com",
            "recovery_code": "abandon " * 23 + "art",
            "new_password": "a new strong password 1",
        },
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_recover_demo_account_refused(client):
    """The demo account has no password path — even its own (widely-seeded) recovery phrase
    must not reset it; it's treated as if the email had no account."""
    reg = await _register(client, "demo-recover@example.com")
    phrase = reg["recovery_code"]
    # app.db.SessionLocal is rebound by the client fixture to the test engine — access it at
    # runtime (a module-level `from app.db import SessionLocal` would capture the original).
    async with app.db.SessionLocal() as s:
        u = (
            await s.execute(select(User).where(User.email == "demo-recover@example.com"))
        ).scalar_one()
        u.is_demo = True
        await s.commit()

    r = await client.post(
        "/auth/recover-account",
        json={
            "email": "demo-recover@example.com",
            "recovery_code": phrase,  # her REAL phrase — still refused because the account is demo
            "new_password": "a new strong password 1",
        },
    )
    assert r.status_code == 400


# --- archive passphrase end-to-end --------------------------------------------------------


@pytest.mark.asyncio
async def test_archive_export_import_with_passphrase(client):
    reg = await _register(client, "bob@example.com")
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]

    # Plain export = a ZIP (PK magic); protected export = the DMARC container.
    plain = await client.get(
        f"/families/{fid}/archive", headers=await proof_headers(client, _auth(token), fid)
    )
    assert plain.status_code == 200 and plain.content[:2] == b"PK"
    # The passphrase rides a header (not the URL query) so it can't be co-logged.
    enc = await client.get(
        f"/families/{fid}/archive",
        headers=await proof_headers(
            client,
            _auth(token)
            | {
                "X-Archive-Passphrase": quote(
                    "caf\u00e9 \u20ac \u043f\u0430\u0440\u043e\u043b\u044c"
                )
            },
            fid,
        ),
    )
    assert enc.status_code == 200
    assert archive_crypto.looks_encrypted(enc.content[:8])

    for header in ("", "seven77"):
        refused = await client.get(
            f"/families/{fid}/archive",
            headers=await proof_headers(
                client, _auth(token) | {"X-Archive-Passphrase": header}, fid
            ),
        )
        assert refused.status_code == 422 and "8 to 256 characters" in refused.text
        assert "seven77" not in refused.text

    # Import needs the passphrase; wrong/missing is rejected, right one imports.
    def _upload(pw_header=None):
        headers = _auth(token) | ({"X-Archive-Passphrase": pw_header} if pw_header else {})
        return client.post(
            f"/families/{fid}/archive/import",
            files={"file": ("a.enc", enc.content, "application/octet-stream")},
            headers=headers,
        )

    missing = await _upload()
    assert missing.status_code == 422 and "passphrase_required" in missing.text
    wrong = await _upload("nope")
    assert wrong.status_code == 422 and "passphrase_incorrect" in wrong.text
    # Not percent-encoded: refused, never read as some other passphrase.
    raw = await _upload("caf\u00e9 du matin".encode())
    assert raw.status_code == 422 and "passphrase_incorrect" in raw.text
    # The same words from a device that writes the accent as its own character.
    right = await _upload(quote("cafe\u0301 \u20ac \u043f\u0430\u0440\u043e\u043b\u044c"))
    assert right.status_code == 200, right.text
