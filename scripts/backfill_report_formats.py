"""Bounded Tier-0 fill of live legacy links after snapshot-aware writers deploy.

PYTHONPATH=$PWD python scripts/backfill_report_formats.py --batch-size 200 --max-batches 20

Captures current creator preferences, not historical creation-time preferences.
No cipher, audit row, credential read or sharing-authority change is involved.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import sys
from typing import cast

from sqlalchemy import Table, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.report import ProfileShareLink
from app.models.user import User
from app.services.render_preferences import resolve_render_preferences


def _eligible(cutoff: datetime.datetime) -> tuple[ColumnElement[bool], ...]:
    return (
        ProfileShareLink.format_preferences.is_(None),
        ProfileShareLink.revoked_at.is_(None),
        ProfileShareLink.expires_at > cutoff,
        ProfileShareLink.created_at <= cutoff,
    )


async def backfill_batch(
    session: AsyncSession, *, batch_size: int, cutoff: datetime.datetime
) -> int:
    """Fill at most batch_size rows in the caller's transaction; never commit."""
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    links = (
        await session.execute(
            select(ProfileShareLink.id, ProfileShareLink.created_by_user_id)
            .where(*_eligible(cutoff))
            .order_by(ProfileShareLink.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True, of=ProfileShareLink)
        )
    ).all()
    creator_ids = {row.created_by_user_id for row in links if row.created_by_user_id is not None}
    creators = {}
    if creator_ids:
        rows = await session.execute(
            select(User.id, User.country, User.date_style, User.time_style, User.timezone).where(
                User.id.in_(creator_ids)
            )
        )
        creators = {row.id: row for row in rows}
    filled = 0
    for link in links:
        creator = creators.get(link.created_by_user_id)
        snapshot = resolve_render_preferences(
            country=creator.country if creator else None,
            date_style=creator.date_style if creator else None,
            time_style=creator.time_style if creator else None,
            timezone=creator.timezone if creator else None,
        )
        result = await session.execute(
            update(cast(Table, ProfileShareLink.__table__))
            .where(
                ProfileShareLink.id == link.id,
                ProfileShareLink.format_preferences.is_(None),
            )
            .values(
                format_preferences=snapshot.model_dump(mode="json"),
                updated_at=ProfileShareLink.updated_at,
            )
            .returning(ProfileShareLink.id)
        )
        if result.scalar_one_or_none() is not None:
            filled += 1
    return filled


async def _run(
    *, batch_size: int, max_batches: int, dry_run: bool, cutoff: datetime.datetime
) -> int:
    from app import db

    if dry_run:
        async with db.SessionLocal() as session:
            bounded = (
                select(ProfileShareLink.id)
                .where(*_eligible(cutoff))
                .limit(batch_size * max_batches)
                .subquery()
            )
            count = await session.scalar(select(func.count()).select_from(bounded))
        print(f"Cutoff {cutoff.isoformat()}; dry-run candidate lower bound: {count}; filled: 0.")
        return 2 if count else 0

    total = 0
    for _ in range(max_batches):
        async with db.SessionLocal() as session:
            count = await backfill_batch(session, batch_size=batch_size, cutoff=cutoff)
            await session.commit()
        total += count
        if count == 0:
            break
    # SKIP LOCKED can return zero while another transaction holds every candidate.
    # An unlocked MVCC read sees those uncommitted rows even if that writer rolls back.
    async with db.SessionLocal() as session:
        remaining = await session.scalar(
            select(ProfileShareLink.id).where(*_eligible(cutoff)).limit(1)
        )
    print(
        f"Cutoff {cutoff.isoformat()}; filled: {total}; "
        f"eligible rows remain: {'yes' if remaining is not None else 'no'}."
    )
    return 2 if remaining is not None else 0


def _bounded_int(value: str) -> int:
    try:
        number = int(value)
        if 1 <= number <= 1000:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("must be an integer between 1 and 1000")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=_bounded_int, default=200)
    parser.add_argument("--max-batches", type=_bounded_int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(
            _run(
                batch_size=args.batch_size,
                max_batches=args.max_batches,
                dry_run=args.dry_run,
                cutoff=datetime.datetime.now(datetime.UTC),
            )
        )
    except Exception:
        # Driver exceptions can include SQL parameters; do not emit the traceback.
        print("Report format backfill failed; no values were logged.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
