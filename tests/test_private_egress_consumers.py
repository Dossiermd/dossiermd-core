"""Private sources stop real egress before secrets, ciphertext or transport."""

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app import db
from app.models.document import Document, DocumentCollection
from app.models.record import MedicalRecord
from app.models.share import SharedRecord
from app.security.principal import Principal
from app.services import report_share, share_link, sharing
from tests.capability_client import (
    document_content,
    document_meta,
    handle_headers,
    report_content,
    report_meta,
)
from tests.policy_assertions import no_policy_effects, row_of
from tests.private_egress_helpers import prepare_egress_case
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture

# Report mints bind the validated session (enforce mode).
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
    pytest.mark.usefixtures("enforced_mode"),
]


@pytest.mark.parametrize("direct", [False, True])
async def test_connected_mint_refuses_erased_recipient_before_work(client, monkeypatch, direct):
    from app.models.family import Family
    from app.models.family_key import FamilyKey
    from app.services.erasure.cut import cut_family

    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    async with db.SessionLocal() as session:
        await cut_family(
            session,
            case.recipient_id,
            requested_by=None,
            via="operator",
            actor_id="test-operator",
        )
        await session.commit()
    async with db.SessionLocal() as session:
        assert (await session.get(Family, case.recipient_id)).erasure_requested_at is not None
        assert (
            await session.scalar(
                select(FamilyKey.id).where(FamilyKey.family_id == case.recipient_id)
            )
            is None
        )
        assert (
            await sharing.accepted_connection_between(session, case.family_id, case.recipient_id)
            is not None
        )  # The sweep has not removed the accepted connection yet.
    before = await case.snapshot()
    with no_policy_effects(monkeypatch) as effects:
        if direct:
            async with db.SessionLocal() as session:
                with pytest.raises(HTTPException) as denied:
                    await sharing.share_record(
                        session,
                        record=await session.get(MedicalRecord, case.source_id),
                        recipient_family_id=case.recipient_id,
                        principal=Principal.user(str(case.user_id)),
                        shared_by_user_id=case.user_id,
                    )
                assert denied.value.status_code == 404
                assert not session.new and not session.dirty
                assert await session.scalar(select(SharedRecord.id)) is None
        else:
            response = await case.invoke()
            assert response.status_code == 404, response.text
            assert case.secret not in response.text
    effects.assert_zero()
    assert await case.snapshot() == before


@pytest.mark.parametrize(
    "operation,state",
    [
        ("document_mint", "private"),
        ("document_mint", "private_parent"),
        ("collection_mint", "private"),
        ("collection_mint", "mixed"),
        ("collection_mint", "private_parent"),
        ("connected_mint", "private"),
        ("report_mint", "private"),
    ],
)
async def test_private_mint_is_pre_work(client, monkeypatch, operation, state):
    case = await prepare_egress_case(client, operation=operation, state=state)
    before = await case.snapshot()
    with no_policy_effects(monkeypatch) as effects:
        response = await case.invoke()
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"
    effects.assert_zero()
    assert await case.snapshot() == before
    assert case.secret not in response.text


@pytest.mark.parametrize(
    "operation", ["document_mint", "collection_mint", "connected_mint", "report_mint"]
)
async def test_direct_private_mint_is_pre_work(client, monkeypatch, operation):
    case = await prepare_egress_case(client, operation=operation, state="private")
    async with db.SessionLocal() as session:
        principal = Principal.user(str(case.user_id))
        with no_policy_effects(monkeypatch) as effects, pytest.raises(HTTPException) as denied:
            if operation == "connected_mint":
                await sharing.share_record(
                    session,
                    record=await session.get(MedicalRecord, case.source_id),
                    recipient_family_id=case.recipient_id,
                    principal=principal,
                    shared_by_user_id=case.user_id,
                )
            elif operation == "report_mint":
                await report_share.create_report_link(
                    session,
                    family_id=case.family_id,
                    member_id=case.member_id,
                    sections=["records"],
                    condition_ids=[case.source_id],
                    expires_in_days=7,
                    created_by_user_id=case.user_id,
                    principal=principal,
                )
            else:
                model = Document if operation == "document_mint" else DocumentCollection
                await share_link.create_link(
                    session,
                    **{
                        "document" if model is Document else "collection": await session.get(
                            model, case.source_id
                        )
                    },
                    expires_in_days=7,
                    created_by_user_id=case.user_id,
                    principal=principal,
                )
        assert denied.value.status_code == 409
        assert denied.value.detail["code"] == "private_source"
        effects.assert_zero()


@pytest.mark.parametrize(
    "operation", ["document_mint", "collection_mint", "report_mint", "connected_mint"]
)
async def test_allowed_mint_and_read_control(client, operation):
    case = await prepare_egress_case(client, operation=operation, state="public")
    created = await case.invoke()
    assert created.status_code == 201, created.text
    data = created.json()
    if operation == "connected_mint":
        path = f"/families/{case.recipient_id}/shares/incoming/{data['id']}"
        headers = {"Authorization": f"Bearer {case.recipient_token}"}
    else:
        purpose = "report" if operation == "report_mint" else "document"
        read = report_content if purpose == "report" else document_content
        response = await read(client, data["token"], password=data["password"])
        assert response.status_code == 200, response.text
        return
    response = await client.get(path, headers=headers)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "operation", ["document_mint", "collection_mint", "report_mint", "connected_mint"]
)
@pytest.mark.parametrize("surface", ["read", "meta"])
async def test_existing_capability_rechecks_private_source(client, monkeypatch, operation, surface):
    case = await prepare_egress_case(client, operation=operation, state="public")
    case.body.pop("recipient_email", None)
    created = await case.invoke()
    assert created.status_code == 201, created.text
    data = created.json()
    purpose = "report" if operation == "report_mint" else "document"
    # The capability already exists AND is already opened: the action must recheck.
    opened = None
    if operation != "connected_mint":
        opened = await handle_headers(
            client, purpose, data["token"], **{"X-Share-Password": data["password"]}
        )
        assert isinstance(opened, dict), opened.text
    async with db.SessionLocal() as session:
        if operation in {"document_mint", "collection_mint"}:
            criterion = (
                Document.id == case.source_id
                if operation == "document_mint"
                else Document.collection_id == case.source_id
            )
            await session.execute(
                update(Document).where(criterion).values(exclude_from_processing=True)
            )
        else:
            await session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == case.source_id)
                .values(exclude_from_processing=True)
            )
        await session.commit()
    if operation == "connected_mint":
        path = (
            f"/families/{case.recipient_id}/family-history"
            if surface == "meta"
            else f"/families/{case.recipient_id}/shares/incoming/{data['id']}"
        )
        headers = {"Authorization": f"Bearer {case.recipient_token}"}
    else:
        path = f"/capabilities/{purpose}/" + ("meta" if surface == "meta" else "content")
        headers = opened
    with no_policy_effects(monkeypatch) as effects:
        if operation == "connected_mint":
            response = await client.get(path, headers=headers)
        else:
            response = await client.post(path, json={}, headers=headers)
    if operation == "connected_mint" and surface == "meta":
        assert response.status_code == 200, response.text
        assert response.json()["entries"] == []
    else:
        assert response.status_code == 404, response.text
        if operation != "connected_mint":
            assert response.json() == {"detail": {"code": "capability_unavailable"}}
            assert "no-store" in response.headers["cache-control"]
    effects.assert_zero()
    assert case.secret not in response.text


@pytest.mark.parametrize("mutation", ["private", "hereditary_off"])
async def test_connected_transition_permanently_retires_wrap(client, monkeypatch, mutation):
    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    created = await case.invoke()
    assert created.status_code == 201, created.text
    field = "exclude_from_processing" if mutation == "private" else "is_hereditary"
    for value in [True, False] if mutation == "private" else [False, True]:
        changed = await client.patch(
            f"/families/{case.family_id}/records/{case.source_id}",
            headers={"Authorization": f"Bearer {case.token}"},
            json={field: value},
        )
        assert changed.status_code == 200, changed.text
    async with db.SessionLocal() as session:
        shared = await session.get(SharedRecord, uuid.UUID(created.json()["id"]))
        assert shared.cek_wrapped_recipient is None
        assert shared.status == "revoked"
    with no_policy_effects(monkeypatch) as effects:
        denied = await client.get(
            f"/families/{case.recipient_id}/shares/incoming/{created.json()['id']}",
            headers={"Authorization": f"Bearer {case.recipient_token}"},
        )
        incoming = await client.get(
            f"/families/{case.recipient_id}/shares/incoming",
            headers={"Authorization": f"Bearer {case.recipient_token}"},
        )
        history = await client.get(
            f"/families/{case.recipient_id}/family-history",
            headers={"Authorization": f"Bearer {case.recipient_token}"},
        )
    assert denied.status_code == 404
    assert incoming.status_code == 200 and incoming.json() == []
    assert history.status_code == 200 and history.json()["entries"] == []
    effects.assert_zero()
    fresh = await case.invoke()
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["id"] != created.json()["id"]


@pytest.mark.parametrize("include_tier2", [False, True])
async def test_report_triggers_never_select_private_cycle(
    client, monkeypatch, frozen_app_clock, include_tier2
):
    from sqlalchemy import event

    from app.models.cycle import CycleLog
    from app.models.episode import Episode
    from app.security.boundary import open_family_cipher
    from tests.private_egress_helpers import source_row
    from tests.test_share_links import _ctx

    monkeypatch.setattr(report_share, "_now", lambda: frozen_app_clock)
    token, fid, mid = await _ctx(client, "trigger-egress@example.com")
    fid, mid = uuid.UUID(fid), uuid.UUID(mid)
    async with db.SessionLocal() as session:
        private = await source_row(session, "cycle_logs", fid, mid, exclude_from_processing=True)
        public = await source_row(session, "cycle_logs", fid, mid, exclude_from_processing=False)
        ep = await source_row(session, "episodes", fid, mid)
        async with open_family_cipher(
            session, fid, Principal.worker("fixture"), reason="fixture"
        ) as cipher:
            for cid in (private, public):
                row = await session.get(CycleLog, cid)
                row.payload_ciphertext = cipher.encrypt_str(
                    '{"flow":"medium"}', context=row.aad_context("payload_ciphertext")
                )
            row = await session.get(Episode, ep)
            row.payload_ciphertext = cipher.encrypt_str(
                '{"kind":"migraine"}', context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    async with db.SessionLocal() as session:
        cycle_queries = []

        def observe(state):
            query = state.statement
            if state.is_select and "cycle_logs.payload_ciphertext" in str(query):
                cycle_queries.append(query)

        event.listen(session.sync_session, "do_orm_execute", observe)
        with no_policy_effects(
            monkeypatch, forbidden_contexts=(f"cycle:{private}".encode(),)
        ) as effects:
            report = await report_share.assemble_report(
                session,
                family_id=fid,
                member_id=mid,
                sections=["triggers", "cycle"],
                principal=Principal.worker("fixture"),
                reason="fixture",
                include_tier2=include_tier2,
            )
        assert report.triggers
        assert report.cycle is not None
        assert effects.boundary_opens > 0
        assert effects.forbidden_decrypts == 0
        assert cycle_queries
        # Execute the actual captured predicates against stored IDs: the private row must
        # never be an input, including the trigger engine's separate cycle query.
        for query in cycle_queries:
            ids = set(await session.scalars(query.with_only_columns(CycleLog.id)))
            assert private not in ids
            assert public in ids


async def test_all_private_report_opens_no_cipher(client, monkeypatch):
    case = await prepare_egress_case(client, operation="report_mint", state="private")
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(
            f"/families/{case.family_id}/members/{case.member_id}/report",
            params={"sections": "records,documents"},
            headers={"Authorization": f"Bearer {case.token}"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["records"] == []
    effects.assert_zero()


@pytest.mark.parametrize("state", ["private", "private_parent"])
async def test_pat_document_parent_policy(client, monkeypatch, state):
    from tests.test_api_v1 import _mint

    case = await prepare_egress_case(client, operation="document_mint", state=state)
    pat = await _mint(client, case.token, ["documents:read"])
    with no_policy_effects(monkeypatch) as effects:
        listed = await client.get(
            "/api/v1/documents?limit=1", headers={"Authorization": f"Bearer {pat}"}
        )
        denied = await client.get(
            f"/api/v1/documents/{case.source_id}/content",
            headers={"Authorization": f"Bearer {pat}"},
        )
    assert listed.status_code == 200
    assert listed.json() == []
    assert denied.status_code == 404
    effects.assert_zero()


@pytest.mark.parametrize("operation", ["document_mint", "collection_mint"])
async def test_unlinking_private_parent_does_not_reopen_file_link(client, operation):
    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(client, operation=operation, state="public")
    case.body.pop("recipient_email", None)
    created = await case.invoke()
    assert created.status_code == 201, created.text
    async with db.SessionLocal() as session:
        rid = await source_row(
            session, "medical_records", case.family_id, case.member_id, exclude_from_processing=True
        )
        await session.commit()
    group = "documents" if operation == "document_mint" else "collections"
    path = f"/families/{case.family_id}/{group}/{case.source_id}/links"
    headers = {"Authorization": f"Bearer {case.token}"}
    linked = await client.post(path, headers=headers, json={"record_id": str(rid)})
    assert linked.status_code == 201, linked.text
    unlinked = await client.delete(path + f"/{rid}", headers=headers)
    assert unlinked.status_code == 204, unlinked.text
    denied = await document_meta(client, created.json()["token"])
    assert denied.status_code == 404
    remint = await case.invoke()
    assert remint.status_code == 409
    async with db.SessionLocal() as session:
        docs = list(
            await session.scalars(
                select(Document).where(
                    Document.id == case.source_id
                    if operation == "document_mint"
                    else Document.collection_id == case.source_id
                )
            )
        )
        assert docs and all(doc.exclude_from_processing for doc in docs)


async def test_deleting_private_collection_child_cannot_reactivate_link(client):
    case = await prepare_egress_case(client, operation="collection_mint", state="public")
    case.body.pop("recipient_email", None)
    created = await case.invoke()
    async with db.SessionLocal() as session:
        doc = (
            await session.scalars(select(Document).where(Document.collection_id == case.source_id))
        ).first()
        doc.exclude_from_processing = True
        did = doc.id
        await session.commit()
    deleted = await client.delete(
        f"/families/{case.family_id}/documents/{did}",
        headers={"Authorization": f"Bearer {case.token}"},
    )
    assert deleted.status_code == 204
    response = await document_meta(client, created.json()["token"])
    assert response.status_code == 404


async def test_explicit_report_link_stays_revoked_after_private_source_is_restored(client):
    case = await prepare_egress_case(client, operation="report_mint", state="public")
    created = await case.invoke()
    assert created.status_code == 201
    handle = created.json()["token"]
    for private in (True, False):
        response = await client.patch(
            f"/families/{case.family_id}/records/{case.source_id}",
            headers={"Authorization": f"Bearer {case.token}"},
            json={"exclude_from_processing": private},
        )
        assert response.status_code == 200, response.text
    assert (await report_meta(client, handle)).status_code == 404


async def test_propagation_rechecks_current_source_before_nudge(client, monkeypatch):
    from app.models.policy import SharingPolicy
    from app.services.propagation import propagate_record

    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, case.source_id)
        policy = (
            await session.scalars(
                select(SharingPolicy).where(SharingPolicy.family_id == case.family_id)
            )
        ).one()
        policy.enabled = True
        await session.commit()
        from app.services.private_egress import lock_source_egress_families

        await lock_source_egress_families(session, family_id=case.family_id, sources=())
        async with db.SessionLocal() as other:
            await other.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == case.source_id)
                .values(exclude_from_processing=True)
            )
            await other.commit()
        with no_policy_effects(monkeypatch) as effects:
            assert (
                await propagate_record(
                    session, record, Principal.worker("propagation"), shared_by_user_id=case.user_id
                )
                == []
            )
        effects.assert_zero()


async def test_direct_nudge_does_not_traverse_a_stale_private_source(client, monkeypatch):
    from app.services import propagation

    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    calls = []
    original = propagation.assemble_connected_tree

    async def tree(*args, **kwargs):
        calls.append(True)
        return await original(*args, **kwargs)

    monkeypatch.setattr(propagation, "assemble_connected_tree", tree)
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, case.source_id)
        async with db.SessionLocal() as other:
            await other.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == case.source_id)
                .values(exclude_from_processing=True)
            )
            await other.commit()
        assert (
            await propagation.notify_first_degree_relatives(
                session, record, Principal.user(str(case.user_id))
            )
            == 0
        )
    assert calls == []


async def test_deleting_public_document_keeps_retained_children_public(client):
    from app.models.schedule import CalendarEvent
    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(client, operation="document_mint", state="public")
    async with db.SessionLocal() as session:
        event_id = await source_row(
            session,
            "calendar_events",
            case.family_id,
            case.member_id,
            document_id=case.source_id,
            exclude_from_processing=False,
        )
        await session.commit()
    response = await client.delete(
        f"/families/{case.family_id}/documents/{case.source_id}",
        headers={"Authorization": f"Bearer {case.token}"},
    )
    assert response.status_code == 204
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event is not None and not event.exclude_from_processing


@pytest.mark.parametrize(
    "kind", ["cycle_logs", "supplements", "lab_panels", "treatment_cycles", "calendar_events"]
)
@pytest.mark.parametrize("state", ["public", "mixed", "all_private"])
async def test_report_source_controls_use_real_queries(
    client, monkeypatch, frozen_app_clock, kind, state
):
    from app.security.envelope import FamilyCipher
    from app.services import report_share
    from tests.private_egress_helpers import prepare_report_source_case

    monkeypatch.setattr(report_share, "_now", lambda: frozen_app_clock)
    case = await prepare_report_source_case(
        client, kind=kind, state=state, today=frozen_app_clock.date()
    )
    decrypt = FamilyCipher.decrypt
    contexts = []

    def counted(cipher, *args, **kwargs):
        contexts.append(row_of(kwargs.get("context")))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted)
    response = await case.read()
    assert response.status_code == 200, response.text
    if state == "public":
        assert all(context in contexts for context in case.contexts)
    elif state == "mixed":
        assert case.contexts[0] not in contexts and case.contexts[1] in contexts
    else:
        assert not set(case.contexts).intersection(contexts)


async def test_inserting_private_collection_child_permanently_retires_existing_link(client):
    from app.models.document import DocumentType, ScanStatus
    from app.services.documents import UploadedFile, store_documents

    case = await prepare_egress_case(client, operation="collection_mint", state="public")
    case.body.pop("recipient_email")
    case.body["password_protect"] = False
    shared = await case.invoke()
    assert shared.status_code == 201
    async with db.SessionLocal() as session:
        added = await store_documents(
            session,
            family_id=case.family_id,
            member_id=case.member_id,
            files=[UploadedFile("private.txt", "text/plain", b"private child")],
            document_type=DocumentType.other,
            document_date=None,
            exclude_from_processing=True,
            principal=Principal.user(str(case.user_id)),
            scan_status=ScanStatus.clean,
            collection_id=case.source_id,
        )
        await session.commit()
        from app.models.document import DocumentShareLink

        link = await session.get(DocumentShareLink, uuid.UUID(shared.json()["id"]))
        assert link.revoked_at is not None
        child = added[0].id
    await client.delete(
        f"/families/{case.family_id}/documents/{child}",
        headers={"Authorization": f"Bearer {case.token}"},
    )
    assert (await document_meta(client, shared.json()["token"])).status_code == 404


async def test_appointment_egress_locks_metadata_before_decrypt(
    client, monkeypatch, frozen_app_clock
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services import report_share
    from tests.private_egress_helpers import prepare_report_source_case

    monkeypatch.setattr(report_share, "_now", lambda: frozen_app_clock)
    case = await prepare_report_source_case(
        client, kind="calendar_events", state="public", today=frozen_app_clock.date()
    )
    locked = []
    execute = AsyncSession.execute

    async def observed(session, statement, *args, **kwargs):
        if getattr(statement, "_for_update_arg", None) is not None and any(
            getattr(t, "name", None) == "calendar_events" for t in statement.get_final_froms()
        ):
            locked.append(True)
        return await execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    response = await case.read()
    assert response.status_code == 200
    assert locked, "public appointment titles require the source-row SHARE fence"


async def test_worker_attribution_does_not_authorize_recipient_decryption(
    client, monkeypatch, frozen_app_clock
):
    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    made = await case.invoke()
    assert made.status_code == 201
    async with db.SessionLocal() as session:
        row = await session.get(SharedRecord, uuid.UUID(made.json()["id"]))
        with no_policy_effects(monkeypatch) as effects, pytest.raises(PermissionError):
            await sharing.read_shared(session, row, Principal.worker("not-a-recipient-grant"))
        effects.assert_zero()


async def test_report_out_of_window_measurements_open_no_boundary(client, monkeypatch):
    import datetime

    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(client, operation="report_mint", state="public")
    async with db.SessionLocal() as session:
        await source_row(
            session,
            "measurements",
            case.family_id,
            case.member_id,
            measured_at=datetime.datetime(2001, 1, 1, tzinfo=datetime.UTC),
        )
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(
            f"/families/{case.family_id}/members/{case.member_id}/report",
            params={"sections": "measurements", "window_days": 7},
            headers={"Authorization": f"Bearer {case.token}"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["measurements"] == []
    effects.assert_zero()


@pytest.mark.parametrize(
    "kind,section,date_field,cap",
    [
        ("lab_panels", "labs", "collected_on", "LABS_MAX_PANELS"),
        ("workout_sessions", "exercise", "performed_on", "EXERCISE_MAX_SESSIONS"),
        ("assessments", "assessments", "taken_on", "ASSESSMENTS_MAX"),
    ],
)
async def test_report_never_promotes_an_unlocked_row_after_cohort_discovery(
    client, monkeypatch, frozen_app_clock, kind, section, date_field, cap
):
    import datetime

    from app.models import Base
    from app.security.envelope import FamilyCipher
    from app.services import report_share
    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(client, operation="report_mint", state="public")
    monkeypatch.setattr(report_share, "_now", lambda: frozen_app_clock)
    monkeypatch.setattr(report_share, cap, 1)
    table = Base.metadata.tables[kind]
    today = frozen_app_clock.date()
    ids = []
    async with db.SessionLocal() as session:
        for offset in (0, 1):
            values = {date_field: today - datetime.timedelta(days=offset)}
            if "payload_ciphertext" in table.c:
                values["payload_ciphertext"] = b"unopened synthetic payload"
            ids.append(await source_row(session, kind, case.family_id, case.member_id, **values))
        await session.commit()
    original = report_share.sources_eligible
    discovered = []

    async def mutate_before_source_lock(session, **kwargs):
        discovered.extend(ref.source_id for ref in kwargs["sources"] if ref.kind == kind)
        # A deterministic checkpoint of a committed raw metadata transition between
        # candidate discovery and SHARE acquisition; PG proves the actual row conflict.
        values = (
            {"exclude_from_processing": True}
            if kind == "lab_panels"
            else {date_field: today - datetime.timedelta(days=2)}
        )
        await session.execute(table.update().where(table.c.id == ids[0]).values(**values))
        return await original(session, **kwargs)

    contexts = []
    decrypt = FamilyCipher.decrypt

    def observe(cipher, *args, **kwargs):
        contexts.append(kwargs.get("context", b""))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(report_share, "sources_eligible", mutate_before_source_lock)
    monkeypatch.setattr(FamilyCipher, "decrypt", observe)
    response = await client.get(
        f"/families/{case.family_id}/members/{case.member_id}/report",
        params={"sections": section},
        headers={"Authorization": f"Bearer {case.token}"},
    )
    assert response.status_code == 200, response.text
    assert discovered == [ids[0]]
    assert all(str(ids[1]).encode() not in context for context in contexts), contexts
    if kind == "lab_panels":
        assert contexts == []
