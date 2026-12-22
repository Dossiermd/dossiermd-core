"""Challenge issuance serializes concurrent requests for the same scope on PostgreSQL."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text

import app.db as db
from app.models.email_challenge import EmailChallenge
from app.models.user import User
from app.services import email_verification as ev

pytestmark = pytest.mark.pg


def _create_tables(connection, schema):
    connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
    User.__table__.create(connection)
    EmailChallenge.__table__.create(connection)


@pytest.mark.asyncio
async def test_concurrent_signup_issuance_leaves_only_the_newest_challenge(pg_client):
    schema = "email_verification_concurrency_" + uuid4().hex
    email = "concurrent@example.com"
    async with db.SessionLocal() as setup, setup.begin():
        connection = await setup.connection()
        await connection.run_sync(_create_tables, schema)

    try:
        async with db.SessionLocal() as session_a, db.SessionLocal() as session_b:
            await session_a.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await session_b.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            first = await ev.issue_challenge(
                session_a, purpose=ev.ChallengePurpose.signup, email=email
            )
            second_task = asyncio.create_task(
                ev.issue_challenge(session_b, purpose=ev.ChallengePurpose.signup, email=email)
            )
            try:
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(second_task), timeout=0.5)
                await session_a.commit()
                second = await asyncio.wait_for(second_task, timeout=5)
                await session_b.commit()
            finally:
                if not second_task.done():
                    second_task.cancel()
                await asyncio.gather(second_task, return_exceptions=True)

        async with db.SessionLocal() as check:
            await check.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            stmt = select(EmailChallenge).where(
                EmailChallenge.purpose == ev.ChallengePurpose.signup.value,
                EmailChallenge.email == email,
                EmailChallenge.consumed_at.is_(None),
            )
            rows = (await check.execute(stmt)).scalars().all()
            assert len(rows) == 1
            assert rows[0].id == second.challenge.id
            # Re-armed by the second start; the first code stands until the new mail is sent.
            assert ev.code_matches(rows[0], second.code)
            assert ev.code_matches(rows[0], first.code)
    finally:
        async with db.SessionLocal() as cleanup, cleanup.begin():
            await cleanup.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
