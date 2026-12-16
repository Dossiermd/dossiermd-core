"""Shared fictional creation case; the PG lane constructs its own client case."""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import and_, func, or_, select

import app.db as db
from app.models.family import FamilyMember
from app.models.idempotency import IdempotencyKey
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement, SupplementSpan
from app.services.idempotency import form_endpoint
from tests.test_supplements import _context

BASE_CREATE = {
    "kind": "medication",
    "name": "Ramipril",
    "dose": 5.0,
    "dose_unit": "mg",
    "supplement_class": "ace_inhibitor",
    "started_on": "2026-09-07",
}


@dataclass
class CreationCase:
    client: AsyncClient
    token: str
    family_id: str
    member_id: str

    @property
    def url(self) -> str:
        return f"/families/{self.family_id}/supplements"

    def auth(self, key: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.token}"}
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    def body(self, **changes) -> dict:
        return {**BASE_CREATE, "member_id": self.member_id, **changes}

    async def create(self, **changes) -> dict:
        response = await self.client.post(
            self.url, json=self.body(**changes), headers=self.auth(uuid.uuid4().hex)
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def counts(self) -> tuple[int, int, int, int]:
        family_id = uuid.UUID(self.family_id)
        async with db.SessionLocal() as session:
            counts = [
                await session.scalar(
                    select(func.count()).select_from(model).where(model.family_id == family_id)
                )
                for model in (Supplement, SupplementSpan, CalendarEvent)
            ]
            receipts = await session.scalar(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(
                    or_(
                        IdempotencyKey.resource_id.in_(
                            select(Supplement.id).where(Supplement.family_id == family_id)
                        ),
                        and_(
                            IdempotencyKey.endpoint == form_endpoint("supplement", family_id),
                            IdempotencyKey.user_id
                            == select(FamilyMember.user_id)
                            .where(
                                FamilyMember.family_id == family_id,
                                FamilyMember.id == uuid.UUID(self.member_id),
                            )
                            .scalar_subquery(),
                        ),
                    )
                )
            )
        return (*counts, receipts)


@pytest_asyncio.fixture
async def creation_case(client, monkeypatch):
    import app.api.supplement as route

    token, family_id, member_id = await _context(
        client, "creation-" + uuid.uuid4().hex + "@example.com"
    )
    monkeypatch.setattr(route, "_today", lambda: datetime.date(2026, 9, 7))
    monkeypatch.setattr(
        route, "_now", lambda: datetime.datetime(2026, 9, 7, 12, tzinfo=datetime.UTC)
    )
    return CreationCase(client, token, family_id, member_id)
