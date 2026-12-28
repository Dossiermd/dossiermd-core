"""The in-process collector: no I/O, never raises, and bounded whatever arrives."""

import builtins
import subprocess
import sys
import threading
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.models.secops import SecopsEvent
from app.services.secops import (
    SignalKind,
    collector,
    emit,
    flusher,
    note_active,
    pseudonym,
    threat_ranges,
)
from app.services.secops.collector import bind_scope, health, swap_buffer, swap_notes, unbind_scope
from app.services.secops.constants import ACTIVE_NOTES_CAP, FANOUT_CAP
from app.services.secops.rules import RULE_BY_ID
from app.services.secops.signals import RouteClass

K = SignalKind
ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 11, 6, 12, 0, 5, 250_000, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = START

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    fixed = Clock()
    monkeypatch.setattr(collector, "_now", lambda: fixed.now)
    return fixed


def scope(ip="203.0.113.9", path="/auth/login"):
    client = (ip, 443) if ip else None
    return {"type": "http", "method": "POST", "path": path, "headers": [], "client": client}


class Http:
    def __init__(self, ip="203.0.113.9", path="/auth/login"):
        self.scope = scope(ip, path)


class Broken:
    @property
    def scope(self):
        raise AssertionError("scope was read")


def _spread(index):
    """One address per index, so a per-network cap never applies."""
    return f"10.{index // 250}.{index % 250}.1"


def held():
    return list(collector._state.held.values())


def only(rows, kind):
    found = [row for row in rows if row.kind == kind.value]
    assert len(found) == 1
    return found[0]


def test_package_import_stays_light():
    code = (
        "import sys, app.services.secops; "
        "print([m for m in sys.modules if m.startswith(('app.models', 'app.api', 'app.schemas'))])"
    )
    done = subprocess.run(  # noqa: S603 - fixed interpreter and literal code
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, check=True
    )
    assert done.stdout.strip() == "[]"


def test_pending_event_mirrors_the_table():
    assert {f.name for f in fields(collector.PendingEvent)} == set(
        SecopsEvent.__table__.columns.keys()
    )


def test_disabled_is_a_no_op():
    token = bind_scope({})
    try:
        emit(K.LOGIN_FAILED, request=Broken(), subject="a@example.com")
        emit(K.LOGIN_FAILED)
    finally:
        unbind_scope(token)
    assert swap_buffer() == []
    assert health().dropped == 0


def test_emit_never_raises(secops_on, monkeypatch):
    assert emit(K.LOGIN_SUCCESS, attrs={"nope": object()}) is None
    assert health().dropped == 0

    calls = (
        lambda: emit("not.a.kind"),
        lambda: emit(K.LOGIN_FAILED, attrs=5),
        lambda: emit(K.LOGIN_FAILED, user_id="not-a-uuid"),
        lambda: emit(K.LOGIN_FAILED, subject=5),
        lambda: emit(K.LOGIN_FAILED, token_ref=5),
        lambda: emit(K.LOGIN_FAILED, target_ref=5),
        lambda: emit(K.LOGIN_FAILED, route_class="not-a-class"),
        lambda: emit(K.LOGIN_FAILED, request=Broken()),
    )
    for call in calls:
        assert call() is None
    assert health().dropped == len(calls)

    token = bind_scope({})
    try:
        assert emit(K.LOGIN_FAILED) is None
    finally:
        unbind_scope(token)
    assert health().dropped == len(calls) + 1

    def explode(*args, **kwargs):
        raise RuntimeError("no key")

    monkeypatch.setattr(pseudonym, "key_id", explode)
    assert emit(K.LOGIN_FAILED) is None
    assert health().dropped == len(calls) + 2


def test_thread_safety(secops_on):
    def worker(number):
        for index in range(1000):
            emit(K.TOKEN_INVALID, attrs={"reason": "signature" if index % 2 else "realm"})
            if index % 250 == 0:
                emit(K.LOGIN_SUCCESS, user_id=numbers[number])

    numbers = [uuid4() for _ in range(8)]
    threads = [threading.Thread(target=worker, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rows = swap_buffer()
    assert sum(r.count for r in rows if r.kind == K.TOKEN_INVALID.value) == 8000
    assert sum(r.count for r in rows if r.kind == K.LOGIN_SUCCESS.value) == 32
    assert health().dropped == 0


def test_never_both_user_and_subject(secops_on):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user, subject="a@example.com")
    row = only(swap_buffer(), K.LOGIN_FAILED)
    assert row.user_id == user
    assert row.subject_hash is None


def test_coalesces_within_bucket(secops_on, clock):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    clock.advance(30)
    emit(K.LOGIN_FAILED, user_id=user)
    row = only(swap_buffer(), K.LOGIN_FAILED)
    assert row.count == 2
    assert row.bucket == START.replace(second=0, microsecond=0)
    assert row.first_seen_at == START.replace(microsecond=0)
    assert row.last_seen_at == START + timedelta(seconds=30)


def test_new_bucket_makes_a_new_row(secops_on, clock):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    emit(K.PAT_USED, user_id=user)
    clock.advance(60)
    emit(K.LOGIN_FAILED, user_id=user)
    emit(K.PAT_USED, user_id=user)
    rows = swap_buffer()
    assert len([r for r in rows if r.kind == K.LOGIN_FAILED.value]) == 2
    assert only(rows, K.PAT_USED).bucket == START.replace(minute=0, second=0, microsecond=0)
    assert only(rows, K.PAT_USED).count == 2


def test_attrs_are_part_of_the_key(secops_on):
    user = uuid4()
    emit(K.LOGIN_SUCCESS, user_id=user, attrs={"new_device": 1})
    emit(K.LOGIN_SUCCESS, user_id=user, attrs={"new_device": 0})
    rows = swap_buffer()
    assert sorted(r.attrs["new_device"] for r in rows) == [0, 1]


def test_unknown_attr_dropped(secops_on):
    emit(K.LOGIN_SUCCESS, attrs={"route": "/x"})
    emit(K.ADMIN_LOGIN_FAILED, attrs={"stage": "/families/1"})
    rows = swap_buffer()
    assert only(rows, K.LOGIN_SUCCESS).attrs == {}
    assert only(rows, K.ADMIN_LOGIN_FAILED).attrs == {}


def test_closed_attrs_are_kept(secops_on):
    from app.services.secops.signals import ProbeClass

    emit(K.ADMIN_LOGIN_FAILED, attrs={"stage": "factor"})
    emit(K.PROBE_UNMATCHED, attrs={"probe_class": ProbeClass.php})
    emit(K.LOGIN_SUCCESS, attrs={"new_device": True})
    rows = swap_buffer()
    assert only(rows, K.ADMIN_LOGIN_FAILED).attrs == {"stage": "factor"}
    assert only(rows, K.PROBE_UNMATCHED).attrs == {"probe_class": "php"}
    assert only(rows, K.LOGIN_SUCCESS).attrs == {"new_device": 1}


def test_kind_without_network_stores_none(secops_on):
    emit(K.RATE_LIMIT_TRIPPED, request=Http(), route_class=RouteClass.auth)
    row = only(swap_buffer(), K.RATE_LIMIT_TRIPPED)
    assert row.network_hash is None
    assert row.coarse_hash is None
    assert row.route_class == "auth"
    assert health().blind == 0


def test_network_comes_from_the_request_or_the_bound_scope(secops_on):
    expected = pseudonym.network_keys("203.0.113.9")
    emit(K.LOGIN_FAILED, request=Http())
    assert only(swap_buffer(), K.LOGIN_FAILED).network_hash == expected[0]

    token = bind_scope(scope())
    try:
        emit(K.LOGIN_FAILED)
    finally:
        unbind_scope(token)
    row = only(swap_buffer(), K.LOGIN_FAILED)
    assert (row.network_hash, row.coarse_hash) == expected

    emit(K.LOGIN_FAILED)
    assert only(swap_buffer(), K.LOGIN_FAILED).network_hash is None


def test_unverified_identity_leaves_network_null_and_reports_blind(secops_on):
    emit(K.LOGIN_FAILED, request=Http(ip=None))
    row = only(swap_buffer(), K.LOGIN_FAILED)
    assert row.network_hash is None
    assert row.coarse_hash is None
    assert health().blind == 1
    assert collector.take_unreported() == (False, True)
    assert collector.take_unreported() == (False, False)


def test_no_scope_is_not_blindness(secops_on):
    emit(K.LOGIN_FAILED)
    assert health().blind == 0


def test_shared_path_never_reaches_target_hash(secops_on):
    token = bind_scope(scope(path="/shared/abc"))
    try:
        emit(K.ACCESS_FOREIGN_FAMILY, target_ref="abc")
    finally:
        unbind_scope(token)
    emit(K.ACCESS_FOREIGN_FAMILY, target_ref="abc", request=Http(path="/capabilities/abc"))
    emit(K.ACCESS_FOREIGN_FAMILY, target_ref="abc", route_class=RouteClass.public_link)
    rows = swap_buffer()
    assert sum(r.count for r in rows) == 3
    assert all(r.target_hash is None for r in rows)

    emit(K.ACCESS_FOREIGN_FAMILY, target_ref="abc", request=Http(path="/families/abc/x"))
    assert only(swap_buffer(), K.ACCESS_FOREIGN_FAMILY).target_hash == pseudonym.target_hash("abc")


def test_low_priority_cannot_spend_the_reserve(secops_on, clock):
    for index in range(401):
        emit(K.PAT_INVALID, token_ref=f"token-{index}", request=Http(ip=_spread(index)))
    low = [r for r in swap_buffer() if r.kind == K.PAT_INVALID.value]
    assert len([r for r in low if r.token_hash is not None]) == 400
    assert len([r for r in low if r.token_hash is None]) == 1

    for _ in range(101):
        emit(K.LOGIN_FAILED, user_id=uuid4())
    high = swap_buffer()
    assert len([r for r in high if r.user_id is not None]) == 100
    assert len([r for r in high if r.user_id is None]) == 1


def test_degrades_in_order(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 4)
    near, far = Http("203.0.113.9"), Http("198.51.100.7")
    user = uuid4()
    auth = RouteClass.auth
    emit(K.LOGIN_FAILED, subject="a@example.com", request=near, route_class=auth)
    emit(K.LOGIN_FAILED, request=near, route_class=auth)
    emit(K.LOGIN_FAILED, user_id=user, route_class=auth)
    emit(K.LOGIN_FAILED, subject="spent@example.com", route_class=auth)

    assert health().degraded == 0
    emit(K.LOGIN_FAILED, subject="a@example.com", request=near, target_ref="t", route_class=auth)
    emit(K.LOGIN_FAILED, subject="b@example.com", request=near, target_ref="t", route_class=auth)
    emit(K.LOGIN_FAILED, user_id=user, request=far, target_ref="t", route_class=auth)
    emit(K.LOGIN_FAILED, subject="c@example.com", request=far, target_ref="t", route_class=auth)
    emit(K.LOGIN_FAILED, user_id=uuid4(), request=far, route_class=auth)

    assert health().degraded == 5
    rows = swap_buffer()
    assert len(rows) == 5
    assert all(r.target_hash is None for r in rows)
    assert all(r.route_class == "auth" and r.kind == K.LOGIN_FAILED.value for r in rows)
    network = pseudonym.network_keys("203.0.113.9")[0]
    subject = pseudonym.subject_hash("a@example.com")
    by_shape = {(r.subject_hash, r.network_hash, r.user_id): r.count for r in rows}
    assert by_shape[(subject, network, None)] == 2, "only the target went"
    assert by_shape[(None, network, None)] == 2, "the target and the subject went"
    assert by_shape[(None, None, user)] == 2, "the network went too"
    assert by_shape[(None, None, None)] == 2, "the floor keeps kind, route class and count"
    assert sum(r.count for r in rows) == 9


def test_daily_budget_degrades(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_DAY", 3)
    for _ in range(3):
        emit(K.LOGIN_FAILED, user_id=uuid4())
        clock.advance(60)
    assert health().degraded == 0

    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert health().degraded == 1
    assert len([r for r in swap_buffer() if r.user_id is None]) == 1

    clock.advance(86400)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert all(r.user_id is not None for r in swap_buffer())


def test_login_success_is_never_stripped(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    monkeypatch.setattr(collector, "NEW_KEYS_PER_DAY", 1)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    users = [uuid4() for _ in range(5)]
    for user in users:
        emit(K.LOGIN_SUCCESS, user_id=user, request=Http())
    rows = [r for r in swap_buffer() if r.kind == K.LOGIN_SUCCESS.value]
    assert {r.user_id for r in rows} == set(users)
    assert all(r.network_hash and r.coarse_hash for r in rows)
    assert health().degraded == 0


def test_fanout_collapses_at_25(secops_on, clock):
    user = uuid4()
    for index in range(40):
        emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, target_ref=f"family-{index}")
    rows = swap_buffer()
    assert FANOUT_CAP == 25
    assert len(rows) == 26
    assert sum(r.count for r in rows) == 40
    collapsed = [r for r in rows if r.target_hash is None]
    assert len(collapsed) == 1
    assert collapsed[0].user_id == user
    assert collapsed[0].count == 15


def test_fanout_collapses_subjects_onto_their_network(secops_on, clock):
    for index in range(30):
        emit(K.LOGIN_FAILED, subject=f"{index}@example.com", request=Http())
    rows = swap_buffer()
    assert len(rows) == 26
    assert sum(r.count for r in rows) == 30
    collapsed = only([r for r in rows if r.subject_hash is None], K.LOGIN_FAILED)
    assert collapsed.network_hash == pseudonym.network_keys("203.0.113.9")[0]


def test_fanout_collapse_is_not_degradation(secops_on, clock):
    for index in range(30):
        emit(K.LOGIN_FAILED, subject=f"{index}@example.com", request=Http())

    assert len(swap_buffer()) == 26, "the collapse did happen"
    assert health().degraded == 0
    assert collector.take_unreported() == (False, False)


def test_budget_loss_is_still_degradation(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    user = uuid4()
    emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, target_ref="family-1")
    emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, target_ref="family-2")

    assert health().degraded == 1
    assert collector.take_unreported() == (True, False)
    assert {r.target_hash is None for r in swap_buffer()} == {True, False}


def test_a_collapsed_row_past_the_budget_is_still_degradation(secops_on, clock, monkeypatch):
    """With the budget gone the collapsed row loses its network as well, which is a real loss."""
    monkeypatch.setattr(collector, "FANOUT_CAP", 1)
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, subject="a@example.com", request=Http())
    emit(K.LOGIN_FAILED, subject="b@example.com", request=Http())

    assert health().degraded == 1
    assert collector.take_unreported() == (True, False)
    assert any(r.network_hash is None for r in swap_buffer())


def test_a_keepalive_past_the_budget_loses_nothing(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 0)
    emit(K.SENSOR_FLUSHER_ALIVE, attrs={"role": "worker"})

    assert only(swap_buffer(), K.SENSOR_FLUSHER_ALIVE).attrs == {"role": "worker"}
    assert health().degraded == 0


def test_fanout_opens_again_next_minute(secops_on, clock):
    user = uuid4()
    for index in range(26):
        emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, target_ref=f"family-{index}")
    swap_buffer()
    clock.advance(60)
    emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, target_ref="family-99")
    assert only(swap_buffer(), K.ACCESS_FOREIGN_FAMILY).target_hash is not None


def test_a_flush_does_not_refund_the_budget(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 2)
    users = [uuid4(), uuid4()]
    for user in users:
        emit(K.LOGIN_FAILED, user_id=user)
    swap_buffer()
    for user in users:
        emit(K.LOGIN_FAILED, user_id=user)
    assert {r.user_id for r in swap_buffer()} == set(users), "a known key spends nothing"
    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert only(swap_buffer(), K.LOGIN_FAILED).user_id is None


def test_an_hourly_key_spends_one_unit_of_budget_per_bucket(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_DAY", 2)

    def poll_each_minute_with_a_flush_between():
        for _ in range(60):
            emit(K.PAT_USED, user_id=user, token_ref="token", request=Http())
            rows = swap_buffer()
            assert only(rows, K.PAT_USED).user_id == user
            clock.advance(60)

    user = uuid4()
    poll_each_minute_with_a_flush_between()
    assert collector._state.day_keys == 1
    assert health().degraded == 0

    poll_each_minute_with_a_flush_between()
    assert collector._state.day_keys == 2, "the next hour is a new row, so it is a new key"
    assert health().degraded == 0


def test_a_closed_bucket_is_forgotten(secops_on, clock):
    emit(K.PAT_USED, user_id=uuid4())
    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert len(collector._state.charged) == 2

    clock.advance(60)
    emit(K.CIPHER_AUTH_FAILED)
    assert len(collector._state.charged) == 2, "the minute key went, the hourly key stayed"

    clock.advance(3600)
    emit(K.CIPHER_AUTH_FAILED)
    assert len(collector._state.charged) == 1, "only the key just emitted"


PROVEN = (K.RECOVERY_USED, K.RESET_COMPLETED, K.SESSION_NETWORK_CHANGE, K.TWOFA_FAILED)


@pytest.mark.parametrize("kind", PROVEN)
def test_a_spray_cannot_take_the_account_off_a_proven_signal(secops_on, clock, monkeypatch, kind):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, subject="spray@example.com", request=Http("198.51.100.7"))
    victim = uuid4()
    emit(kind, user_id=victim, token_ref="device", request=Http())

    row = only(swap_buffer(), kind)
    assert row.user_id == victim
    assert row.token_hash == pseudonym.token_hash("device")
    assert row.network_hash is None, "the spec's three steps still run"
    assert row.coarse_hash is None
    assert health().degraded == 1


@pytest.mark.parametrize("kind", PROVEN)
def test_a_proven_signal_past_the_budget_grows_with_accounts_not_networks(
    secops_on, clock, monkeypatch, kind
):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, subject="spray@example.com")
    thief = uuid4()
    for index in range(50):
        emit(kind, user_id=thief, token_ref="device", request=Http(f"2001:db8:{index:x}::1"))

    row = only(swap_buffer(), kind)
    assert row.count == 50
    assert row.user_id == thief


@pytest.mark.parametrize("kind", PROVEN)
def test_a_requeue_keeps_the_account_on_a_proven_signal(secops_on, clock, monkeypatch, kind):
    victim = uuid4()
    emit(kind, user_id=victim, request=Http())
    emit(K.LOGIN_FAILED, user_id=uuid4(), request=Http())
    rows = swap_buffer()

    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 0)
    collector.requeue(rows)

    held = swap_buffer()
    assert only(held, kind).user_id == victim
    assert only(held, kind).network_hash is None
    assert only(held, K.LOGIN_FAILED).user_id is None


def test_a_spray_cannot_hide_a_second_factor_burst(secops_on, clock, monkeypatch):
    rule = RULE_BY_ID["ato.second_factor_burst"]
    assert rule.group_by == ("user_id",)
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, subject="spray@example.com", request=Http("198.51.100.7"))
    victim = uuid4()
    for index in range(rule.threshold):
        emit(K.TWOFA_FAILED, user_id=victim, request=Http(f"2001:db8:{index:x}::1"))
    rows = swap_buffer()

    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 0)
    collector.requeue(rows)

    row = only(swap_buffer(), K.TWOFA_FAILED)
    assert row.user_id == victim
    assert row.count == rule.threshold


def test_a_stored_key_cannot_be_tested_without_the_secret(secops_on, monkeypatch):
    """Erasure nulls `user_id`, so the key must not let a database reader test a candidate."""
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    row = only(swap_buffer(), K.LOGIN_SUCCESS)
    assert collector._dedupe_key(row) == row.dedupe_key, "processes sharing the secret coalesce"

    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("another-secret" * 4))
    assert collector._dedupe_key(row) != row.dedupe_key


def test_degradation_sets_health(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert health().degraded == 0
    assert collector.take_unreported() == (False, False)

    emit(K.LOGIN_FAILED, user_id=uuid4())
    assert health().degraded == 1
    assert collector.take_unreported() == (True, False)
    assert collector.take_unreported() == (False, False)

    emit(K.CIPHER_AUTH_FAILED)
    assert health().degraded == 1, "a signal with nothing to lose is not degraded"


def test_threat_tag_only_on_account_and_operator(secops_on):
    threat_ranges.load("feodo", ["203.0.113.0/24"])
    emit(K.LOGIN_FAILED, request=Http())
    emit(K.ADMIN_LOGIN_FAILED, request=Http())
    emit(K.ACCESS_FOREIGN_FAMILY, request=Http())
    emit(K.WEBHOOK_FORGED, request=Http())
    rows = swap_buffer()
    assert only(rows, K.LOGIN_FAILED).threat_tag == "feodo"
    assert only(rows, K.ADMIN_LOGIN_FAILED).threat_tag == "feodo"
    assert only(rows, K.ACCESS_FOREIGN_FAMILY).threat_tag is None
    assert only(rows, K.WEBHOOK_FORGED).threat_tag is None


def test_a_row_can_decline_the_threat_tag_and_keep_its_network(secops_on):
    threat_ranges.load("feodo", ["203.0.113.0/24"])
    user = uuid4()
    emit(K.LOGIN_SUCCESS, user_id=user, request=Http(), threat_match=False)
    [row] = swap_buffer()
    assert row.threat_tag is None
    assert row.network_hash is not None


def test_declining_the_threat_tag_still_counts_a_tor_exit(secops_on):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http(), threat_match=False)
    assert only(held(), K.FEED_TOR_SEEN).count == 1


def test_tor_never_tags_a_row(secops_on):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    threat_ranges.load("feodo", ["203.0.113.9/32"])
    user = uuid4()
    emit(K.LOGIN_SUCCESS, user_id=user, request=Http())
    emit(K.LOGIN_SUCCESS, user_id=user, request=Http())
    emit(K.ACCESS_FOREIGN_FAMILY, user_id=user, request=Http())
    assert only(swap_buffer(), K.LOGIN_SUCCESS).threat_tag is None
    tor = only(held(), K.FEED_TOR_SEEN)
    assert tor.count == 2
    assert tor.user_id is None
    assert tor.network_hash is None
    assert tor.coarse_hash is None


def test_a_tor_row_holds_no_time_finer_than_its_hour(secops_on, clock):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    clock.advance(17 * 60)
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    clock.advance(30)
    emit(K.LOGIN_FAILED, user_id=uuid4(), request=Http())

    tor = only(held(), K.FEED_TOR_SEEN)
    hour = START.replace(minute=0, second=0, microsecond=0)
    assert (tor.bucket, tor.first_seen_at, tor.last_seen_at, tor.count) == (hour, hour, hour, 2)
    accounts = [row for row in swap_buffer() if row.user_id is not None]
    assert len(accounts) == 2
    for row in accounts:
        assert {row.first_seen_at, row.last_seen_at}.isdisjoint({tor.first_seen_at})


def test_a_tor_row_waits_for_its_hour_and_one_flush_after(secops_on, clock):
    """Released with sign-ins of its hour still in the batch, its write would name them."""
    threat_ranges.load("tor", ["203.0.113.9/32"])
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    assert [row.kind for row in swap_buffer()] == [K.LOGIN_SUCCESS.value]
    assert collector.release_held() == [], "its hour is still open"

    clock.advance(3600)
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http(ip="198.51.100.4"))
    swap_buffer()
    assert collector.release_held() == [], "the swap before this one began inside its hour"

    swap_buffer()
    [tor] = collector.release_held()
    assert (tor.kind, tor.count) == (K.FEED_TOR_SEEN.value, 1)
    assert held() == []


def test_a_held_row_put_back_waits_for_the_next_release(secops_on, clock):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    swap_buffer()
    collector.release_held()
    clock.advance(3600)
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    for _ in range(2):
        swap_buffer()
        released = collector.release_held()
    collector.hold(released)

    hour = START.replace(minute=0, second=0, microsecond=0)
    assert sorted(row.bucket for row in held()) == [hour, hour + timedelta(hours=1)]
    swap_buffer()
    assert [row.bucket for row in collector.release_held()] == [hour], "the next hour is open"


def test_junk_tokens_collapse_onto_their_network(secops_on, clock):
    for index in range(40):
        emit(K.PAT_INVALID, token_ref=f"dmk_junk{index:08d}", request=Http())
    rows = swap_buffer()

    assert len(rows) == FANOUT_CAP + 1
    assert sum(row.count for row in rows) == 40
    collapsed = only([row for row in rows if row.token_hash is None], K.PAT_INVALID)
    assert collapsed.count == 15
    assert collapsed.network_hash == pseudonym.network_keys("203.0.113.9")[0]
    assert health().degraded == 0, "a collapse loses nothing a detector reads"


def test_junk_tokens_are_capped_per_network(secops_on, clock):
    for ip in ("203.0.113.9", "198.51.100.4"):
        for index in range(FANOUT_CAP):
            emit(K.PAT_INVALID, token_ref=f"dmk_{ip}{index}", request=Http(ip=ip))
    assert all(row.token_hash is not None for row in swap_buffer())


def test_the_junk_token_cap_outlasts_the_minute(secops_on, clock):
    for minute in range(3):
        for index in range(FANOUT_CAP + 1):
            emit(K.PAT_INVALID, token_ref=f"dmk_{minute}junk{index:06d}", request=Http())
        clock.advance(60)
    rows = swap_buffer()

    assert len([row for row in rows if row.token_hash is not None]) == FANOUT_CAP
    assert [row.count for row in rows if row.token_hash is None] == [1, 26, 26]


def test_the_junk_token_cap_ends_with_the_day(secops_on, clock):
    for index in range(FANOUT_CAP):
        emit(K.PAT_INVALID, token_ref=f"dmk_today{index:06d}", request=Http())
    clock.advance(86400)
    emit(K.PAT_INVALID, token_ref="dmk_tomorrow0000", request=Http())

    tomorrow = [row for row in swap_buffer() if row.bucket > START]
    assert [row.token_hash for row in tomorrow] == [pseudonym.token_hash("dmk_tomorrow0000")]


def test_a_junk_token_flood_across_the_day_cannot_spend_the_budget(secops_on, clock, monkeypatch):
    """Three addresses, an hour of fresh tokens each minute, against a day budget of 1000."""
    monkeypatch.setattr(collector, "NEW_KEYS_PER_DAY", 1000)
    floods = [Http(ip=ip) for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3")]
    for minute in range(60):
        for flood in floods:
            for index in range(FANOUT_CAP + 1):
                emit(K.PAT_INVALID, token_ref=f"dmk_{minute:03d}{index:09d}", request=flood)
        clock.advance(60)
    for index in range(60):
        emit(K.LINK_PROBE, request=Http(path=f"/shared/guess-{index}"))

    probe = only(swap_buffer(), K.LINK_PROBE)
    assert (probe.count, probe.network_hash) == (60, pseudonym.network_keys("203.0.113.9")[0])
    assert health().degraded == 0


def test_junk_tokens_cannot_spend_the_budget(secops_on, clock):
    for index in range(collector.NEW_KEYS_PER_MINUTE):
        emit(K.PAT_INVALID, token_ref=f"dmk_junk{index:08d}", request=Http())
    for index in range(60):
        emit(K.LINK_PROBE, request=Http(path=f"/shared/guess-{index}"))

    probe = only(swap_buffer(), K.LINK_PROBE)
    assert (probe.count, probe.network_hash) == (60, pseudonym.network_keys("203.0.113.9")[0])
    assert health().degraded == 0


def test_fanout_follows_an_account_across_networks(secops_on, clock):
    user = uuid4()
    for index in range(30):
        emit(
            K.ACCESS_FOREIGN_FAMILY,
            user_id=user,
            target_ref=f"family-{index}",
            request=Http(ip=f"203.0.113.{index + 1}"),
        )
    assert len([row for row in swap_buffer() if row.target_hash is None]) == 5


@pytest.mark.parametrize("value", [2, -1, "1", 0.5, None])
def test_a_flag_holds_only_zero_or_one(secops_on, value):
    emit(K.LOGIN_SUCCESS, attrs={"new_device": value})
    assert only(swap_buffer(), K.LOGIN_SUCCESS).attrs == {}


def test_note_active_is_a_no_op_when_disabled():
    note_active(user_id=uuid4(), ip="203.0.113.9")
    assert swap_notes() == []


def test_note_active_never_raises(secops_on, monkeypatch):
    def explode(ip):
        raise RuntimeError("no key")

    monkeypatch.setattr(pseudonym, "network_keys", explode)
    assert note_active(user_id=uuid4(), ip="203.0.113.9") is None
    assert swap_notes() == []


def test_note_needs_a_network(secops_on):
    note_active(user_id=uuid4(), ip=None)
    note_active(user_id=uuid4(), ip="not an address")
    assert swap_notes() == []


def test_notes_are_capped(secops_on, monkeypatch):
    monkeypatch.setattr(collector, "ACTIVE_NOTES_CAP", 3)
    assert ACTIVE_NOTES_CAP == 5000
    user = uuid4()
    for _ in range(2):
        note_active(user_id=user, ip="203.0.113.9")
    assert health().notes == 1, "the same note is one note"
    for _ in range(5):
        note_active(user_id=uuid4(), ip="203.0.113.9")
    assert health().notes == 3
    assert health().notes_dropped == 3
    notes = swap_notes()
    assert len(notes) == 3
    assert swap_notes() == []
    assert health().degraded == 0, "an undercount of active users degrades no signal"


def test_requeue_merges_and_stays_within_budget(secops_on, clock):
    survivor = uuid4()
    for _ in range(3):
        for index in range(300):
            emit(K.PAT_INVALID, token_ref=str(uuid4()), request=Http(ip=_spread(index)))
        clock.advance(60)
    emit(K.LOGIN_SUCCESS, user_id=survivor)
    emit(K.LOGIN_FAILED, user_id=survivor)
    rows = swap_buffer()
    total = sum(r.count for r in rows)

    emit(K.LOGIN_FAILED, user_id=survivor)
    collector.requeue(rows)

    held = swap_buffer()
    assert sum(r.count for r in held) == total + 1
    assert len(held) <= collector.NEW_KEYS_PER_MINUTE + 3, "one floor row per spilled bucket"
    assert only(held, K.LOGIN_SUCCESS).user_id == survivor
    assert only(held, K.LOGIN_FAILED).count == 2
    assert health().degraded > 0


def test_a_requeue_past_the_budget_keeps_high_priority_rows_first(secops_on, clock, monkeypatch):
    users = [uuid4() for _ in range(3)]
    for user in users:
        emit(K.RESET_REQUESTED, user_id=user)
    for user in users:
        emit(K.LOGIN_FAILED, user_id=user)
    rows = swap_buffer()
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 3)
    collector.requeue(rows)

    held = swap_buffer()
    assert {row.user_id for row in held if row.kind == K.LOGIN_FAILED.value} == set(users)
    assert {row.user_id for row in held if row.kind == K.RESET_REQUESTED.value} == {None}


def test_a_requeue_past_the_budget_keeps_every_sign_in(secops_on, clock, monkeypatch):
    users = [uuid4() for _ in range(3)]
    for user in users:
        emit(K.LOGIN_SUCCESS, user_id=user, request=Http())
    rows = swap_buffer()
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 0)
    collector.requeue(rows)

    held = swap_buffer()
    assert {row.user_id for row in held} == set(users)
    assert all(row.network_hash is not None for row in held)
    assert health().degraded == 0


def test_a_requeued_row_keeps_its_earlier_start(secops_on, clock):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    rows = swap_buffer()
    clock.advance(30)
    emit(K.LOGIN_FAILED, user_id=user)
    collector.requeue(rows)

    row = only(swap_buffer(), K.LOGIN_FAILED)
    assert row.count == 2
    assert row.first_seen_at == START.replace(microsecond=0)
    assert row.last_seen_at == START + timedelta(seconds=30)


def test_no_decoys_module_means_no_decoys_and_no_import(secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    for name in [name for name in sys.modules if name.endswith(".secops.decoys")]:
        monkeypatch.delitem(sys.modules, name)
    emit(K.LOGIN_FAILED, user_id=uuid4())

    emit(K.LOGIN_FAILED, subject="anyone@example.com")

    assert not any(name.endswith(".secops.decoys") for name in sys.modules)
    assert health().dropped == 0


def test_the_emit_path_imports_nothing_at_runtime(secops_on, clock, monkeypatch):
    # Past the cap and past the budget, the two places the collector asks about decoys. It asks
    # under its lock, and an import there could wait on a thread that is waiting on that lock.
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", FANOUT_CAP)
    monkeypatch.setattr(get_settings(), "email_from", "no-reply@example.com")
    # As `flusher.start_loop` does before any request arrives.
    flusher.load_decoys()
    pseudonym.key_id()
    imported: list[str] = []
    real = builtins.__import__

    def recording(name, *args, **kwargs):
        imported.append(name)
        return real(name, *args, **kwargs)

    # By hand: `monkeypatch.setattr` itself imports.
    builtins.__import__ = recording
    try:
        for index in range(FANOUT_CAP * 3):
            emit(K.LOGIN_FAILED, subject=f"person{index}@example.com")
        emit(K.PAT_INVALID, token_ref=str(uuid4()))
    finally:
        builtins.__import__ = real

    assert imported == []
    assert health().dropped == 0


def test_note_fault_counts_as_degradation():
    collector.note_fault()

    assert health().degraded == 1
    assert collector.take_unreported() == (True, False)
    assert collector.take_unreported() == (False, False)

    collector.note_fault()
    collector.reset()

    assert health().degraded == 0
    assert collector.take_unreported() == (False, False)


def test_reset_clears_everything(secops_on, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 0)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    note_active(user_id=uuid4(), ip="203.0.113.9")
    collector.reset()
    state = health()
    assert (state.buffered, state.notes, state.dropped, state.degraded, state.blind) == (
        0,
        0,
        0,
        0,
        0,
    )
    assert collector.take_unreported() == (False, False)
