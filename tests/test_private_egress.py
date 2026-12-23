"""Query and point policy must reject the same source graph before crypto/effects."""

import uuid

import pytest

from app.models import Base
from app.services import private_egress as policy
from tests.policy_assertions import no_policy_effects
from tests.private_egress_helpers import KINDS, make_private_case, selected_source_ids

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("frozen_app_clock")]


@pytest.mark.parametrize("kind", KINDS)
async def test_public_source_query_and_point_agree(client, monkeypatch, kind):
    case = await make_private_case(client, kind=kind, state="public")
    async with case.session() as session:
        with no_policy_effects(monkeypatch) as effects:
            assert await policy.sources_eligible(
                session,
                family_id=case.family_id,
                sources=(case.source, case.source),
                member_ids=frozenset({case.member_id}),
            )
        effects.assert_zero()
    assert case.source.source_id in await selected_source_ids(case, purpose="processing")


@pytest.mark.parametrize(
    "state", ["private", "private_parent", "missing", "foreign", "pending_person", "pending_family"]
)
@pytest.mark.parametrize("purpose", ["processing", "public_share"])
async def test_ineligible_source_has_no_effects(client, monkeypatch, state, purpose):
    case = await make_private_case(client, kind="documents", state=state)
    async with case.session() as session:
        with no_policy_effects(monkeypatch) as effects:
            assert not await policy.sources_eligible(
                session,
                family_id=case.family_id,
                sources=(case.source,),
                member_ids=frozenset({case.member_id}),
                purpose=purpose,
            )
        effects.assert_zero()
    assert case.source.source_id not in await selected_source_ids(case, purpose=purpose)


@pytest.mark.parametrize(
    "kind", [k for k in KINDS if "exclude_from_processing" in Base.metadata.tables[k].c]
)
async def test_authorized_copy_retains_private_originals(client, kind):
    from app.services.feature_flags import PolicyAction, evaluate_target_policy

    case = await make_private_case(client, kind=kind, state="private")
    async with case.session() as session:
        assert (
            await evaluate_target_policy(
                session, case.actor, case.family_id, None, PolicyAction("export", "archive")
            )
        ).allowed
        assert not await policy.processing_sources_eligible(
            session,
            family_id=case.family_id,
            sources=(case.source,),
            member_ids=frozenset({case.member_id}),
        )
        assert await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(case.source,),
            member_ids=frozenset({case.member_id}),
            purpose="copy_of_record",
        )
    assert case.source.source_id in await selected_source_ids(case, purpose="copy_of_record")


@pytest.mark.parametrize("bad", ["kind", "member", "purpose"])
async def test_unknown_or_mismatched_reference_denies(client, bad):
    case = await make_private_case(client, kind="documents", state="public")
    ref = policy.SourceRef(
        "unknown" if bad == "kind" else "documents",
        case.source.source_id,
        uuid.uuid4() if bad == "member" else case.member_id,
    )
    async with case.session() as session:
        assert not await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(ref,),
            member_ids=frozenset({case.member_id}),
            purpose="unknown" if bad == "purpose" else "processing",
        )


@pytest.mark.parametrize(
    "kind,column,parent",
    [
        (kind, column, parent)
        for kind, parents in policy.PARENTS.items()
        for column, parent in parents.items()
    ],
)
async def test_each_parent_edge_applies_before_selection(client, kind, column, parent):
    from dataclasses import replace

    from tests.private_egress_helpers import source_row

    case = await make_private_case(client, kind=kind, state="public")
    async with case.session() as session:
        parent_id = await source_row(
            session, parent, case.family_id, case.member_id, exclude_from_processing=True
        )
        table = Base.metadata.tables[kind]
        await session.execute(
            table.update().where(table.c.id == case.source.source_id).values({column: parent_id})
        )
        await session.commit()
    for purpose, allowed in (
        ("processing", False),
        ("public_share", False),
        ("copy_of_record", True),
    ):
        async with case.session() as session:
            assert (
                await policy.sources_eligible(
                    session,
                    family_id=case.family_id,
                    sources=(case.source,),
                    member_ids=frozenset({case.member_id}),
                    purpose=purpose,
                )
                is allowed
            )
        assert (
            case.source.source_id in await selected_source_ids(case, purpose=purpose)
        ) is allowed
    # An actual row cannot be claimed as a different person's source.
    claimed = replace(case.source, member_id=uuid.uuid4())
    async with case.session() as session:
        assert not await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(claimed,),
            member_ids=frozenset({claimed.member_id}),
            purpose="copy_of_record",
        )


@pytest.mark.parametrize("purpose", ["processing", "public_share", "copy_of_record"])
@pytest.mark.parametrize("scope", ["family", "person", "login"])
async def test_pending_erasure_request_denies_every_purpose(client, scope, purpose):
    import datetime

    from sqlalchemy import select

    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember

    case = await make_private_case(client, kind="medical_records", state="public")
    async with case.session() as session:
        user_id = await session.scalar(
            select(FamilyMember.user_id).where(FamilyMember.id == case.member_id)
        )
        now = datetime.datetime.now(datetime.UTC)
        session.add(
            ErasureRequest(
                scope=scope,
                target_family_id=case.family_id,
                target_member_id=case.member_id if scope == "person" else None,
                target_user_id=user_id if scope == "login" else None,
                requested_via="self",
                accepted_at=now,
                next_attempt_at=now,
            )
        )
        await session.commit()
    async with case.session() as session:
        assert not await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(case.source,),
            member_ids=frozenset({case.member_id}),
            purpose=purpose,
        )
    assert case.source.source_id not in await selected_source_ids(case, purpose=purpose)


async def test_copy_does_not_bypass_scanning_or_subject_scope(client):
    case = await make_private_case(client, kind="documents", state="public")
    async with case.session() as session:
        assert not await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(case.source,),
            member_ids=frozenset(),
            purpose="copy_of_record",
        )
        from app.models.document import Document

        await session.execute(
            Document.__table__.update()
            .where(Document.id == case.source.source_id)
            .values(scan_status="infected")
        )
        await session.commit()
    assert case.source.source_id not in await selected_source_ids(case, purpose="copy_of_record")


def test_purpose_and_inherited_privacy_are_not_writable_contract_fields():
    import json
    from pathlib import Path

    schemas = json.loads(Path("openapi.json").read_text())["components"]["schemas"]
    for name in ("HubCreate", "HubUpdate", "HubDataRequest", "ReportShareCreate"):
        assert "purpose" not in schemas[name]["properties"]
        assert "inherited_private" not in schemas[name]["properties"]
    for name in ("HubOut", "HubSummaryOut"):
        assert "inherited_private" in schemas[name]["required"]


async def test_panel_unlink_retains_private_document_ancestry(client):
    import datetime

    from sqlalchemy import update

    from app.models.lab import LabPanel
    from app.models.measurement import ObservationSource
    from app.security.principal import Principal
    from app.services.lab import PanelContent, create_panel, decrypt_panel, update_panel
    from tests.device_transport import open_family_cipher

    case = await make_private_case(client, kind="documents", state="private")
    async with case.session() as session:
        # A real panel: latching it private re-seals its content, so it must be readable.
        created = await create_panel(
            session,
            family_id=case.family_id,
            member_id=case.member_id,
            principal=Principal.worker("test"),
            panel_type="custom",
            collected_on=datetime.date(2026, 11, 1),
            fasting=None,
            source=ObservationSource.manual,
            document_id=case.source.source_id,
            content=PanelContent("Synthetic panel", None, None),
            results=[],
        )
        panel_id = created.id
        await session.commit()
    async with case.session() as session:
        # A row from before the latch existed: linked to a private document, flag still off.
        await session.execute(
            update(LabPanel).where(LabPanel.id == panel_id).values(exclude_from_processing=False)
        )
        await session.commit()
    async with case.session() as session:
        panel = await session.get(LabPanel, panel_id)
        await update_panel(session, panel, principal=Principal.worker("test"), document_id=None)
        await session.commit()
    async with case.session() as session:
        panel = await session.get(LabPanel, panel_id)
        assert panel.document_id is None and panel.exclude_from_processing is True
        async with open_family_cipher(
            session, case.family_id, Principal.worker("test"), reason="read", for_write=False
        ) as cipher:
            assert decrypt_panel(cipher, panel).panel_name == "Synthetic panel"
    async with case.session() as session:
        assert not await policy.sources_eligible(
            session,
            family_id=case.family_id,
            sources=(policy.SourceRef("lab_panels", panel_id, case.member_id),),
            member_ids=frozenset({case.member_id}),
            purpose="public_share",
        )
