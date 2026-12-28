"""Report/erasure cases over real registration, records, links and cuts.

Every ``call`` drives a production HTTP route or service; states are real cuts with the
sweep wake withheld, or committed open requests where a cut would also remove the access
under test (documented per state). Nothing here replaces eligibility or cut functions.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app import db
from app.models.audit import AuditLog
from app.models.breakglass import BreakGlassRequest
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.schedule import Notification
from tests.capability_client import report_content, report_meta
from tests.capability_helpers import link_token
from tests.erasure_helpers import _add_member, _add_record, _auth, _ctx
from tests.report_review_cases import (
    mint_report_link,
    post_link,
    reviewed_template,
)

PASSWORD = "correct horse battery staple"
REPORT_UNAVAILABLE = "This report is unavailable."
LINK_UNAVAILABLE = "This link has expired or is unavailable."
# A link read goes through the opened handle; every unavailable state is the
# capability transport's one refusal.
CAPABILITY_UNAVAILABLE = {"code": "capability_unavailable"}
STATES = ("live", "pending_person", "pending_family", "pending_login", "ledger_only")


@dataclass
class DirectResponse:
    """A direct service call mapped into the HTTP shape (only ReportUnavailableError)."""

    status_code: int
    detail: str = ""
    headers: dict[str, str] = field(default_factory=lambda: {"cache-control": "no-store"})
    body: Any = None

    def json(self) -> Any:
        return self.body if self.status_code == 200 else {"detail": self.detail}

    @property
    def text(self) -> str:
        return str(self.json())


@dataclass
class ReportErasureCase:
    client: Any
    state: str
    kind: str
    token: str
    family_id: str
    member_id: str
    target_member_id: str
    owner_id: str
    record_id: str
    link_id: uuid.UUID
    raw_token: str
    password: str | None
    hub_id: str | None = None
    session_factory: Any = None

    @property
    def auth_headers(self) -> dict[str, str]:
        return _auth(self.token)

    async def call(self, entry: str):
        base = f"/families/{self.family_id}/members/{self.target_member_id}"
        if entry == "mint":
            return await post_link(
                self.client,
                f"{base}/report-links",
                {"sections": ["records"], "password_protect": True},
                self.auth_headers,
            )
        if entry == "hub":
            assert self.hub_id is not None
            return await post_link(
                self.client,
                f"{base}/report-links",
                {"hub_ref": self.hub_id, "password_protect": True},
                self.auth_headers,
            )
        if entry == "preview":
            return await self.client.get(
                f"{base}/report", params={"sections": "records"}, headers=self.auth_headers
            )
        if entry == "read":
            return await report_content(self.client, self.raw_token, password=self.password or None)
        if entry == "meta":
            return await report_meta(self.client, self.raw_token)
        if entry in ("assembly", "build"):
            from app.security.principal import Principal
            from app.services.report_share import (
                ReportUnavailableError,
                assemble_report,
                build_report,
            )

            async with db.SessionLocal() as session:
                try:
                    if entry == "assembly":
                        report = await assemble_report(
                            session,
                            family_id=uuid.UUID(self.family_id),
                            member_id=uuid.UUID(self.target_member_id),
                            sections=["records"],
                            principal=Principal.user(self.owner_id),
                            reason="report print/preview",
                        )
                    else:
                        link = ProfileShareLink(
                            id=self.link_id,
                            family_id=uuid.UUID(self.family_id),
                            member_id=uuid.UUID(self.member_id),
                        )
                        report = await build_report(session, link)
                except ReportUnavailableError as exc:
                    return DirectResponse(404, str(exc))
                finally:
                    await session.rollback()
            return DirectResponse(200, body=report.model_dump(mode="json"))
        raise AssertionError(entry)

    async def cut(self, scope: str, *, mail: Any = None) -> None:
        """Real cut with the sweep wake withheld (the shared key stays for person scope)."""
        from app.tasks import InlineDispatcher

        with patch.object(InlineDispatcher, "wake_erasure", AsyncMock()):
            if scope == "person":
                response = await self.client.request(
                    "DELETE",
                    f"/families/{self.family_id}/members/{self.member_id}",
                    json={"password": "correct horse battery staple"},
                    headers=self.auth_headers,
                )
            elif scope == "family":
                response = await self.client.post(
                    f"/families/{self.family_id}/erase",
                    json={"password": PASSWORD, "confirm": "DELETE"},
                    headers=self.auth_headers,
                )
            else:
                raise AssertionError(scope)
        assert response.status_code == 202, response.text

    async def counts(self) -> dict[str, int]:
        fid = uuid.UUID(self.family_id)
        async with db.SessionLocal() as session:

            async def count(statement) -> int:
                return int(await session.scalar(statement) or 0)

            return {
                "links": await count(
                    select(func.count(ProfileShareLink.id)).where(ProfileShareLink.family_id == fid)
                ),
                "live_links": await count(
                    select(func.count(ProfileShareLink.id)).where(
                        ProfileShareLink.family_id == fid, ProfileShareLink.revoked_at.is_(None)
                    )
                ),
                "accesses": await count(
                    select(func.coalesce(func.sum(ProfileShareLink.access_count), 0)).where(
                        ProfileShareLink.family_id == fid
                    )
                ),
                "audits": await count(
                    select(func.count(AuditLog.id)).where(AuditLog.family_id == fid)
                ),
                "notifications": await count(
                    select(func.count(Notification.id)).where(Notification.kind == "break_glass")
                ),
                "pending_requests": await count(
                    select(func.count(BreakGlassRequest.id)).where(
                        BreakGlassRequest.status == "pending"
                    )
                ),
                "active_schedules": await count(
                    select(func.count(ReportSchedule.id)).where(
                        ReportSchedule.family_id == fid, ReportSchedule.active.is_(True)
                    )
                ),
            }


async def _mint(client, token, fid, member_id, **body) -> dict:
    payload = {"sections": ["records"], "password_protect": True, **body}
    if payload.get("hub_ref") is not None:
        del payload["sections"]  # a hub link shares only its hub
    response = await mint_report_link(client, fid, member_id, payload, _auth(token))
    assert response.status_code == 201, response.text
    return response.json()


async def _open_request(**values) -> None:
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        session.add(
            ErasureRequest(
                requested_via="owner",
                status="accepted",
                next_attempt_at=now,
                accepted_at=now,
                options={"stays": "nothing"},
                **values,
            )
        )
        await session.commit()


async def apply_state(case: ReportErasureCase, state: str) -> None:
    fid, mid = uuid.UUID(case.family_id), uuid.UUID(case.member_id)
    if state == "live":
        return
    if state == "pending_person":
        await case.cut("person")
    elif state == "pending_family":
        # A committed family request + timestamp with the cut's own membership/key/capability
        # deletion withheld: the window where the shared DEK still exists (the real family
        # cut also removes the actor's membership, so it cannot exercise this guard).
        await _open_request(scope="family", target_family_id=fid)
        async with db.SessionLocal() as session:
            family = await session.get(Family, fid)
            family.erasure_requested_at = datetime.datetime.now(datetime.UTC)
            await session.commit()
    elif state == "pending_login":
        # A synthetic login bound to the subject; its open login request is the only marker.
        login_token, _ = await _ctx(case.client, f"login-{uuid.uuid4().hex[:10]}@example.com")
        login_id = (await case.client.get("/me", headers=_auth(login_token))).json()["id"]
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, mid)
            member.user_id = uuid.UUID(login_id)
            await session.commit()
        await _open_request(scope="login", target_user_id=uuid.UUID(login_id))
    elif state == "ledger_only":
        # A legacy request with no person timestamp and no cut-time capability deletion.
        await _open_request(scope="person", target_family_id=fid, target_member_id=mid)
    elif state == "missing":
        case.target_member_id = str(uuid.uuid4())
    elif state == "foreign":
        other_token, other_fid = await _ctx(
            case.client, f"foreign-{uuid.uuid4().hex[:10]}@example.com"
        )
        case.target_member_id = (await _add_member(case.client, other_token, other_fid, "Other"))[
            "id"
        ]
    else:
        raise AssertionError(state)


async def make_report_erasure_case(
    client, *, state: str, kind: str = "ordinary"
) -> ReportErasureCase:
    tag = uuid.uuid4().hex[:10]
    token, fid = await _ctx(client, f"l9-{tag}@example.com")
    owner_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    subject = await _add_member(client, token, fid, "Subject")
    record = await _add_record(client, token, fid, subject["id"], "Asthma")
    hub_id = None
    password: str | None
    if kind == "emergency":
        from tests.test_breakglass import _connect, _register

        grantee_tok, grantee_fid, _ = await _register(client, f"grantee-{tag}@example.com")
        conn_id = await _connect(client, token, fid, grantee_tok, grantee_fid)
        grant = await client.post(
            f"/families/{fid}/break-glass-grants",
            json={
                "member_id": subject["id"],
                "connection_id": conn_id,
                "sections": ["records"],
                "delay_hours": 0,
                "include_private": True,
            },
            headers=_auth(token),
        )
        assert grant.status_code == 201, grant.text
        created = await client.post(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            json={"member_id": subject["id"]},
            headers=_auth(grantee_tok),
        )
        assert created.status_code == 201, created.text
        polled = await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            headers=_auth(grantee_tok),
        )
        released = polled.json()[0]
        assert released["status"] == "released", polled.text
        raw_token = link_token(released["url"])
        password = None
    else:
        body: dict[str, Any] = {}
        if kind == "condition":
            body["condition_ids"] = [record["id"]]
        if kind == "hub":
            from tests.hub_helpers import enable_flag
            from tests.test_hub_share import make_hub

            await enable_flag("hub_builder")
            hub = await make_hub(
                client, token, fid, subject["id"], [{"id": "n", "kind": "note", "text": "x"}]
            )
            hub_id = hub["id"]
            body = {"hub_ref": hub_id, "sections": []}
        minted = await _mint(client, token, fid, subject["id"], **body)
        raw_token, password = minted["token"], minted["password"]
    from app.services.share_link import hash_token

    async with db.SessionLocal() as session:
        link_id = await session.scalar(
            select(ProfileShareLink.id).where(ProfileShareLink.token == hash_token(raw_token))
        )
    assert link_id is not None
    case = ReportErasureCase(
        client=client,
        state=state,
        kind=kind,
        token=token,
        family_id=fid,
        member_id=subject["id"],
        target_member_id=subject["id"],
        owner_id=owner_id,
        record_id=record["id"],
        link_id=link_id,
        raw_token=raw_token,
        password=password,
        hub_id=hub_id,
        session_factory=db.SessionLocal,
    )
    await apply_state(case, state)
    return case


@dataclass
class ParkedDispatch:
    """A real report mail parked after begin_email, before the egress guard."""

    task: asyncio.Task[Any]
    arrived: asyncio.Event
    release: asyncio.Event
    bodies: list[str]
    sends: list[str]
    outcome: dict[str, Any]

    async def resume(self) -> ParkedResult:
        self.release.set()
        returned = await asyncio.wait_for(self.task, timeout=10)
        from app.services import email as email_service

        await email_service.drain_spawned_emails(timeout=5)
        return ParkedResult(
            emailed=bool(self.outcome.get("emailed")),
            status=self.outcome.get("status"),
            returned=returned,
            body_marks=len(self.bodies),
            transport_sends=len(self.sends),
        )

    async def cancel_and_drain(self) -> None:
        self.release.set()
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        from app.services import email as email_service

        await email_service.drain_spawned_emails(timeout=5)


@dataclass
class ParkedResult:
    emailed: bool
    status: int | None
    returned: Any
    body_marks: int
    transport_sends: int


def parked_mail(monkeypatch):
    """Wrap the real after-begin seam; preserve its arguments and reservation."""
    from app.services import email as email_service

    arrived, release = asyncio.Event(), asyncio.Event()
    bodies: list[str] = []
    sends: list[str] = []
    begin = email_service.begin_email
    mark = email_service.mark_email_body

    async def parked_begin(reservation):
        state = await begin(reservation)
        arrived.set()
        await release.wait()
        return state

    async def marked(reservation):
        bodies.append(reservation.intent.purpose)
        return await mark(reservation)

    class Relay:
        async def send(self, *, to: str, subject: str, text: str) -> None:
            sends.append(to)

    monkeypatch.setattr(email_service, "begin_email", parked_begin)
    monkeypatch.setattr(email_service, "mark_email_body", marked)
    monkeypatch.setattr(email_service, "get_email_sender", lambda: Relay())
    return arrived, release, bodies, sends


async def park_dispatch(case: ReportErasureCase, monkeypatch, entry: str) -> ParkedDispatch:
    """Start the actual caller and wait until its real mail send is parked."""
    arrived, release, bodies, sends = parked_mail(monkeypatch)
    outcome: dict[str, Any] = {}
    if entry in ("manual", "spawned"):
        # Manual: the request is still inside its bounded wait when the send resumes.
        # Spawned: that wait has ended, the response is out, and the send carries on.
        monkeypatch.setattr("app.api.members.EMAIL_WAIT_S", 30.0 if entry == "manual" else 0.01)

        async def run() -> Any:
            response = await mint_report_link(
                case.client,
                case.family_id,
                case.member_id,
                {
                    "sections": ["records"],
                    "password_protect": True,
                    "recipient_email": "gp@example.org",
                },
                case.auth_headers,
            )
            outcome["status"] = response.status_code
            outcome["emailed"] = response.status_code == 201 and response.json()["emailed"]
            return response
    elif entry == "schedule":
        template = await reviewed_template(
            case.client,
            case.family_id,
            {"member_id": case.member_id, "name": "Weekly", "sections": ["records"]},
            case.auth_headers,
        )
        assert template.status_code == 201, template.text
        created = await case.client.post(
            f"/families/{case.family_id}/report-schedules",
            json={
                "template_id": template.json()["id"],
                "recipient_email": "gp@example.org",
                "cadence": "weekly",
                "shows_password": True,
            },
            headers=case.auth_headers,
        )
        assert created.status_code == 201, created.text
        async with db.SessionLocal() as session:
            schedule = await session.get(ReportSchedule, uuid.UUID(created.json()["id"]))
            schedule.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
                minutes=1
            )
            await session.commit()
        import app.worker.main as worker

        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)

        async def run() -> Any:
            sent = await worker.send_report_schedules({})
            outcome["emailed"] = sent > 0
            return sent
    else:
        raise AssertionError(entry)
    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(arrived.wait(), timeout=10)
    except TimeoutError:
        task.cancel()
        raise AssertionError("the report mail never reached its dispatch seam") from None
    if entry == "spawned":
        # The response returned without waiting for the parked send (spawned lifetime).
        await asyncio.wait_for(asyncio.shield(task), timeout=10)
    return ParkedDispatch(task, arrived, release, bodies, sends, outcome)


async def public_status(case: ReportErasureCase) -> int:
    response = await report_content(case.client, case.raw_token, password=case.password or None)
    return response.status_code


async def pending_release_count() -> int:
    async with db.SessionLocal() as session:
        return int(
            await session.scalar(
                select(func.count(BreakGlassRequest.id)).where(
                    BreakGlassRequest.status == "pending"
                )
            )
            or 0
        )
