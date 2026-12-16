"""Current stored creator policy governs capability and scheduled execution seams."""

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select

from app import db
from app.models.document import DocumentShareLink
from app.models.family import Family, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.intake import IntakeLink, IntakeSubmission
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.user import User
from app.services import intake, report_schedule, report_share, share_link
from app.services.hubs.share import build_hub_share
from tests.capability_client import (
    document_content,
    document_meta,
    intake_catalog,
    intake_meta,
    intake_submit,
    report_content,
    report_meta,
)
from tests.capability_helpers import link_token
from tests.edition import requires_hosted
from tests.policy_assertions import no_policy_effects
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    post_link,
)
from tests.target_policy_helpers import hosted_billing_on
from tests.test_share_links import _auth, _ctx, _upload
from tests.test_share_password_email import _schedule

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
    pytest.mark.usefixtures("enforced_mode"),
]


async def prepare_capability(client, kind, *, with_record=False):
    token, fid, mid = await _ctx(client, f"cap-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    sections = ["profile"]
    if with_record:
        # Profile fields are plaintext (no boundary is opened without encrypted input),
        # so a real read needs one encrypted record in scope.
        response = await client.post(
            f"/families/{fid}/records",
            json={"member_id": mid, "record_type": "condition", "title": "Asthma"},
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        sections.append("records")
    if kind == "document":
        did = await _upload(client, token, fid, mid)
        endpoint = f"documents/{did}/share-links"
    elif kind == "collection":
        response = await client.post(
            f"/families/{fid}/collections",
            data={"member_id": mid, "name": "Study", "document_type": "imaging"},
            files=[("files", ("scan.dcm", b"DICM" + b"0" * 64, "application/dicom"))],
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        endpoint = f"collections/{response.json()['id']}/share-links"
    else:
        endpoint = f"members/{mid}/{'intake' if kind == 'intake' else 'report'}-links"
    body = {"password_protect": True, "sections": sections}
    if kind == "hub":
        from tests.hub_helpers import enable_flag
        from tests.test_hub_share import make_hub

        await enable_flag("hub_builder")
        hub = await make_hub(
            client, token, fid, mid, [{"id": "note", "kind": "note", "text": "Note"}]
        )
        # A hub link shares only its hub, so it carries no ordinary sections.
        body = {"password_protect": True, "hub_ref": hub["id"]}
    response = await post_link(client, f"/families/{fid}/{endpoint}", body, _auth(token))
    assert response.status_code == 201, response.text
    created = response.json()
    model = (
        IntakeLink
        if kind == "intake"
        else DocumentShareLink
        if kind in ("document", "collection")
        else ProfileShareLink
    )
    feature = (
        None
        if kind == "intake"
        else "documents"
        if kind in ("document", "collection")
        else "condition_hubs"
        if kind == "hub"
        else "reports"
    )
    return dict(
        token=token,
        family_id=uuid.UUID(fid),
        member_id=uuid.UUID(mid),
        user_id=uid,
        id=uuid.UUID(created["id"]),
        raw=created["token"],
        password=created["password"],
        model=model,
        feature=feature,
        kind=kind,
    )


UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


async def _read(client, case, suffix: str, *, password: str | None = None):  # type: ignore[no-untyped-def]
    """The canonical handle read for a case (the /shared token URLs are retired): the
    link's metadata for ``"/meta"``, else its content (an intake's catalog)."""
    kind, raw = case["kind"], case["raw"]
    if kind == "intake":
        if suffix:
            return await intake_meta(client, raw)
        return await intake_catalog(client, raw, password=password)
    if kind in ("document", "collection"):
        if suffix:
            return await document_meta(client, raw)
        return await document_content(client, raw, password=password)
    if suffix:
        return await report_meta(client, raw)
    return await report_content(client, raw, password=password)


async def deny_capability(case, reason):
    async with db.SessionLocal() as session:
        if reason in {"flag_off", "country_off"}:
            row = await session.scalar(
                select(FeatureFlag).where(FeatureFlag.key == case["feature"])
            )
            if row is None:
                row = FeatureFlag(key=case["feature"], default_enabled=True)
                session.add(row)
            row.rules = (
                {"deny": {"families": [str(case["family_id"])]}}
                if reason == "flag_off"
                else {"deny": {"countries": ["US"]}}
            )
            if reason == "country_off":
                (await session.get(User, case["user_id"])).country = "US"
        elif reason == "departed_actor":
            await session.execute(
                delete(Membership).where(
                    Membership.family_id == case["family_id"], Membership.user_id == case["user_id"]
                )
            )
        elif reason == "demoted_actor":
            row = await session.scalar(
                select(Membership).where(
                    Membership.family_id == case["family_id"], Membership.user_id == case["user_id"]
                )
            )
            row.role = Role.member if case["kind"] == "intake" else Role.viewer
        elif reason == "inactive_actor":
            (await session.get(User, case["user_id"])).is_active = False
        elif reason == "unknown_actor":
            (await session.get(case["model"], case["id"])).created_by_user_id = None
        elif reason == "erasing_family":
            (
                await session.get(Family, case["family_id"])
            ).erasure_requested_at = datetime.datetime.now(datetime.UTC)
        elif reason == "foreign_family":
            other = Family(name="Unrelated")
            session.add(other)
            await session.flush()
            (await session.get(case["model"], case["id"])).family_id = other.id
        else:
            raise AssertionError(reason)
        await session.commit()


# A direct report caller gets the typed refusal; the adapters map it to the same
# 404 as an unknown link, so it is a refusal here too.
REFUSALS = (HTTPException, report_share.ReportUnavailableError)


def assert_refusal(error):
    if isinstance(error, HTTPException):
        assert error.status_code == 404


async def assert_refused(resolving):
    """A denied capability resolves like an unknown one: None, or the uniform 404 that
    ``require_link_servable`` raises before any effect."""
    try:
        resolved = await resolving
    except HTTPException as error:
        assert (error.status_code, error.detail) == (404, share_link.LINK_UNAVAILABLE)
    except report_share.ReportUnavailableError:
        pass
    else:
        assert resolved is None


@pytest.mark.parametrize(
    "kind,reason",
    [
        (kind, reason)
        for kind in ("report", "document", "collection", "hub", "intake")
        for reason in (
            "departed_actor",
            "demoted_actor",
            "inactive_actor",
            "unknown_actor",
            "erasing_family",
            "foreign_family",
        )
    ]
    + [
        (kind, reason)
        for kind in ("report", "document", "collection", "hub")
        for reason in ("flag_off", "country_off")
    ],
)
async def test_public_and_direct_capabilities_refuse_before_effects(
    client, monkeypatch, kind, reason
):
    case = await prepare_capability(client, kind)
    async with db.SessionLocal() as session:
        stale = await session.get(case["model"], case["id"])
        baseline = await session.scalar(select(func.count()).select_from(IntakeSubmission))
        await session.commit()
        await deny_capability(case, reason)
        with no_policy_effects(monkeypatch) as effects:
            for suffix in ("/meta", ""):
                response = await _read(client, case, suffix, password=case["password"])
                assert response.status_code == 404, response.text
                assert response.json() == UNAVAILABLE
                assert response.headers.get("cache-control") == "no-store"
            if kind == "intake":
                response = await intake_submit(
                    client, case["raw"], {"answers": {}}, password=case["password"]
                )
                assert response.status_code == 404, response.text
                resolver = intake.resolve_active_intake
            elif kind in ("document", "collection"):
                resolver = share_link.resolve_active
            else:
                resolver = report_share.resolve_active_report
            await assert_refused(resolver(session, case["raw"]))
            if kind != "intake":
                reader = (
                    share_link.read_through_link
                    if kind == "document"
                    else share_link.read_collection_through_link
                    if kind == "collection"
                    else report_share.build_report
                )
                with pytest.raises(REFUSALS) as failure:
                    await reader(session, stale)
                assert_refusal(failure.value)
                if kind == "hub":
                    with pytest.raises(REFUSALS) as direct_hub:
                        await build_hub_share(session, stale, principal=report_share.LINK_PRINCIPAL)
                    assert_refusal(direct_hub.value)
            effects.assert_zero()
        assert await session.scalar(select(func.count()).select_from(IntakeSubmission)) == baseline


@pytest.mark.parametrize(
    "kind,seed_hub_flag",
    [(kind, False) for kind in ("report", "document", "collection", "hub", "intake")]
    + [("hub", True)],
)
async def test_allowed_capability_reaches_real_read_or_submission(
    client, monkeypatch, kind, seed_hub_flag
):
    if seed_hub_flag:
        # The baseline migration seeds this row OFF on PostgreSQL; SQLite starts without it.
        async with db.SessionLocal() as session:
            row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
            if row is None:
                row = FeatureFlag(key="hub_builder")
                session.add(row)
            row.default_enabled, row.rules = False, {}
            await session.commit()
    case = await prepare_capability(client, kind, with_record=kind == "report")
    with no_policy_effects(monkeypatch) as effects:
        response = await _read(client, case, "", password=case["password"])
        assert response.status_code == 200, response.text
        if kind == "intake":
            response = await intake_submit(
                client, case["raw"], {"answers": {}}, password=case["password"]
            )
            assert response.status_code == 200, response.text
        assert effects.boundary_opens > 0
        assert effects.kms_unwraps > 0
    async with db.SessionLocal() as session:
        row = await session.get(case["model"], case["id"])
        assert (row.token_hash if kind == "intake" else row.token) == share_link.hash_token(
            case["raw"]
        )


@pytest.mark.parametrize("after_commit", [False, True])
@pytest.mark.parametrize("policy_cut", ["flag", pytest.param("plan", marks=requires_hosted)])
async def test_schedule_policy_pause_is_durable_and_unsent_link_is_retired(
    client, monkeypatch, after_commit, policy_cut
):
    token, fid, mid = await _ctx(client, f"schedule-{uuid.uuid4().hex}@example.com")
    created = await _schedule(client, token, fid, mid)
    sid = uuid.UUID(created["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        (await session.get(ReportSchedule, sid)).next_run_at = now - datetime.timedelta(days=1)
        await session.commit()

    async def deny():
        async with db.SessionLocal() as session:
            if policy_cut == "flag":
                session.add(FeatureFlag(key="reports", default_enabled=False, rules={}))
            else:
                from app.services.instance_settings import set_setting

                hosted_billing_on(monkeypatch)
                await set_setting(session, "billing", {"features_disabled": {"free": ["reports"]}})
            await session.commit()

    if not after_commit:
        await deny()
    async with db.SessionLocal() as session:
        commit = session.commit
        denied = False

        async def flip():
            nonlocal denied
            await commit()
            async with db.SessionLocal() as observer:
                minted = await observer.scalar(select(func.count()).select_from(ProfileShareLink))
            if after_commit and minted and not denied:
                denied = True
                await deny()

        monkeypatch.setattr(session, "commit", flip)
        with no_policy_effects(monkeypatch) as effects:
            assert await report_schedule.send_due_report_schedules(session, now=now) == 0
            effects.assert_zero()
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, sid)
        assert row.active is False and row.last_status == "policy_denied"
        assert report_schedule._aware(row.next_run_at) == now - datetime.timedelta(days=1)
        links = list((await session.scalars(select(ProfileShareLink))).all())
        assert len(links) == int(after_commit)
        assert all(link.revoked_at is not None for link in links)
        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "reports"))
        if policy_cut == "plan":
            from app.services.instance_settings import set_setting

            await set_setting(session, "billing", {"features_disabled": {"free": []}})
        await session.commit()
    # A new worker/session and re-enabled policy do not replay the paused occurrence.
    async with db.SessionLocal() as restarted:
        with no_policy_effects(monkeypatch) as effects:
            assert await report_schedule.send_due_report_schedules(restarted, now=now) == 0
            effects.assert_zero()
    resumed = await client.patch(
        f"/families/{fid}/report-schedules/{sid}", json={"active": True}, headers=_auth(token)
    )
    assert resumed.status_code == 200, resumed.text
    async with db.SessionLocal() as restarted:
        row = await restarted.get(ReportSchedule, sid)
        resumed_at = report_schedule._aware(row.next_run_at)
        assert resumed_at > now
        with no_policy_effects(monkeypatch) as effects:
            assert await report_schedule.send_due_report_schedules(restarted, now=now) == 0
            effects.assert_zero()
            assert await report_schedule.send_due_report_schedules(restarted, now=resumed_at) == 1
            assert effects.email_sends == 1


@pytest.mark.parametrize("kind", ["weekly", "caregiver"])
@pytest.mark.parametrize(
    "cut",
    [
        "before_counts",
        "before_send",
        "caregiver_off",
        pytest.param("caregiver_plan_off", marks=requires_hosted),
        "allowed",
    ],
)
async def test_digest_rechecks_the_captured_owner(client, monkeypatch, kind, cut):
    from types import SimpleNamespace

    from app.models.schedule import CalendarEvent, EventStatus, EventType
    from app.services import caregiver, digest
    from app.worker import main as worker

    token, fid, mid = await _ctx(client, f"digest-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 10, 18 if kind == "weekly" else 19, 12, tzinfo=datetime.UTC)

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    async with db.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(fid))
        (await session.get(User, uid)).email_verified_at = now
        setattr(
            family, "digest_email_enabled" if kind == "weekly" else "caregiver_digest_enabled", True
        )
        session.add(
            CalendarEvent(
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(mid),
                event_type=EventType.appointment,
                scheduled_for=now.date() - datetime.timedelta(days=2),
                status=EventStatus.scheduled,
                title_ciphertext=b"",
            )
        )
        await session.commit()
    original = digest.digest_counts if kind == "weekly" else caregiver.members_needing_attention
    calls = []

    async def count(session, family_id, today, **kwargs):
        calls.append("count")
        result = await original(session, family_id, today, **kwargs)
        if cut == "before_send":
            async with db.SessionLocal() as other:
                await other.execute(
                    delete(Membership).where(
                        Membership.user_id == uid, Membership.family_id == uuid.UUID(fid)
                    )
                )
                await other.commit()
        return result

    monkeypatch.setattr(
        digest if kind == "weekly" else caregiver,
        "digest_counts" if kind == "weekly" else "members_needing_attention",
        count,
    )
    sent = []

    async def send(*args, **kwargs):
        # Like the real send_email, the dispatch guard decides at send time.
        async with kwargs["egress_guard"]() as allowed:
            if not allowed:
                return "suppressed"
            sent.append(args)
            return "sent"

    monkeypatch.setattr(worker, "send_email", send)
    if cut == "before_counts":
        async with db.SessionLocal() as session:
            row = await session.scalar(
                select(Membership).where(
                    Membership.user_id == uid, Membership.family_id == uuid.UUID(fid)
                )
            )
            row.role = Role.member
            await session.commit()
    if cut == "caregiver_off":
        async with db.SessionLocal() as session:
            session.add(FeatureFlag(key="caregiver", default_enabled=False, rules={}))
            await session.commit()
    elif cut == "caregiver_plan_off":
        from app.services.instance_settings import set_setting

        hosted_billing_on(monkeypatch)
        async with db.SessionLocal() as session:
            await set_setting(session, "billing", {"features_disabled": {"free": ["caregiver"]}})
            await session.commit()
    result = await (worker.weekly_digest({}) if kind == "weekly" else worker.caregiver_digest({}))
    feature_off = cut in {"caregiver_off", "caregiver_plan_off"}
    allowed = cut == "allowed" or (feature_off and kind == "weekly")
    assert result == int(allowed)
    assert len(sent) == int(allowed)
    # The scan counts once; an allowed send recounts under the dispatch guard's locks. A
    # departed owner is refused by the guard before it counts.
    assert calls == (
        []
        if cut == "before_counts" or (feature_off and kind == "caregiver")
        else ["count", "count"]
        if allowed
        else ["count"]
    )


@pytest.mark.parametrize("reason", ["flag_off", "departed_actor", "demoted_actor"])
async def test_delayed_breakglass_release_rechecks_stored_grant_creator(
    client, monkeypatch, reason
):
    from app.models.breakglass import BreakGlassRequest
    from app.services import breakglass
    from tests.test_breakglass import _setup
    from tests.test_breakglass_release import _grant, _request

    token, fid, mid, grantee, _, connection = await _setup(client, uuid.uuid4().hex)
    await _grant(client, token, fid, mid, connection, delay_hours=0)
    request_id = await _request(client, grantee, connection, mid)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    case = dict(feature="reports", family_id=uuid.UUID(fid), user_id=uid, kind="report")
    await deny_capability(case, reason)
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(request_id))
        with no_policy_effects(monkeypatch) as effects:
            resolved, raw = await breakglass.resolve_request(session, req=req)
            assert raw is None
            assert resolved.status == "cancelled"
            effects.assert_zero()
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(ProfileShareLink)) == 0


@requires_hosted
@pytest.mark.parametrize("kind", ["report", "document", "collection", "hub"])
async def test_capability_plan_off_and_cleanup_remain_available(client, monkeypatch, kind):

    from app.services.instance_settings import set_setting

    case = await prepare_capability(client, kind)
    hosted_billing_on(monkeypatch)
    async with db.SessionLocal() as session:
        await set_setting(session, "billing", {"features_disabled": {"free": [case["feature"]]}})
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await _read(client, case, "/meta")
        assert response.status_code == 404, response.text
        effects.assert_zero()
    fid = case["family_id"]
    overview = await client.get(f"/families/{fid}/shares/overview", headers=_auth(case["token"]))
    assert overview.status_code == 200, overview.text
    endpoint = "document-share-links" if kind in ("document", "collection") else "report-links"
    response = await client.delete(
        f"/families/{fid}/{endpoint}/{case['id']}", headers=_auth(case["token"])
    )
    assert response.status_code == 204, response.text


@pytest.mark.parametrize("kind", ["report", "document", "collection", "hub", "intake"])
async def test_direct_capability_mint_rechecks_creator(client, monkeypatch, kind):
    from app.models.document import Document, DocumentCollection
    from app.security.principal import Principal

    case = await prepare_capability(client, kind)
    await deny_capability(case, "demoted_actor")
    async with db.SessionLocal() as session:
        existing = await session.get(case["model"], case["id"])
        before = await session.scalar(select(func.count()).select_from(case["model"]))
        kwargs = dict(
            expires_in_days=7,
            created_by_user_id=case["user_id"],
            principal=Principal.worker("not-a-grant"),
        )
        if kind in ("document", "collection"):
            kwargs["document" if kind == "document" else "collection"] = await session.get(
                Document if kind == "document" else DocumentCollection,
                existing.document_id if kind == "document" else existing.collection_id,
            )
            mint = share_link.create_link
        else:
            kwargs.update(family_id=case["family_id"], member_id=case["member_id"])
            mint = intake.mint_intake_link if kind == "intake" else report_share.create_report_link
            if kind != "intake":
                kwargs["sections"] = ["profile"]
                kwargs["hub_ref"] = existing.hub_ref
        with no_policy_effects(monkeypatch) as effects:
            with pytest.raises(HTTPException) as failed:
                await mint(session, **kwargs)
            assert failed.value.status_code == 404
            effects.assert_zero()
        assert await session.scalar(select(func.count()).select_from(case["model"])) == before
        if kind in ("document", "collection"):
            endpoint = (
                f"documents/{existing.document_id}/share-links"
                if kind == "document"
                else f"collections/{existing.collection_id}/share-links"
            )
        else:
            endpoint = (
                f"members/{case['member_id']}/{'intake' if kind == 'intake' else 'report'}-links"
            )
        body = {"hub_ref": existing.hub_ref} if kind == "hub" else {}
        with no_policy_effects(monkeypatch) as effects:
            response = await post_link(
                client, f"/families/{case['family_id']}/{endpoint}", body, _auth(case["token"])
            )
            assert response.status_code == 404, response.text
            effects.assert_zero()


async def test_direct_public_submission_requires_a_live_stored_link(client, monkeypatch):
    case = await prepare_capability(client, "intake")
    async with db.SessionLocal() as session:
        stale = await session.get(IntakeLink, case["id"])
        await session.commit()
        await deny_capability(case, "demoted_actor")
        # The public admission refuses a link whose creator was demoted, before
        # any effect.
        with no_policy_effects(monkeypatch) as effects:
            with pytest.raises(HTTPException) as failed:
                await intake.submit_intake_link(
                    session,
                    link_id=stale.id,
                    family_id=case["family_id"],
                    expected_password_hash=stale.password_hash,
                    answers={},
                    principal=intake.INTAKE_LINK_PRINCIPAL,
                )
            assert failed.value.status_code == 404
            effects.assert_zero()
        assert await session.scalar(select(func.count()).select_from(IntakeSubmission)) == 0


@pytest.mark.parametrize("feature", ["reports", "documents", "condition_hubs"])
async def test_stored_family_not_another_allowed_membership_selects_policy(
    client, monkeypatch, feature
):
    from app.services.feature_flags import resolve_target_flags

    kind = {"reports": "report", "documents": "document", "condition_hubs": "hub"}[feature]
    case = await prepare_capability(client, kind)
    async with db.SessionLocal() as session:
        other = Family(name="Other allowed family")
        session.add(other)
        await session.flush()
        session.add(Membership(family_id=other.id, user_id=case["user_id"], role=Role.owner))
        row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == feature))
        if row is None:
            row = FeatureFlag(key=feature)
            session.add(row)
        row.default_enabled = False
        row.rules = {"allow": {"families": [str(other.id)]}}
        await session.commit()
        assert (await resolve_target_flags(session, user_id=case["user_id"], family_id=other.id))[
            feature
        ] is True
    with no_policy_effects(monkeypatch) as effects:
        response = await _read(client, case, "/meta")
        assert response.status_code == 404, response.text
        effects.assert_zero()


@pytest.mark.parametrize("reason", ["grant_off", "owner_demoted", "connection_ended"])
async def test_released_bridge_retains_current_grant_authority(client, monkeypatch, reason):
    from app.models.breakglass import BreakGlassGrant
    from app.models.connection import ConnectionStatus, UnitConnection
    from tests.test_breakglass_release import _released

    released = await _released(client, uuid.uuid4().hex, include_private=True)
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(released["grant_id"]))
        if reason == "grant_off":
            grant.active = False
        elif reason == "owner_demoted":
            membership = await session.scalar(
                select(Membership).where(
                    Membership.user_id == grant.created_by_user_id,
                    Membership.family_id == grant.family_id,
                )
            )
            membership.role = Role.member
        else:
            (
                await session.get(UnitConnection, grant.connection_id)
            ).status = ConnectionStatus.revoked
        await session.commit()
    raw = link_token(released["url"])
    with no_policy_effects(monkeypatch) as effects:
        for suffix in ("/meta", ""):
            response = await _read(client, {"kind": "report", "raw": raw}, suffix)
            assert response.status_code == 404, response.text
            assert response.headers["cache-control"] == "no-store"
        effects.assert_zero()


async def test_report_mint_denial_precedes_hub_decrypt(client, monkeypatch):
    case = await prepare_capability(client, "hub")
    async with db.SessionLocal() as session:
        hub_ref = (await session.get(ProfileShareLink, case["id"])).hub_ref
    await deny_capability(case, "flag_off")
    with no_policy_effects(monkeypatch) as effects:
        response = await mint_report_link(
            client, case["family_id"], case["member_id"], {"hub_ref": hub_ref}, _auth(case["token"])
        )
        assert response.status_code == 404, response.text
        effects.assert_zero()


@pytest.mark.parametrize("action", ["create", "password", "resume"])
async def test_schedule_admission_off_precedes_hash_or_reservation(client, monkeypatch, action):
    from app.api import reports

    token, fid, mid = await _ctx(client, f"admission-{uuid.uuid4().hex}@example.com")
    created = await _schedule(client, token, fid, mid)
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="reports", default_enabled=False, rules={}))
        await session.commit()
    calls = []
    # Schedule passwords are hashed through the admitted async share-password lane.
    original_hash = reports.hash_share_password_async
    original_reserve = reports.reserve

    async def hashed(*args, **kwargs):
        calls.append("hash")
        return await original_hash(*args, **kwargs)

    async def reserved(*args, **kwargs):
        calls.append("reserve")
        return await original_reserve(*args, **kwargs)

    monkeypatch.setattr(reports, "hash_share_password_async", hashed)
    monkeypatch.setattr(reports, "reserve", reserved)
    path = f"/families/{fid}/report-schedules"
    if action == "create":
        response = await client.post(
            path,
            json={
                "template_id": created["template_id"],
                "recipient_email": "clinician@example.com",
                "cadence": "weekly",
                "shows_password": True,
            },
            headers=_auth(token),
        )
    elif action == "password":
        response = await client.post(f"{path}/{created['id']}/password", headers=_auth(token))
    else:
        response = await client.patch(
            f"{path}/{created['id']}", json={"active": True}, headers=_auth(token)
        )
    assert response.status_code == 404, response.text
    assert calls == []
    assert (await client.get(path, headers=_auth(token))).status_code == 200
    assert (
        await client.patch(f"{path}/{created['id']}", json={"active": False}, headers=_auth(token))
    ).status_code == 200
    assert (await client.delete(f"{path}/{created['id']}", headers=_auth(token))).status_code == 204


@pytest.mark.parametrize("kind", ["report", "document", "collection", "intake"])
async def test_new_capability_is_retired_if_policy_changes_before_mail(client, monkeypatch, kind):
    from sqlalchemy.ext.asyncio import AsyncSession

    case = await prepare_capability(client, kind)
    async with db.SessionLocal() as session:
        row = await session.get(case["model"], case["id"])
        endpoint = (
            f"documents/{row.document_id}/share-links"
            if kind == "document"
            else f"collections/{row.collection_id}/share-links"
            if kind == "collection"
            else f"members/{case['member_id']}/{'intake' if kind == 'intake' else 'report'}-links"
        )
    commit = AsyncSession.commit
    flipped = False

    async def flip(session):
        nonlocal flipped
        minted = any(
            isinstance(row, case["model"])
            and row.family_id == case["family_id"]
            and row.id != case["id"]
            for row in list(session.identity_map.values()) + list(session.new)
        )
        await commit(session)
        if minted and not flipped:
            flipped = True
            await deny_capability(case, "departed_actor" if kind == "intake" else "flag_off")

    monkeypatch.setattr(AsyncSession, "commit", flip)
    with no_policy_effects(monkeypatch) as effects:
        response = await post_link(
            client,
            f"/families/{case['family_id']}/{endpoint}",
            {"recipient_email": "recipient@example.com", "password_protect": True},
            _auth(case["token"]),
        )
        assert flipped
        assert response.status_code == 404, response.text
        # The mint generated and hashed its password before its commit flipped the policy;
        # nothing after the flip (mail body, send, decrypt) may run.
        assert (effects.tokens, effects.password_work) == (1, 1)
        effects.tokens = effects.password_work = 0
        effects.assert_zero()
    async with db.SessionLocal() as session:
        newly_minted = await session.scalar(
            select(case["model"]).where(
                case["model"].family_id == case["family_id"], case["model"].id != case["id"]
            )
        )
        assert newly_minted is not None and newly_minted.revoked_at is not None


@pytest.mark.parametrize(
    "reason", ["departed_actor", "demoted_actor", "inactive_actor", "unknown_actor"]
)
async def test_schedule_current_creator_denial_precedes_all_effects(client, monkeypatch, reason):
    token, fid, mid = await _ctx(client, f"schedule-actor-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    created = await _schedule(client, token, fid, mid)
    sid = uuid.UUID(created["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        (await session.get(ReportSchedule, sid)).next_run_at = now - datetime.timedelta(days=1)
        await session.commit()
    await deny_capability(
        dict(family_id=uuid.UUID(fid), user_id=uid, model=ReportSchedule, id=sid, kind="report"),
        reason,
    )
    async with db.SessionLocal() as session:
        with no_policy_effects(monkeypatch) as effects:
            assert await report_schedule.send_due_report_schedules(session, now=now) == 0
            effects.assert_zero()
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, sid)
        assert row.active is False and row.last_status == "policy_denied"
        assert report_schedule._aware(row.next_run_at) == now - datetime.timedelta(days=1)
        assert await session.scalar(select(func.count()).select_from(ProfileShareLink)) == 0


@pytest.mark.parametrize("kind", ["report", "document", "collection", "hub", "intake"])
async def test_restored_pre_revocation_link_cannot_restore_departed_creator(
    client, monkeypatch, kind
):
    case = await prepare_capability(client, kind)
    async with db.SessionLocal() as session:
        row = await session.get(case["model"], case["id"])
        row.revoked_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    await deny_capability(case, "departed_actor")
    # Reintroduce the pre-revocation capability metadata, as an older archive may.
    async with db.SessionLocal() as session:
        row = await session.get(case["model"], case["id"])
        row.revoked_at = None
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await _read(client, case, "", password=case["password"])
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"
        effects.assert_zero()


@pytest.mark.parametrize("kind", ["report", "document", "intake"])
async def test_capability_discovery_does_not_flush_stale_rows(client, kind):
    case = await prepare_capability(client, kind)
    attr = "use_count" if kind == "intake" else "access_count"
    resolver = (
        intake.resolve_active_intake
        if kind == "intake"
        else share_link.resolve_active
        if kind == "document"
        else report_share.resolve_active_report
    )
    async with db.SessionLocal() as session:
        row = await session.get(case["model"], case["id"])
        setattr(row, attr, 777)
        if kind == "intake":
            current = await resolver(session, case["raw"])
            assert current is not None
            assert getattr(current, attr) == 0
            await session.commit()
        else:
            # Report and document resolvers freeze the family set first, and that lock
            # refuses a session holding pending writes rather than flush them.
            with pytest.raises(HTTPException) as refused:
                await resolver(session, case["raw"])
            assert refused.value.status_code == 409
            await session.rollback()
    async with db.SessionLocal() as observer:
        assert getattr(await observer.get(case["model"], case["id"]), attr) == 0


@pytest.mark.parametrize("operation", ["create", "retry", "password"])
@pytest.mark.parametrize("cut_during_hash", [False, True])
async def test_schedule_password_preparation_precedes_family_lock_and_rechecks_policy(
    client, monkeypatch, operation, cut_during_hash
):
    from app.api import reports

    token, fid, mid = await _ctx(client, f"schedule-kdf-{uuid.uuid4().hex}@example.com")
    created = await _schedule(client, token, fid, mid, key="schedule-kdf-fixture-0001")
    locked = False
    hashed = False
    lock, hash_password, reserve = (
        reports.acquire_family_crypto_lock,
        reports.hash_share_password_async,
        reports.reserve,
    )
    reservations = []

    async def freeze(*args, **kwargs):
        nonlocal locked
        assert hashed, "password preparation must finish before the family lock"
        locked = True
        return await lock(*args, **kwargs)

    async def prepare(*args, **kwargs):
        nonlocal hashed
        assert not locked
        value = await hash_password(*args, **kwargs)
        hashed = True
        if cut_during_hash:
            async with db.SessionLocal() as session:
                session.add(FeatureFlag(key="reports", default_enabled=False, rules={}))
                await session.commit()
        return value

    async def reserved(*args, **kwargs):
        reservations.append(True)
        return await reserve(*args, **kwargs)

    monkeypatch.setattr(reports, "acquire_family_crypto_lock", freeze)
    monkeypatch.setattr(reports, "hash_share_password_async", prepare)
    monkeypatch.setattr(reports, "reserve", reserved)
    path = f"/families/{fid}/report-schedules"
    if operation == "password":
        response = await client.post(f"{path}/{created['id']}/password", headers=_auth(token))
    else:
        response = await client.post(
            path,
            json={
                "template_id": created["template_id"],
                "recipient_email": "clinician@example.com",
                "cadence": "weekly",
                "shows_password": True,
            },
            headers={
                **_auth(token),
                "Idempotency-Key": "schedule-kdf-fixture-0001"
                if operation == "retry"
                else "schedule-kdf-new-0001",
            },
        )
    assert hashed and locked
    assert response.status_code == (
        404 if cut_during_hash else 200 if operation == "password" else 201
    ), response.text
    if cut_during_hash:
        assert reservations == []
        async with db.SessionLocal() as session:
            rows = list(await session.scalars(select(ReportSchedule)))
            assert len(rows) == 1 and rows[0].id == uuid.UUID(created["id"])
            assert share_link.check_share_password(rows[0].password_hash, created["password"])
