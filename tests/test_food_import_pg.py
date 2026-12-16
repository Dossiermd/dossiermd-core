"""The food-catalog upsert on real Postgres (``ON CONFLICT`` is Postgres-only, so the SQLite
lane can't run it). See the ``pg_client`` fixture for how the lane is switched on."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from app import db
from app.models.nutrition import FoodCatalogItem
from app.services.food_import import ParsedFood, upsert_foods

pytestmark = pytest.mark.pg


def _food(code: str, name: str, popularity: int | None) -> ParsedFood:
    return ParsedFood(
        external_id=code,
        name=name,
        brand=None,
        barcode=code,
        nutrients={"calories": 100.0},
        popularity=popularity,
    )


@pytest.mark.asyncio
async def test_upsert_takes_a_batch_that_names_a_product_twice_and_updates_on_reimport(
    pg_client,
):
    """A batch naming one product twice made Postgres refuse the whole statement ("ON CONFLICT
    DO UPDATE command cannot affect row a second time") — partway through a multi-million-row
    import. The last copy wins, and a re-import updates in place rather than duplicating."""
    tag = uuid.uuid4().hex[:8]
    source = f"t{tag}"
    try:
        async with db.SessionLocal() as session:
            first = [_food(f"{tag}-1", "Oat milk", 3), _food(f"{tag}-1", "Oat milk 1L", 9)]
            assert await upsert_foods(session, source, first) == 1
            await upsert_foods(session, source, [_food(f"{tag}-1", "Oat drink", 40)])
            await session.commit()

            rows = (
                await session.execute(
                    select(FoodCatalogItem.name, FoodCatalogItem.popularity).where(
                        FoodCatalogItem.source == source
                    )
                )
            ).all()
            assert rows == [("Oat drink", 40)]
    finally:
        async with db.SessionLocal() as session:
            await session.execute(delete(FoodCatalogItem).where(FoodCatalogItem.source == source))
            await session.commit()
