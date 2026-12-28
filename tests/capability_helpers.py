"""Shared capability fixtures: a handle-store double and committed real rows.

The SQLite functional lane uses :class:`HandleStore` for the handle keys and the existing
``memory_auth_policy`` decision double for admission. Real PostgreSQL/Redis lanes pass the
real stores (``tests/test_capability_pg.py``); nothing here patches a resolver.
"""

from __future__ import annotations

import datetime as dt
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.services.capabilities import _HANDLE_PREFIX

NOW = dt.datetime(2026, 10, 16, 12, tzinfo=dt.UTC)
PASSWORD = "correct horse battery staple"


class HandleStore:
    """Redis subset the capability adapters touch: SET NX PX / GET / PTTL for handles, the
    fail-open INCR/EXPIRE counters, the share-password failure counter and the fixed-window
    admission script."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.deadline_ms: dict[str, int] = {}
        self.gets: list[str] = []
        self.fail_set: BaseException | None = None
        self.set_reply: object = True
        self.fail_get: BaseException | None = None

    @staticmethod
    def clock_ms() -> int:
        from app.services import capabilities

        return int(capabilities._now().timestamp() * 1000)

    def _live(self, key: str) -> bool:
        deadline = self.deadline_ms.get(key)
        if deadline is not None and deadline <= self.clock_ms():
            self.values.pop(key, None)
            self.deadline_ms.pop(key, None)
        return key in self.values

    async def set(self, key, value, *, nx=False, px=None, ex=None):  # type: ignore[no-untyped-def]
        if self.fail_set is not None:
            raise self.fail_set
        if self.set_reply is not True:
            return self.set_reply
        if nx and self._live(key):
            return None
        self.values[key] = value.encode() if isinstance(value, str) else value
        if px is not None:
            self.deadline_ms[key] = self.clock_ms() + int(px)
        return True

    async def get(self, key):  # type: ignore[no-untyped-def]
        self.gets.append(key)
        if self.fail_get is not None:
            raise self.fail_get
        return self.values.get(key) if self._live(key) else None

    async def getdel(self, key):  # type: ignore[no-untyped-def]
        value = await self.get(key)
        await self.delete(key)
        return value

    async def pttl(self, key):  # type: ignore[no-untyped-def]
        if not self._live(key):
            return -2
        deadline = self.deadline_ms.get(key)
        return -1 if deadline is None else deadline - self.clock_ms()

    async def delete(self, *keys):  # type: ignore[no-untyped-def]
        for key in keys:
            self.values.pop(key, None)
            self.deadline_ms.pop(key, None)

    async def incr(self, key):  # type: ignore[no-untyped-def]
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    async def expire(self, key, seconds, *, nx=False):  # type: ignore[no-untyped-def]
        return True

    async def ttl(self, key):  # type: ignore[no-untyped-def]
        remaining = await self.pttl(key)
        return remaining if remaining < 0 else max(1, remaining // 1000)

    async def eval(self, script, numkeys, *keys_and_args):  # type: ignore[no-untyped-def]
        from app.services.cost_admission import _ANONYMOUS_ADMIT
        from app.services.ratelimit import _COUNT_IN_WINDOW

        if script == _COUNT_IN_WINDOW:
            key, window_s = keys_and_args[0], int(keys_and_args[1])
            if not self._live(key):
                self.values[key] = b"0"
                self.deadline_ms[key] = self.clock_ms() + window_s * 1000
            self.values[key] = str(int(self.values[key]) + 1).encode()
            return int(self.values[key])
        if script != _ANONYMOUS_ADMIT:
            raise AssertionError("unexpected script")
        key, limit, window_ms = keys_and_args[0], int(keys_and_args[1]), int(keys_and_args[2])
        now = int(time.time() * 1000)
        state = self.values.get(key)
        if not isinstance(state, dict) or now - state["started"] >= window_ms:
            self.values[key] = {"started": now, "count": 1}
            return 1
        if state["count"] >= limit:
            return 0
        state["count"] += 1
        return 1

    def handle_keys(self) -> set[str]:
        return {key for key in self.values if key.startswith(_HANDLE_PREFIX) and self._live(key)}


@dataclass
class CapabilityCase:
    """One committed authority plus how to act on it (``headers`` carries the account)."""

    purpose: str
    token: str
    authority_id: uuid.UUID
    expires_at: dt.datetime | None
    headers: dict[str, str] = field(default_factory=dict)
    action_path: str = ""
    action_body: dict[str, Any] = field(default_factory=dict)
    success_status: int = 200
    unavailable_status: int = 404
    extra: dict[str, Any] = field(default_factory=dict)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def register(client, email: str) -> tuple[str, str, str]:  # type: ignore[no-untyped-def]
    """A verified-off account with its own family: (access token, family id, self member)."""
    from tests.account_acceptance import valid_acceptance

    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit = (await client.get("/me", headers=auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit, me


async def open_handle(client, purpose: str, token: str) -> str:  # type: ignore[no-untyped-def]
    opened = await client.post("/capabilities/open", json={"purpose": purpose, "token": token})
    assert opened.status_code == 200, opened.text
    return opened.json()["handle"]


async def seed_sender(user_id: uuid.UUID, *, expires_in: dt.timedelta) -> tuple[str, uuid.UUID]:
    """An unconfirmed trusted sender awaiting its confirmation click."""
    import app.db as db
    from app.models.inbound_mail import TrustedSender, TrustedSenderOrigin
    from app.services.share_link import hash_token

    token = secrets.token_urlsafe(32)
    async with db.SessionLocal() as session:
        sender = TrustedSender(
            user_id=user_id,
            address=f"{uuid.uuid4().hex[:8]}@clinic.example",
            origin=TrustedSenderOrigin.own,
            confirm_token_hash=hash_token(token),
            confirm_expires_at=dt.datetime.now(dt.UTC) + expires_in,
        )
        session.add(sender)
        await session.commit()
        return token, sender.id


def link_token(url: str) -> str:
    """The raw token of a produced capability link: the ``#token=`` fragment,
    else a former ``?token=`` query, else the former last path segment."""
    parts = urlsplit(url)
    for raw in (parts.fragment, parts.query):
        if raw:
            return parse_qs(raw)["token"][0]
    return parts.path.rstrip("/").rsplit("/", 1)[-1]


async def plain_document_link(
    case: dict[str, str], *, collection: str | None = None, password: str | None = None
) -> str:
    """The token of an unsealed link, which no family with its own keys can make any more. The
    route that reads one keeps its proof until it goes: open the family on the server first."""
    from sqlalchemy import select

    from app import db
    from app.models.document import Document, DocumentCollection
    from app.models.family import Membership
    from app.security.boundary import Principal
    from app.services.share_link import create_link

    family_id = uuid.UUID(case["unit"])
    async with db.SessionLocal() as session:
        owner = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == family_id)
        )
        assert owner is not None
        _, raw = await create_link(
            session,
            document=None if collection else await session.get(Document, uuid.UUID(case["doc"])),
            collection=await session.get(DocumentCollection, uuid.UUID(collection))
            if collection
            else None,
            expires_in_days=7,
            created_by_user_id=owner,
            principal=Principal.user(str(owner)),
            password=password,
        )
        await session.commit()
    return raw


async def plain_report_link(unit: str, member: str, *, password: str) -> tuple[uuid.UUID, str]:
    """The same for a person's report: the link's id and its token."""
    from sqlalchemy import select

    from app import db
    from app.models.family import Membership
    from app.security.boundary import Principal
    from app.services.report_share import create_report_link

    async with db.SessionLocal() as session:
        owner = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == uuid.UUID(unit))
        )
        assert owner is not None
        link, raw = await create_report_link(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            sections=["profile"],
            expires_in_days=7,
            created_by_user_id=owner,
            principal=Principal.user(str(owner)),
            password=password,
        )
        await session.commit()
        return link.id, raw
