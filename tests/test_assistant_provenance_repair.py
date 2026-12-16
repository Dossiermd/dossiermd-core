"""Legacy assistant repair preserves opaque history without inventing authority."""

from __future__ import annotations

import datetime
import json
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.family import Family, FamilyMember
from app.models.instance_setting import InstanceSetting
from app.models.user import User
from app.services import authority_repair as repair

KEY = "authority_repair_assistant_v1"
PENDING = {"state": "pending", "stage": "threads", "cursor": None, "scanned": 0, "invalidated": 0}


def _assert_schema(connection):
    inspector = sa.inspect(connection)
    complete = next(
        c for c in inspector.get_columns("assistant_threads") if c["name"] == "provenance_complete"
    )
    assert complete["nullable"] is False and complete["default"] in ("false", "0")
    for table, unique, indexed in (
        (
            "assistant_thread_subjects",
            {"thread_id", "member_id"},
            {"family_id", "thread_id", "member_id"},
        ),
        (
            "assistant_thread_sources",
            {"thread_id", "source_kind", "source_id"},
            {"family_id", "thread_id", "member_id", "source_id"},
        ),
    ):
        assert any(
            set(c["column_names"]) == unique for c in inspector.get_unique_constraints(table)
        )
        assert indexed <= {i["column_names"][0] for i in inspector.get_indexes(table)}
        # Source/person identifiers retain erasure evidence after originals disappear.
        fks = inspector.get_foreign_keys(table)
        assert {tuple(f["constrained_columns"]) for f in fks} == {("family_id",), ("thread_id",)}
        if connection.dialect.name == "sqlite":
            # SQLite reflection omits inline REFERENCES actions; inspect the actual FK.
            assert {
                f["on_delete"]
                for f in connection.execute(sa.text(f"PRAGMA foreign_key_list({table})")).mappings()
            } == {"CASCADE"}
        else:
            assert all(f["options"]["ondelete"] == "CASCADE" for f in fks)
    sources = {c["name"]: c for c in inspector.get_columns("assistant_thread_sources")}
    assert sources["member_id"]["nullable"] is True
    assert sources["source_kind"]["type"].length == 40


async def seed_legacy(factory):
    ids = [uuid.UUID(int=n) for n in (200, 300, 400, 500, 600)]
    async with factory() as session:
        family, foreign = Family(name="Synthetic"), Family(name="Other synthetic")
        user = User(
            email="synthetic-repair@example.com", display_name="Synthetic", password_hash="unused"
        )
        session.add_all([family, foreign, user])
        await session.flush()
        member = FamilyMember(family_id=family.id, display_name="Synthetic")
        other = FamilyMember(family_id=foreign.id, display_name="Other")
        session.add_all([member, other])
        await session.flush()
        # Null author, scoped author, unscoped author, corrupt foreign scope, empty old thread.
        for tid, author, selected in zip(
            ids,
            (None, user.id, user.id, user.id, user.id),
            (member.id, member.id, None, other.id, None),
            strict=True,
        ):
            session.add(
                AssistantThread(
                    id=tid,
                    family_id=family.id,
                    created_by=author,
                    member_id=selected,
                    title_ciphertext=b"opaque-title",
                )
            )
        await session.flush()
        session.add(
            AssistantMessage(
                thread_id=ids[1],
                role="user",
                position=0,
                sent_at=datetime.datetime.now(datetime.UTC),
                content_ciphertext=b"opaque-message",
                citations_ciphertext=b"opaque-citations",
            )
        )
        marker = await session.get(InstanceSetting, KEY)
        if marker is None:
            session.add(InstanceSetting(key=KEY, value=dict(PENDING)))
        else:
            marker.value = dict(PENDING)
        await session.commit()
    return SimpleNamespace(ids=ids, family=family.id, member=member.id, author=user.id)


async def snapshot(factory):
    from app.models.assistant import AssistantThreadSubject

    async with factory() as session:
        return (
            (await session.get(InstanceSetting, KEY)).value,
            (
                await session.execute(
                    sa.select(
                        AssistantThread.id,
                        AssistantThread.created_by,
                        AssistantThread.member_id,
                        AssistantThread.title_ciphertext,
                        AssistantThread.provenance_complete,
                    ).order_by(AssistantThread.id)
                )
            ).all(),
            (
                await session.execute(
                    sa.select(
                        AssistantThreadSubject.thread_id,
                        AssistantThreadSubject.family_id,
                        AssistantThreadSubject.member_id,
                    ).order_by(AssistantThreadSubject.thread_id)
                )
            ).all(),
            (
                await session.execute(
                    sa.select(
                        AssistantMessage.content_ciphertext, AssistantMessage.citations_ciphertext
                    )
                )
            ).all(),
        )


@pytest.mark.asyncio
async def test_assistant_repair_bounded_resume_never_infers_author_or_completeness(
    client, monkeypatch
):
    seeded = await seed_legacy(db.SessionLocal)
    from app.security import boundary

    def no_cipher(*args, **kwargs):
        pytest.fail("repair opened encrypted history")

    monkeypatch.setattr(boundary, "open_family_cipher", no_cipher)
    first = await repair.repair_authority_batch(phase="assistant", batch_size=1)
    assert first["state"] == "pending" and first["scanned"] == 1
    assert first["cursor"] == seeded.ids[0].hex
    result = await repair.repair_authority(phase="assistant", batch_size=1)
    assert result["state"] == result["stage"] == "complete"
    assert result["scanned"] == 5 and result["cursor"] is None
    checkpoint, rows, subjects, messages = await snapshot(db.SessionLocal)
    assert all(
        r.provenance_complete is False and r.title_ciphertext == b"opaque-title" for r in rows
    )
    assert [r.created_by for r in rows] == [None] + [seeded.author] * 4
    assert subjects == [(tid, seeded.family, seeded.member) for tid in seeded.ids[:2]]
    assert messages == [(b"opaque-message", b"opaque-citations")]
    assert await repair.repair_authority(phase="assistant", batch_size=1) == result
    assert await snapshot(db.SessionLocal) == (checkpoint, rows, subjects, messages)


@pytest.mark.asyncio
async def test_assistant_crash_rolls_back_subject_and_checkpoint_then_resumes(client, monkeypatch):
    await seed_legacy(db.SessionLocal)
    first = await repair.repair_authority_batch(phase="assistant", batch_size=1)
    before = await snapshot(db.SessionLocal)
    original = AsyncSession.commit

    async def crash(session):
        await session.flush()
        raise RuntimeError("repair crash probe")

    monkeypatch.setattr(AsyncSession, "commit", crash)
    with pytest.raises(RuntimeError, match="repair crash probe"):
        await repair.repair_authority_batch(phase="assistant", batch_size=1)
    assert await snapshot(db.SessionLocal) == before
    monkeypatch.setattr(AsyncSession, "commit", original)
    result = await repair.repair_authority(phase="assistant", batch_size=1)
    assert first["scanned"] == 1 and result["scanned"] == 5


@pytest.mark.asyncio
async def test_final_scan_revisits_missing_dependency_before_cursor(client):
    from app.models.assistant import AssistantThreadSubject

    seeded = await seed_legacy(db.SessionLocal)
    await repair.repair_authority_batch(phase="assistant", batch_size=1)
    async with db.SessionLocal() as session:
        await session.execute(
            sa.delete(AssistantThreadSubject).where(
                AssistantThreadSubject.thread_id == seeded.ids[0]
            )
        )
        await session.commit()
    result = await repair.repair_authority(phase="assistant", batch_size=1)
    assert result["state"] == "complete"
    assert len((await snapshot(db.SessionLocal))[2]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "pending"])
async def test_assistant_marker_closes_api_and_ordinary_worker(client, monkeypatch, state):
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, KEY)
        if marker is not None:
            await session.delete(marker)
        if state == "pending":
            session.add(InstanceSetting(key=KEY, value=dict(PENDING)))
        await session.commit()
    from fastapi import FastAPI

    from app import main
    from app.worker import main as worker

    settings = main.get_settings().model_copy(update={"auto_create_schema": False})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    with pytest.raises(RuntimeError, match="Authority repair"):
        await worker.on_startup({})
    with pytest.raises(RuntimeError, match="Authority repair"):
        async with main.lifespan(FastAPI()):
            pytest.fail("served without assistant repair")
    ctx = {}
    await worker.on_authority_repair_startup(ctx)
    assert ctx["authority_repair_only"] is True


def test_assistant_cli_bounds():
    from app.cli import build_parser

    assert (
        build_parser()
        .parse_args(["repair-authority", "--phase", "assistant", "--batch-size", "1"])
        .phase
        == "assistant"
    )
    for size in ("0", "501"):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["repair-authority", "--phase", "assistant", "--batch-size", size]
            )


@pytest.mark.asyncio
async def test_repair_worker_reaches_assistant_and_counts_only_this_run(client):
    from app.worker.main import repair_authority_pending

    await seed_legacy(db.SessionLocal)
    assert await repair_authority_pending({}) == 5
    assert await repair_authority_pending({}) == 0


@pytest.mark.asyncio
async def test_assistant_cli_outputs_only_counts_and_completion(client, capsys):
    from app.cli import _repair_authority

    await seed_legacy(db.SessionLocal)
    await _repair_authority(SimpleNamespace(phase="assistant", batch_size=1))
    output = capsys.readouterr().out
    assert json.loads(output)["state"] == "complete"
    assert json.loads(output)["scanned"] == 5
    assert "opaque" not in output and "synthetic-repair" not in output


@pytest.mark.asyncio
async def test_dependency_identifiers_survive_person_delete_and_cascade_with_thread(client):
    from app.models.assistant import AssistantThreadSource, AssistantThreadSubject

    seeded = await seed_legacy(db.SessionLocal)
    await repair.repair_authority(phase="assistant", batch_size=1)
    async with db.SessionLocal() as session:
        session.add(
            AssistantThreadSource(
                family_id=seeded.family,
                thread_id=seeded.ids[1],
                source_kind="medical_records",
                source_id=uuid.uuid4(),
                member_id=seeded.member,
            )
        )
        await session.commit()
        await session.execute(sa.delete(FamilyMember).where(FamilyMember.id == seeded.member))
        await session.commit()
        assert (
            await session.scalar(sa.select(sa.func.count()).select_from(AssistantThreadSubject))
            == 2
        )
        assert await session.scalar(sa.select(AssistantThreadSource.member_id)) == seeded.member
        assert (await session.get(AssistantThread, seeded.ids[1])).member_id is None
        await session.execute(
            sa.delete(AssistantThread).where(AssistantThread.id.in_(seeded.ids[:2]))
        )
        await session.commit()
        for model in (AssistantThreadSubject, AssistantThreadSource, AssistantMessage):
            assert await session.scalar(sa.select(sa.func.count()).select_from(model)) == 0
