"""hub_builder ships OFF and stays OFF even when its row is missing."""

from __future__ import annotations

import uuid

import pytest

import app.db as db
from app.config import get_settings
from app.models.audit import AuditAction
from app.services.feature_flags import KNOWN_FLAGS, resolve_target_flags


def test_hub_builder_is_known_and_off_by_default():
    defaults = {key: default for key, _desc, default in KNOWN_FLAGS}
    assert defaults["hub_builder"] is False
    assert defaults["condition_hubs"] is True


@pytest.mark.asyncio
async def test_hub_builder_resolves_off_without_a_row(client):
    async with db.SessionLocal() as s:
        flags = await resolve_target_flags(s, user_id=uuid.uuid4(), family_id=None)
    assert flags["hub_builder"] is False


def test_audit_actions_and_budget_exist():
    for name in ("hub_create", "hub_update", "hub_delete", "hub_hide", "hub_share_preview"):
        assert AuditAction(name).value == name
        assert len(name) <= 40  # the column is varchar(40), native_enum=False
    assert get_settings().hub_decrypt_budget == 200_000
