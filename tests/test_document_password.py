"""Password-protected document handling: detect → prompt → decrypt → store."""

from __future__ import annotations

import io

import pikepdf
import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "U",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _encrypted_pdf(password: str) -> bytes:
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    buf = io.BytesIO()
    pdf.save(buf, encryption=pikepdf.Encryption(user=password, owner=password))
    return buf.getvalue()


async def _upload(client, token, unit_id, self_id, data, *, password=None):
    form = {"member_id": self_id, "document_type": "letter"}
    if password is not None:
        form["password"] = password
    return await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("secret.pdf", data, "application/pdf")},
        data=form,
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_password_protected_pdf_requires_then_decrypts(client):
    token, unit_id, self_id = await _ctx(client, "pw@example.com")
    encrypted = _encrypted_pdf("s3cret-pass")

    # 1) No password -> the app asks for one.
    r1 = await _upload(client, token, unit_id, self_id, encrypted)
    assert r1.status_code == 422
    assert r1.json()["detail"] == "password_required"

    # 2) Wrong password -> told it's incorrect.
    r2 = await _upload(client, token, unit_id, self_id, encrypted, password="nope")
    assert r2.status_code == 422
    assert r2.json()["detail"] == "password_incorrect"

    # 3) Correct password -> stored, decrypted.
    r3 = await _upload(client, token, unit_id, self_id, encrypted, password="s3cret-pass")
    assert r3.status_code == 201, r3.text
    doc_id = r3.json()[0]["id"]

    # The stored/downloaded file opens WITHOUT a password — decrypted for future ease.
    content = await client.get(
        f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token)
    )
    assert content.status_code == 200
    with pikepdf.open(io.BytesIO(content.content)) as reopened:
        assert not reopened.is_encrypted


@pytest.mark.asyncio
async def test_plain_pdf_uploads_without_password(client):
    token, unit_id, self_id = await _ctx(client, "plain@example.com")
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    buf = io.BytesIO()
    pdf.save(buf)
    r = await _upload(client, token, unit_id, self_id, buf.getvalue())
    assert r.status_code == 201, r.text  # not protected -> no prompt
