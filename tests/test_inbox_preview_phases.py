"""Inbox parsing cannot retain the family lock or release stale attachments."""

import pytest
from sqlalchemy import update

from app import db
from app.api import inbox
from app.models.inbound_mail import InboundMessage, InboundStatus
from tests.inbound_mail_helpers import auth
from tests.test_inbox_api import _private_item

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("changed", [False, True])
async def test_inbox_preview_splits_unlocked_and_rechecks_the_source(client, monkeypatch, changed):
    ctx, msg, url = await _private_item(client, monkeypatch)
    observed = []
    original_owned, original_split = inbox.owned_item, inbox.split_isolated

    async def owned(session, **kwargs):
        observed.append(session)
        return await original_owned(session, **kwargs)

    async def split(*args, **kwargs):
        assert not observed[-1].in_transaction()
        assert not observed[-1].info.get("family_crypto_locks")
        if changed:
            async with db.SessionLocal() as competing:
                await competing.execute(
                    update(InboundMessage)
                    .where(InboundMessage.id == msg.id)
                    .values(status=InboundStatus.discarded)
                )
                await competing.commit()
        return await original_split(*args, **kwargs)

    monkeypatch.setattr(inbox, "owned_item", owned)
    monkeypatch.setattr(inbox, "split_isolated", split)
    response = await client.get(url, headers=auth(ctx.token))
    assert response.status_code == (409 if changed else 200), response.text
    if changed:
        assert b"Haemoglobin" not in response.content
