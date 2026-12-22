"""Digest classification and locks stay proportional to the contributing source set."""

import ast
import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models.family import Family, FamilyMember
from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification
from app.models.supplement import Supplement, SupplementIntake
from app.services import private_egress
from app.services.digest import DigestCounts, digest_counts
from app.worker import main as worker
from tests.private_egress_helpers import prepare_digest_dispatch_case, source_row
from tests.source_roots import python_sources

TODAY = datetime.date(2026, 11, 1)


def test_every_constructed_notification_kind_has_an_explicit_processing_policy():
    trees = [(path, ast.parse(path.read_text())) for path, _ in python_sources(Path("."))]
    calls = [
        (path, tree, node)
        for path, tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    ]

    def values(expr, path, tree, owner=None):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return {expr.value}
        if isinstance(expr, ast.IfExp):
            return values(expr.body, path, tree) | values(expr.orelse, path, tree)
        if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Name):
            # `kind = BELL_KINDS[notice.kind]`: every value of a module-level constant table.
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    table, targets = node.value, node.targets
                elif isinstance(node, ast.AnnAssign):
                    table, targets = node.value, [node.target]
                else:
                    continue
                if isinstance(table, ast.Dict) and any(
                    isinstance(t, ast.Name) and t.id == expr.value.id for t in targets
                ):
                    found = set()
                    for item in table.values:
                        found |= values(item, path, tree)
                    return found
        if isinstance(expr, ast.Name):
            if owner is not None:
                # A local `kind = <expr>` inside the constructing function classifies itself.
                for node in ast.walk(owner):
                    if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == expr.id for t in node.targets
                    ):
                        return values(node.value, path, tree)
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == expr.id for target in node.targets
                ):
                    return values(node.value, path, tree)
            if expr.id == "kind" and owner is not None:
                found = set()
                for caller_path, caller_tree, call in calls:
                    if isinstance(call.func, ast.Name) and call.func.id == owner.name:
                        argument = next(k.value for k in call.keywords if k.arg == "kind")
                        found.update(values(argument, caller_path, caller_tree))
                assert found, (path, owner.name)
                return found
        pytest.fail(f"Unclassified notification kind expression at {path}:{expr.lineno}")

    constructed = set()
    for path, tree, call in calls:
        if not isinstance(call.func, ast.Name) or call.func.id != "Notification":
            continue
        owner = next(
            (
                node
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and call in ast.walk(node)
            ),
            None,
        )
        expr = next((k.value for k in call.keywords if k.arg == "kind"), None)
        constructed.update({"reminder"} if expr is None else values(expr, path, tree, owner))
    classified = (
        set(private_egress._OPERATIONAL_NOTICES)
        | set(private_egress._NOTIFICATION_SOURCES)
        | set(getattr(private_egress, "_EXCLUDED_NOTICES", {}))
    )
    assert constructed <= classified, constructed - classified
    # Exclusions require a reviewable reason, not an accidental fall-through.
    assert all(private_egress._EXCLUDED_NOTICES.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["break_glass", "moved_out", "connection_accepted", "link_confirmed"]
)
async def test_operational_notice_alone_sends_weekly_digest(client, mail, monkeypatch, kind):
    case = await prepare_digest_dispatch_case(client, kind="weekly", mixed=False)
    async with db.SessionLocal() as session:
        await session.execute(delete(Notification).where(Notification.family_id == case.family_id))
        await session.execute(
            delete(CalendarEvent).where(CalendarEvent.family_id == case.family_id)
        )
        session.add(
            Notification(
                family_id=case.family_id, member_id=case.member_id, kind=kind, due_on=TODAY
            )
        )
        await session.commit()

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 1, 12, tzinfo=datetime.UTC)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    assert await worker.weekly_digest({}) == 1
    assert len(mail.sent) == 1
    assert "1 unread notification" in mail.sent[0]["text"]


@pytest.mark.asyncio
async def test_login_private_inbox_notices_do_not_enter_family_counts(db_session):
    family = Family(name="Unit")
    db_session.add(family)
    await db_session.flush()
    member = FamilyMember(family_id=family.id, display_name="Person")
    db_session.add(member)
    await db_session.flush()
    for kind in ("inbox", "inbox_held", "unknown_future_kind"):
        db_session.add(
            Notification(family_id=family.id, member_id=member.id, kind=kind, due_on=TODAY)
        )
    await db_session.flush()
    assert await digest_counts(db_session, family.id, TODAY) == DigestCounts(0, 0, 0)


@pytest.mark.asyncio
async def test_weekly_notification_dependencies_are_batched(
    client, mail, monkeypatch, record_property
):
    case = await prepare_digest_dispatch_case(client, kind="weekly", mixed=False)
    async with db.SessionLocal() as session:
        session.add_all(
            Notification(
                family_id=case.family_id,
                member_id=case.member_id,
                kind="reminder",
                event_id=case.source_id,
                due_on=TODAY,
            )
            for _ in range(100)
        )
        await session.commit()
        engine = session.bind.sync_engine

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 1, 12, tzinfo=datetime.UTC)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    statements = []

    def executed(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", executed)
    try:
        assert await worker.weekly_digest({}) == 1
    finally:
        event.remove(engine, "before_cursor_execute", executed)
    assert "101 unread notifications" in mail.sent[0]["text"]
    record_property("sql_statements", len(statements))
    assert len(statements) <= 100, len(statements)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zone,hour,day_offset",
    [
        (None, 12, 0),
        ("America/Los_Angeles", 1, -1),
        ("Asia/Kathmandu", 20, 1),
    ],
)
async def test_caregiver_locks_only_count_sources_and_adherence_window(
    client,
    mail,
    monkeypatch,
    zone,
    hour,
    day_offset,
):
    case = await prepare_digest_dispatch_case(
        client, kind="caregiver", mixed=False, source_kind="supplements"
    )
    irrelevant = set()
    local_day = case.today + datetime.timedelta(days=day_offset)
    async with db.SessionLocal() as session:
        if zone:
            from app.schemas import DoseSchedule, DoseSlot

            supplement = await session.get(Supplement, case.source_id)
            supplement.schedule = DoseSchedule(
                pattern="daily", tz=zone, slots=[DoseSlot(time="09:00")]
            ).model_dump(mode="json")
        for offset, status, event_type in (
            (1, EventStatus.scheduled, EventType.appointment),
            (-300, EventStatus.completed, EventType.appointment),
            (-1, EventStatus.scheduled, EventType.supplement),
        ):
            irrelevant.add(
                await source_row(
                    session,
                    "calendar_events",
                    case.family_id,
                    case.member_id,
                    scheduled_for=case.today + datetime.timedelta(days=offset),
                    status=status,
                    event_type=event_type,
                )
            )
        inactive = await source_row(
            session, "supplements", case.family_id, case.member_id, active=False
        )
        irrelevant.add(inactive)
        intakes = []
        for sid, offset in (
            (case.source_id, -28),
            (case.source_id, -27),
            (case.source_id, 0),
            (case.source_id, 1),
            (inactive, -1),
        ):
            row = SupplementIntake(
                family_id=case.family_id,
                member_id=case.member_id,
                supplement_id=sid,
                taken_on=local_day + datetime.timedelta(days=offset),
            )
            session.add(row)
            intakes.append(row)
        await session.commit()
        expected = {intakes[1].id, intakes[2].id}

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 2, hour, tzinfo=datetime.UTC)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    checked, locked_intakes = set(), set()
    eligible, execute = private_egress.processing_sources_eligible, AsyncSession.execute

    async def observed(session, **kwargs):
        checked.update(ref.source_id for ref in kwargs["sources"])
        return await eligible(session, **kwargs)

    async def executed(session, statement, *args, **kwargs):
        result = await execute(session, statement, *args, **kwargs)
        if getattr(statement, "_for_update_arg", None) is not None and list(
            statement.selected_columns
        ) == [SupplementIntake.id]:
            frozen = result.freeze()
            locked_intakes.update(frozen().scalars())
            return frozen()
        return result

    monkeypatch.setattr(private_egress, "processing_sources_eligible", observed)
    monkeypatch.setattr(AsyncSession, "execute", executed)
    assert await worker.caregiver_digest({}) == 1
    assert len(mail.sent) == 1
    assert not checked.intersection(irrelevant)
    assert locked_intakes == expected
