"""The key service's rolling-window admission core (kms/budgets.py)."""

from __future__ import annotations

import concurrent.futures
import threading
from uuid import UUID

import pytest

from kms.budgets import BudgetBusy, BudgetKey, Budgets, validate_global_limit


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


def family_key(n: int) -> BudgetKey:
    return BudgetKey("family", UUID(int=n))


def totp_key(n: int) -> BudgetKey:
    return BudgetKey("totp", UUID(int=n))


def inbound_key(owner: int, address: int) -> BudgetKey:
    return BudgetKey("inbound", UUID(int=owner), UUID(int=address))


PROBE = BudgetKey("probe", None)


def _fill(budgets: Budgets, key: BudgetKey, n: int) -> None:
    for _ in range(n):
        budgets.admit(key)


def _refused(budgets: Budgets, key: BudgetKey) -> int:
    with pytest.raises(BudgetBusy) as busy:
        budgets.admit(key)
    return busy.value.retry_after_seconds


def test_family_saturation_does_not_spend_another_family_or_probe(clock):
    budgets = Budgets(clock=clock)
    _fill(budgets, family_key(1), 600)
    assert _refused(budgets, family_key(1)) == 60
    budgets.admit(family_key(2))
    budgets.admit(PROBE)
    clock.advance(59.01)
    assert _refused(budgets, family_key(1)) == 1
    clock.advance(0.99)
    budgets.admit(family_key(1))


def test_simultaneous_admission_cannot_overrun_family_limit():
    budgets = Budgets(clock=lambda: 1000.0)
    key = family_key(1)
    start = threading.Barrier(8)

    def contend() -> int:
        start.wait(timeout=5)
        admitted = 0
        for _ in range(100):
            try:
                budgets.admit(key)
                admitted += 1
            except BudgetBusy:
                pass
        return admitted

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(contend) for _ in range(8)]
        assert sum(future.result(timeout=10) for future in futures) == 600


@pytest.mark.parametrize("order", ["patient_first", "identity_first", "probe_first"])
def test_exact_pools_and_reserves_in_every_order(clock, order):
    budgets = Budgets(clock=clock)

    def patients() -> None:
        for n in range(1, 10):
            _fill(budgets, family_key(n), 600)
        _refused(budgets, family_key(10))

    def identities() -> None:
        for n in range(1, 10):
            _fill(budgets, totp_key(n), 60)
        _refused(budgets, totp_key(10))
        _refused(budgets, inbound_key(11, 12))

    def probes() -> None:
        _fill(budgets, PROBE, 60)
        _refused(budgets, PROBE)

    steps = {
        "patient_first": (patients, identities, probes),
        "identity_first": (identities, probes, patients),
        "probe_first": (probes, patients, identities),
    }[order]
    for step in steps:
        step()
    assert budgets._buckets[("global", None)].__len__() == 6000


def test_wraps_and_unwraps_share_one_family_limit_and_namespaces_are_separate(clock):
    budgets = Budgets(clock=clock)
    _fill(budgets, totp_key(7), 60)
    _refused(budgets, totp_key(7))
    # The same UUID as an inbound owner is a different namespace.
    budgets.admit(inbound_key(7, 8))


def test_one_login_shares_its_bound_across_addresses_and_an_address_keeps_its_own(clock):
    budgets = Budgets(clock=clock)
    for address in range(100, 160):
        budgets.admit(inbound_key(1, address))
    _refused(budgets, inbound_key(1, 999))
    # Another login is independent ...
    budgets.admit(inbound_key(2, 999))
    # ... and changing owner metadata cannot bypass one address's 60.
    budgets = Budgets(clock=clock)
    for owner in range(1, 61):
        budgets.admit(inbound_key(owner, 500))
    _refused(budgets, inbound_key(61, 500))


def test_refused_attempts_charge_nothing(clock):
    budgets = Budgets(clock=clock)
    _fill(budgets, family_key(1), 600)
    before = budgets.state_size()
    for _ in range(100):
        _refused(budgets, family_key(1))
    assert budgets.state_size() == before
    assert len(budgets._buckets[("global", None)]) == 600


def test_whole_window_expires_and_retry_after_is_never_zero(clock):
    budgets = Budgets(clock=clock)
    _fill(budgets, PROBE, 60)
    clock.advance(59.9999)
    assert _refused(budgets, PROBE) == 1
    clock.advance(0.0001)
    _fill(budgets, PROBE, 60)


def test_the_largest_wait_of_several_saturated_pools_wins(clock):
    budgets = Budgets(clock=clock)
    for n in range(1, 10):
        _fill(budgets, family_key(n), 600)  # patient pool full at t=1000
        clock.advance(1.0)
    # family 10 is new; patient pool's oldest entry is at 1000 → wait 51 s at t=1009.
    assert _refused(budgets, family_key(10)) == 51


def test_a_lower_global_limit_keeps_the_same_reserve(clock):
    budgets = Budgets(global_limit=1000, clock=clock)
    _fill(budgets, family_key(1), 400)
    _refused(budgets, family_key(2))
    for n in range(1, 10):
        _fill(budgets, totp_key(n), 60)
    _fill(budgets, PROBE, 60)
    assert len(budgets._buckets[("global", None)]) == 1000


@pytest.mark.parametrize("raw", ["0", "599", "600", "6001", "1.5", "abc", "-1", "１０００"])
def test_invalid_global_limits_refuse_startup(raw):
    with pytest.raises(RuntimeError, match="601..6000"):
        validate_global_limit(raw)


@pytest.mark.parametrize(("raw", "expected"), [(None, 6000), ("", 6000), ("601", 601)])
def test_valid_global_limits(raw, expected):
    assert validate_global_limit(raw) == expected


def test_churn_of_unique_owners_stays_bounded_and_expired_owners_disappear(clock):
    budgets = Budgets(clock=clock)
    for window in range(3):
        base = window * 100_000
        for n in range(5400):
            budgets.admit(family_key(base + n))
        for n in range(540):
            budgets.admit(inbound_key(base + 50_000 + n, base + 60_000 + n))
        assert budgets.state_size() <= 12_000
        clock.advance(60.0)
    budgets.admit(PROBE)  # one call prunes everything that expired
    assert budgets.state_size() == 0
    assert set(budgets._buckets) == {("global", None), ("probe", None)}


def test_refused_unique_keys_do_not_grow_state(clock):
    budgets = Budgets(clock=clock)
    for n in range(1, 10):
        _fill(budgets, family_key(n), 600)
    size = budgets.state_size()
    for n in range(10, 5000):
        _refused(budgets, family_key(n))
    assert budgets.state_size() == size


@pytest.mark.parametrize("pool", ["patient", "identity", "global"])
def test_eight_threads_contend_for_the_last_slot(pool):
    budgets = Budgets(clock=lambda: 1000.0)
    if pool == "patient":
        for n in range(1, 10):
            _fill(budgets, family_key(n), 600 if n < 9 else 599)
        keys = [family_key(100 + i) for i in range(8)]
    elif pool == "identity":
        for n in range(1, 10):
            _fill(budgets, totp_key(n), 60 if n < 9 else 59)
        keys = [totp_key(100 + i) for i in range(8)]
    else:
        for n in range(1, 10):
            _fill(budgets, family_key(n), 600)
        for n in range(1, 10):
            _fill(budgets, totp_key(n), 60)
        _fill(budgets, PROBE, 59)
        keys = [PROBE] * 8
    start = threading.Barrier(8)

    def one(key: BudgetKey) -> bool:
        start.wait(timeout=5)
        try:
            budgets.admit(key)
        except BudgetBusy:
            return False
        return True

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        outcomes = list(executor.map(one, keys))
    assert outcomes.count(True) == 1


def test_a_denied_family_does_not_block_another_under_contention():
    budgets = Budgets(clock=lambda: 1000.0)
    _fill(budgets, family_key(1), 600)
    start = threading.Barrier(8)

    def run(i: int) -> tuple[int, int]:
        start.wait(timeout=5)
        key = family_key(1 if i % 2 else 2)
        ok = 0
        for _ in range(100):
            try:
                budgets.admit(key)
                ok += 1
            except BudgetBusy:
                pass
        return i % 2, ok

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(run, range(8)))
    assert sum(ok for parity, ok in results if parity) == 0
    assert sum(ok for parity, ok in results if not parity) == 400
