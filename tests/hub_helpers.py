"""Shared helpers for the hubs test modules. Plain functions, not fixtures, so
each test module stays explicit about what it seeds."""

from __future__ import annotations

import contextlib
import datetime
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import select

import app.db as db
from app.models.family import FamilyMember, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.device_transport import open_family_cipher

PW = "correct horse battery staple"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def register(client, email: str) -> str:
    def body(address: str) -> dict:
        return {
            "acceptance": valid_acceptance(),
            "email": address,
            "password": PW,
            "display_name": address.split("@")[0],
            "family_name": "Hubs",
            "country": "GB",
        }

    r = await client.post("/auth/register", json=body(email))
    if r.status_code != 201 and "already registered" in r.text:
        # The PG lane keeps one database for the whole run, so a fixed address that an earlier
        # test registered is taken: use a unique alias (SQLite tests never get here).
        local, _, domain = email.partition("@")
        r = await client.post(
            "/auth/register", json=body(f"{local}+{uuid.uuid4().hex[:8]}@{domain}")
        )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


async def ctx(client, email: str) -> tuple[str, uuid.UUID, uuid.UUID]:
    """(token, family id, the registering user's own member id)."""
    token = await register(client, email)
    me = (await client.get("/me", headers=auth(token))).json()
    fid = uuid.UUID(me["units"][0]["id"])
    async with db.SessionLocal() as s:
        member_id = (
            (await s.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid)))
            .scalars()
            .first()
        )
    assert member_id is not None
    return token, fid, member_id


async def add_login(client, fid: uuid.UUID, email: str, role: Role) -> str:
    """A second login with ``role`` in family ``fid``; returns its token."""
    token = await register(client, email)
    uid = uuid.UUID((await client.get("/me", headers=auth(token))).json()["id"])
    async with db.SessionLocal() as s:
        s.add(Membership(family_id=fid, user_id=uid, role=role))
        await s.commit()
    return token


async def enable_flag(key: str, enabled: bool = True) -> None:
    async with db.SessionLocal() as s:
        # PostgreSQL migrations seed hub_builder; SQLite starts without the row.
        row = await s.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
        if row is None:
            row = FeatureFlag(key=key, description=key)
            s.add(row)
        row.default_enabled, row.rules = enabled, {}
        await s.commit()


async def add_condition(
    client,
    token: str,
    fid: uuid.UUID,
    member_id: uuid.UUID,
    title: str,
    code: str | None = None,
    *,
    private: bool = False,
    ended_on: str | None = None,
) -> uuid.UUID:
    body: dict = {
        "member_id": str(member_id),
        "record_type": "condition",
        "title": title,
        "exclude_from_processing": private,
    }
    if code:
        body |= {"code_system": "icd10", "code": code}
    if ended_on:
        body["ended_on"] = ended_on
    r = await client.post(f"/families/{fid}/records", json=body, headers=auth(token))
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


async def add_reading(
    client,
    token: str,
    fid: uuid.UUID,
    member_id: uuid.UUID,
    metric: str,
    value: float,
    at: datetime.datetime,
    *,
    value2: float | None = None,
    unit: str | None = None,
    custom: str | None = None,
) -> dict:
    body: dict = {
        "member_id": str(member_id),
        "metric_type": metric,
        "value": value,
        "measured_at": at.isoformat(),
    }
    if value2 is not None:
        body["value2"] = value2
    if unit is not None:
        body["unit"] = unit
    if custom is not None:
        body["custom_metric"] = custom
    r = await client.post(f"/families/{fid}/measurements", json=body, headers=auth(token))
    assert r.status_code == 201, r.text
    return r.json()


async def accept_range(
    client, token: str, fid, member_id, metric: str, unit: str, **band: float
) -> None:
    """Store the person's OWN range (user-owned ranges: no reading is judged without one).

    Tests that predate the rule keep their expectations by accepting the band the product
    used to apply silently, e.g. ``accept_range(..., "blood_glucose", "mmol/L", low=3.9, high=7.8)``.
    """
    r = await client.put(
        f"/families/{fid}/metric-ranges",
        json={"member_id": str(member_id), "metric_type": metric, "unit": unit, **band},
        headers=auth(token),
    )
    assert r.status_code == 200, r.text


GENERAL_BP = {"low": 90, "high": 120, "value2_low": 60, "value2_high": 80}


async def add_supplement(
    client,
    token: str,
    fid: uuid.UUID,
    member_id: uuid.UUID,
    name: str,
    *,
    kind: str = "supplement",
    private: bool = False,
) -> uuid.UUID:
    r = await client.post(
        f"/families/{fid}/supplements",
        json={
            "member_id": str(member_id),
            "name": name,
            "kind": kind,
            "exclude_from_processing": private,
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


def stat_tile(tile_id: str, key: str, stat: str = "latest", **extra) -> dict:
    return {
        "id": tile_id,
        "kind": "stat",
        "ref": {"domain": "measurement", "key": key, "field": "value"},
        "stat": stat,
        **extra,
    }


async def hub_data(
    client,
    token: str,
    fid: uuid.UUID,
    member_id: uuid.UUID,
    tiles: list[dict] | None = None,
    *,
    hub_id: str | None = None,
    window: dict | None = None,
    tz: str = "UTC",
    status: int = 200,
) -> dict[str, dict]:
    body: dict = {"tz": tz}
    if hub_id is not None:
        body["hub_id"] = hub_id
    else:
        body["tiles"] = tiles or []
    if window is not None:
        body["window"] = window
    r = await client.post(
        f"/families/{fid}/members/{member_id}/hub-data", json=body, headers=auth(token)
    )
    assert r.status_code == status, r.text
    if status != 200:
        return {}
    return {t["tile_id"]: t for t in r.json()["tiles"]}


@contextlib.asynccontextmanager
async def resolve_ctx(
    fid: uuid.UUID,
    member_id: uuid.UUID,
    *,
    mode: str = "app",
    journal: bool = True,
    tz: str = "UTC",
    budget: int = 200_000,
):
    """A ResolveContext over a real session + open cipher, for loader-level tests."""
    from app.services.hubs.context import DecryptBudget, ResolveContext

    principal = Principal.worker("test")
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, principal, reason="test") as cipher:
            yield ResolveContext(
                session=s,
                family_id=fid,
                member_id=member_id,
                cipher=cipher,
                principal=principal,
                tz=ZoneInfo(tz),
                now=datetime.datetime.now(tz=datetime.UTC),
                mode=mode,
                journal_readable=journal,
                budget=DecryptBudget(budget),
            )
