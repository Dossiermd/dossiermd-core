"""Emailing a document, collection or intake link never holds up the response.

Each of these creates a capability link and can email it. The send used to be awaited
inside the request, and smtplib's 15 s timeout is per socket operation, so a slow or
black-holed relay held the response past every client deadline (iOS 10 s). The client
then retried a create that had already committed: a second live link to the same health
data, and the first one's token and password — returned only once — lost.

``emailed`` keeps meaning "the relay took it" (the precedent is the report link,
tests/test_member_report_link_email.py): the request waits a bounded ``EMAIL_WAIT_S`` for
an honest answer, says False when it has none, and the send carries on in the background.
"""

from __future__ import annotations

import asyncio

import pytest

from app.services import email as email_service
from tests.test_idempotency import _auth, _ctx


class _StalledRelay:
    """A black-holed relay: nothing is accepted until the test releases it."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.sent: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        await self.release.wait()
        self.sent.append(to)


async def _document_link(client, token: str, unit_id: str, self_id: str):
    up = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("letter.pdf", b"%PDF-1.4 letter", "application/pdf")},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    return f"/families/{unit_id}/documents/{up.json()[0]['id']}/share-links"


async def _collection_link(client, token: str, unit_id: str, self_id: str):
    up = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Knee MRI", "document_type": "imaging"},
        files=[("files", ("IM001.dcm", b"DICM" + b"\x01" * 64, "application/dicom"))],
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    return f"/families/{unit_id}/collections/{up.json()['id']}/share-links"


async def _intake_link(client, token: str, unit_id: str, self_id: str):
    return f"/families/{unit_id}/members/{self_id}/intake-links"


@pytest.mark.asyncio
@pytest.mark.parametrize("make_url", [_document_link, _collection_link, _intake_link])
async def test_a_stalled_relay_does_not_hold_the_link_response(client, monkeypatch, make_url):
    relay = _StalledRelay()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    token, unit_id, self_id = await _ctx(client, f"n30-{make_url.__name__}@example.com")
    url = await make_url(client, token, unit_id, self_id)

    resp = await asyncio.wait_for(
        client.post(url, json={"recipient_email": "gp@example.org"}, headers=_auth(token)),
        # An awaited send never returns here; the bounded wait returns just after its limit.
        timeout=email_service.EMAIL_WAIT_S + 5,
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["url"] and resp.json()["password"]
    assert resp.json()["emailed"] is False  # unconfirmed: the client says to copy the link
    # Still trying in the background — not abandoned with the response.
    relay.release.set()
    await email_service.drain_spawned_emails(timeout=5)
    assert relay.sent == ["gp@example.org"]


class _AnsweringRelay:
    """A healthy relay: every message is accepted after a short round trip, well inside
    ``EMAIL_WAIT_S`` — so a site that stopped waiting still reads it as unsent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        await asyncio.sleep(0.2)
        self.sent.append(to)


@pytest.mark.asyncio
@pytest.mark.parametrize("make_url", [_document_link, _collection_link, _intake_link])
async def test_a_relay_that_answers_in_time_reports_the_link_emailed(client, monkeypatch, make_url):
    """The positive half: a relay that takes the message inside the bounded wait reads True.
    A site that stopped waiting (``wait_s`` of about 0) would report every link unsent."""
    relay = _AnsweringRelay()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    token, unit_id, self_id = await _ctx(client, f"n30-ok-{make_url.__name__}@example.com")
    url = await make_url(client, token, unit_id, self_id)

    resp = await client.post(url, json={"recipient_email": "gp@example.org"}, headers=_auth(token))

    assert resp.status_code == 201, resp.text
    assert resp.json()["emailed"] is True
    await email_service.drain_spawned_emails(timeout=5)
    assert relay.sent == ["gp@example.org"]
