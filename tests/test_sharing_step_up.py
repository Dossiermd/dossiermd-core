# ruff: noqa: F811
"""Step-up for sharing: no outward share without a fresh, bound proof."""

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import func, select

from app import db
from app.api import breakglass as breakglass_api
from app.api import history as history_api
from app.api import v1 as v1_api
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.claim_grant import ClaimGrant
from app.models.connection import UnitConnection
from app.models.connection_code import ConnectionCode
from app.models.document import DocumentShareLink
from app.models.family import Invitation, Role
from app.models.idempotency import IdempotencyKey
from app.models.intake import IntakeLink
from app.models.policy import SharingPolicy
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.schedule import Notification
from app.models.share import SharedRecord
from app.models.user import User
from app.services import passkeys, recent_auth
from app.services.report_sections import REVIEW_REQUIRED_STATUS
from tests.claim_helpers import PASSWORD, claim_case
from tests.conftest import _functional_stores
from tests.erasure_helpers import _auth
from tests.hub_helpers import add_login, enable_flag
from tests.recent_auth_cases import (  # noqa: F401
    actor_for,
    add_passkey,
    assertion,
    clock,
    mint_receipt,
    receipt_store,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    review_token,
    reviewed_template,
)
from tests.test_breakglass import _connect

# Report mints and template reviews bind the validated session (enforce mode).
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]

FIXTURE = json.loads(open("tests/fixtures/recent_auth_v1.json").read())
REQUIRED = {
    "detail": {
        "code": "recent_auth_required",
        "message": FIXTURE["RECENT_AUTH_SHARING_REQUIRED"],
        "purpose": "sharing",
        "max_age_seconds": 300,
    }
}
_CAPABILITY_MODELS = (
    BreakGlassGrant,
    ClaimGrant,
    ConnectionCode,
    DocumentShareLink,
    IdempotencyKey,
    IntakeLink,
    Invitation,
    ProfileShareLink,
    ReportSchedule,
    SharedRecord,
    UnitConnection,
)


@dataclass
class Call:
    method: str
    path: str
    body: dict[str, Any]
    headers: dict[str, str]
    family_id: str
    ok: int = 201
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class World:
    client: Any
    mail: Any
    owner: Any
    other: Any
    connection_id: str
    functional_store: Any

    @property
    def fid(self) -> str:
        return self.owner.family_id

    def _call(self, method, path, body=None, ok=201) -> Call:
        return Call(method, path, body or {}, self.owner.headers, self.fid, ok)

    async def post(self, path, *, headers=None, ok=201, **kwargs):
        response = await self.client.post(path, headers=headers or self.owner.headers, **kwargs)
        assert response.status_code == ok, response.text
        return response.json()

    async def document(self) -> str:
        created = await self.post(
            f"/families/{self.fid}/documents",
            data={"member_id": self.owner.self_id, "document_type": "lab_report"},
            files={"file": ("labs.pdf", b"%PDF-1.4 synthetic", "application/pdf")},
        )
        return created[0]["id"]

    async def template(self) -> str:
        # Only a reviewed (doctor-v1) template can be scheduled.
        created = await reviewed_template(
            self.client,
            self.fid,
            {"member_id": self.owner.self_id, "name": "Clinic"},
            self.owner.headers,
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]

    async def reviewed(self, body: dict[str, Any]) -> dict[str, Any]:
        """A report-link body with a current review receipt for exactly its scope."""
        token = await review_token(
            self.client, self.fid, self.owner.self_id, body, self.owner.headers
        )
        return {**body, "review_token": token}

    async def schedule(self) -> dict[str, Any]:
        return await self.post(
            f"/families/{self.fid}/report-schedules",
            json={
                "template_id": await self.template(),
                "recipient_email": "clinic@example.com",
                "cadence": "weekly",
                "shows_password": True,
            },
        )

    async def managed_person(self) -> str:
        created = await self.post(
            f"/families/{self.fid}/members",
            json={"display_name": "Synthetic adult", "birth_year": 1990},
        )
        return created["id"]

    async def record(self) -> str:
        created = await self.post(
            f"/families/{self.fid}/records",
            json={"member_id": self.owner.self_id, "record_type": "note", "title": "Synthetic"},
        )
        return created["id"]

    async def released_request(self) -> str:
        await self.post(
            f"/families/{self.fid}/break-glass-grants",
            json={
                "member_id": self.owner.self_id,
                "connection_id": self.connection_id,
                "sections": ["records"],
                "delay_hours": 0,
                "include_private": False,
            },
        )
        await self.post(
            f"/connections/{self.connection_id}/break-glass",
            headers=self.other.headers,
            json={"member_id": self.owner.self_id},
        )
        polled = await self.client.get(
            f"/connections/{self.connection_id}/break-glass", headers=self.other.headers
        )
        assert polled.json()[0]["status"] == "released", polled.text
        return polled.json()[0]["id"]


async def _document_link(w: World) -> Call:
    path = f"/families/{w.fid}/documents/{await w.document()}/share-links"
    return w._call("POST", path, {"password_protect": False})


async def _protected_document_link(w: World) -> Call:
    path = f"/families/{w.fid}/documents/{await w.document()}/share-links"
    return w._call("POST", path, {"recipient_email": "gp@example.com"})


async def _collection_link(w: World) -> Call:
    created = await w.post(
        f"/families/{w.fid}/collections",
        data={"member_id": w.owner.self_id, "name": "Synthetic"},
        files=[("files", ("a.txt", b"Synthetic slice", "text/plain"))],
    )
    path = f"/families/{w.fid}/collections/{created['id']}/share-links"
    return w._call("POST", path, {"password_protect": False})


async def _report_link(w: World) -> Call:
    path = f"/families/{w.fid}/members/{w.owner.self_id}/report-links"
    return w._call("POST", path, await w.reviewed({"password_protect": False}))


async def _hub_link(w: World) -> Call:
    await enable_flag("hub_builder")
    me = w.owner.self_id
    hub = await w.post(
        f"/families/{w.fid}/members/{me}/hubs", json={"mode": "blank", "title": "Clinic view"}
    )
    saved = await w.client.put(
        f"/families/{w.fid}/hubs/{hub['id']}",
        json={
            "version": hub["version"],
            "title": "Clinic view",
            "default_window": {"preset": "30d"},
            "tiles": [],
        },
        headers=w.owner.headers,
    )
    assert saved.status_code == 200, saved.text
    path = f"/families/{w.fid}/members/{me}/report-links"
    body = {"password_protect": False, "hub_ref": saved.json()["id"]}
    return w._call("POST", path, await w.reviewed(body))


async def _intake_link(w: World) -> Call:
    path = f"/families/{w.fid}/members/{w.owner.self_id}/intake-links"
    return w._call("POST", path, {"password_protect": False, "recipient_email": "kin@example.com"})


async def _report_schedule(w: World) -> Call:
    return w._call(
        "POST",
        f"/families/{w.fid}/report-schedules",
        {
            "template_id": await w.template(),
            "recipient_email": "clinic@example.com",
            "cadence": "weekly",
        },
    )


async def _schedule_recipient(w: World) -> Call:
    created = await w.schedule()
    return w._call(
        "PATCH",
        f"/families/{w.fid}/report-schedules/{created['id']}",
        {"recipient_email": "attacker@example.com"},
        ok=200,
    )


async def _record_share(w: World) -> Call:
    return w._call(
        "POST",
        f"/families/{w.fid}/records/{await w.record()}/shares",
        {"recipient_family_id": w.other.family_id},
    )


async def _invitation(w: World) -> Call:
    return w._call("POST", f"/units/{w.fid}/invitations", {"email": "new@example.com"})


async def _graduation(w: World) -> Call:
    path = f"/families/{w.fid}/members/{await w.managed_person()}/graduation-invite"
    return w._call("POST", path, {"email": "grad@example.com"})


async def _invitation_resend(w: World) -> Call:
    created = await w.post(f"/units/{w.fid}/invitations", json={"email": "again@example.com"})
    path = f"/units/{w.fid}/invitations/{created['id']}/resend"
    return w._call("POST", path, ok=200)


async def _connection_code(w: World) -> Call:
    return w._call("POST", f"/units/{w.fid}/connection-code")


async def _connection_request(w: World) -> Call:
    third = await actor_for(w.client)
    code = await w.post(f"/units/{third.family_id}/connection-code", headers=third.headers)
    return w._call("POST", f"/units/{w.fid}/connections", {"connection_code": code["code"]})


async def _connection_accept(w: World) -> Call:
    third = await actor_for(w.client)
    code = await w.post(f"/units/{w.fid}/connection-code")
    pending = await w.post(
        f"/units/{third.family_id}/connections",
        headers=third.headers,
        json={"connection_code": code["code"]},
    )
    return w._call("POST", f"/connections/{pending['id']}/accept", ok=200)


async def _claim_grant(w: World) -> Call:
    # Setup signs a co-member in through the functional invitation store; the route's own
    # limiter then needs the store that also holds this test's receipts.
    app.dependency_overrides[get_redis] = w.functional_store
    case = await claim_case(w.client, w.mail)
    app.dependency_overrides[get_redis] = lambda: _functional_stores["mutation"]
    return Call(
        "POST",
        f"/families/{case['fid']}/members/{case['mid']}/claim-grants",
        {"claimant_user_id": case["uid"], "current_password": PASSWORD},
        _auth(case["owner"]),
        case["fid"],
    )


async def _break_glass_grant(w: World) -> Call:
    return w._call(
        "POST",
        f"/families/{w.fid}/break-glass-grants",
        {
            "member_id": await w.managed_person(),
            "connection_id": w.connection_id,
            "sections": ["records"],
            "delay_hours": 24,
            "include_private": False,
        },
    )


async def _grant_edit(w: World, body: dict[str, Any], *, switched_off: bool = False) -> Call:
    """A PATCH reaching an existing grant: it can widen it as far as a create can."""
    grant = (await _send(w.client, await _break_glass_grant(w))).json()
    path = f"/families/{w.fid}/break-glass-grants/{grant['id']}"
    if switched_off:
        off = await w.client.patch(path, headers=w.owner.headers, json={"active": False})
        assert off.status_code == 200, off.text
    return w._call("PATCH", path, body, ok=200)


async def _grant_private(w: World) -> Call:
    return await _grant_edit(w, {"include_private": True})


async def _grant_no_veto(w: World) -> Call:
    return await _grant_edit(w, {"delay_hours": 0})


async def _grant_all_sections(w: World) -> Call:
    return await _grant_edit(w, {"sections": []})


async def _grant_longer_link(w: World) -> Call:
    return await _grant_edit(w, {"link_expires_days": 365})


async def _grant_back_on(w: World) -> Call:
    return await _grant_edit(w, {"active": True}, switched_off=True)


async def _sharing_policy_widened(w: World) -> Call:
    """The policy that generates record shares in bulk is itself an outward share."""
    path = f"/families/{w.fid}/sharing-policy"
    return w._call("PUT", path, {"only_hereditary": False, "max_degree": 3}, ok=200)


async def _sharing_policy_on(w: World) -> Call:
    path = f"/families/{w.fid}/sharing-policy"
    off = await w.client.put(path, headers=w.owner.headers, json={"enabled": False})
    assert off.status_code == 200, off.text
    return w._call("PUT", path, {"enabled": True}, ok=200)


async def _report_template_widened(w: World) -> Call:
    """A scheduled report reads its template's sections at send time."""
    created = await w.schedule()
    path = f"/families/{w.fid}/report-templates/{created['template_id']}"
    return w._call("PATCH", path, {"sections": ["profile", "records", "hereditary"]}, ok=200)


async def _break_glass_reissue(w: World) -> Call:
    path = f"/connections/{w.connection_id}/break-glass/{await w.released_request()}/reissue"
    return Call("POST", path, {}, w.other.headers, w.other.family_id, 200)


CASES: dict[str, Callable[[World], Awaitable[Call]]] = {
    "document_link": _document_link,
    "document_link_mailed": _protected_document_link,
    "collection_link": _collection_link,
    "report_link": _report_link,
    "hub_link": _hub_link,
    "intake_link": _intake_link,
    "report_schedule": _report_schedule,
    "report_schedule_recipient": _schedule_recipient,
    "record_share": _record_share,
    "invitation": _invitation,
    "graduation_invite": _graduation,
    "invitation_resend": _invitation_resend,
    "connection_code": _connection_code,
    "connection_request": _connection_request,
    "connection_accept": _connection_accept,
    "claim_grant": _claim_grant,
    "break_glass_grant": _break_glass_grant,
    "break_glass_reissue": _break_glass_reissue,
    "break_glass_grant_private": _grant_private,
    "break_glass_grant_no_veto": _grant_no_veto,
    "break_glass_grant_all_sections": _grant_all_sections,
    "break_glass_grant_longer_link": _grant_longer_link,
    "break_glass_grant_back_on": _grant_back_on,
    "sharing_policy_widened": _sharing_policy_widened,
    "sharing_policy_on": _sharing_policy_on,
    "report_template_widened": _report_template_widened,
}


@pytest.fixture
def functional_store(client):
    return app.dependency_overrides[get_redis]


@pytest.fixture
async def world(client, mail, functional_store, receipt_store, memory_auth_policy, clock):
    owner = await actor_for(client)
    other = await actor_for(client)
    connection_id = await _connect(
        client, owner.token, owner.family_id, other.token, other.family_id
    )
    return World(client, mail, owner, other, connection_id, functional_store)


async def _state() -> dict[str, Any]:
    async with db.SessionLocal() as session:
        counts = {
            model.__tablename__: await session.scalar(select(func.count()).select_from(model))
            for model in _CAPABILITY_MODELS
        }
        tokens = set(await session.scalars(select(Invitation.token)))
        links = set(await session.scalars(select(ProfileShareLink.token)))
        recipients = set(await session.scalars(select(ReportSchedule.recipient_email)))
        policies = set(
            (
                await session.execute(
                    select(
                        SharingPolicy.family_id,
                        SharingPolicy.enabled,
                        SharingPolicy.only_hereditary,
                        SharingPolicy.max_degree,
                    )
                )
            ).all()
        )
        templates = set(
            (await session.execute(select(ReportTemplate.id, ReportTemplate.sections))).all()
        )
        grants = set(
            (
                await session.execute(
                    select(
                        BreakGlassGrant.sections,
                        BreakGlassGrant.delay_hours,
                        BreakGlassGrant.include_private,
                        BreakGlassGrant.link_expires_days,
                        BreakGlassGrant.active,
                    )
                )
            ).all()
        )
    return {
        **counts,
        "tokens": tokens,
        "links": links,
        "recipients": recipients,
        "grants": grants,
        "policies": policies,
        "templates": templates,
    }


async def _receipt(client, headers, family_id, *, purpose="sharing", password=PASSWORD) -> str:
    response = await client.post(
        "/auth/step-up",
        headers=headers,
        json={"purpose": purpose, "family_id": family_id, "current_password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()["step_up_token"]


async def _send(client, call: Call, token: str | None = None, **headers):
    if token is not None:
        headers["X-Step-Up-Token"] = token
    return await client.request(
        call.method,
        call.path,
        headers={**call.headers, **call.extra, **headers},
        json=call.body,
    )


@pytest.mark.parametrize("case", list(CASES))
async def test_a_share_needs_the_sharing_proof_and_a_fresh_one_passes(world, sharing_proof, case):
    call = await CASES[case](world)
    await world.mail.flush()
    before, sent = await _state(), len(world.mail.sent)
    sharing_proof.enforce()

    refused = await _send(world.client, call)

    assert refused.status_code == 428, refused.text
    assert refused.json() == REQUIRED
    assert await _state() == before
    await world.mail.flush()
    assert len(world.mail.sent) == sent

    token = await _receipt(world.client, call.headers, call.family_id)
    allowed = await _send(world.client, call, token)
    assert allowed.status_code == call.ok, allowed.text


@pytest.mark.parametrize(
    "case",
    [name for name in CASES if name not in {"break_glass_reissue", "connection_request"}],
)
async def test_a_stranger_gets_the_routes_own_refusal_first(world, sharing_proof, case):
    call = await CASES[case](world)
    sharing_proof.enforce()
    stranger = await actor_for(world.client)
    response = await world.client.request(
        call.method, call.path, headers=stranger.headers, json=call.body
    )
    assert response.status_code in {403, 404}, response.text


async def test_a_receipt_is_reused_inside_its_ttl_and_refused_after_it(world, sharing_proof, clock):
    first, second = await _document_link(world), await _report_link(world)
    sharing_proof.enforce()
    token = await _receipt(world.client, world.owner.headers, world.fid)
    for call in (first, second, first):
        response = await _send(world.client, call, token)
        assert response.status_code == 201, response.text
    clock.advance(301)
    response = await _send(world.client, first, token)
    assert response.status_code == 428
    assert response.json() == REQUIRED


async def test_a_receipt_is_bound_to_its_session(world, sharing_proof, client):
    call = await _document_link(world)
    sharing_proof.enforce()
    token = await _receipt(client, world.owner.headers, world.fid)
    login = await client.post(
        "/auth/login",
        json={"email": await _email(world.owner.user_id), "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    other_session = {"Authorization": f"Bearer {login.json()['access_token']}"}
    response = await client.post(
        call.path, headers={**other_session, "X-Step-Up-Token": token}, json=call.body
    )
    assert response.status_code == 428
    assert response.json() == REQUIRED


async def _email(user_id) -> str:
    async with db.SessionLocal() as session:
        return (await session.get(User, user_id)).email


async def test_a_receipt_is_bound_to_its_family(world, sharing_proof, client):
    call = await _document_link(world)
    sharing_proof.enforce()
    own = await _receipt(client, world.other.headers, world.other.family_id)
    response = await client.post(
        call.path, headers={**world.other.headers, "X-Step-Up-Token": own}, json=call.body
    )
    assert response.status_code in {403, 404}
    third = await _document_link(world)
    response = await _send(client, third, own)
    assert response.status_code == 428


async def test_a_credential_change_retires_the_receipt(world, sharing_proof, client):
    call = await _document_link(world)
    sharing_proof.enforce()
    token = await _receipt(client, world.owner.headers, world.fid)
    await add_passkey(world.owner)
    response = await _send(client, call, token)
    assert response.status_code == 428
    assert response.json() == REQUIRED


async def test_a_bulk_receipt_does_not_satisfy_sharing(world, sharing_proof, client):
    call = await _document_link(world)
    sharing_proof.enforce()
    headers = await mint_receipt(client, world.owner)
    response = await client.post(call.path, headers=headers, json=call.body)
    assert response.status_code == 428
    assert response.json() == REQUIRED


async def test_a_sharing_receipt_does_not_satisfy_bulk(world, client):
    token = await _receipt(client, world.owner.headers, world.fid)
    response = await client.get(
        f"/families/{world.fid}/archive",
        headers={**world.owner.headers, "X-Step-Up-Token": token},
    )
    assert response.status_code == 428
    assert response.json()["detail"]["purpose"] == "bulk_egress"
    assert response.json()["detail"]["message"] == FIXTURE["RECENT_AUTH_REQUIRED"]


async def test_a_passkey_ceremony_keeps_its_purpose(world, client):
    credential = await add_passkey(world.owner)
    begun = await client.post(
        "/auth/step-up/passkey/begin",
        headers=world.owner.headers,
        json={"purpose": "bulk_egress", "family_id": world.fid},
    )
    assert begun.status_code == 200, begun.text
    crossed = await client.post(
        "/auth/step-up",
        headers=world.owner.headers,
        json={
            "purpose": "sharing",
            "family_id": world.fid,
            "passkey_handle": begun.json()["handle"],
            "credential": assertion(credential, begun.json()["options"]),
        },
    )
    assert crossed.status_code == 400, crossed.text
    assert crossed.json()["detail"]["code"] == "reauth_failed"

    begun = await client.post(
        "/auth/step-up/passkey/begin",
        headers=world.owner.headers,
        json={"purpose": "sharing", "family_id": world.fid},
    )
    assert begun.status_code == 200, begun.text
    matched = await client.post(
        "/auth/step-up",
        headers=world.owner.headers,
        json={
            "purpose": "sharing",
            "family_id": world.fid,
            "passkey_handle": begun.json()["handle"],
            "credential": assertion(credential, begun.json()["options"]),
        },
    )
    assert matched.status_code == 200, matched.text


async def test_revocation_needs_no_proof(world, sharing_proof, client):
    fid, headers = world.fid, world.owner.headers
    document = (await _send(client, await _document_link(world))).json()
    report = (await _send(client, await _report_link(world))).json()
    intake = (await _send(client, await _intake_link(world))).json()
    invited = (await _send(client, await _invitation(world))).json()
    schedule = await world.schedule()
    shared = (await _send(client, await _record_share(world))).json()
    await _send(client, await _connection_code(world))
    grant = (await _send(client, await _break_glass_grant(world))).json()
    sharing_proof.enforce()

    for method, path, body, expected in (
        ("DELETE", f"/families/{fid}/document-share-links/{document['id']}", None, 204),
        ("DELETE", f"/families/{fid}/report-links/{report['id']}", None, 204),
        ("DELETE", f"/families/{fid}/intake-links/{intake['id']}", None, 204),
        ("DELETE", f"/units/{fid}/invitations/{invited['id']}", None, 204),
        ("DELETE", f"/units/{fid}/connection-code", None, 204),
        ("POST", f"/families/{fid}/shares/{shared['id']}/revoke", None, 200),
        (
            "PATCH",
            f"/families/{fid}/report-schedules/{schedule['id']}",
            {"active": False},
            200,
        ),
        ("DELETE", f"/families/{fid}/report-schedules/{schedule['id']}", None, 204),
        (
            "PATCH",
            f"/families/{fid}/break-glass-grants/{grant['id']}",
            {"active": False},
            200,
        ),
        ("DELETE", f"/families/{fid}/break-glass-grants/{grant['id']}", None, 204),
    ):
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code == expected, f"{path}: {response.text}"


async def test_a_schedule_edit_without_a_new_recipient_needs_no_proof(world, sharing_proof, client):
    created = await world.schedule()
    sharing_proof.enforce()
    path = f"/families/{world.fid}/report-schedules/{created['id']}"
    for body in ({"cadence": "monthly"}, {"recipient_email": "clinic@example.com"}):
        response = await client.patch(path, headers=world.owner.headers, json=body)
        assert response.status_code == 200, response.text


_GRANT_AS_STORED = {
    "sections": ["records"],
    "delay_hours": 0,
    "include_private": False,
    "link_expires_days": 7,
}


async def test_switching_a_grant_off_needs_no_proof_and_still_revokes_its_link(
    world, sharing_proof, client
):
    request_id = await world.released_request()
    async with db.SessionLocal() as session:
        released = await session.get(BreakGlassRequest, uuid.UUID(request_id))
        grant_id, link_id = released.grant_id, released.released_link_id
    sharing_proof.enforce()

    response = await client.patch(
        f"/families/{world.fid}/break-glass-grants/{grant_id}",
        headers=world.owner.headers,
        json={**_GRANT_AS_STORED, "active": False},  # a client may send the whole form
    )

    assert response.status_code == 200, response.text
    assert response.json()["active"] is False
    async with db.SessionLocal() as session:
        assert (await session.get(ProfileShareLink, link_id)).revoked_at is not None


async def test_a_grant_patch_resending_its_values_needs_no_proof(world, sharing_proof, client):
    request_id = await world.released_request()
    async with db.SessionLocal() as session:
        grant_id = (await session.get(BreakGlassRequest, uuid.UUID(request_id))).grant_id
    sharing_proof.enforce()
    before = await _state()

    response = await client.patch(
        f"/families/{world.fid}/break-glass-grants/{grant_id}",
        headers=world.owner.headers,
        json={**_GRANT_AS_STORED, "active": True},
    )

    assert response.status_code == 200, response.text
    assert await _state() == before


async def test_a_grant_widened_after_the_unlocked_look_is_refused(
    world, sharing_proof, client, monkeypatch
):
    """The proof is checked before the lock; a change that only appears under it is a 428."""
    call = await _grant_private(world)
    assert (await _send(client, call)).status_code == 200  # already private: resending is free
    sharing_proof.enforce()
    real = breakglass_api.lock_grant

    async def narrowed_meanwhile(session, grant_id):
        async with db.SessionLocal() as other:
            (await other.get(BreakGlassGrant, grant_id)).include_private = False
            await other.commit()
        return await real(session, grant_id)

    monkeypatch.setattr(breakglass_api, "lock_grant", narrowed_meanwhile)

    response = await _send(client, call)

    assert response.status_code == 428, response.text
    assert response.json() == REQUIRED
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(call.path.rsplit("/", 1)[1]))
        assert grant.include_private is False


async def test_demo_keeps_its_existing_denial(world, sharing_proof, client):
    call = await _document_link(world)
    sharing_proof.enforce()
    async with db.SessionLocal() as session:
        (await session.get(User, world.owner.user_id)).is_demo = True
        await session.commit()
    response = await _send(client, call)
    assert response.status_code == 403
    assert response.json()["detail"] == "the demo account is read-only"


async def test_a_personal_access_token_never_reaches_a_share_route(world, client):
    call = await _document_link(world)
    created = await client.post(
        "/me/api-tokens",
        headers=world.owner.headers,
        json={"name": "automation", "scopes": ["read"], "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    response = await client.post(
        call.path,
        headers={"Authorization": f"Bearer {created.json()['token']}"},
        json=call.body,
    )
    assert response.status_code == 401, response.text


async def test_the_public_api_has_no_share_route():
    paths = {getattr(route, "path", "") for route in v1_api.api_v1.routes}
    for fragment in (
        "share-links",
        "report-links",
        "intake-links",
        "report-schedules",
        "/shares",
        "invitations",
        "connection-code",
        "/connections",
        "claim-grants",
        "break-glass",
        "graduation-invite",
    ):
        assert not [path for path in paths if fragment in path]


async def test_a_replay_needs_a_live_receipt_and_mints_nothing(world, sharing_proof, client):
    call = await _invitation(world)
    sharing_proof.enforce()
    token = await _receipt(client, world.owner.headers, world.fid)
    key = {"Idempotency-Key": str(uuid.uuid4())}

    first = await _send(client, call, token, **key)
    assert first.status_code == 201, first.text
    assert first.json()["token"]
    state = await _state()

    refused = await _send(client, call, **key)
    assert refused.status_code == 428
    assert refused.json() == REQUIRED
    assert await _state() == state

    replay = await _send(client, call, token, **key)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["token"] is None
    assert await _state() == state


async def test_a_schedule_replay_cannot_reissue_a_password_without_a_receipt(
    world, sharing_proof, client
):
    call = await _report_schedule(world)
    call.body["shows_password"] = True
    sharing_proof.enforce()
    token = await _receipt(client, world.owner.headers, world.fid)
    key = {"Idempotency-Key": str(uuid.uuid4())}

    first = await _send(client, call, token, **key)
    assert first.status_code == 201, first.text
    schedule_id = uuid.UUID(first.json()["id"])
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(ReportSchedule.password_hash).where(ReportSchedule.id == schedule_id)
        )

    refused = await _send(client, call, **key)
    assert refused.status_code == 428
    async with db.SessionLocal() as session:
        assert stored == await session.scalar(
            select(ReportSchedule.password_hash).where(ReportSchedule.id == schedule_id)
        )


async def test_the_proof_never_waits_under_a_family_lock(world, sharing_proof):
    class Held:
        info = {"family_crypto_locks": {uuid.uuid4()}}

    with pytest.raises(RuntimeError):
        await recent_auth.require_sharing_auth(None, None, Held(), None, uuid.uuid4())


async def test_the_fixture_copy_matches_the_server():
    assert FIXTURE["RECENT_AUTH_SHARING_DESCRIPTION"] == (
        "Enter your password or use a passkey to share your records."
    )
    assert FIXTURE["RECENT_AUTH_SHARING_CANCELLED"] == "Sharing cancelled."
    assert recent_auth.recent_auth_required("sharing").detail == REQUIRED["detail"]
    assert passkeys._STEP_UP  # the shared ceremony store, one namespace for both purposes


# --- The auto-share policy ----------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"enabled": False},
        {"only_hereditary": True, "max_degree": 1},
        {"receive_history_alerts": False},
        {"enabled": True, "only_hereditary": True, "max_degree": 1},  # the stored values again
    ],
)
async def test_narrowing_the_sharing_policy_needs_no_proof(world, sharing_proof, client, body):
    sharing_proof.enforce()
    response = await client.put(
        f"/families/{world.fid}/sharing-policy", headers=world.owner.headers, json=body
    )
    assert response.status_code == 200, response.text


async def test_a_widened_policy_is_audited_and_every_owner_is_told(world, sharing_proof, client):
    path = f"/families/{world.fid}/sharing-policy"
    response = await client.put(
        path, headers=world.owner.headers, json={"only_hereditary": False, "max_degree": 10}
    )
    assert response.status_code == 200, response.text
    fid = uuid.UUID(world.fid)
    async with db.SessionLocal() as session:
        reasons = set(
            await session.scalars(
                select(AuditLog.reason).where(
                    AuditLog.family_id == fid,
                    AuditLog.action == AuditAction.sharing_policy_update,
                )
            )
        )
        bells = list(
            await session.scalars(
                select(Notification).where(
                    Notification.family_id == fid, Notification.kind == "sharing_policy"
                )
            )
        )
    assert reasons == {"only_hereditary: on -> off", "max_degree: 1 -> 10"}
    assert [b.user_id for b in bells] == [world.owner.user_id]  # user-scoped, never family-wide
    listed = await client.get(f"/families/{world.fid}/notifications", headers=world.owner.headers)
    assert "sharing_policy" in {n["kind"] for n in listed.json()}
    # Narrowing back is audited too, and tells nobody.
    response = await client.put(path, headers=world.owner.headers, json={"max_degree": 2})
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        assert "max_degree: 10 -> 2" in set(
            await session.scalars(
                select(AuditLog.reason).where(AuditLog.action == AuditAction.sharing_policy_update)
            )
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.kind == "sharing_policy")
            )
            == 1
        )


async def test_a_policy_widened_after_the_unlocked_look_is_refused(
    world, sharing_proof, client, monkeypatch
):
    """The proof is checked before the lock; a widening that only appears under it is a 428."""
    path = f"/families/{world.fid}/sharing-policy"
    off = await client.put(path, headers=world.owner.headers, json={"only_hereditary": False})
    assert off.status_code == 200, off.text
    sharing_proof.enforce()
    real = history_api.acquire_family_crypto_lock

    async def narrowed_meanwhile(session, family_id, **kwargs):
        async with db.SessionLocal() as other:
            policy = await other.scalar(
                select(SharingPolicy).where(SharingPolicy.family_id == family_id)
            )
            policy.only_hereditary = True
            await other.commit()
        return await real(session, family_id, **kwargs)

    monkeypatch.setattr(history_api, "acquire_family_crypto_lock", narrowed_meanwhile)

    response = await client.put(path, headers=world.owner.headers, json={"only_hereditary": False})

    assert response.status_code == 428, response.text
    assert response.json() == REQUIRED
    async with db.SessionLocal() as session:
        policy = await session.scalar(
            select(SharingPolicy).where(SharingPolicy.family_id == uuid.UUID(world.fid))
        )
        assert policy.only_hereditary is True


# --- A scheduled report's template ---------------------------------------------------


async def _narrow_schedule(w: World) -> dict[str, Any]:
    """A live schedule over a one-section template with a 30-day window."""
    template = await reviewed_template(
        w.client,
        w.fid,
        {
            "member_id": w.owner.self_id,
            "name": "Narrow",
            "sections": ["profile"],
            "window_days": 30,
        },
        w.owner.headers,
    )
    assert template.status_code == 201, template.text
    return await w.post(
        f"/families/{w.fid}/report-schedules",
        json={
            "template_id": template.json()["id"],
            "recipient_email": "clinic@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
    )


async def _creator_reviews(w: World, template_id: str, sections: list[str]) -> None:
    """An unreviewed widening also clears the template's review, so the creator
    reviews the wider definition before resuming."""
    body = {"sections": sections, "window_days": 30}
    token = await review_token(w.client, w.fid, w.owner.self_id, body, w.owner.headers)
    reviewed = await w.client.patch(
        f"/families/{w.fid}/report-templates/{template_id}",
        headers=w.owner.headers,
        json={**body, "review_token": token},
    )
    assert reviewed.status_code == 200, reviewed.text


async def test_a_template_change_without_a_live_schedule_or_widening_needs_no_proof(
    world, sharing_proof, client
):
    template = await world.template()
    scheduled = await _narrow_schedule(world)
    sharing_proof.enforce()
    base = f"/families/{world.fid}/report-templates"
    for path, body in (
        (f"{base}/{template}", {"window_days": 365}),  # unscheduled
        (f"{base}/{scheduled['template_id']}", {"sections": ["profile"]}),  # the same
        (f"{base}/{scheduled['template_id']}", {"name": "Renamed"}),
        (f"{base}/{scheduled['template_id']}", {"window_days": 7}),  # shorter
    ):
        response = await client.patch(path, headers=world.owner.headers, json=body)
        assert response.status_code == 200, f"{body}: {response.text}"


async def test_a_co_member_widening_a_template_pauses_the_creators_schedule(
    world, sharing_proof, client
):
    scheduled = await _narrow_schedule(world)
    co = await add_login(
        client, uuid.UUID(world.fid), f"co-{uuid.uuid4().hex}@example.com", Role.member
    )
    co_headers = {"Authorization": f"Bearer {co}"}
    widened = await client.patch(
        f"/families/{world.fid}/report-templates/{scheduled['template_id']}",
        headers=co_headers,
        json={"sections": ["profile", "records"]},
    )
    assert widened.status_code == 200, widened.text
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(scheduled["id"]))
        assert row.active is False
        assert row.last_status == REVIEW_REQUIRED_STATUS
    path = f"/families/{world.fid}/report-schedules/{scheduled['id']}"
    refused = await client.patch(path, headers=co_headers, json={"active": True})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "report_review_required"
    await _creator_reviews(world, scheduled["template_id"], ["profile", "records"])
    resumed = await client.patch(path, headers=world.owner.headers, json={"active": True})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["active"] is True


async def test_a_paused_schedule_also_waits_for_its_creator_after_a_widening(
    world, sharing_proof, client
):
    """Only live schedules were marked, so a paused one could be resumed by
    anyone and would send the wider scope."""
    scheduled = await _narrow_schedule(world)
    path = f"/families/{world.fid}/report-schedules/{scheduled['id']}"
    paused = await client.patch(path, headers=world.owner.headers, json={"active": False})
    assert paused.status_code == 200, paused.text
    co = await add_login(
        client, uuid.UUID(world.fid), f"co-{uuid.uuid4().hex}@example.com", Role.member
    )
    co_headers = {"Authorization": f"Bearer {co}"}
    widened = await client.patch(
        f"/families/{world.fid}/report-templates/{scheduled['template_id']}",
        headers=co_headers,
        json={"sections": ["profile", "records"]},
    )
    assert widened.status_code == 200, widened.text
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(scheduled["id"]))
        assert (row.active, row.last_status) == (False, REVIEW_REQUIRED_STATUS)
    refused = await client.patch(path, headers=co_headers, json={"active": True})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "report_review_required"


async def test_a_new_recipient_or_password_never_clears_the_creators_review(
    world, sharing_proof, client
):
    """A recipient change or a new password overwrote the review marker, and
    with it the rule that only the creator may resume."""
    scheduled = await _narrow_schedule(world)
    co = await add_login(
        client, uuid.UUID(world.fid), f"co-{uuid.uuid4().hex}@example.com", Role.member
    )
    co_headers = {"Authorization": f"Bearer {co}"}
    widened = await client.patch(
        f"/families/{world.fid}/report-templates/{scheduled['template_id']}",
        headers=co_headers,
        json={"sections": ["profile", "records"]},
    )
    assert widened.status_code == 200, widened.text
    path = f"/families/{world.fid}/report-schedules/{scheduled['id']}"
    moved = await client.patch(
        path, headers=co_headers, json={"recipient_email": "elsewhere@example.com"}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["last_status"] == REVIEW_REQUIRED_STATUS
    password = await client.post(f"{path}/password", headers=co_headers)
    assert password.status_code == 200, password.text
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(scheduled["id"]))
        assert (row.active, row.last_status) == (False, REVIEW_REQUIRED_STATUS)
    refused = await client.patch(path, headers=co_headers, json={"active": True})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "report_review_required"
    await _creator_reviews(world, scheduled["template_id"], ["profile", "records"])
    resumed = await client.patch(path, headers=world.owner.headers, json={"active": True})
    assert resumed.status_code == 200, resumed.text


async def test_the_creators_own_widening_pauses_until_reviewed(world, sharing_proof, client):
    """Report review supersedes the earlier rule "the creator's own widening keeps it running": every actual
    scope change pauses every live schedule, and clears the review until one is given."""
    scheduled = await world.schedule()
    widened = await client.patch(
        f"/families/{world.fid}/report-templates/{scheduled['template_id']}",
        headers=world.owner.headers,
        json={"sections": ["profile", "records", "hereditary"]},
    )
    assert widened.status_code == 200, widened.text
    assert widened.json()["selection_policy_version"] is None
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(scheduled["id"]))
        assert (row.active, row.last_status) == (False, REVIEW_REQUIRED_STATUS)
