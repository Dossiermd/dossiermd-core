"""app/services/email_verification.py."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.email_challenge import EmailChallenge
from app.models.user import User
from app.services import email_verification as ev


async def _user(db_session, email: str = "u@example.com", verified: bool = True) -> User:
    u = User(
        email=email,
        password_hash="x",
        display_name="U",
        email_verified_at=dt.datetime.now(dt.UTC) if verified else None,
    )
    db_session.add(u)
    await db_session.flush()
    return u


@pytest.mark.asyncio
async def test_pending_elevation_cleanup_locks_memberships_in_house_order() -> None:
    from unittest.mock import AsyncMock

    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import AsyncSession

    session = AsyncMock(spec=AsyncSession)
    session.scalars.return_value = []
    assert await ev.clear_pending_elevations(session, uuid.uuid4()) == []
    statement = session.scalars.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ORDER BY memberships.family_id, memberships.id FOR UPDATE" in sql


def test_code_normalisation_and_leading_zero() -> None:
    assert ev.normalize_code(" 012 345 ") == "012345"
    assert ev.normalize_code("012-345") == "012345"
    assert ev.normalize_code("\t012345\n") == "012345"
    assert ev.normalize_code("012\u0085345") == "012345"
    assert ev.normalize_code("\ufeff012345") == "012345"
    assert ev.normalize_code("012\u00a0345") == "012345"
    assert ev.normalize_code("０１２３４５") == ""


def test_generated_code_keeps_a_leading_zero(monkeypatch) -> None:
    monkeypatch.setattr(ev.secrets, "randbelow", lambda limit: 12345)
    ch = EmailChallenge(id=uuid.uuid4())
    issued = ev.rotate_challenge(ch)
    assert issued.code == "012345"
    assert ev.check_code(ch, "012345") is True


@pytest.mark.asyncio
async def test_issue_stores_no_raw_secret_and_codes_are_zero_padded(db_session) -> None:
    issued = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="n@example.com", payload={"k": 1}
    )
    ch = issued.challenge
    assert len(issued.code) == ev.CODE_LENGTH and issued.code.isdigit()
    assert issued.code not in (ch.code_hmac, ch.link_hash)
    assert issued.link_token not in (ch.code_hmac, ch.link_hash)
    assert ch.code_hmac == ev.code_hmac(ch.id, issued.code)
    assert ev.is_live(ch)


@pytest.mark.asyncio
async def test_check_code_accepts_pasted_forms(db_session) -> None:
    issued = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="p@example.com"
    )
    spaced = f" {issued.code[:3]} {issued.code[3:]} "
    assert ev.check_code(issued.challenge, spaced) is True


@pytest.mark.asyncio
async def test_fifth_miss_expires_but_resend_revives(db_session) -> None:
    issued = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="b@example.com"
    )
    ch = issued.challenge
    wrong = "000000" if issued.code != "000000" else "111111"
    for _ in range(ev.MAX_CODE_ATTEMPTS):
        assert ev.check_code(ch, wrong) is False
    assert not ev.is_live(ch)
    assert ev.check_code(ch, issued.code) is False  # burned: even the right code fails
    assert ch.consumed_at is None and ev.is_resendable(ch)
    again = ev.rotate_challenge(ch)
    assert ch.attempts == 0 and ev.is_live(ch)
    assert ev.check_code(ch, issued.code) is (issued.code == again.code)
    assert ev.check_code(ch, again.code) is True


@pytest.mark.asyncio
async def test_issue_supersedes_the_previous_unconsumed_row(db_session) -> None:
    u = await _user(db_session)
    first = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.change, email="x@example.com", user_id=u.id
    )
    second = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.verify, email=u.email, user_id=u.id
    )
    got = await ev.pending_for_user(db_session, u.id)
    assert got is not None and got.id == second.challenge.id
    assert await ev.challenge_for_link(db_session, first.link_token) is None
    assert (await ev.challenge_for_link(db_session, second.link_token)).id == second.challenge.id


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", list(ev.ChallengePurpose))
async def test_pending_lookups_prefer_the_newest_unconsumed_row(db_session, purpose) -> None:
    u = await _user(db_session)
    now = dt.datetime.now(dt.UTC)
    older = EmailChallenge(
        id=uuid.uuid4(),
        purpose=purpose.value,
        email="old@example.com" if purpose is ev.ChallengePurpose.change else u.email,
        user_id=None if purpose is ev.ChallengePurpose.signup else u.id,
        created_at=now - dt.timedelta(minutes=1),
    )
    newer = EmailChallenge(
        id=uuid.uuid4(),
        purpose=purpose.value,
        email="new@example.com" if purpose is ev.ChallengePurpose.change else u.email,
        user_id=older.user_id,
        created_at=now,
    )
    # Bypass issuance to model duplicate rows left by the old concurrent-issuance race.
    ev.rotate_challenge(older)
    ev.rotate_challenge(newer)
    db_session.add_all([older, newer])
    await db_session.flush()

    if purpose is ev.ChallengePurpose.signup:
        got = await ev.pending_signup(db_session, u.email)
    else:
        got = await ev.pending_for_user(db_session, u.id)
    if purpose.value in ev._INVITE_PURPOSES:
        # Account pending-state lookups must never expose an invitation challenge.
        assert got is None
        assert await ev.pending_email_for(db_session, u.id) is None
        assert ev.is_live(older) and ev.is_live(newer)
        return
    assert got is not None and got.id == newer.id
    if purpose is ev.ChallengePurpose.change:
        assert await ev.pending_email_for(db_session, u.id) == "new@example.com"


@pytest.mark.asyncio
async def test_consume_clears_payload_and_kills_link(db_session) -> None:
    issued = await ev.issue_challenge(
        db_session,
        purpose=ev.ChallengePurpose.signup,
        email="c@example.com",
        payload={"password_hash": "argon"},
    )
    ev.consume(issued.challenge)
    await db_session.flush()
    assert issued.challenge.payload is None
    assert await ev.challenge_for_link(db_session, issued.link_token) is None
    assert await ev.pending_signup(db_session, "c@example.com") is None


@pytest.mark.asyncio
async def test_trusted_email_and_status(db_session, monkeypatch) -> None:
    from app.config import get_settings

    verified = await _user(db_session, "v@example.com", verified=True)
    unverified = await _user(db_session, "n@example.com", verified=False)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    assert ev.trusted_email(verified) == "v@example.com"
    assert ev.trusted_email(unverified) is None
    assert ev.email_status(verified) == "verified"
    assert ev.email_status(unverified) == "unverified"
    monkeypatch.setattr(get_settings(), "email_verification", False)
    assert ev.trusted_email(unverified) == "n@example.com"
    assert ev.email_status(unverified) == "unchecked"


@pytest.mark.asyncio
async def test_pending_email_for_reports_only_a_change(db_session) -> None:
    u = await _user(db_session)
    await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.verify, email=u.email, user_id=u.id
    )
    assert await ev.pending_email_for(db_session, u.id) is None
    await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.change, email="new@example.com", user_id=u.id
    )
    assert await ev.pending_email_for(db_session, u.id) == "new@example.com"


@pytest.mark.asyncio
async def test_prune_keeps_live_and_resendable_rows(db_session) -> None:
    live = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="l@example.com"
    )
    done = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="d@example.com"
    )
    ev.consume(done.challenge)
    old = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="o@example.com"
    )
    old.challenge.expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(hours=25)
    await db_session.commit()
    assert await ev.prune_email_challenges(db_session) == 2
    await db_session.commit()
    assert (await ev.pending_signup(db_session, "l@example.com")).id == live.challenge.id


@pytest.mark.asyncio
async def test_prune_job_runs_against_the_db(db_session, monkeypatch) -> None:
    import app.worker.main as worker

    live = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="live@example.com"
    )
    done = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="done@example.com"
    )
    ev.consume(done.challenge)
    await db_session.commit()
    monkeypatch.setattr(
        worker, "SessionLocal", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )

    assert await worker.prune_email_challenges_job({}) == 1

    async with worker.SessionLocal() as session:
        assert await session.get(EmailChallenge, done.challenge.id) is None
        assert await session.get(EmailChallenge, live.challenge.id) is not None


def test_prune_job_is_scheduled_nightly() -> None:
    from app.worker.main import WorkerSettings

    jobs = [
        job
        for job in WorkerSettings.cron_jobs
        if job.coroutine.__name__ == "prune_email_challenges_job"
    ]
    assert len(jobs) == 1
    assert jobs[0].hour == 4 and jobs[0].minute == 20
    assert jobs[0].coroutine.__wrapped__.__name__ == "prune_email_challenges_job"
    # Its own slot: it once shared 04:25 with Email in's prune after a merge.
    clash = [j for j in WorkerSettings.cron_jobs if j.hour == 4 and j.minute == 20]
    assert len(clash) == 1


@pytest.mark.asyncio
# Invite code/fragment mail has its own bound-ceremony coverage in test_invitation_proof.py.
@pytest.mark.parametrize(
    "purpose", [ev.ChallengePurpose.signup, ev.ChallengePurpose.change, ev.ChallengePurpose.verify]
)
async def test_code_mail_carries_code_and_link(db_session, mail, purpose) -> None:
    issued = await ev.issue_challenge(
        db_session,
        purpose=purpose,
        email="m@example.com",
        user_id=(await _user(db_session)).id if purpose is not ev.ChallengePurpose.signup else None,
    )
    ev.spawn_code_mail(issued)
    await mail.flush()
    assert mail.last_code("m@example.com") == issued.code
    assert mail.last_link_token("m@example.com") == issued.link_token
    text = mail.to("m@example.com")[-1]["text"]
    line = "If you use the link, you'll be asked for the password you chose when you signed up."
    if purpose is ev.ChallengePurpose.signup:
        assert "finish creating your DossierMD account" in text
        assert f"{ev.verify_email_link(issued.link_token)}\n{line}\n" in text
    else:
        assert line not in text


def _wrong(*codes: str) -> str:
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in codes)


async def _delivery(result: str) -> str:
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["sent", "failed", "suppressed", "uncertain"])
async def test_replaced_code_dies_only_when_the_new_one_is_sent(client, result) -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        first = await ev.issue_challenge(
            session, purpose=ev.ChallengePurpose.signup, email="k@example.com"
        )
        kept_until = first.challenge.expires_at
        second = ev.rotate_challenge(first.challenge)
        while second.code == first.code:
            second = ev.rotate_challenge(first.challenge)
        await session.commit()
        challenge_id = first.challenge.id
        assert await ev.retiring_previous(second, _delivery(result)) == result
    async with SessionLocal() as session:
        ch = await session.get(EmailChallenge, challenge_id)
        assert ev.link_matches(ch, ev.hash_token(first.link_token)) is (result != "sent")
        found = await ev.challenge_for_link(session, first.link_token)
        assert (found is not None) is (result != "sent")
        assert ev.check_code(ch, second.code) is True
        assert ev.check_code(ch, first.code) is (result != "sent")
        if result != "sent":
            # Never past the old code's own expiry, however long the new one runs.
            assert ev._utc(ch.previous_expires_at) == kept_until
            ch.previous_expires_at = ev._now() - dt.timedelta(seconds=1)
            assert ev.is_live(ch) and ev.check_code(ch, first.code) is False


@pytest.mark.asyncio
async def test_a_resend_never_buys_more_guesses_at_the_kept_code(db_session) -> None:
    first = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="g@example.com"
    )
    ch = first.challenge
    for _ in range(ev.MAX_CODE_ATTEMPTS - 1):
        assert ev.check_code(ch, _wrong(first.code)) is False
    again = await ev.issue_challenge(
        db_session, purpose=ev.ChallengePurpose.signup, email="g@example.com"
    )
    assert again.challenge.id == ch.id and ch.attempts == ev.MAX_CODE_ATTEMPTS - 1
    assert ev.check_code(ch, _wrong(first.code, again.code)) is False
    assert ev.check_code(ch, first.code) is False and ev.check_code(ch, again.code) is False


@pytest.mark.asyncio
async def test_sent_mail_forgives_only_the_misses_before_it(client) -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        first = await ev.issue_challenge(
            session, purpose=ev.ChallengePurpose.signup, email="m@example.com"
        )
        ch = first.challenge
        for _ in range(2):
            ev.check_code(ch, _wrong(first.code))
        second = ev.rotate_challenge(ch)
        send = ev.retiring_previous(second, _delivery("sent"))
        ev.check_code(ch, _wrong(first.code, second.code))
        await session.commit()
        await send
        await session.refresh(ch)
        assert ch.attempts == 1


@pytest.mark.asyncio
async def test_sent_code_works_after_the_old_one_burned_in_flight(client) -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        first = await ev.issue_challenge(
            session, purpose=ev.ChallengePurpose.signup, email="f@example.com"
        )
        ch = first.challenge
        for _ in range(ev.MAX_CODE_ATTEMPTS - 1):
            ev.check_code(ch, _wrong(first.code))
        second = ev.rotate_challenge(ch)
        send = ev.retiring_previous(second, _delivery("sent"))
        ev.check_code(ch, _wrong(first.code, second.code))
        assert not ev.is_live(ch)
        await session.commit()
        await send
        await session.refresh(ch)
        assert ch.attempts == 1 and ev.check_code(ch, second.code) is True


@pytest.mark.asyncio
async def test_a_code_never_carries_over_to_another_address_or_login(db_session) -> None:
    u, other = await _user(db_session), await _user(db_session, "o@example.com")
    for email, user in (("b@example.com", u), ("a@example.com", other)):
        first = await ev.issue_challenge(
            db_session, purpose=ev.ChallengePurpose.change, email="a@example.com", user_id=u.id
        )
        next_ = await ev.issue_challenge(
            db_session, purpose=ev.ChallengePurpose.change, email=email, user_id=user.id
        )
        assert next_.challenge.id != first.challenge.id
        assert next_.challenge.previous_code_hmac is None
