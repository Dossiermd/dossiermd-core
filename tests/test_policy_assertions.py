import importlib
import sys
import uuid

import httpx
import pytest

from app import db
from app.security.principal import Principal
from tests.device_transport import holding_keys
from tests.policy_assertions import no_policy_effects
from tests.test_measurements import _ctx


@pytest.mark.asyncio
async def test_real_boundary_and_imported_alias_are_counted(client, monkeypatch):
    from app.api import measurement
    from app.security import boundary

    _, family_id, _ = await _ctx(client, "policy-observer@example.com")
    with no_policy_effects(monkeypatch) as effects:
        # Existing imported alias and newly imported canonical name both observe entry.
        for opener in (measurement.open_family_cipher, boundary.open_family_cipher):
            async with db.SessionLocal() as session:
                context = opener(
                    session,
                    uuid.UUID(family_id),
                    Principal.worker("policy-test"),
                    reason="export",
                    for_write=False,
                )
                with holding_keys(family_id):
                    async with context:
                        pass
        assert effects.boundary_opens == 2
        assert effects.kms_unwraps == 0  # the family's own keys open it, never the key service


@pytest.mark.asyncio
async def test_real_transport_is_counted_without_network(monkeypatch):
    with no_policy_effects(monkeypatch) as effects:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200))
        ) as client:
            await client.get("https://synthetic.invalid/")
        assert effects.vendor_calls == 1


@pytest.mark.asyncio
async def test_both_mail_entry_points_are_counted(monkeypatch, mail):
    from app.services import email
    from app.services.email_budgets import MailIntent

    with no_policy_effects(monkeypatch) as effects:
        await email.send_email(
            MailIntent(
                purpose="security", to="policy@example.com", dedupe_id="policy-observer-mail"
            ),
            "Synthetic",
            "Synthetic",
        )
        await email.send_link_email(
            to="policy@example.com",
            subject="Synthetic",
            intro="Synthetic",
            url="https://synthetic.invalid/",
            password_protected=True,
        )
        await mail.flush()
        assert effects.email_sends == 2


def test_a_module_first_imported_while_counting_keeps_no_wrapper(monkeypatch):
    from app.security import boundary

    name = "app.services.connector_ingest"
    package = importlib.import_module("app.services")
    importlib.import_module(name)
    # Load it again as if for the first time; the end of the test puts the loaded one back.
    monkeypatch.setattr(package, "connector_ingest", sys.modules[name])
    monkeypatch.delitem(sys.modules, name)
    with no_policy_effects(monkeypatch):
        module = importlib.import_module(name)
        assert module.open_family_cipher is boundary.open_family_cipher
    assert module.open_family_cipher is boundary.open_family_cipher
