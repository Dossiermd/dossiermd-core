"""Exercise search ranking cases, run on SQLite and on real PostgreSQL."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.exercise import ExerciseCatalogItem
from app.models.family import Family
from app.services.exercise import search_catalog


async def assert_exercise_search_ranking(session: AsyncSession) -> None:
    family_id = uuid.uuid4()
    session.add(Family(id=family_id, name="Runners"))
    await session.flush()

    def own(name: str, *, id: uuid.UUID | None = None, verified: bool = False) -> None:
        # Its own category keeps the seeded library out of the results on PostgreSQL.
        session.add(
            ExerciseCatalogItem(
                id=id or uuid.uuid4(),
                family_id=family_id,
                name=name,
                category=cat,
                verified=verified,
            )
        )

    async def found(query: str, **kw: int) -> list[str]:
        rows = await search_catalog(session, family_id, query, category=cat, **kw)
        return [item.name for item, _ in rows]

    # The whole name, whole words, the start of a word, then letters inside a word.
    # The match outranks verified and custom; within one kind of match those still count.
    cat = f"rank-{family_id.hex[:8]}"
    own("Crunch", verified=True)
    own("Trunk Twist")
    own("Running (Outdoor)")
    own("Hill-Run")
    own("Verified Run", verified=True)
    own("Run")
    session.add(ExerciseCatalogItem(name="Any Run", category=cat, source="seed", verified=True))
    await session.flush()
    ranked = [
        "Run",
        "Verified Run",
        "Hill-Run",
        "Any Run",
        "Running (Outdoor)",
        "Crunch",
        "Trunk Twist",
    ]
    assert await found("run") == ranked
    assert await found(" RUN ") == ranked
    assert await found("run", limit=5) == ranked[:5]  # ranked before the limit
    # Two letters take the bounded-suggestions path; it ranks too.
    assert (await found("ru"))[-2:] == ["Crunch", "Trunk Twist"]
    # Punctuation alone matches literally and ranks nothing.
    assert await found("-") == ["Hill-Run"]

    # Accents fold both ways, composed or decomposed, and in either case.
    cat = f"fold-{family_id.hex[:8]}"
    own("Le développé couché")
    own("De\u0301veloppe\u0301")
    own("ÉPAULÉ")
    await session.flush()
    for query in ("developpe", "Développé", "de\u0301veloppe\u0301"):
        assert await found(query) == ["De\u0301veloppe\u0301", "Le développé couché"]
    assert await found("epaule") == await found("épaulé") == ["ÉPAULÉ"]

    # Equal ranks keep one order: the name, then the id.
    cat = f"ties-{family_id.hex[:8]}"
    ids = sorted(uuid.uuid4() for _ in range(5))
    for id in reversed(ids):
        own("Squat", id=id)
    await session.flush()
    rows = await search_catalog(session, family_id, "squat", category=cat)
    assert [item.id for item, _ in rows] == ids
