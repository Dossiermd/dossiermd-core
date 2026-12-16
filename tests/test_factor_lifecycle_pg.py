# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""PostgreSQL proof: one factor proof has one committed winner.

Real routes on distinct backends; the first actor pauses at its authority commit holding the
account lock and the second is proven blocked (tests/test_session_enforcement_pg.py ``race``).
Needs PostgreSQL and Redis:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... \\
      python -m pytest -p no:cacheprovider -W ignore tests/test_factor_lifecycle_pg.py
"""

from __future__ import annotations

import uuid

import pytest

import tests.test_session_enforcement_pg as job_a
from tests.enforcement_cases import factor_case, run_factor_race
from tests.test_session_enforcement_http import enforced_mode

TOTP_USED = "totp_used"


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["pat", "disable"])
async def test_one_totp_step_cannot_authorize_pat_and_disable(
    pg_client, pg_race, enforced_mode, monkeypatch, first
):
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        result = await run_factor_race(c, monkeypatch, first=first)
        assert result[first] in (200, 201)
        # Unchanged authority: 400 totp_used. After disable's session cut the PAT request's
        # own session is stale: 401 (never a second commit).
        assert result["disable" if first == "pat" else "pat"] in (400, 401, 409)
        rows = [r for r in await c.used_steps() if r.timestep == 1793620800 // 30 + c.step]
        assert len(rows) == 1
        assert rows[0].factor_id == c.factor_id


@pytest.mark.pg_race
async def test_two_reissues_with_one_step_have_one_winner(
    pg_client, pg_race, enforced_mode, monkeypatch
):
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        before = await c.recovery_state()
        code = c.code()
        replies = await job_a.race(
            pg_race, monkeypatch, True, lambda: c.reissue(code), lambda: c.reissue(code)
        )
        assert sorted(r.status_code for r in replies) in ([200, 400], [200, 401])
        after = await c.recovery_state()
        assert after.token_version == before.token_version + 1  # one replacement only
        assert after.generation != before.generation
        assert await c.enabled_secret_is_unchanged()


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["pat", "disable"])
async def test_one_recovery_code_has_one_winner(
    pg_client, pg_race, enforced_mode, monkeypatch, first
):
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        reissued = await c.enable_at(c.step)
        assert reissued.status_code == 200, reissued.text
        code = reissued.json()["recovery_codes"][0]
        actors = {"pat": lambda: c.mint_pat(code), "disable": lambda: c.disable(code)}
        second = "disable" if first == "pat" else "pat"
        replies = await job_a.race(pg_race, monkeypatch, True, actors[first], actors[second])
        assert replies[0].status_code in (200, 201), replies[0].text
        assert replies[1].status_code in (400, 401, 409), replies[1].text


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["acknowledge", "reissue"])
async def test_reissue_and_acknowledgement_in_either_order(
    pg_client, pg_race, enforced_mode, monkeypatch, first
):
    """Ack-first may acknowledge G1 before the reissue clears it; reissue-first leaves the
    old session stale (401). Neither order acknowledges G2 from G1; ack spends no step."""
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        g1 = (await c.recovery_state()).generation
        steps_before = len(await c.used_steps())
        code = c.code()
        actors = {"acknowledge": lambda: c.acknowledge(g1), "reissue": lambda: c.reissue(code)}
        second = "reissue" if first == "acknowledge" else "acknowledge"
        replies = dict(
            zip(
                (first, second),
                await job_a.race(pg_race, monkeypatch, True, actors[first], actors[second]),
                strict=True,
            )
        )
        assert replies["reissue"].status_code == 200, replies["reissue"].text
        if first == "acknowledge":
            assert replies["acknowledge"].status_code == 204
        else:
            assert replies["acknowledge"].status_code == 401
        state = await c.recovery_state()
        assert state.generation != g1 and state.acknowledged_at is None
        assert len(await c.used_steps()) == steps_before + 1  # the reissue's step only
        c.pair = replies["reissue"].json()["session"]
        assert (await c.acknowledge(g1)).status_code == 409


@pytest.mark.pg_race
async def test_lost_enable_response_recovers_only_with_explicit_fresh_proof(
    pg_client, pg_race, enforced_mode, monkeypatch
):
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        await c.enable_at(c.step, discard_response=True)
        lost = await c.recovery_state()
        assert lost.acknowledged_at is None
        await c.sign_in_at(c.step + 1)
        replay = await c.enable_at(c.step + 1, proof_step=c.step)
        assert replay.status_code == 400
        assert replay.json()["detail"]["code"] == TOTP_USED
        assert await c.recovery_state() == lost
        replacement = await c.enable_at(c.step + 2)
        assert replacement.status_code == 200
        body = replacement.json()
        assert body["recovery_generation"] != str(lost.generation)
        assert len(body["recovery_codes"]) == 10
        assert await c.codes_are_current(body["recovery_codes"])
        assert await c.enabled_secret_is_unchanged()
        assert (await c.acknowledge(lost.generation)).status_code == 409
        assert (await c.acknowledge(body["recovery_generation"])).status_code == 204


# --- checkpoint 2: passkey completion, one recovery hash, disable vs acknowledgement --------


async def _passkey_begun(c, monkeypatch, code: str):
    """Begin a passkey enrolment proven by ``code`` (its step or recovery hash is stored in
    the ceremony) and stub only the WebAuthn verifier; the spend under test is real."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.services import passkeys
    from tests.test_auth_step_up import MemoryRedis
    from tests.test_session_enforcement_http import _auth

    store = MemoryRedis()
    from app.deps import get_redis
    from app.main import app

    app.dependency_overrides[get_redis] = lambda: store
    begin = await c.client.post(
        "/auth/passkeys/register/begin",
        json={"current_password": "correct horse battery staple", "totp_code": code},
        headers=_auth(c.pair["access_token"]),
    )
    assert begin.status_code == 200, begin.text
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                # Unique per case: credential ids are unique, and this lane's database is shared.
                credential_id=uuid.uuid4().bytes,
                credential_public_key=b"key",
                sign_count=0,
            )
        ),
    )

    def complete():
        return c.client.post(
            "/auth/passkeys/register/complete",
            json={"credential": {}, "name": "Race key"},
            headers=_auth(c.pair["access_token"]),
        )

    return complete


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["passkey", "competitor"])
@pytest.mark.parametrize("competitor", ["pat", "disable", "reissue"])
async def test_passkey_completion_and_another_change_share_one_step(
    pg_client, pg_race, enforced_mode, monkeypatch, first, competitor
):
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        code = c.code()
        complete = await _passkey_begun(c, monkeypatch, code)
        other = {
            "pat": lambda: c.mint_pat(code),
            "disable": lambda: c.disable(code),
            "reissue": lambda: c.reissue(code),
        }[competitor]
        actors = (complete, other) if first == "passkey" else (other, complete)
        replies = await job_a.race(pg_race, monkeypatch, True, *actors)
        assert replies[0].status_code in (200, 201), replies[0].text
        assert replies[1].status_code in (400, 401, 409), replies[1].text
        step = 1793620800 // 30 + c.step
        assert len([r for r in await c.used_steps() if r.timestep == step]) == 1


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["sign_in", "passkey"])
async def test_one_recovery_code_across_sign_in_and_passkey(
    pg_client, pg_race, enforced_mode, monkeypatch, first
):
    from tests.test_session_enforcement_http import _login

    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        reissued = await c.enable_at(c.step)
        code = reissued.json()["recovery_codes"][0]
        complete = await _passkey_begun(c, monkeypatch, code)
        login = (await _login(c.client, c.email, "recovery-race-device")).json()

        def sign_in():
            return c.client.post(
                "/auth/2fa/verify",
                json={"challenge": login["challenge"], "code": code},
                headers={"X-Device-Id": "recovery-race-device"},
            )

        actors = (sign_in, complete) if first == "sign_in" else (complete, sign_in)
        replies = await job_a.race(pg_race, monkeypatch, True, *actors)
        assert replies[0].status_code in (200, 201), replies[0].text
        assert replies[1].status_code in (400, 409), replies[1].text
        import json as _json

        from app.models import User
        from app.security import totp

        async with pg_race.observer() as s:
            hashes = _json.loads((await s.get(User, c.user_id)).totp_recovery or "[]")
        assert totp.hash_recovery_code(code) not in hashes


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["acknowledge", "disable"])
async def test_disable_and_acknowledgement_in_either_order(
    pg_client, pg_race, enforced_mode, monkeypatch, first
):
    """Ack-first may acknowledge G1 before disable clears it; disable-first leaves the old
    session stale (401). Either way the factor ends off with no generation."""
    async with factor_case(pg_client, pg_race, monkeypatch) as c:
        g1 = (await c.recovery_state()).generation
        code = c.code()
        actors = {"acknowledge": lambda: c.acknowledge(g1), "disable": lambda: c.disable(code)}
        second = "disable" if first == "acknowledge" else "acknowledge"
        replies = dict(
            zip(
                (first, second),
                await job_a.race(pg_race, monkeypatch, True, actors[first], actors[second]),
                strict=True,
            )
        )
        assert replies["disable"].status_code == 200, replies["disable"].text
        assert replies["acknowledge"].status_code == (204 if first == "acknowledge" else 401)
        state = await c.recovery_state()
        assert not state.enabled and state.generation is None and state.acknowledged_at is None
