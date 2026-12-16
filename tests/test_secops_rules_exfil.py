"""Junk tokens cannot blind the link enumeration rule (exfil.link_enumeration)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.services.secops import collector
from app.services.secops.constants import FANOUT_CAP
from tests.test_secops_threshold_rules import _fired, _from_address, _network, _probe_links

pytestmark = pytest.mark.usefixtures("secops_on")


async def _probe_links_past_the_open_budget(client, auth_policy, count: int) -> None:
    """``count`` link misses from one network. The open admits at most its per-network guess
    budget per window (a refused open is a 429, not a link refusal), so the auth
    admission store's clock steps one window on between batches; the detector's is untouched."""
    from app.services.ratelimit import AUTH_POLICIES

    budget, window = AUTH_POLICIES["capability_open"].network
    for first in range(0, count, budget):
        if first:
            auth_policy.advance(window + 1)
        await _probe_links(client, min(budget, count - first), first=first)


async def test_junk_api_tokens_cannot_blind_link_enumeration(
    client, monkeypatch, memory_auth_policy
):
    """One address spends no more than the fan-out cap of keys on tokens it invented itself."""
    frozen = datetime.now(UTC)
    # One minute's budget, so the probes below meet whatever the junk tokens left of it.
    monkeypatch.setattr(collector, "_now", lambda: frozen)
    for index in range(collector.NEW_KEYS_PER_MINUTE):
        junk = {"Authorization": f"Bearer dmk_{index:012d}xxxx"}
        assert (await client.get("/api/v1/whoami", headers=junk)).status_code == 401
    await _probe_links_past_the_open_budget(client, memory_auth_policy, 60)

    [alert] = await _fired("exfil.link_enumeration")

    assert (alert.entity_type, alert.entity_key) == ("network", _network())
    assert alert.evidence["observed"] == 60
    assert collector.health().degraded == 0


async def test_a_junk_token_flood_over_minutes_cannot_blind_link_enumeration(
    client, monkeypatch, memory_auth_policy
):
    """Three addresses, fresh tokens every minute, against a day budget the old cap let them spend."""
    clock = [datetime.now(UTC) - timedelta(minutes=4)]
    monkeypatch.setattr(collector, "_now", lambda: clock[0])
    monkeypatch.setattr(collector, "NEW_KEYS_PER_DAY", 200)
    for minute in range(3):
        for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
            async with _from_address(ip) as http:
                for index in range(FANOUT_CAP + 1):
                    junk = {"Authorization": f"Bearer dmk_{minute}{index:011d}xxxx"}
                    assert (await http.get("/api/v1/whoami", headers=junk)).status_code == 401
        clock[0] += timedelta(minutes=1)
    await _probe_links_past_the_open_budget(client, memory_auth_policy, 60)

    [alert] = await _fired("exfil.link_enumeration")

    assert (alert.entity_type, alert.entity_key) == ("network", _network())
    assert alert.evidence["observed"] == 60
    assert collector.health().degraded == 0
