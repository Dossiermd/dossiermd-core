"""Fail if the ORM models define a table/column the migrations don't create.

This guards the recurring mistake app/CLAUDE.md names: *"If you add a column/enum value and
forget the migration, dev startup won't reflect it."* It runs against a real Postgres that
has had ``alembic upgrade head`` applied (the CI smoke job), then compares the set of
(table, column) names in ``Base.metadata`` against what actually exists at head.

Deliberately NOT ``alembic check``: full autogenerate comparison is unusably noisy on this
codebase (custom index names, JSON vs JSONB, pg_trgm GIN indexes it can't round-trip), so it
would fire on every run. Presence-of-table/column is the high-signal, false-positive-free
subset that catches the "forgot the migration" case without the cosmetic churn. Types,
indexes and constraints are intentionally out of scope here.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.models import Base


async def _db_columns() -> dict[str, set[str]]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public'"
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    cols: dict[str, set[str]] = {}
    for table_name, column_name in rows:
        cols.setdefault(table_name, set()).add(column_name)
    return cols


async def main() -> int:
    db_cols = await _db_columns()
    problems: list[str] = []
    for table in Base.metadata.sorted_tables:
        if table.name not in db_cols:
            problems.append(
                f"table '{table.name}' is defined in the models but MISSING at head "
                "(forgot a create-table migration?)"
            )
            continue
        for column in table.columns:
            if column.name not in db_cols[table.name]:
                problems.append(
                    f"column '{table.name}.{column.name}' is defined in the models but "
                    "MISSING at head (forgot an add-column migration?)"
                )
    if problems:
        print("Schema drift — the models define objects the migrations don't create:")
        for p in problems:
            print(f"  - {p}")
        print("\nGenerate + commit a migration:  alembic revision --autogenerate -m '...'")
        return 1
    print(
        f"Schema in sync: all {len(Base.metadata.sorted_tables)} model tables and their "
        "columns exist at head."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
