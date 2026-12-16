"""Real-store seeding for the strict capability lane (PostgreSQL + Redis); no resolver mocks."""

from __future__ import annotations

import datetime as dt
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit

from tests.capability_helpers import (
    PASSWORD,
    CapabilityCase,
    auth,
    link_token,
    open_handle,
    register,
)
from tests.edition import hosted_cases
from tests.report_review_cases import (
    mint_report_link,
)
from tests.test_session_enforcement_http import enforce_session_mode


def _handle(handle: str, **extra: str) -> dict[str, str]:
    return {"X-Capability-Handle": handle, **extra}


async def _report_token(client, monkeypatch, *, password: bool):  # type: ignore[no-untyped-def]
    # The mint carries a real review receipt, which binds an enforced session; only
    # the report seeds switch modes (the invite and gift flows keep the lane's own mode).
    enforce_session_mode(monkeypatch)
    token, unit, me = await register(client, f"pr-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": password}, auth(token))
    assert created.status_code == 201, created.text
    raw = link_token(created.json()["url"])
    return raw, created.json().get("password"), uuid.UUID(created.json()["id"])


async def _document_token(client, *, password: bool):  # type: ignore[no-untyped-def]
    token, unit, me = await register(client, f"pd-{uuid.uuid4().hex[:8]}@example.com")
    uploaded = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": me, "document_type": "lab_report"},
        files={"file": ("labs.pdf", b"%PDF-1.4 strict lane", "application/pdf")},
        headers=auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    link = await client.post(
        f"/families/{unit}/documents/{uploaded.json()[0]['id']}/share-links",
        json={"password_protect": password},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    raw = link_token(link.json()["url"])
    return raw, link.json().get("password"), uuid.UUID(link.json()["id"])


async def _intake_token(client):  # type: ignore[no-untyped-def]
    token, unit, _ = await register(client, f"pi-{uuid.uuid4().hex[:8]}@example.com")
    person = await client.post(
        f"/families/{unit}/members", json={"display_name": "Gran Strict"}, headers=auth(token)
    )
    link = await client.post(
        f"/families/{unit}/members/{person.json()['id']}/intake-links",
        json={"password_protect": True},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    raw = link.json()["url"].rsplit("token=", 1)[-1]
    return raw, link.json()["password"], uuid.UUID(link.json()["id"])


async def _sealed_case(client, monkeypatch, operation: str) -> CapabilityCase:  # type: ignore[no-untyped-def]
    """An activated device-sealed link (ADR-0061), played end to end with the reference seal:
    a report link behind a share password, a single-document link without one."""
    import json

    from app.security import outward_seal as seal
    from tests.outward_helpers import device_member, sealed_report
    from tests.test_share_links import DOC
    from tests.test_tno_outward_reports import _review_token

    enforce_session_mode(monkeypatch)
    dev, mid = await device_member(client, f"psl-{uuid.uuid4().hex[:6]}")
    if operation == "report_sealed":
        scope = {"sections": ["records"], "expires_in_days": 7}
        review = await _review_token(dev, mid, scope)
        prepared = await dev.post(
            f"/families/{dev.fid}/members/{mid}/report-links/prepare",
            {**scope, "password": True, "review_token": review},
        )
        assert prepared.status_code == 201, prepared.text
        p = prepared.json()
        body, purpose, kind = json.dumps(p["report"]).encode(), "report", "report-links"
        password = True
    else:
        path = f"/families/{dev.fid}/documents"
        uploaded = await dev.client.post(
            path,
            data={"member_id": mid, "document_type": "lab_report"},
            files={"file": ("labs.pdf", DOC, "application/pdf")},
            headers=dev.headers("POST", path),
        )
        assert uploaded.status_code == 201, uploaded.text
        prepared = await dev.post(
            f"/families/{dev.fid}/documents/{uploaded.json()[0]['id']}/share-links/prepare",
            {"expires_in_days": 7, "password": False},
        )
        assert prepared.status_code == 201, prepared.text
        p = prepared.json()
        body, purpose, kind = DOC, "document", "share-links"
        password = False
    envelope, _k_link, keys, salt = sealed_report(
        p["blob_id"], body, password=password, purpose=purpose
    )
    up = await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    assert up.status_code == 204, up.text
    activate: dict = {}
    if keys is not None:
        activate = {"auth_salt": seal.b64u(salt), "auth_verifier": seal.b64u(keys.verifier)}
    done = await dev.post(f"/families/{dev.fid}/{kind}/{p['link_id']}/activate", activate)
    assert done.status_code == 200, done.text
    raw = done.json()["token"]
    handle = await open_handle(client, purpose, raw)
    extra = {"X-Share-Auth": seal.b64u(keys.auth)} if keys is not None else {}
    return CapabilityCase(
        purpose,
        raw,
        uuid.UUID(p["link_id"]),
        None,
        headers=_handle(handle, **extra),
        action_path=f"/capabilities/{purpose}/sealed",
        action_body={} if purpose == "report" else {"index": 0},
    )


async def seed_operation(client, mail, monkeypatch, operation: str) -> CapabilityCase:  # type: ignore[no-untyped-def]
    """A committed authority plus one successful request for ``operation``."""
    from app.config import get_settings
    from tests.capability_helpers import seed_sender

    if operation == "open_capability":
        raw, _, link_id = await _report_token(client, monkeypatch, password=False)
        return CapabilityCase(
            "report",
            raw,
            link_id,
            None,
            action_path="/capabilities/open",
            action_body={"purpose": "report", "token": raw},
        )
    if operation in ("report_meta", "report_content"):
        raw, password, link_id = await _report_token(client, monkeypatch, password=True)
        handle = await open_handle(client, "report", raw)
        path = "/capabilities/report/" + operation.split("_")[1]
        return CapabilityCase(
            "report",
            raw,
            link_id,
            None,
            headers=_handle(handle, **{"X-Share-Password": password}),
            action_path=path,
        )
    if operation in ("document_meta", "document_content"):
        raw, password, link_id = await _document_token(client, password=True)
        handle = await open_handle(client, "document", raw)
        return CapabilityCase(
            "document",
            raw,
            link_id,
            None,
            headers=_handle(handle, **{"X-Share-Password": password}),
            action_path="/capabilities/document/" + operation.split("_")[1],
        )
    if operation in ("report_sealed", "document_sealed"):
        return await _sealed_case(client, monkeypatch, operation)
    if operation == "document_content_collection":
        # A collection link: the same /capabilities/document/content route builds a ZIP, whose
        # declared plaintext size is checked against the public bound first (decoded-limit).
        token, unit, me = await register(client, f"pc-{uuid.uuid4().hex[:8]}@example.com")
        created = await client.post(
            f"/families/{unit}/collections",
            data={"member_id": me, "name": "Study", "document_type": "imaging"},
            files=[
                ("files", (f"slice{i}.dcm", b"DICM" + bytes([i]) * 64, "application/dicom"))
                for i in range(2)
            ],
            headers=auth(token),
        )
        assert created.status_code == 201, created.text
        link = await client.post(
            f"/families/{unit}/collections/{created.json()['id']}/share-links",
            json={"expires_in_days": 7, "password_protect": False},
            headers=auth(token),
        )
        assert link.status_code == 201, link.text
        raw = link_token(link.json()["url"])
        handle = await open_handle(client, "document", raw)
        return CapabilityCase(
            "document",
            raw,
            uuid.UUID(link.json()["id"]),
            None,
            headers=_handle(handle),
            action_path="/capabilities/document/content",
        )
    if operation.startswith("intake_"):
        raw, password, link_id = await _intake_token(client)
        handle = await open_handle(client, "intake", raw)
        body = (
            {"answers": {"allergies": [{"type": "allergy", "substance": "Penicillin"}]}}
            if operation == "intake_submit"
            else {}
        )
        return CapabilityCase(
            "intake",
            raw,
            link_id,
            None,
            headers=_handle(handle, **{"X-Share-Password": password}),
            action_path="/capabilities/intake/" + operation.split("_")[1],
            action_body=body,
        )
    if operation.startswith(("support_", "gift_")):
        # Support threads and gift cards are the hosted extension's.
        cases = hosted_cases("capability_cases")
        assert cases is not None, f"{operation} needs the hosted extension"
        return await cases.seed_operation(client, monkeypatch, operation)
    if operation == "sender_confirmation":
        monkeypatch.setattr("app.services.inbound_mail.gate.email_in_configured", lambda *a: True)
        monkeypatch.setattr("app.api.capabilities.email_in_configured", lambda *a: True)
        token, _, _ = await register(client, f"ps-{uuid.uuid4().hex[:8]}@example.com")
        me = (await client.get("/me", headers=auth(token))).json()
        raw, sender_id = await seed_sender(uuid.UUID(me["id"]), expires_in=dt.timedelta(hours=1))
        handle = await open_handle(client, "sender_confirmation", raw)
        return CapabilityCase(
            "sender_confirmation",
            raw,
            sender_id,
            None,
            headers=_handle(handle),
            action_path="/capabilities/sender_confirmation/confirm",
        )
    if operation == "verify_email_confirm":
        from tests.account_acceptance import valid_acceptance

        monkeypatch.setattr(get_settings(), "email_verification", True)
        email = f"pv-{uuid.uuid4().hex[:8]}@example.com"
        started = await client.post(
            "/auth/register",
            json={
                "email": email,
                "password": PASSWORD,
                "display_name": "Ada",
                "family_name": "Ada's",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
        assert started.status_code == 202, started.text
        await mail.flush()
        raw = mail.last_link_token(email)
        handle = await open_handle(client, "verify_email", raw)
        return CapabilityCase(
            "verify_email",
            raw,
            uuid.uuid4(),
            None,
            headers=_handle(handle),
            action_path="/capabilities/verify_email/confirm",
            action_body={"password": PASSWORD},
        )
    if operation == "signin_exchange":
        import re

        email = f"po-{uuid.uuid4().hex[:8]}@example.com"
        await register(client, email)
        requested = await client.post("/auth/signin-link/request", json={"email": email})
        assert requested.status_code == 202, requested.text
        await mail.flush()
        message = next(m for m in reversed(mail.sent) if m["to"] == email)
        raw = re.search(r"#token=([A-Za-z0-9_-]{43})", message["text"])[1]
        handle = await open_handle(client, "signin", raw)
        return CapabilityCase(
            "signin",
            raw,
            uuid.uuid4(),
            None,
            headers=_handle(handle),
            action_path="/capabilities/signin/exchange",
            action_body={"preauth_nonce": secrets.token_urlsafe(32), "stage": "primary"},
            extra={"email": email},
        )
    if operation == "reset_confirm":
        return await seed_reset(client, mail, monkeypatch)
    if operation in ("invite_preview", "invite_accept"):
        return await seed_invitation(client, mail, operation)
    raise AssertionError(f"unknown operation {operation}")


async def seed_invitation(client, mail, operation: str) -> CapabilityCase:  # type: ignore[no-untyped-def]
    from app.api.auth import _issue_tokens
    from app.models.user import User

    owner, unit, _ = await register(client, f"pio-{uuid.uuid4().hex[:8]}@example.com")
    email = f"pir-{uuid.uuid4().hex[:8]}@example.com"
    member = await client.post(
        f"/families/{unit}/members", headers=auth(owner), json={"display_name": "Recipient"}
    )
    invite = await client.post(
        f"/units/{unit}/invitations",
        headers=auth(owner),
        json={"email": email, "member_id": member.json()["id"]},
    )
    assert invite.status_code == 201, invite.text
    raw = invite.json()["token"]
    handle = await open_handle(client, "invite", raw)
    if operation == "invite_preview":
        return CapabilityCase(
            "invite",
            raw,
            uuid.UUID(invite.json()["id"]),
            None,
            headers=_handle(handle),
            action_path="/capabilities/invite/preview",
        )
    import app.db as db

    async with db.SessionLocal() as session:
        user = User(
            email=email,
            password_hash="unused",
            display_name="Recipient",
            email_verified_at=dt.datetime.now(dt.UTC),
        )
        session.add(user)
        await session.commit()
        headers = auth(_issue_tokens(user).access_token)
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_handle(handle)}, json={}
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    link = next(
        line for line in mail.to(email)[-1]["text"].splitlines() if "/accept-invite#" in line
    )
    proof = parse_qs(urlsplit(link).fragment)["token"][0]
    proof_handle = await open_handle(client, "invite", proof)
    return CapabilityCase(
        "invite",
        proof,
        uuid.UUID(invite.json()["id"]),
        None,
        headers={**headers, **_handle(proof_handle)},
        action_path="/capabilities/invite/accept",
        extra={"challenge_id": started.json()["challenge_id"], "email": email},
    )


def enforce_sessions(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The reset handle exists only in enforce (``tests/test_session_enforcement_http.py``'s
    ``enforced_mode`` values; monkeypatch restores prepare)."""
    from uuid import UUID

    from app.config import get_settings
    from tests.test_session_enforcement_http import AUDIENCE, ISSUER

    settings = get_settings()
    for name, value in (
        ("session_mode", "enforce"),
        ("email_verification", False),
        ("auth_region", "eu"),
        ("auth_user_issuer", ISSUER),
        ("auth_user_audience", AUDIENCE),
        ("auth_admin_issuer", "https://admin.eu.example.com"),
        ("auth_admin_audience", "dossiermd:eu:admin"),
        ("auth_deployment_epoch", UUID(int=701)),
    ):
        monkeypatch.setattr(settings, name, value)


async def seed_reset(client, mail, monkeypatch) -> CapabilityCase:  # type: ignore[no-untyped-def]
    """A committed, hash-indexed reset row (enforce) and one opened handle to it."""
    import re

    from sqlalchemy import select

    import app.db as db
    from app.models.password_reset_authority import PasswordResetAuthority
    from app.services.password_reset import reset_token_hash
    from tests.test_auth_session_end import _register

    enforce_sessions(monkeypatch)
    email = f"rs-{uuid.uuid4().hex[:8]}@example.com"
    await _register(client, email, f"rs-{uuid.uuid4().hex[:8]}")
    requested = await client.post("/auth/request-reset", json={"email": email})
    assert requested.status_code == 204, requested.text
    await mail.flush()
    message = next(m for m in reversed(mail.sent) if m["to"] == email and "/reset" in m["text"])
    raw = re.search(r"/reset[?#]token=([^\s&]+)", message["text"])[1]
    async with db.SessionLocal() as session:
        row_id = await session.scalar(
            select(PasswordResetAuthority.id).where(
                PasswordResetAuthority.token_hash == reset_token_hash(raw)
            )
        )
    assert row_id is not None
    handle = await open_handle(client, "reset", raw)
    return CapabilityCase(
        "reset",
        raw,
        row_id,
        None,
        headers=_handle(handle),
        action_path="/capabilities/reset/confirm",
        action_body={"new_password": "a long unrelated passphrase"},
        success_status=204,
    )
