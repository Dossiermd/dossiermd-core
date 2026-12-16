"""Synthetic Inbox receipt, through the real encrypted receiving service.

Run inside the disposable file-safety-e2e API container after enabling Email in for a synthetic
account. Uses the fixed corpus clock; it does not replace scanner/parser/trust checks.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID


async def main() -> None:
    from app import db
    from app.config import get_settings
    from app.models.inbound_mail import InboundVia
    from app.services.inbound_mail import receive

    settings = get_settings()
    if (
        os.environ.get("E2E_FILE_SAFETY_DISPOSABLE") != "1"
        or settings.environment != "development"
        or settings.deployment_kind != "self_hosted"
        or settings.inbound_address_domain != "files.example.invalid"
    ):
        raise SystemExit("Requires the isolated synthetic file-safety stack")
    # Only this receiving module's UUID factory changes; crypto/audit UUIDs remain independent.
    identity = UUID("00000000-0000-0000-0000-000000000031")
    if sys.argv[1] == "--legacy":
        await legacy_accepted_summary(identity)
        return
    raw = Path(sys.argv[2]).read_bytes()
    with patch.object(receive, "uuid", SimpleNamespace(uuid4=lambda: identity)):
        async with db.SessionLocal() as session:
            result = await receive.receive_message(
                session,
                None,
                raw,
                [sys.argv[1]],
                InboundVia.cli,
                now=datetime(2026, 10, 16, 12, tzinfo=UTC),
            )
    if result.accepted != 1:
        raise SystemExit("Synthetic receipt was not accepted; do not skip this gate")
    print(identity)


async def legacy_accepted_summary(identity: UUID) -> None:
    """Only the fixed synthetic receipt: simulate old accepted metadata, retaining real bytes.

    Prepare outside the write lock, then lock and revalidate the encrypted source and identity.
    The public preview endpoint must still refuse these active attachments after this seed.
    """
    from sqlalchemy import select

    from app import db
    from app.models.inbound_mail import InboundMessage, InboundStatus
    from app.security.boundary import open_family_cipher
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.inbound_mail.process import encrypt_summary, load_summary

    async with db.SessionLocal() as session:
        row = await session.get(InboundMessage, identity)
        if row is None or row.status != InboundStatus.ready:
            raise SystemExit("The real worker must finish the accepted synthetic receipt first")
        family_id, owner_id = row.family_id, row.owner_user_id
        principal = Principal.user(str(owner_id))
        summary = await load_summary(session, row, principal=principal, reason="preview inbox part")
        source = (
            await session.execute(
                select(InboundMessage.summary_ciphertext).where(InboundMessage.id == identity)
            )
        ).scalar_one()
        await session.commit()
        active = [part for part in summary.parts if part.filename in {"active.html", "active.svg"}]
        if len(active) != 2 or any(part.kind != "dropped" or part.infected for part in active):
            raise SystemExit("Expected exactly two policy-dropped synthetic active parts")
        for part in active:
            part.kind = "attachment"
            part.drop_reason = None
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        current = (
            await session.execute(
                select(InboundMessage)
                .where(InboundMessage.id == identity)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        current_source = (
            await session.execute(
                select(InboundMessage.summary_ciphertext).where(InboundMessage.id == identity)
            )
        ).scalar_one()
        if (current.family_id, current.owner_user_id, current.status, current_source) != (
            family_id,
            owner_id,
            InboundStatus.ready,
            source,
        ):
            raise SystemExit("Receipt changed during legacy preparation")
        async with open_family_cipher(
            session, family_id, principal, reason="store forwarded email summary", for_write=True
        ) as cipher:
            current.summary_ciphertext = encrypt_summary(cipher, current, summary)
        await session.commit()


if __name__ == "__main__":
    asyncio.run(main())
