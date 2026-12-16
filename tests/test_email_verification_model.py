"""email_challenges + users.email_verified_at."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import select

from app.backup.archive import BACKUP_EXCLUDED_TABLES
from app.models.audit import AuditAction, retention_class_for
from app.models.email_challenge import EmailChallenge
from app.models.user import User


@pytest.mark.asyncio
async def test_challenge_round_trips_and_cascades_with_its_user(db_session) -> None:
    user = User(email="a@example.com", password_hash="x", display_name="A")
    db_session.add(user)
    await db_session.flush()
    assert user.email_verified_at is None
    ch = EmailChallenge(
        id=uuid.uuid4(),
        purpose="change",
        email="b@example.com",
        user_id=user.id,
        code_hmac="0" * 64,
        link_hash="1" * 64,
        expires_at=dt.datetime.now(dt.UTC) + dt.timedelta(minutes=30),
        payload=None,
    )
    db_session.add(ch)
    await db_session.commit()
    assert ch.attempts == 0 and ch.consumed_at is None
    await db_session.delete(user)
    await db_session.commit()
    # Query, don't session.get(): the sessionmaker uses expire_on_commit=False, so get()
    # would answer from the identity map with the stale object.
    left = await db_session.execute(select(EmailChallenge).where(EmailChallenge.id == ch.id))
    assert left.scalar_one_or_none() is None


def test_challenges_never_ride_a_family_backup() -> None:
    assert "email_challenges" in BACKUP_EXCLUDED_TABLES


def test_email_verify_is_a_security_audit_action() -> None:
    assert retention_class_for(AuditAction.email_verify) == retention_class_for(
        AuditAction.email_change
    )
