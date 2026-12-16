"""Ciphertext and metadata revisions fencing a prepared portable read."""

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Family, Membership
from app.models.family_key import FamilyKey


async def source_revision(session: AsyncSession, family_id: uuid.UUID) -> bytes:
    """Fence the complete portable source, including children and offloaded-blob refs."""
    from app.backup.archive import BACKUP_TABLES, _encode_value, _table_select

    digest = hashlib.sha256()
    models: list[type[Any]] = [
        Family,
        FamilyKey,
        Membership,
        *(model for model, _, _ in BACKUP_TABLES),
    ]
    for model in models:
        table = model.__table__
        statement = (
            (
                select(Family).where(Family.id == family_id)
                if model is Family
                else _table_select(model, family_id)
            )
            .with_only_columns(*table.c, maintain_column_froms=True)
            .order_by(table.c.id)
        )
        digest.update(table.name.encode())
        async for row in await session.stream(statement):
            for value in row:
                encoded = (
                    value
                    if isinstance(value, bytes)
                    else json.dumps(
                        _encode_value(value),
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                )
                digest.update(len(encoded).to_bytes(8, "big"))
                digest.update(encoded)
    return digest.digest()
