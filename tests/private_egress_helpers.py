"""Real metadata graphs for private-egress tests; ciphertext is never opened here."""

import datetime
import uuid
from dataclasses import dataclass

from sqlalchemy import Boolean, Date, DateTime, Enum, Integer, LargeBinary, func, select

from app import db
from app.models import Base
from app.models.document import RecordDocumentLink
from app.models.family import Family, FamilyMember
from app.services.feature_flags import PolicyActor
from app.services.private_egress import SourceRef
from tests.capability_client import handle_headers, report_content
from tests.hub_helpers import ctx
from tests.policy_assertions import row_of
from tests.record_share_helpers import share_with

KINDS = (
    "medical_records",
    "documents",
    "supplements",
    "treatment_cycles",
    "calendar_events",
    "lab_panels",
    "lab_results",
    "measurements",
    "cycle_logs",
    "sleep_entries",
    "workout_sessions",
    "food_entries",
    "immunizations",
    "hubs",
    "document_collections",
    "episodes",
    "assessments",
    "social_histories",
)


async def source_row(session, kind, family_id, member_id, **values):
    table = Base.metadata.tables[kind]
    data = {"id": uuid.uuid4(), "family_id": family_id, "member_id": member_id, **values}
    if kind in ("cycle_logs", "sleep_entries"):
        count = await session.scalar(select(func.count()).select_from(table))
        data["logged_on" if kind == "cycle_logs" else "night_of"] = datetime.date(
            2026, 11, 1
        ) - datetime.timedelta(days=count)
    if kind == "lab_results" and "panel_id" not in data:
        data["panel_id"] = await source_row(session, "lab_panels", family_id, member_id)
    for column in table.c:
        if column.name in data or column.nullable or column.default or column.server_default:
            continue
        typ = column.type
        if isinstance(typ, LargeBinary):
            value = b"synthetic-unopened-ciphertext"
        elif isinstance(typ, DateTime):
            value = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)
        elif isinstance(typ, Date):
            value = datetime.date(2026, 11, 1)
        elif isinstance(typ, Enum):
            value = typ.enums[0]
        elif isinstance(typ, Boolean):
            value = False
        elif isinstance(typ, Integer):
            value = 1
        else:
            value = "synthetic"
        data[column.name] = value
    await session.execute(table.insert().values(**data))
    return data["id"]


@dataclass
class PrivateCase:
    family_id: uuid.UUID
    member_id: uuid.UUID
    source: SourceRef
    public_source: SourceRef
    actor: PolicyActor
    token: str

    def session(self):
        return db.SessionLocal()


async def make_private_case(client, *, kind, state):
    token, fid, mid = await ctx(client, "source-policy@example.com")
    async with db.SessionLocal() as session:
        public = await source_row(session, kind, fid, mid)
        source = public if kind == "social_histories" else await source_row(session, kind, fid, mid)
        table = Base.metadata.tables[kind]
        if state == "private":
            await session.execute(
                table.update().where(table.c.id == source).values(exclude_from_processing=True)
            )
        elif state == "private_parent":
            parent = await source_row(
                session, "medical_records", fid, mid, exclude_from_processing=True
            )
            session.add(RecordDocumentLink(family_id=fid, record_id=parent, document_id=source))
        elif state == "missing":
            source = uuid.uuid4()
        elif state == "foreign":
            fid = uuid.uuid4()
        elif state == "pending_person":
            await session.execute(
                FamilyMember.__table__.update()
                .where(FamilyMember.id == mid)
                .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
            )
        elif state == "pending_family":
            await session.execute(
                Family.__table__.update()
                .where(Family.id == fid)
                .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
            )
        user = await session.scalar(select(FamilyMember.user_id).where(FamilyMember.id == mid))
        await session.commit()
    return PrivateCase(
        fid,
        mid,
        SourceRef(kind, source, mid),
        SourceRef(kind, public, mid),
        PolicyActor(user),
        token,
    )


async def selected_source_ids(case, *, purpose):
    from app.services.private_egress import source_predicate

    table = Base.metadata.tables[case.source.kind]
    async with case.session() as session:
        return set(
            await session.scalars(
                select(table.c.id).where(
                    source_predicate(case.source.kind, family_id=case.family_id, purpose=purpose)
                )
            )
        )


@dataclass
class EgressCase:
    client: object
    token: str
    family_id: uuid.UUID
    member_id: uuid.UUID
    user_id: uuid.UUID
    operation: str
    source_id: uuid.UUID
    endpoint: str
    body: dict
    secret: str = "PRIVATE-EGRESS-SENTINEL"
    recipient_id: uuid.UUID | None = None
    recipient_token: str | None = None

    async def invoke(self):
        if self.operation == "connected_mint":
            return await share_with(self.source_id, self.recipient_id)
        return await self.client.post(
            self.endpoint, json=self.body, headers={"Authorization": f"Bearer {self.token}"}
        )

    async def live_capabilities(self) -> set[uuid.UUID]:
        """Ids of the un-revoked share links and active shares this case's family owns.

        Compare against the set taken BEFORE the raced mint: the setup's own committed copy
        stays unrevoked after its source goes private or is deleted (it is dead because policy
        denies it, which the tests assert separately), so only a NEW id is a leak.
        """
        from app.models.document import DocumentShareLink
        from app.models.report import ProfileShareLink
        from app.models.share import SharedRecord, ShareStatus

        async with db.SessionLocal() as session:
            ids: set[uuid.UUID] = set()
            for link in (DocumentShareLink, ProfileShareLink):
                ids.update(
                    await session.scalars(
                        select(link.id).where(
                            link.family_id == self.family_id, link.revoked_at.is_(None)
                        )
                    )
                )
            ids.update(
                await session.scalars(
                    select(SharedRecord.id).where(
                        SharedRecord.owner_family_id == self.family_id,
                        SharedRecord.status == ShareStatus.active,
                    )
                )
            )
            return ids

    async def snapshot(self):
        from app.models.document import DocumentShareLink
        from app.models.report import ProfileShareLink
        from app.models.share import SharedRecord

        async with db.SessionLocal() as session:
            return (
                await session.scalar(select(func.count()).select_from(DocumentShareLink)),
                await session.scalar(select(func.count()).select_from(ProfileShareLink)),
                tuple(
                    (
                        await session.execute(
                            select(
                                SharedRecord.id,
                                SharedRecord.status,
                                SharedRecord.cek_wrapped_recipient,
                            ).order_by(SharedRecord.id)
                        )
                    ).all()
                ),
            )


async def prepare_egress_case(client, *, operation: str, state: str) -> EgressCase:
    from app.models.document import Document
    from app.models.record import MedicalRecord
    from tests.test_share_links import _auth, _ctx, _upload
    from tests.test_sharing import _accept_connection

    token, fid, mid = await _ctx(client, f"egress-{uuid.uuid4().hex}@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    body = {"password_protect": True, "recipient_email": "recipient@example.com"}
    recipient_id = recipient_token = None
    if operation == "document_mint":
        sid = await _upload(client, token, fid, mid)
        endpoint = f"documents/{sid}/share-links"
        doc_ids = [sid]
    elif operation == "collection_mint":
        response = await client.post(
            f"/families/{fid}/collections",
            data={"member_id": mid, "name": "Study", "document_type": "imaging"},
            files=[
                ("files", (name, b"DICM" + b"0" * 64, "application/dicom"))
                for name in ("public.dcm", "private.dcm")
            ],
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        sid = response.json()["id"]
        endpoint = f"collections/{sid}/share-links"
        async with db.SessionLocal() as session:
            doc_ids = list(
                await session.scalars(
                    select(Document.id)
                    .where(Document.collection_id == uuid.UUID(sid))
                    .order_by(Document.id)
                )
            )
    else:
        response = await client.post(
            f"/families/{fid}/records",
            headers=_auth(token),
            json={
                "member_id": mid,
                "record_type": "condition",
                "title": "PRIVATE-EGRESS-SENTINEL",
                "is_hereditary": True,
            },
        )
        assert response.status_code == 201, response.text
        sid = response.json()["id"]
        doc_ids = []
        if operation == "connected_mint":
            recipient_token, other, other_mid = await _ctx(
                client, f"recipient-{uuid.uuid4().hex}@example.com"
            )
            cid = await _accept_connection(client, token, fid, recipient_token, other)
            proposal = await client.post(
                f"/connections/{cid}/links",
                headers=_auth(token),
                json={"member_id": mid, "suggested_member_id": other_mid},
            )
            assert proposal.status_code == 201, proposal.text
            confirmation = await client.post(
                f"/links/{proposal.json()['id']}/confirm",
                headers=_auth(recipient_token),
                json={"member_id": other_mid},
            )
            assert confirmation.status_code == 200, confirmation.text
            recipient_id = uuid.UUID(other)
            body = {"recipient_family_id": other}
            endpoint = ""  # no route: ``invoke`` shares through the service
        else:
            endpoint = f"members/{mid}/report-links"
            body.update(sections=["records"], condition_ids=[sid])
    async with db.SessionLocal() as session:
        if state in {"private", "mixed"}:
            ids = doc_ids[:1] if state == "mixed" else doc_ids
            if doc_ids:
                for did in ids:
                    row = await session.get(Document, uuid.UUID(str(did)))
                    row.exclude_from_processing = True
            else:
                (await session.get(MedicalRecord, uuid.UUID(sid))).exclude_from_processing = True
        elif state == "private_parent":
            parent = await source_row(
                session,
                "medical_records",
                uuid.UUID(fid),
                uuid.UUID(mid),
                exclude_from_processing=True,
            )
            session.add(
                RecordDocumentLink(
                    family_id=uuid.UUID(fid),
                    record_id=parent,
                    **(
                        {"document_id": uuid.UUID(sid)}
                        if operation == "document_mint"
                        else {"collection_id": uuid.UUID(sid)}
                    ),
                )
            )
        elif state == "erasing":
            (
                await session.get(FamilyMember, uuid.UUID(mid))
            ).erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    if operation == "report_mint" and state == "public":
        # An ordinary mint needs a current review receipt for exactly its scope; a
        # private/erasing source refuses before the review, so only the public case takes one.
        from tests.report_review_cases import review_token

        body["review_token"] = await review_token(
            client, fid, mid, body, {"Authorization": f"Bearer {token}"}
        )
    return EgressCase(
        client,
        token,
        uuid.UUID(fid),
        uuid.UUID(mid),
        uuid.UUID(uid),
        operation,
        uuid.UUID(sid),
        f"/families/{fid}/{endpoint}",
        body,
        recipient_id=recipient_id,
        recipient_token=recipient_token,
    )


@dataclass
class ReportSourceCase:
    client: object
    token: str
    family_id: uuid.UUID
    member_id: uuid.UUID
    kind: str
    ids: tuple[uuid.UUID, ...]
    contexts: tuple[bytes, ...]
    url: str
    params: dict
    mutation_url: str
    mutation_body: dict
    # A hub share link is read through its opened handle, not a token URL.
    share_token: str | None = None
    share_handle: dict | None = None

    async def open(self) -> None:
        """Open the share link now (e.g. before a race), so ``read`` exercises only the
        action's own authority recheck."""
        if self.share_token is not None:
            headers = await handle_headers(self.client, "report", self.share_token)
            assert isinstance(headers, dict), headers
            self.share_handle = headers

    async def read(self):
        if self.share_handle is not None:
            return await self.client.post(
                "/capabilities/report/content", json={}, headers=self.share_handle
            )
        if self.share_token is not None:
            return await report_content(self.client, self.share_token)
        return await self.client.get(
            self.url, params=self.params, headers={"Authorization": f"Bearer {self.token}"}
        )

    async def privatize(self):
        if self.kind == "calendar_events":
            # Retained appointment privacy is a server-owned marker, with no PATCH field.
            from app.models.schedule import CalendarEvent
            from app.services.private_egress import lock_source_egress_families

            async with db.SessionLocal() as session:
                # Every writer of a processing marker serializes at the complete family
                # freeze; readers no longer hold source-row locks to wait on.
                await lock_source_egress_families(session, family_id=self.family_id, sources=())
                await session.execute(
                    CalendarEvent.__table__.update()
                    .where(CalendarEvent.id == self.ids[0])
                    .values(exclude_from_processing=True)
                )
                await session.commit()
            return
        response = await self.client.patch(
            self.mutation_url,
            json=self.mutation_body,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        assert response.status_code == 200, response.text


async def prepare_report_source_case(client, *, kind, state, today):
    from app.models.cycle import CycleLog
    from app.models.lab import LabPanel
    from app.models.schedule import CalendarEvent
    from app.models.supplement import Supplement
    from app.models.treatment import TreatmentCycle
    from tests.hub_helpers import enable_flag
    from tests.test_hub_share import make_hub, mint

    token, fid, mid = await ctx(client, f"report-source-{uuid.uuid4().hex}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/families/{fid}"
    model, path, section, extra = {
        "cycle_logs": (CycleLog, "cycle-logs", "cycle", {"flow": "medium"}),
        "supplements": (
            Supplement,
            "supplements",
            "supplements",
            {"name": "PUBLIC SOURCE", "frequency": "daily"},
        ),
        "lab_panels": (
            LabPanel,
            "lab-panels",
            "labs",
            {
                "panel_type": "custom",
                "panel_name": "PUBLIC SOURCE",
                "collected_on": today.isoformat(),
            },
        ),
        "treatment_cycles": (
            TreatmentCycle,
            "treatment-cycles",
            "treatments",
            {"regimen": "PUBLIC SOURCE", "started_on": today.isoformat(), "cycle_length_days": 21},
        ),
        "calendar_events": (
            CalendarEvent,
            "events",
            "profile",
            {"title": "PUBLIC SOURCE", "scheduled_for": today.isoformat()},
        ),
    }[kind]
    if kind in {"cycle_logs", "treatment_cycles", "calendar_events"}:
        await enable_flag(
            {
                "cycle_logs": "cycle",
                "treatment_cycles": "treatments",
                "calendar_events": "hub_builder",
            }[kind]
        )
    ids, contexts = [], []
    for index in range(2):
        private = state == "all_private" or (state == "mixed" and index == 0)
        body = {"member_id": str(mid), **extra}
        if kind == "supplements":
            body["name"] = f"PUBLIC SOURCE {index}"
        if kind == "cycle_logs":
            body["logged_on"] = (today - datetime.timedelta(days=index)).isoformat()
        if kind != "calendar_events":
            body["exclude_from_processing"] = private
        response = await client.post(f"{base}/{path}", json=body, headers=headers)
        assert response.status_code in {200, 201}, response.text
        sid = uuid.UUID(response.json()["id"])
        async with db.SessionLocal() as session:
            row = await session.get(model, sid)
            if kind == "calendar_events":
                row.exclude_from_processing = private
            contexts.append(row_of(row.aad_context(_main_column(model))))
            await session.commit()
        ids.append(sid)
    url, params = f"{base}/members/{mid}/report", {"sections": section}
    share_token = None
    if kind == "calendar_events":
        hub = await make_hub(
            client,
            token,
            fid,
            mid,
            [
                {
                    "id": "a",
                    "kind": "appointments",
                    "days_ahead": 90,
                    "width": "half",
                    "height": "short",
                }
            ],
        )
        shared = await mint(client, token, fid, mid, hub["id"], password_protect=False)
        assert shared.status_code == 201, shared.text
        url, params = "/capabilities/report/content", {}
        share_token = shared.json()["token"]
    mutation_body = {"exclude_from_processing": True}
    mutation_url = f"{base}/{path}/{ids[0]}"
    if kind == "cycle_logs":
        mutation_url = f"{base}/{path}"
        mutation_body.update(member_id=str(mid), logged_on=today.isoformat())
    return ReportSourceCase(
        client,
        token,
        fid,
        mid,
        kind,
        tuple(ids),
        tuple(contexts),
        url,
        params,
        mutation_url,
        mutation_body,
        share_token,
    )


@dataclass
class ManualExtractCase:
    family_id: uuid.UUID
    document_id: uuid.UUID
    member_id: uuid.UUID
    token: str
    parent_id: uuid.UUID

    async def assert_legacy_child_flag(self):
        from app.models.document import Document

        async with db.SessionLocal() as session:
            assert (
                await session.scalar(
                    select(Document.exclude_from_processing).where(Document.id == self.document_id)
                )
                is False
            )


async def prepare_manual_extract_case(client, *, parent_link, stored_text, private=True):
    from app.models.document import Document
    from app.security.principal import Principal
    from tests.device_transport import open_family_cipher
    from tests.test_documents import _auth, _ctx, _upload_bytes

    token, fid, mid = await _ctx(client, f"processing-{uuid.uuid4().hex}@example.com")
    text = "BP 120/80 mmHg\nHaemoglobin 135 g/L\n"
    up = await _upload_bytes(client, token, fid, mid, "synthetic.txt", text.encode(), "text/plain")
    assert up.status_code == 201, up.text
    did, fid, mid = uuid.UUID(up.json()[0]["id"]), uuid.UUID(fid), uuid.UUID(mid)
    created = await client.post(
        f"/families/{fid}/records",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "record_type": "condition",
            "title": "Synthetic parent",
            "exclude_from_processing": private,
        },
    )
    assert created.status_code == 201, created.text
    parent = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        document = await session.get(Document, did)
        # Store a genuine pre-existing review snapshot before attaching private ancestry.
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="parse document"
        ) as cipher:
            document.text_ciphertext = (
                cipher.encrypt_str(text, context=document.aad_context("text_ciphertext"))
                if stored_text
                else None
            )
            document.llm_candidates_ciphertext = None
        if parent_link == "collection":
            collection = await source_row(session, "document_collections", fid, mid)
            document.collection_id = collection
            session.add(
                RecordDocumentLink(family_id=fid, record_id=parent, collection_id=collection)
            )
        else:
            session.add(RecordDocumentLink(family_id=fid, record_id=parent, document_id=did))
        await session.commit()
    return ManualExtractCase(fid, did, mid, token, parent)


@dataclass
class DigestPrivacyCase:
    family_id: uuid.UUID


async def prepare_digest_privacy_case(session, *, mixed, caregiver=False):
    from app.models.schedule import CalendarEvent, EventType, Notification
    from app.models.supplement import Supplement

    today = datetime.date(2026, 11, 2 if caregiver else 1)
    family = Family(name="Unit")
    session.add(family)
    await session.flush()
    for kind in (
        "own",
        "medical_records",
        "documents",
        "supplements",
        "treatment_cycles",
        "public",
    ):
        if kind == "public" and not mixed:
            continue
        member = FamilyMember(family_id=family.id, display_name="Synthetic")
        session.add(member)
        await session.flush()
        kw = {}
        if kind not in ("own", "public"):
            key = {
                "medical_records": "record_id",
                "documents": "document_id",
                "supplements": "supplement_id",
                "treatment_cycles": "treatment_cycle_id",
            }[kind]
            kw[key] = await source_row(
                session, kind, family.id, member.id, exclude_from_processing=True
            )
        for offset in (-1, 2):
            if kind == "treatment_cycles":
                kw["treatment_cycle_id"] = await source_row(
                    session, kind, family.id, member.id, exclude_from_processing=True
                )
            event = CalendarEvent(
                family_id=family.id,
                member_id=member.id,
                event_type=EventType.appointment,
                scheduled_for=today + datetime.timedelta(days=offset),
                title_ciphertext=b"",
                exclude_from_processing=kind == "own",
                **kw,
            )
            session.add(event)
            await session.flush()
            session.add(
                Notification(
                    family_id=family.id,
                    member_id=member.id,
                    kind="reminder",
                    event_id=event.id,
                    due_on=today,
                )
            )
    if caregiver:
        for private in [True, False] if mixed else [True]:
            member = FamilyMember(family_id=family.id, display_name="Regimen")
            session.add(member)
            await session.flush()
            session.add(
                Supplement(
                    family_id=family.id,
                    member_id=member.id,
                    frequency="daily",
                    started_on=today - datetime.timedelta(days=20),
                    exclude_from_processing=private,
                    payload_ciphertext=b"",
                )
            )
    await session.flush()
    return DigestPrivacyCase(family.id)


@dataclass
class DigestDispatchCase:
    client: object
    token: str
    family_id: uuid.UUID
    member_id: uuid.UUID
    user_id: uuid.UUID
    source_id: uuid.UUID
    source_kind: str
    today: datetime.date
    source_family_id: uuid.UUID | None = None
    source_token: str | None = None

    async def privatize(self):
        if self.source_kind == "calendar_events":
            from sqlalchemy import update

            from app.models.schedule import CalendarEvent

            async with db.SessionLocal() as session:
                await session.execute(
                    update(CalendarEvent)
                    .where(CalendarEvent.id == self.source_id)
                    .values(exclude_from_processing=True)
                )
                await session.commit()
        else:
            route = (
                "records"
                if self.source_kind in {"medical_records", "connected_record"}
                else "supplements"
            )
            response = await self.client.patch(
                f"/families/{self.source_family_id or self.family_id}/{route}/{self.source_id}",
                headers={"Authorization": f"Bearer {self.source_token or self.token}"},
                json={"exclude_from_processing": True},
            )
            assert response.status_code == 200, response.text


async def prepare_digest_dispatch_case(client, *, kind, mixed, source_kind="calendar_events"):
    from app.models.family import Membership
    from app.models.schedule import CalendarEvent, EventType, Notification
    from app.models.user import User
    from tests.test_documents import _auth, _ctx

    connected = None
    if source_kind == "connected_record":
        connected = await prepare_egress_case(client, operation="connected_mint", state="public")
        token, fid = connected.recipient_token, connected.recipient_id
        async with db.SessionLocal() as session:
            mid = await session.scalar(select(FamilyMember.id).where(FamilyMember.family_id == fid))
            await session.execute(
                Notification.__table__.update()
                .where(Notification.family_id == fid)
                .values(read_at=datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC))
            )
            await session.commit()
    else:
        token, fid, mid = await _ctx(client, f"digest-{uuid.uuid4().hex}@example.com")
        fid, mid = uuid.UUID(fid), uuid.UUID(mid)
    today = datetime.date(2026, 11, 1 if kind == "weekly" else 2)
    source = connected.source_id if connected else None
    if source_kind in ("medical_records", "supplements"):
        route = "records" if source_kind == "medical_records" else "supplements"
        body = (
            {"record_type": "condition", "title": "Synthetic parent"}
            if route == "records"
            else {
                "name": "Synthetic regimen",
                "kind": "medication",
                "frequency": "daily",
                "started_on": str(today - datetime.timedelta(days=20)),
            }
        )
        response = await client.post(
            f"/families/{fid}/{route}",
            headers=_auth(token),
            json={"member_id": str(mid), "exclude_from_processing": False, **body},
        )
        assert response.status_code == 201, response.text
        source = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        family = await session.get(Family, fid)
        family.name = "Unit"
        family.digest_email_enabled = kind == "weekly"
        family.caregiver_digest_enabled = kind == "caregiver"
        owner = await session.scalar(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == fid)
        )
        owner.email_verified_at = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)
        owner_id = owner.id
        if connected:
            session.add(
                Notification(
                    family_id=fid,
                    member_id=mid,
                    kind="family_history",
                    source_record_id=source,
                    due_on=today,
                )
            )
        if source_kind not in {"supplements", "connected_record"}:
            event = CalendarEvent(
                family_id=fid,
                member_id=mid,
                event_type=EventType.appointment,
                scheduled_for=today - datetime.timedelta(days=1),
                title_ciphertext=b"",
                record_id=source,
            )
            session.add(event)
            await session.flush()
            if source is None:
                source = event.id
            session.add(
                Notification(
                    family_id=fid, member_id=mid, kind="reminder", event_id=event.id, due_on=today
                )
            )
        if mixed:
            for offset in (-1, 2):
                member = FamilyMember(family_id=fid, display_name="Allowed")
                session.add(member)
                await session.flush()
                event = CalendarEvent(
                    family_id=fid,
                    member_id=member.id,
                    event_type=EventType.appointment,
                    scheduled_for=today
                    + datetime.timedelta(days=offset if kind == "weekly" else -1),
                    title_ciphertext=b"",
                )
                session.add(event)
                await session.flush()
                session.add(
                    Notification(
                        family_id=fid,
                        member_id=member.id,
                        kind="reminder",
                        event_id=event.id,
                        due_on=today,
                    )
                )
        await session.commit()
    return DigestDispatchCase(
        client,
        token,
        fid,
        mid,
        owner_id,
        source,
        source_kind,
        today,
        connected.family_id if connected else None,
        connected.token if connected else None,
    )


def _main_column(model) -> str:
    """The first encrypted column the rotation registry lists for ``model``: the one a read of
    the row always decrypts, so its column-bound AAD witnesses that read."""
    from app.security.rotation import encrypted_models

    for spec in encrypted_models():
        if spec.model is model:
            return spec.fields[0].attr
    raise LookupError(model)
