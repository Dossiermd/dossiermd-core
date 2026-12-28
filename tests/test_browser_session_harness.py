"""Safety prerequisites for the private browser harness, without opening sockets."""

import pytest


def test_harness_requires_explicit_disposable_loopback_stores(monkeypatch):
    from tests.browser_session_app import validate_harness_environment

    for name in ("DM_TEST_DATABASE_URL", "DM_TEST_REDIS_URL", "DM_SESSION_E2E_DISPOSABLE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        validate_harness_environment()
    monkeypatch.setenv("DM_SESSION_E2E_DISPOSABLE", "1")
    monkeypatch.setenv(
        "DM_TEST_DATABASE_URL", "postgresql+asyncpg://fixture:synthetic@127.0.0.1:5432/scratch"
    )
    monkeypatch.setenv("DM_TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
    validate_harness_environment()
    monkeypatch.setenv(
        "DM_TEST_DATABASE_URL", "postgresql+asyncpg://fixture:synthetic@production.example/scratch"
    )
    with pytest.raises(ValueError, match="loopback"):
        validate_harness_environment()


async def test_consecutive_release_cases_authenticate_without_resetting_totp_history(
    monkeypatch, db_session
):
    import os
    import sys
    from unittest.mock import AsyncMock

    from redis.asyncio import Redis
    from sqlalchemy import func, select

    from app import db
    from app.api import admin as admin_api
    from app.api import admin_auth
    from app.config import get_settings
    from app.models import TotpUsedStep, User
    from app.security import boundary, tokens, totp
    from app.services import browser_sessions, cost_admission, email, ratelimit
    from app.services import sessions as core
    from app.services.sessions import consume_totp_step
    from tests.browser_session_app import create_session_test_app

    # Exercise the private fixture actions with the sequential SQLite store; no
    # socket, Redis admission, interactive issuer or PostgreSQL race is simulated.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("DM_SESSION_E2E_DISPOSABLE", "1")
    monkeypatch.setenv(
        "DM_TEST_DATABASE_URL", "postgresql+asyncpg://fixture:synthetic@127.0.0.1:5432/scratch"
    )
    monkeypatch.setenv("DM_TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
    monkeypatch.setattr(db, "engine", db_session.bind)
    restored = (
        (browser_sessions, "_now"),
        (browser_sessions, "read_context"),
        (tokens, "_now"),
        # The fixture app swaps this for a fixture-clock wrapper (an operator chain lasts 30
        # minutes); left behind it expires every later operator session in this worker.
        (core, "validate_access_session"),
        # Also swapped by the fixture app (fixture-clock `_now`, step-up consume). Left behind,
        # `admin_auth._now` stays dated at the fixture clock and every later operator sign-in
        # in this worker mints a token for a session that "expired" days ago (HTTP 500).
        (admin_auth, "_now"),
        (admin_api, "_consume_step_up"),
        # The live-update stream clock, also set to the fixture clock (live-update tickets).
        (core, "utc_now"),
        (totp, "matching_step"),
        (email, "get_email_sender"),
        (cost_admission, "ANONYMOUS_KEY"),
        (ratelimit, "browser_network_key"),
        # Families the server can open without a device.
        (boundary, "_is_demo_only_family"),
        (boundary, "deterministic_demo_vault_bundle"),
    )
    for module, name in restored:
        monkeypatch.setattr(module, name, getattr(module, name))

    async def no_keys(**kwargs):
        for key in ():
            yield key

    store = AsyncMock()
    store.scan_iter = no_keys
    monkeypatch.setattr(Redis, "from_url", lambda *args, **kwargs: store)
    try:
        # Every module global the fixture app swaps must be in `restored`, or it leaks into
        # later tests in this xdist worker (a frozen clock expires their sessions).
        modules = [m for n, m in list(sys.modules.items()) if n.startswith("app.")]
        before = {(m.__name__, k): v for m in modules for k, v in vars(m).items()}
        app = create_session_test_app()
        swapped = {
            key
            for key, value in before.items()
            if vars(sys.modules[key[0]]).get(key[1], before) is not value
        }
        assert swapped <= {(module.__name__, name) for module, name in restored}, sorted(
            swapped - {(module.__name__, name) for module, name in restored}
        )
        # GET /events reads this one; without it every live-update stream is refused.
        assert app.state.redis is store
        command = app.state.fixture_command
        user = User(
            email="release-totp@example.com", password_hash="unused", display_name="Fictional"
        )
        db_session.add(user)
        await db_session.commit()
        user_id = user.id
        secret = "JBSWY3DPEHPK3PXP"
        factor_id = totp.factor_id(secret)
        for case_number in range(2):
            await command({"action": "advance", "ms": 31000})
            now = tokens._now()
            code = totp._hotp(secret, int(now.timestamp()) // 30)
            step = totp.matching_step(secret, code)
            assert step is not None
            args = dict(user_id=user_id, factor_id=factor_id, timestep=step, now=now)
            accepted = await consume_totp_step(db_session, **args)
            assert accepted is True, f"release case {case_number + 1} reused a consumed step"
            await db_session.commit()
            assert await consume_totp_step(db_session, **args) is False
            await db_session.rollback()
            await command({"action": "dispose"})
            assert await db_session.scalar(select(func.count()).select_from(TotpUsedStep)) == (
                case_number + 1
            )
    finally:
        get_settings.cache_clear()


def test_fixture_app_leaves_no_frozen_clock_behind_in_the_worker():
    """Regression: the fixture app swaps process clocks for the fixture clock; a test that
    drives it must restore every one (this file runs before later operator sign-ins in the
    same xdist worker, whose tokens a frozen `admin_auth._now` would mint already expired)."""
    from datetime import UTC, datetime, timedelta

    from app.api import admin_auth
    from app.security import tokens

    real = datetime.now(UTC)
    from app.services import sessions

    for clock in (admin_auth._now, tokens._now, sessions.utc_now):
        assert abs(clock() - real) < timedelta(minutes=1)
