"""Scale quick-wins: AI cost caps (max_tokens in the payload), and bounded record/document
list reads (a default cap + working limit/offset paging) so a decades-long family can't trigger
an unbounded server-side decrypt/serialize."""

from __future__ import annotations

import pytest

from app.api.assistant import _ai_payload
from app.config import get_settings
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def test_ai_payload_caps_max_tokens():
    """The chat payload forwards a max_tokens cap so a runaway completion can't burn unbounded cost."""
    payload = _ai_payload("q", [], [], {"provider": "openai"})
    assert payload["max_tokens"] == get_settings().ai_max_tokens
    assert payload["max_tokens"] > 0


@pytest.mark.asyncio
async def test_records_list_paginates_and_defaults_bounded(client):
    token, unit_id, self_id = await _ctx(client, "recpage@example.com")
    for i in range(5):
        r = await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": self_id,
                "record_type": "note",
                "title": f"note-{i}",
                "occurred_on": f"2026-01-0{i + 1}",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    # Default (no params) returns all 5 — the 2000 cap is a safety valve, not normal truncation.
    allr = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    assert len(allr) == 5

    # limit caps; offset pages. Paged reads are most-recent-first (occurred_on desc).
    page1 = (await client.get(f"/families/{unit_id}/records?limit=2", headers=_auth(token))).json()
    assert len(page1) == 2
    page2 = (
        await client.get(f"/families/{unit_id}/records?limit=2&offset=2", headers=_auth(token))
    ).json()
    assert len(page2) == 2
    # No overlap between disjoint pages.
    assert {r["id"] for r in page1}.isdisjoint({r["id"] for r in page2})


@pytest.mark.asyncio
async def test_documents_list_accepts_limit_offset(client):
    """list_documents gained limit/offset (was unbounded). Empty family still lists fine, and the
    params are accepted (bounding a decades-long / imaging-heavy metadata list)."""
    token, unit_id, _ = await _ctx(client, "docpage@example.com")
    r = await client.get(f"/families/{unit_id}/documents?limit=10&offset=0", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json() == []
