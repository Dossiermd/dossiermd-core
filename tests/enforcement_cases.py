"""Reset-race plumbing for session enforcement (tests/test_reset_enforcement_pg.py).

Test plumbing only: every actor calls the real routes; nothing here decides or mutates
authority itself, except that ``release`` makes a waiting reset due. Each request
gets its own pooled PostgreSQL session from ``pg_client``'s sessionmaker; the observer reads
on a fresh ``pg_race`` connection. The held race (tests/test_session_enforcement_pg.py
``race``) pauses the first actor at its authority commit, with its account lock held,
starts the second and proves a backend is blocked behind it before releasing.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update

import app.db as app_db
from app.models import AuthSession, RefreshCredential, User, UserDevice
from app.models.api_key import PersonalAccessToken
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.password_reset_hold import PasswordResetHold
from app.security.opaque import b64u_encode, oprf_blind
from app.services import password_reset_hold
from tests.capability_client import reset_password
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_session_enforcement_http import NEW_PASSWORD, _auth, _login


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass
class ResetCase:
    client: Any
    pg_race: Any
    mail: Any
    email: str
    user_id: UUID
    original_version: int
    pair: dict = field(repr=False)
    seeded_sessions: int = 0

    async def request_reset(self) -> str:
        reply = await self.client.post("/auth/request-reset", json={"email": self.email})
        assert reply.status_code == 204, reply.text
        await self.mail.flush()
        link = next(
            m
            for m in reversed(self.mail.to(self.email))
            if re.search(r"/reset[?#]token=", m["text"])
        )
        return re.search(r"/reset[?#]token=([^\s&]+)", link["text"]).group(1)

    async def post(self, token: str, password: str = NEW_PASSWORD):
        return await reset_password(self.client, token, password)

    async def guess(self):
        """Someone who knows the address tries a made-up link."""
        return await self.client.post(
            "/auth/opaque/reset/start",
            json={
                "email": self.email,
                "blinded_element": b64u_encode(oprf_blind(NEW_PASSWORD)[1]),
                "reset_token": "not-a-link",
            },
        )

    async def release(self) -> int:
        """The 72 hours pass for this account's waiting reset."""
        async with app_db.SessionLocal() as s:
            await s.execute(
                update(PasswordResetHold)
                .where(PasswordResetHold.user_id == self.user_id)
                .values(release_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            await s.commit()
            return await password_reset_hold.release_due_holds(s)

    async def change_password(self):
        return await self.client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": "competing passphrase 222"},
            headers=_auth(self.pair["access_token"]),
        )

    async def change_email(self, address: str):
        reply = await self.client.post(
            "/auth/change-email",
            json={"new_email": address, "current_password": PASSWORD},
            headers=_auth(self.pair["access_token"]),
        )
        if reply.status_code == 204:
            self.email = address
        return reply

    async def sign_in(self, password: str = PASSWORD) -> dict:
        reply = await _login(self.client, self.email, f"fresh-{uuid4().hex[:8]}", password)
        assert reply.status_code == 200, reply.text
        self.pair = reply.json()
        return self.pair

    async def snapshot(self) -> SimpleNamespace:
        """Committed authority on a fresh observer; secrets compare as digests."""
        async with self.pg_race.observer() as s:
            user = await s.get(User, self.user_id)

            async def rows(*columns, where):
                return sorted(
                    tuple(map(str, r)) for r in (await s.execute(select(*columns).where(where)))
                )

            chains = await rows(
                AuthSession.id, AuthSession.revoked_at, where=AuthSession.user_id == self.user_id
            )
            return SimpleNamespace(
                password=_digest(user.opaque_record.hex()),
                email=user.email,
                verified=user.email_verified_at,
                token_version=user.token_version,
                sessions=chains,
                devices=await rows(
                    UserDevice.id,
                    UserDevice.auth_epoch,
                    UserDevice.revoked_at,
                    where=UserDevice.user_id == self.user_id,
                ),
                envelopes=await rows(
                    RefreshCredential.id,
                    RefreshCredential.retry_envelope.is_(None),
                    where=RefreshCredential.session_id.in_([UUID(c[0]) for c in chains]),
                ),
                pats=await rows(
                    PersonalAccessToken.id,
                    PersonalAccessToken.revoked_at,
                    where=PersonalAccessToken.user_id == self.user_id,
                ),
                resets=await rows(
                    PasswordResetAuthority.id,
                    PasswordResetAuthority.consumed_at,
                    where=PasswordResetAuthority.user_id == self.user_id,
                ),
            )

    async def consumed_reset_count(self) -> int:
        async with self.pg_race.observer() as s:
            return await s.scalar(
                select(func.count())
                .select_from(PasswordResetAuthority)
                .where(
                    PasswordResetAuthority.user_id == self.user_id,
                    PasswordResetAuthority.consumed_at.is_not(None),
                )
            )

    async def session_count(self) -> int:
        async with self.pg_race.observer() as s:
            return await s.scalar(
                select(func.count())
                .select_from(AuthSession)
                .where(AuthSession.user_id == self.user_id)
            )


@contextlib.asynccontextmanager
async def reset_case(pg_client, pg_race, mail):
    """A fictional account with one opaque session and one PAT on migrated PG."""
    from app.models.family import Membership

    email = f"reset-race-{uuid4().hex[:12]}@example.com"
    pair = await _register(pg_client, email, f"reset-race-{uuid4().hex[:8]}")
    async with app_db.SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == email))).one()
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
        s.add(
            PersonalAccessToken(
                user_id=user.id,
                family_id=family_id,
                name="Race fixture",
                token_hash=_digest(email),
                last_four="aaaa",
                scopes=["read"],
            )
        )
        await s.commit()
        user_id, version = user.id, user.token_version
    case = ResetCase(pg_client, pg_race, mail, email, user_id, version, pair)
    case.seeded_sessions = await case.session_count()
    yield case


async def run_reset_race(c: ResetCase, monkeypatch, *, first: str, second: str):
    """One reset link; two actual actors race for the account lock, ``first`` holding it.

    The actors are ``reset``, ``password_change`` and ``email_change``. Returns the two replies; the held race fails
    unless PostgreSQL reports the second backend blocked behind the first."""
    from tests.test_session_enforcement_pg import race

    token = await c.request_reset()
    actors = {
        "reset": lambda: c.post(token),
        "password_change": c.change_password,
        "email_change": lambda: c.change_email(f"moved-{uuid4().hex[:8]}@example.com"),
    }
    return await race(c.pg_race, monkeypatch, True, actors[first], actors[second])


# --- Factor proofs -------------------------------------------------------

FACTOR_T0 = 1_793_620_800  # 2026-11-02T12:00:00Z, a step boundary


@dataclass
class FactorCase:
    """An enabled account (its enable spent step 0) with the authenticator clock frozen.

    ``step`` is the first unused step. ``pair`` is the current published session."""

    client: Any
    pg_race: Any
    clock: SimpleNamespace
    email: str
    user_id: UUID
    secret: str = field(repr=False)
    factor_id: str = field(repr=False)
    pair: dict = field(repr=False)
    step: int = 1

    def code(self, step: int | None = None) -> str:
        from app.security import totp

        return totp._hotp(self.secret, FACTOR_T0 // 30 + (self.step if step is None else step))

    def at(self, step: int) -> None:
        self.clock.now = float(FACTOR_T0 + 30 * step)

    async def mint_pat(self, code: str):
        return await self.client.post(
            "/me/api-tokens",
            json={
                "name": f"race-{uuid4().hex[:6]}",
                "current_password": PASSWORD,
                "totp_code": code,
            },
            headers=_auth(self.pair["access_token"]),
        )

    async def disable(self, code: str):
        return await self.client.post(
            "/auth/2fa/disable",
            json={"current_password": PASSWORD, "code": code},
            headers=_auth(self.pair["access_token"]),
        )

    async def reissue(self, code: str):
        return await self.client.post(
            "/auth/2fa/enable",
            json={"current_password": PASSWORD, "code": code},
            headers=_auth(self.pair["access_token"]),
        )

    async def enable_at(
        self, step: int, *, proof_step: int | None = None, discard_response: bool = False
    ):
        """POST the real enable (reissue) at ``step`` with the code of ``proof_step``. A
        successful nested session is adopted unless the response is discarded AFTER the
        server committed it (a lost response)."""
        self.at(step)
        reply = await self.reissue(self.code(step if proof_step is None else proof_step))
        if reply.status_code == 200 and not discard_response:
            self.pair = reply.json()["session"]
        return reply

    async def sign_in_at(self, step: int) -> dict:
        """Real password + factor sign-in at ``step``; adopts its new session."""
        self.at(step)
        device = f"factor-{uuid4().hex[:8]}"
        login = await _login(self.client, self.email, device)
        assert login.status_code == 200 and login.json()["totp_required"] is True, login.text
        verified = await self.client.post(
            "/auth/2fa/verify",
            json={"challenge": login.json()["challenge"], "code": self.code(step)},
            headers={"X-Device-Id": device},
        )
        assert verified.status_code == 200, verified.text
        self.pair = verified.json()
        return self.pair

    async def acknowledge(self, generation: Any):
        return await self.client.post(
            "/auth/2fa/recovery/acknowledge",
            json={"recovery_generation": str(generation), "saved": True},
            headers=_auth(self.pair["access_token"]),
        )

    async def used_steps(self) -> list:
        from app.models import TotpUsedStep

        async with self.pg_race.observer() as s:
            return list(
                (
                    await s.execute(
                        select(TotpUsedStep.factor_id, TotpUsedStep.timestep).where(
                            TotpUsedStep.user_id == self.user_id
                        )
                    )
                ).all()
            )

    async def recovery_state(self) -> SimpleNamespace:
        """Redacted, immutable factor snapshot: digests, generation, acknowledgement, tv."""
        async with self.pg_race.observer() as s:
            user = await s.get(User, self.user_id)
            return SimpleNamespace(
                hashes=_digest(user.totp_recovery or ""),
                secret=_digest(user.totp_secret or ""),
                generation=user.totp_recovery_generation,
                acknowledged_at=user.totp_recovery_acknowledged_at,
                token_version=user.token_version,
                enabled=user.totp_enabled,
            )

    async def codes_are_current(self, codes: list[str]) -> bool:
        import json

        from app.security import totp

        async with self.pg_race.observer() as s:
            stored = json.loads((await s.get(User, self.user_id)).totp_recovery or "[]")
        return sorted(stored) == sorted(totp.hash_recovery_code(c) for c in codes)

    async def enabled_secret_is_unchanged(self) -> bool:
        return (await self.recovery_state()).secret == self._secret_digest

    _secret_digest: str = field(default="", repr=False)


@contextlib.asynccontextmanager
async def factor_case(pg_client, pg_race, monkeypatch):
    """A fictional enabled account on migrated PG, enabled at step 0 of a frozen clock."""
    from app.security import totp

    clock = SimpleNamespace(now=float(FACTOR_T0))
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: clock.now))
    email = f"factor-race-{uuid4().hex[:12]}@example.com"
    pair = await _register(pg_client, email, f"factor-race-{uuid4().hex[:8]}")
    setup = await pg_client.post(
        "/auth/2fa/setup", json={"current_password": PASSWORD}, headers=_auth(pair["access_token"])
    )
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await pg_client.post(
        "/auth/2fa/enable",
        json={"current_password": PASSWORD, "code": totp._hotp(secret, FACTOR_T0 // 30)},
        headers=_auth(pair["access_token"]),
    )
    assert enabled.status_code == 200, enabled.text
    async with app_db.SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == email))).one()
        user_id, stored = user.id, user.totp_secret
    case = FactorCase(
        pg_client,
        pg_race,
        clock,
        email,
        user_id,
        secret,
        totp.factor_id(secret),
        enabled.json()["session"],
    )
    case._secret_digest = _digest(stored or "")
    case.at(case.step)
    yield case


async def run_factor_race(c: FactorCase, monkeypatch, *, first: str) -> dict[str, int]:
    """PAT mint versus disable with ONE code, ``first`` holding the account lock at its
    authority commit while the other is proven blocked. Returns statuses by operation."""
    import tests.test_session_enforcement_pg as job_a

    code = c.code()
    actors = {"pat": lambda: c.mint_pat(code), "disable": lambda: c.disable(code)}
    second = "disable" if first == "pat" else "pat"
    replies = await job_a.race(c.pg_race, monkeypatch, True, actors[first], actors[second])
    return {first: replies[0].status_code, second: replies[1].status_code}
