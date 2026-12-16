"""Temporary public share links for documents."""

from __future__ import annotations

import datetime
import uuid

import pytest

from app import db
from app.models.document import DocumentShareLink
from app.models.family import Role
from app.models.report import ProfileShareLink
from tests.account_acceptance import valid_acceptance
from tests.capability_client import document_content
from tests.capability_helpers import link_token
from tests.hub_helpers import add_login
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

DOC = b"%PDF-1.4 a lab report a physician should see"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _upload(client, token, unit_id, self_id) -> str:
    r = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "lab_report"},
        files={"file": ("labs.pdf", DOC, "application/pdf")},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()[0]["id"]


def _token_from_url(url: str) -> str:
    return link_token(url)


@pytest.mark.asyncio
async def test_share_link_lets_anyone_view_then_revoke_blocks(client):
    token, unit_id, self_id = await _ctx(client, "share@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)

    # An explicitly unprotected link (password_protect defaults on now; this test covers the
    # bare-token capability + revoke). The URL points at the SPA viewer `/share#token=<token>`.
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 14, "password_protect": False},
            headers=_auth(token),
        )
    ).json()
    assert link["url"].endswith(f"/share#token={link['token']}")
    public_token = _token_from_url(link["url"])

    # No auth header — the physician just opens the link.
    view = await document_content(client, public_token)
    assert view.status_code == 200
    assert view.content == DOC
    assert view.headers["content-disposition"].startswith("inline")

    # It's listed as active, then revoked, then dead.
    links = (
        await client.get(
            f"/families/{unit_id}/documents/{doc_id}/share-links", headers=_auth(token)
        )
    ).json()
    assert len(links) == 1 and links[0]["access_count"] == 1

    rev = await client.delete(
        f"/families/{unit_id}/document-share-links/{link['id']}", headers=_auth(token)
    )
    assert rev.status_code == 204
    assert (await document_content(client, public_token)).status_code == 404
    assert (
        await client.get(
            f"/families/{unit_id}/documents/{doc_id}/share-links", headers=_auth(token)
        )
    ).json() == []


@pytest.mark.asyncio
async def test_expired_link_is_dead(client):
    token, unit_id, self_id = await _ctx(client, "expire@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 1},
            headers=_auth(token),
        )
    ).json()
    public_token = _token_from_url(link["url"])

    # Force expiry into the past.
    async with db.SessionLocal() as s:
        row = await s.get(DocumentShareLink, uuid.UUID(link["id"]))
        row.expires_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
        await s.commit()

    assert (await document_content(client, public_token)).status_code == 404


@pytest.mark.asyncio
async def test_unknown_token_404(client):
    assert (await document_content(client, "not-a-real-token")).status_code == 404


@pytest.mark.asyncio
async def test_shares_overview_lists_then_revoke_clears(client):
    token, unit_id, self_id = await _ctx(client, "overview@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 7},
            headers=_auth(token),
        )
    ).json()

    overview = (
        await client.get(f"/families/{unit_id}/shares/overview", headers=_auth(token))
    ).json()
    items = overview["items"]
    assert any(i["kind"] == "document_link" and i["title"] == "labs.pdf" for i in items)
    dl = next(i for i in items if i["kind"] == "document_link")
    assert dl["password_protected"] is True  # links are password-protected by default
    assert dl["status"] == "active"

    # Revoke via the document-link endpoint → it becomes history (status=revoked), not gone.
    assert (
        await client.delete(
            f"/families/{unit_id}/document-share-links/{link['id']}", headers=_auth(token)
        )
    ).status_code == 204
    overview2 = (
        await client.get(f"/families/{unit_id}/shares/overview", headers=_auth(token))
    ).json()
    dl2 = next(i for i in overview2["items"] if i["kind"] == "document_link")
    assert dl2["status"] == "revoked"

    # Clearing history permanently removes it from the overview.
    assert (
        await client.post(f"/families/{unit_id}/share-history/clear", headers=_auth(token))
    ).status_code == 204
    overview3 = (
        await client.get(f"/families/{unit_id}/shares/overview", headers=_auth(token))
    ).json()
    assert all(i["kind"] != "document_link" for i in overview3["items"])


# Stored original names are legacy metadata a ZIP must never trust.
_HOSTILE_STORED_NAMES = {
    "pdf": "../../A.PDF",
    "txt": "résumé-患者.txt",  # a safe Unicode control keeps its approved suffix
    "html": "C:\\tmp\\x\r\nX-Test: yes.html",
    "svg": "\x00\u202efdp.exe",
    "blocked": "CON.pdf",
}


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_collection_zips_use_flat_safe_names_for_hostile_stored_labels(client):
    import hashlib
    import io
    import unicodedata
    import zipfile

    from sqlalchemy import update

    from app.models.document import Document, ScanStatus
    from tests.file_safety_helpers import SVG_WITH_SCRIPT

    token, unit_id, self_id = await _ctx(client, "enc-collection@example.com")
    payloads = {
        "pdf": DOC,
        "txt": b"Synthetic plain text slice",
        "html": b"Synthetic text slice relabelled as markup",
        "svg": SVG_WITH_SCRIPT,
        "blocked": b"Synthetic slice that a scan blocked",
    }
    uploads = {
        "pdf": ("a.pdf", "application/pdf"),
        "txt": ("b.txt", "text/plain"),
        "html": ("e.txt", "text/plain"),
        "svg": ("c.svg", "image/svg+xml"),
        "blocked": ("d.txt", "text/plain"),
    }
    created = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Synthetic study"},
        files=[
            ("files", (name, payloads[key], content_type))
            for key, (name, content_type) in uploads.items()
        ],
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    collection_id = created.json()["id"]
    by_upload_name = {d["filename"]: d["id"] for d in created.json()["documents"]}
    ids = {key: by_upload_name[name] for key, (name, _) in uploads.items()}
    async with db.SessionLocal() as session:
        for key, hostile in _HOSTILE_STORED_NAMES.items():
            await session.execute(
                update(Document).where(Document.id == uuid.UUID(ids[key])).values(filename=hostile)
            )
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(ids["blocked"]))
            .values(scan_status=ScanStatus.blocked)
        )
        await session.commit()

    authed = await client.get(
        f"/families/{unit_id}/collections/{collection_id}/download", headers=_auth(token)
    )
    assert authed.status_code == 200, authed.text
    link = await client.post(
        f"/families/{unit_id}/collections/{collection_id}/share-links",
        json={"expires_in_days": 1, "password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    public = await document_content(client, _token_from_url(link.json()["url"]))
    assert public.status_code == 200, public.text
    from tests.test_output_encoding import assert_safe_disposition

    for response in (authed, public):
        assert_safe_disposition(response.headers["content-disposition"], f"{collection_id}.zip")
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"

    def entries(body: bytes) -> list[tuple[str, str]]:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            return [(n, hashlib.sha256(archive.read(n)).hexdigest()) for n in archive.namelist()]

    listed = entries(authed.content)
    assert entries(public.content) == listed
    names = [name for name, _ in listed]
    # Opaque UUID names; an active or mismatched slice is .bin, never its label's suffix.
    sent = ("pdf", "txt", "html", "svg")
    suffix = {"pdf": "bin", "txt": "txt", "html": "bin", "svg": "bin"}
    assert sorted(names) == sorted(f"{ids[k]}.{suffix[k]}" for k in sent)
    assert len({unicodedata.normalize("NFC", n.casefold()) for n in names}) == len(names)
    for name in names:
        assert "/" not in name and "\\" not in name
        assert not any(unicodedata.category(c) in {"Cc", "Cf"} for c in name)
    digests = sorted(digest for _, digest in listed)
    assert digests == sorted(hashlib.sha256(payloads[k]).hexdigest() for k in sent)
    # Authorised JSON keeps the original labels untouched.
    detail = await client.get(
        f"/families/{unit_id}/collections/{collection_id}", headers=_auth(token)
    )
    stored = {d["id"]: d["filename"] for d in detail.json()["documents"]}
    assert {stored[ids[k]] for k in _HOSTILE_STORED_NAMES} == set(_HOSTILE_STORED_NAMES.values())


@pytest.mark.asyncio
async def test_a_busy_public_collection_build_is_retryable_not_a_dead_link(client, monkeypatch):
    """Full ZIP slots answer the public collection read with the retryable 503, after
    the token/servable/password checks, and the refused read is not counted as an access."""
    import threading

    from app.services import zip_build

    token, unit_id, self_id = await _ctx(client, "busy-collection@example.com")
    created = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Synthetic study"},
        files=[("files", ("a.txt", b"Synthetic slice", "text/plain"))],
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{unit_id}/collections/{created.json()['id']}/share-links",
        json={"expires_in_days": 1, "password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(zip_build, "_ZIP_SLOTS", slots)
    assert slots.acquire(blocking=False)  # the process is full
    public = await document_content(client, _token_from_url(link.json()["url"]))
    assert public.status_code == 503, public.text
    assert public.json()["detail"]["code"] == "zip_busy"
    assert public.headers["retry-after"] == "1"
    assert "no-store" in public.headers["cache-control"]
    async with db.SessionLocal() as session:
        stored = await session.get(DocumentShareLink, uuid.UUID(link.json()["id"]))
        assert stored.access_count == 0
    # An unknown token is still the uniform dead link, never the busy answer (no oracle).
    unknown = await document_content(client, "not-a-real-token")
    assert unknown.status_code == 404
    slots.release()
    served = await document_content(client, _token_from_url(link.json()["url"]))
    assert served.status_code == 200, served.text


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "suffix", "public_disposition"),
    [
        ("labs.pdf", "pdf", "inline"),
        ("C:" + chr(92) + "x" + chr(13) + chr(10) + 'X-Test: 1";.pdf', "bin", "attachment"),
        ("r" + chr(0xE9) + "sum" + chr(0xE9) + "-" + chr(0x60A3) + ".html", "bin", "attachment"),
    ],
    ids=["safe-control", "crlf-quote", "unicode-active-suffix"],
)
async def test_document_downloads_encode_c3_names(client, stored, suffix, public_disposition):
    """Session and public document headers carry the UUID name through one
    ASCII + RFC 5987 encoder; a stored label never reaches the header."""
    from sqlalchemy import update

    from app.models.document import Document
    from tests.test_output_encoding import assert_safe_disposition

    token, unit_id, self_id = await _ctx(client, f"enc-doc-{suffix}-{len(stored)}@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document).where(Document.id == uuid.UUID(doc_id)).values(filename=stored)
        )
        await session.commit()
    session_download = await client.get(
        f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token)
    )
    link = await client.post(
        f"/families/{unit_id}/documents/{doc_id}/share-links",
        json={"expires_in_days": 1, "password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    public = await document_content(client, _token_from_url(link.json()["url"]))
    for response, disposition in ((session_download, "attachment"), (public, public_disposition)):
        assert response.status_code == 200, response.text
        assert response.content == DOC
        assert "x-test" not in response.headers
        assert_safe_disposition(
            response.headers["content-disposition"], f"{doc_id}.{suffix}", disposition
        )
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in response.headers["content-security-policy"]


# --- Who may revoke an outward link -------------------------------------------------
# A member-role login could revoke anyone's document or report link (cutting off a doctor's
# access). Now only the link's creator, or an owner/admin of the family, may revoke it; the
# overview and the per-resource lists say so per caller (`can_revoke`), so clients hide the
# control. Foreign ids keep their 404.


async def _mint(client, kind: str, token: str, unit_id: str, self_id: str, doc_id: str) -> str:
    if kind == "document":
        r = await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 7, "password_protect": False},
            headers=_auth(token),
        )
    else:
        r = await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["records"], "password_protect": False},
            _auth(token),
        )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _revoke_path(kind: str, unit_id: str, link_id: str) -> str:
    seg = "document-share-links" if kind == "document" else "report-links"
    return f"/families/{unit_id}/{seg}/{link_id}"


async def _overview_can_revoke(client, token: str, unit_id: str) -> dict[str, bool]:
    r = await client.get(f"/families/{unit_id}/shares/overview", headers=_auth(token))
    assert r.status_code == 200, r.text
    return {
        i["id"]: i["can_revoke"]
        for i in r.json()["items"]
        if i["kind"] in ("document_link", "report_link")
    }


async def _list_can_revoke(
    client, kind: str, token: str, unit_id: str, self_id: str, doc_id: str
) -> dict[str, bool]:
    path = (
        f"/families/{unit_id}/documents/{doc_id}/share-links"
        if kind == "document"
        else f"/families/{unit_id}/members/{self_id}/report-links"
    )
    r = await client.get(path, headers=_auth(token))
    assert r.status_code == 200, r.text
    return {row["id"]: row["can_revoke"] for row in r.json()}


def _link_model(kind: str) -> type[DocumentShareLink] | type[ProfileShareLink]:
    return DocumentShareLink if kind == "document" else ProfileShareLink


async def _revoked(kind: str, link_id: str) -> bool:
    async with db.SessionLocal() as s:
        row = await s.get(_link_model(kind), uuid.UUID(link_id))
        assert row is not None
        return row.revoked_at is not None


@pytest.mark.asyncio
@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("kind", ["document", "report"])
async def test_only_creator_or_admin_may_revoke_a_link(client, kind):
    owner, unit_id, self_id = await _ctx(client, f"own-{kind}@example.com")
    doc_id = await _upload(client, owner, unit_id, self_id)
    fid = uuid.UUID(unit_id)
    member = await add_login(client, fid, f"mem-{kind}@example.com", Role.member)
    admin = await add_login(client, fid, f"adm-{kind}@example.com", Role.admin)
    viewer = await add_login(client, fid, f"view-{kind}@example.com", Role.viewer)

    owners_link = await _mint(client, kind, owner, unit_id, self_id, doc_id)
    members_link = await _mint(client, kind, member, unit_id, self_id, doc_id)
    admins_target = await _mint(client, kind, owner, unit_id, self_id, doc_id)

    # Each caller is told, per link, whether Revoke is theirs to use.
    expected = {owners_link: False, members_link: True, admins_target: False}
    assert await _overview_can_revoke(client, member, unit_id) == expected
    assert await _list_can_revoke(client, kind, member, unit_id, self_id, doc_id) == expected
    for token in (owner, admin):
        assert set((await _overview_can_revoke(client, token, unit_id)).values()) == {True}
    # A viewer revokes nothing.
    assert set((await _overview_can_revoke(client, viewer, unit_id)).values()) == {False}

    # Member: refused on someone else's link (stable 403), and the link stays live.
    refused = await client.delete(_revoke_path(kind, unit_id, owners_link), headers=_auth(member))
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "link_revoke_forbidden"
    assert not await _revoked(kind, owners_link)

    # Creator: allowed on their own link.
    ok = await client.delete(_revoke_path(kind, unit_id, members_link), headers=_auth(member))
    assert ok.status_code == 204, ok.text
    assert await _revoked(kind, members_link)

    # Admin and owner: allowed on anyone's.
    ok = await client.delete(_revoke_path(kind, unit_id, admins_target), headers=_auth(admin))
    assert ok.status_code == 204, ok.text
    ok = await client.delete(_revoke_path(kind, unit_id, owners_link), headers=_auth(owner))
    assert ok.status_code == 204, ok.text
    assert await _revoked(kind, admins_target)
    assert await _revoked(kind, owners_link)


@pytest.mark.asyncio
@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("kind", ["document", "report"])
async def test_a_link_without_a_creator_is_owner_admin_only(client, kind):
    owner, unit_id, self_id = await _ctx(client, f"orphan-{kind}@example.com")
    doc_id = await _upload(client, owner, unit_id, self_id)
    member = await add_login(client, uuid.UUID(unit_id), f"orph-m-{kind}@example.com", Role.member)
    link_id = await _mint(client, kind, member, unit_id, self_id, doc_id)
    # The creator's login was erased (created_by_user_id is ON DELETE SET NULL).
    async with db.SessionLocal() as s:
        row = await s.get(_link_model(kind), uuid.UUID(link_id))
        assert row is not None
        row.created_by_user_id = None
        await s.commit()

    assert (await _overview_can_revoke(client, member, unit_id))[link_id] is False
    refused = await client.delete(_revoke_path(kind, unit_id, link_id), headers=_auth(member))
    assert refused.status_code == 403
    ok = await client.delete(_revoke_path(kind, unit_id, link_id), headers=_auth(owner))
    assert ok.status_code == 204


@pytest.mark.asyncio
@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("kind", ["document", "report"])
async def test_a_foreign_link_id_stays_404(client, kind):
    """Another family's link addressed through your own family path is still 'link not
    found', never the new 403, which would confirm the id exists."""
    other, other_unit, other_self = await _ctx(client, f"foreign-{kind}@example.com")
    other_doc = await _upload(client, other, other_unit, other_self)
    foreign_link = await _mint(client, kind, other, other_unit, other_self, other_doc)

    # A MEMBER of the caller's family: an owner/admin passes the revoke rule anyway, so only a
    # member shows that the family check runs before the 403 (a foreign id never answers it).
    _, my_unit, _ = await _ctx(client, f"mine-{kind}@example.com")
    member = await add_login(client, uuid.UUID(my_unit), f"mine-m-{kind}@example.com", Role.member)
    r = await client.delete(_revoke_path(kind, my_unit, foreign_link), headers=_auth(member))
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "link not found"
    assert not await _revoked(kind, foreign_link)


@pytest.mark.asyncio
async def test_overview_can_revoke_follows_each_kinds_own_rule(client):
    """A connection or a shared record is revoked by an owner/admin only, so the overview's
    per-caller can_revoke says so too, rather than a blanket true a member would get 403 on."""
    owner, unit_id, self_id = await _ctx(client, "kinds-own@example.com")
    other, other_unit, _ = await _ctx(client, "kinds-other@example.com")
    conn = (
        await client.post(
            f"/units/{unit_id}/connections",
            json={"target_family_id": other_unit},
            headers=_auth(owner),
        )
    ).json()
    accepted = await client.post(f"/connections/{conn['id']}/accept", headers=_auth(other))
    assert accepted.status_code == 200, accepted.text
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Coeliac disease"},
        headers=_auth(owner),
    )
    assert rec.status_code == 201, rec.text
    shared = await client.post(
        f"/families/{unit_id}/records/{rec.json()['id']}/shares",
        json={"recipient_family_id": other_unit},
        headers=_auth(owner),
    )
    assert shared.status_code == 201, shared.text
    fid = uuid.UUID(unit_id)
    member = await add_login(client, fid, "kinds-mem@example.com", Role.member)
    admin = await add_login(client, fid, "kinds-adm@example.com", Role.admin)

    async def kinds(token: str) -> dict[str, bool]:
        r = await client.get(f"/families/{unit_id}/shares/overview", headers=_auth(token))
        assert r.status_code == 200, r.text
        return {
            i["kind"]: i["can_revoke"]
            for i in r.json()["items"]
            if i["kind"] in ("connection", "record_share")
        }

    assert await kinds(member) == {"connection": False, "record_share": False}
    for token in (owner, admin):
        assert await kinds(token) == {"connection": True, "record_share": True}
    # And the server agrees: the member's revoke of the record share is refused.
    refused = await client.post(
        f"/families/{unit_id}/shares/{shared.json()['id']}/revoke", headers=_auth(member)
    )
    assert refused.status_code == 403, refused.text
