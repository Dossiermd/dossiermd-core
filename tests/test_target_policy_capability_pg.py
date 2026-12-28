"""Real PostgreSQL blocking witnesses for stored capability creator cuts."""

import asyncio
import datetime
import sys
import uuid
from contextvars import ContextVar

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text, update

from app import db, deps
from app.main import app
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.instance_setting import InstanceSetting
from app.models.intake import IntakeSubmission
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.user import User
from app.security import locks
from app.security.principal import Principal
from app.services import private_egress, report_schedule, share_link
from tests.capability_client import HANDLE, open_capability
from tests.edition import requires_hosted
from tests.policy_assertions import no_policy_effects
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)
from tests.target_policy_helpers import hosted_billing_on
from tests.test_share_links import _auth, _ctx
from tests.test_share_password_email import _schedule
from tests.test_target_policy_capabilities import prepare_capability

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.security_foundation,
    pytest.mark.asyncio,
    # A reviewed mint needs an enforced session.
    pytest.mark.usefixtures("enforced_mode", "hub_copies"),
]
_current_name = ContextVar("capability_participant", default=None)
_current_session = ContextVar("capability_session", default=None)


@pytest_asyncio.fixture(autouse=True)
async def restore_operator_policy(pg_client):
    # pg_client retains migrated data between cases. Restore the shared operator
    # rows even on failure; a committed reports OFF must not poison the next race.
    snapshots = []
    async with db.SessionLocal() as session:
        for model, key in (
            (FeatureFlag, "hub_builder"),
            (FeatureFlag, "reports"),
            (InstanceSetting, "billing"),
        ):
            row = await session.scalar(select(model).where(model.key == key))
            snapshots.append(
                (
                    model,
                    key,
                    None
                    if row is None
                    else {
                        column.name: getattr(row, column.name) for column in model.__table__.columns
                    },
                )
            )
    try:
        yield
    finally:
        async with db.SessionLocal() as session:
            for model, key, values in snapshots:
                if values is None:
                    await session.execute(delete(model).where(model.key == key))
                else:
                    await session.merge(model(**values))
            await session.commit()


async def race_creator_cut(
    pg_race, pg_client, monkeypatch, *, case, invoke, revoke_first, mutation
):
    fid = case["family_id"]
    winner, loser = ("mutation", "operation") if revoke_first else ("operation", "mutation")
    checkpoint = pg_race.checkpoint("capability-family-held")
    checkpoint.start.set()
    arriving = asyncio.Event()
    pids = {}
    original = locks.acquire_family_crypto_lock
    original_egress = private_egress.lock_source_egress_families

    async def around(session, family_id, call):
        name = _current_name.get()
        if name and family_id == fid:
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            if name == loser:
                arriving.set()
        result = await call()
        if name == winner and family_id == fid and not checkpoint.arrived.is_set():
            await checkpoint.pause()
        return result

    async def locked(session, family_id, **kwargs):
        return await around(session, family_id, lambda: original(session, family_id, **kwargs))

    async def locked_egress(session, *args, **kwargs):
        # The public readers and the schedule dispatcher freeze the family through the
        # source-egress fence, which takes the same advisory lock.
        return await around(
            session,
            kwargs.get("family_id"),
            lambda: original_egress(session, *args, **kwargs),
        )

    monkeypatch.setattr(share_link, "acquire_family_crypto_lock", locked)
    monkeypatch.setattr(report_schedule, "acquire_family_crypto_lock", locked)
    monkeypatch.setattr(deps, "acquire_family_crypto_lock", locked)
    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "lock_source_egress_families", None) is original_egress
        ):
            monkeypatch.setattr(module, "lock_source_egress_families", locked_egress)

    async def session_override():
        session = _current_session.get()
        assert session is not None
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setitem(app.dependency_overrides, db.get_session, session_override)
    result = None

    async def participant(name):
        nonlocal result
        if name == loser:
            await checkpoint.arrived.wait()
        async with pg_race.participant(name) as node:
            scope = _current_name.set(name)
            session_scope = _current_session.set(node.session)
            try:
                if name == "mutation":
                    user = await node.session.get(User, case["user_id"])
                    current = deps.CurrentUser(user=user, principal=Principal.user(str(user.id)))
                    await deps.require_locked_family_access(fid, current, node.session)
                    await deps.require_family_admin(fid, current, node.session)
                    membership = await node.session.scalar(
                        select(Membership).where(
                            Membership.family_id == fid, Membership.user_id == case["user_id"]
                        )
                    )
                    if mutation == "departure":
                        await node.session.delete(membership)
                    else:
                        membership.role = Role.member if case["kind"] == "intake" else Role.viewer
                    await node.session.commit()
                else:
                    result = await invoke(node.session)
            finally:
                _current_session.reset(session_scope)
                _current_name.reset(scope)

    async def witness():
        await checkpoint.arrived.wait()
        await arriving.wait()
        assert pids[loser] != pids[winner]
        await pg_race.assert_blocked(pids[loser], pids[winner])
        checkpoint.release.set()

    with no_policy_effects(monkeypatch) as effects:
        await pg_race.run(lambda: participant(winner), lambda: participant(loser), witness)
        if revoke_first:
            effects.assert_zero()
    return result


@pytest.mark.parametrize(
    "kind,entry",
    [
        ("report", "meta"),
        ("report", "read"),
        ("document", "meta"),
        ("document", "read"),
        ("collection", "meta"),
        ("collection", "read"),
        ("hub", "meta"),
        ("hub", "read"),
        ("intake", "meta"),
        ("intake", "form"),
        ("intake", "submit"),
    ],
)
@pytest.mark.parametrize("revoke_first", [True, False], ids=["revocation-first", "operation-first"])
@pytest.mark.parametrize("mutation", ["departure", "demotion"])
async def test_capability_policy_serializes_with_creator_change(
    pg_race, pg_client, monkeypatch, kind, entry, revoke_first, mutation
):
    case = await prepare_capability(pg_client, kind)
    # The reader opens the link before the race (the open never consumes it) and
    # acts with the handle inside it, so the race is between the creator cut and the action.
    purpose = {"hub": "report", "collection": "document"}.get(kind, kind)
    opened = await open_capability(pg_client, purpose, case["raw"])
    assert opened.status_code == 200, opened.text
    action = {
        "meta": "meta",
        "read": "content",
        "form": "catalog",
        "submit": "submit",
    }[entry]
    body = (
        {"answers": {}}
        if entry == "submit"
        else {"download": False}
        if purpose == "document" and entry == "read"
        else {}
    )

    async def invoke(session):
        return await pg_client.post(
            f"/capabilities/{purpose}/{action}",
            json=body,
            headers={HANDLE: opened.json()["handle"], "X-Share-Password": case["password"]},
        )

    response = await race_creator_cut(
        pg_race,
        pg_client,
        monkeypatch,
        case=case,
        invoke=invoke,
        revoke_first=revoke_first,
        mutation=mutation,
    )
    if revoke_first:
        assert response.status_code == 404, response.text
    else:
        # A password-protected link releases the family lock for its KDF and then resolves the
        # live link again, so a cut that was queued behind the operation may land in
        # that gap: the reader then answers the uniform 404. Either way the effects must agree
        # with the answer; only the revocation-first order must never serve.
        assert response.status_code in (200, 404), response.text
    served = response.status_code == 200
    async with pg_race.observer() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(IntakeSubmission)
            .where(IntakeSubmission.family_id == case["family_id"])
        )
        assert count == int(entry == "submit" and served)
        row = await session.get(case["model"], case["id"])
        assert (row.token_hash if kind == "intake" else row.token) == share_link.hash_token(
            case["raw"]
        )
        if revoke_first:
            assert (row.use_count if kind == "intake" else row.access_count) == 0


@pytest.mark.parametrize("revoke_first", [True, False], ids=["revocation-first", "operation-first"])
@pytest.mark.parametrize("mutation", ["departure", "demotion"])
async def test_schedule_policy_serializes_with_creator_change(
    pg_race, pg_client, monkeypatch, revoke_first, mutation
):
    token, fid, mid = await _ctx(pg_client, f"schedule-race-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    created = await _schedule(pg_client, token, fid, mid)
    sid = uuid.UUID(created["id"])
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        # The database keeps other tests' due schedules, which this run would send too.
        await session.execute(
            update(ReportSchedule).where(ReportSchedule.id != sid).values(active=False)
        )
        (await session.get(ReportSchedule, sid)).next_run_at = now - datetime.timedelta(days=1)
        await session.commit()
    sent = []

    async def mail(**kwargs):
        sent.append(kwargs)
        return True

    monkeypatch.setattr(report_schedule, "send_link_email", mail)

    async def invoke(session):
        return await report_schedule.send_due_report_schedules(session, now=now)

    case = dict(family_id=uuid.UUID(fid), user_id=uid, kind="report")
    result = await race_creator_cut(
        pg_race,
        pg_client,
        monkeypatch,
        case=case,
        invoke=invoke,
        revoke_first=revoke_first,
        mutation=mutation,
    )
    assert result == len(sent)
    if revoke_first:
        assert result == 0
    # The schedule commits its intent and rechecks before dispatch. A waiting cut
    # can win that second transaction even after an authorized mint.
    async with pg_race.observer() as session:
        row = await session.get(ReportSchedule, sid)
        links = list(
            (
                await session.scalars(
                    select(ProfileShareLink).where(ProfileShareLink.family_id == uuid.UUID(fid))
                )
            ).all()
        )
        if result == 0:
            assert row.active is False and row.last_status == "policy_denied"
            assert all(link.revoked_at is not None for link in links)
        if revoke_first:
            assert links == []


@pytest.mark.parametrize("cut", ["flag", pytest.param("plan", marks=requires_hosted)])
async def test_schedule_committed_operator_policy_wins_dispatch_recheck(
    pg_race, pg_client, monkeypatch, cut
):
    """Operator writes commit independently; they do not claim a family lock."""

    from app.services.instance_settings import set_setting

    token, fid, mid = await _ctx(pg_client, f"schedule-policy-{uuid.uuid4().hex}@example.com")
    created = await _schedule(pg_client, token, fid, mid)
    sid, family_id = uuid.UUID(created["id"]), uuid.UUID(fid)
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        (await session.get(ReportSchedule, sid)).next_run_at = now - datetime.timedelta(days=1)
        await session.commit()
    if cut == "plan":
        hosted_billing_on(monkeypatch)
    checkpoint = pg_race.checkpoint("schedule-mint-committed")
    checkpoint.start.set()
    pids = {}

    async def operation():
        async with pg_race.participant("schedule") as node:
            pids["schedule"] = await node.session.scalar(text("SELECT pg_backend_pid()"))
            commit = node.session.commit
            parked = False

            async def mint_commit():
                nonlocal parked
                await commit()
                if parked:
                    return
                async with pg_race.observer() as observer:
                    minted = await observer.scalar(
                        select(func.count())
                        .select_from(ProfileShareLink)
                        .where(ProfileShareLink.family_id == family_id)
                    )
                if minted:
                    parked = True
                    await checkpoint.pause()

            monkeypatch.setattr(node.session, "commit", mint_commit)
            assert await report_schedule.send_due_report_schedules(node.session, now=now) == 0

    async def operator():
        await checkpoint.arrived.wait()
        async with pg_race.participant("operator") as node:
            pids["operator"] = await node.session.scalar(text("SELECT pg_backend_pid()"))
            assert pids["operator"] != pids["schedule"]
            if cut == "flag":
                flag = await node.session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "reports")
                )
                if flag is None:
                    flag = FeatureFlag(key="reports")
                    node.session.add(flag)
                flag.default_enabled, flag.rules = False, {}
            else:
                await set_setting(
                    node.session, "billing", {"features_disabled": {"free": ["reports"]}}
                )
            await node.session.commit()
        checkpoint.release.set()

    with no_policy_effects(monkeypatch) as effects:
        await pg_race.run(operation, operator)
        effects.assert_zero()
    async with pg_race.observer() as session:
        row = await session.get(ReportSchedule, sid)
        assert row.active is False and row.last_status == "policy_denied"
        assert report_schedule._aware(row.next_run_at) == now - datetime.timedelta(days=1)
        links = list(
            await session.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == family_id)
            )
        )
        assert len(links) == 1 and links[0].revoked_at is not None
