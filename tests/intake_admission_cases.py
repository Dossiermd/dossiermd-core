"""Shared fixtures for the intake admission/list suites (SQLite and PostgreSQL).

Pending/history rows are seeded directly with ONE audited cipher open and batched inserts
(not 100 public requests), with fictional answers. The real services and HTTP routes are
what the tests then exercise.
"""

from __future__ import annotations

import datetime
import json
import uuid
from collections.abc import Sequence

from sqlalchemy import func, select

import app.db as db
from app.models.family import Membership, Role
from app.models.intake import IntakeLink, IntakeSubmission
from app.models.user import User
from app.security.principal import Principal
from tests.device_transport import open_family_cipher

SEED_PRINCIPAL = Principal.worker("test-intake-seed")
FIXTURE_TIME = datetime.datetime(2026, 10, 16, 12, 0, tzinfo=datetime.UTC)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def seed_submissions(
    family_id: str | uuid.UUID,
    member_id: str | uuid.UUID,
    n: int,
    *,
    statuses: Sequence[str] = ("pending",),
    equal_dates: bool = False,
    answers: dict | None = None,
    session_factory=None,
) -> list[uuid.UUID]:
    """Insert ``n`` encrypted submissions, cycling ``statuses``. ``equal_dates`` gives every
    row the same ``created_at`` (the keyset tie-break on id is what keeps pages exact)."""
    family_id, member_id = uuid.UUID(str(family_id)), uuid.UUID(str(member_id))
    factory = session_factory or db.SessionLocal
    ids: list[uuid.UUID] = []
    async with factory() as session:
        async with open_family_cipher(
            session, family_id, SEED_PRINCIPAL, reason="seed intake fixtures"
        ) as cipher:
            for i in range(n):
                sub = IntakeSubmission(
                    id=uuid.uuid4(),
                    family_id=family_id,
                    member_id=member_id,
                    status=statuses[i % len(statuses)],
                    source="link",
                    answers_ciphertext=b"",
                )
                sub.created_at = (
                    FIXTURE_TIME if equal_dates else FIXTURE_TIME + datetime.timedelta(seconds=i)
                )
                payload = answers or {"conditions": [{"label": f"Synthetic condition {i}"}]}
                sub.answers_ciphertext = cipher.encrypt_str(
                    json.dumps(payload), context=sub.aad_context("answers_ciphertext")
                )
                session.add(sub)
                ids.append(sub.id)
        await session.commit()
    return ids


async def pending_count(family_id: str | uuid.UUID, session_factory=None) -> int:
    async with (session_factory or db.SessionLocal)() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(IntakeSubmission)
                .where(
                    IntakeSubmission.family_id == uuid.UUID(str(family_id)),
                    IntakeSubmission.status == "pending",
                )
            )
            or 0
        )


async def link_state(link_id: str | uuid.UUID, session_factory=None) -> IntakeLink:
    async with (session_factory or db.SessionLocal)() as session:
        row = await session.get(IntakeLink, uuid.UUID(str(link_id)))
        assert row is not None
        return row


async def join_as(family_id: str, email: str, role: str) -> None:
    """Add an existing login to the family with ``role`` (fixture shortcut)."""
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
        session.add(Membership(family_id=uuid.UUID(family_id), user_id=user_id, role=Role(role)))
        await session.commit()
