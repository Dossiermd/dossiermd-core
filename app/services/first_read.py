"""The settings row a person or family gets on its first read."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import Base


async def get_or_create_row[T: Base](
    session: AsyncSession, model: type[T], key: str, **owner: uuid.UUID
) -> T:
    """The ``model`` row of this ``owner``, inserted with its defaults when there is none.

    The first reads of a new person arrive together. Both find no row, so the insert has to
    accept one that the other request just made: ``key`` is the model's unique column.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    stmt = select(model).filter_by(**owner)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is not None:
        return row
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    await session.execute(
        insert(model).values(**owner).on_conflict_do_nothing(index_elements=[key])
    )
    return (await session.execute(stmt)).scalar_one()
