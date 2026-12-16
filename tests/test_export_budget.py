"""A failed export build must not spend the
per-user export budget.

GET /backup, /archive and /export build the whole artifact before the first byte. The budget
(6 per user per hour, shared with import and the async POST /exports fallback) used to be
charged BEFORE that build, so every build that then failed still counted: six failures and the
user was locked out of backup, export, import and the async fallback for an hour.

The cap still has to bound how many builds RUN (these are whole-corpus, boundary-opening
builds; the public demo account shares one login), so the charge stays up front and a failed
build gives it back. Charging only after success would let an over-limit caller trigger a full
build before being told 429.
"""

from __future__ import annotations

import asyncio
import tempfile
from types import SimpleNamespace

import pytest
from starlette.requests import Request

import app.api.data as data_api
from app.deps import get_redis
from app.main import app
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers

# `_throttle_export`'s per-user cap. A failing build is attempted one MORE time than this, so
# the old charge-before-build code answers the last failing attempt with 429.
_HOURLY_CAP = 6

# 25 min into an hour (and 5 min into a 600 s demo window): the buckets are derived from
# `time.time() // window`, so on the real clock a run crossing hh:00 UTC splits its charges over
# two buckets — an extra changed key, and a 7th request that lands in a fresh bucket and is served.
_PINNED_NOW = 3600 * 500_000 + 1500


def _pin_clock(monkeypatch) -> None:
    """Pin the limiter's clock, which owns both the charge and its refund key."""
    from app.services import ratelimit

    clock = SimpleNamespace(time=lambda: _PINNED_NOW)
    monkeypatch.setattr(ratelimit, "time", clock)


class _FakeRedis:
    """The slice of the Redis API `rate_limit` and the refund use, over a plain dict."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.expiries: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        if key not in self.counts:
            self.expiries.pop(key, None)
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def decr(self, key: str) -> int:
        if key not in self.counts:
            self.expiries.pop(key, None)
        self.counts[key] = self.counts.get(key, 0) - 1
        return self.counts[key]

    async def delete(self, *keys: str) -> int:
        for key in keys:
            self.expiries.pop(key, None)
        return sum(self.counts.pop(k, None) is not None for k in keys)

    async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
        if key not in self.counts or (nx and key in self.expiries):
            return False
        self.expiries[key] = seconds
        return True

    async def ttl(self, key: str) -> int:
        return self.expiries.get(key, -1) if key in self.counts else -2


@pytest.fixture
def fake_redis():
    fake = _FakeRedis()
    app.dependency_overrides[get_redis] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_redis, None)


class _BuildFailed(RuntimeError):
    """Stands in for a build that dies part-way (disk full on the spool, a dropped DB
    connection, a decrypt error)."""


class _ExpireFailureRedis(_FakeRedis):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("injected EXPIRE failure")
        return await super().expire(key, seconds, nx=nx)


@pytest.mark.parametrize(
    "is_demo, mode, windows",
    [(False, "direct", [3600]), (True, "direct", [600, 3600]), (True, "unverified_proxy", [3600])],
)
async def test_successful_export_next_charge_repairs_missing_ttl(
    monkeypatch, is_demo, mode, windows
):
    from app.config import get_settings

    _pin_clock(monkeypatch)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    fake = _ExpireFailureRedis(failures=len(windows))
    current = SimpleNamespace(user=SimpleNamespace(is_demo=is_demo, id="successful-expiry-failure"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    async with data_api._export_budget(current, request, fake):
        pass
    assert sorted(fake.counts.values()) == [1] * len(windows)
    assert fake.expiries == {}

    async with data_api._export_budget(current, request, fake):
        pass
    assert sorted(fake.counts.values()) == [2] * len(windows)
    assert sorted([await fake.ttl(key) for key in fake.counts]) == windows


@pytest.mark.parametrize(
    "is_demo, mode",
    [(False, "direct"), (True, "direct"), (True, "unverified_proxy")],
)
async def test_successful_export_next_charge_preserves_healthy_ttl(monkeypatch, is_demo, mode):
    from app.config import get_settings

    _pin_clock(monkeypatch)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    fake = _FakeRedis()
    current = SimpleNamespace(user=SimpleNamespace(is_demo=is_demo, id="successful-healthy-ttl"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    async with data_api._export_budget(current, request, fake):
        pass
    assert set(fake.expiries) == set(fake.counts)
    fake.expiries = dict.fromkeys(fake.counts, 17)  # only 17 seconds remain in each TTL

    async with data_api._export_budget(current, request, fake):
        pass
    assert set(fake.counts.values()) == {2}
    assert [await fake.ttl(key) for key in fake.counts] == [17] * len(fake.counts)


@pytest.mark.parametrize(
    "is_demo, mode, windows",
    [(False, "direct", [3600]), (True, "direct", [600, 3600]), (True, "unverified_proxy", [3600])],
)
@pytest.mark.parametrize("retained", [0, 1])
async def test_expire_failure_keeps_export_charge_refundable_and_repairs_ttl(
    monkeypatch, is_demo, mode, windows, retained
):
    from app.config import get_settings

    _pin_clock(monkeypatch)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    fake = _ExpireFailureRedis(failures=len(windows) * (retained + 1))
    current = SimpleNamespace(user=SimpleNamespace(is_demo=is_demo, id="expiry-failure"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    if retained:
        async with data_api._export_budget(current, request, fake):
            pass
    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            assert sorted(fake.counts.values()) == [retained + 1] * len(windows)
            assert fake.expiries == {}  # INCR succeeded, but every initial EXPIRE failed.
            raise _BuildFailed("build died after EXPIRE failed")
    assert sorted(fake.counts.values()) == [retained] * len(windows)
    assert set(fake.expiries) == set(fake.counts)
    assert sorted(fake.expiries.values()) == windows


async def test_export_refund_does_not_extend_a_healthy_ttl(monkeypatch):
    _pin_clock(monkeypatch)
    fake = _ExpireFailureRedis(failures=0)
    key = f"rl:dataexport:user:healthy-ttl:{_PINNED_NOW // 3600}"
    fake.counts[key] = 1
    fake.expiries[key] = 17
    current = SimpleNamespace(user=SimpleNamespace(is_demo=False, id="healthy-ttl"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            raise _BuildFailed("build died with an existing TTL")
    assert fake.counts == {key: 1}
    assert fake.expiries == {key: 17}


async def _fail(*_args, **_kwargs):
    raise _BuildFailed("build died")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str]:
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
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit


async def _failing_attempt(client, url: str, headers: dict[str, str]) -> None:
    """One request whose build fails. The failure must surface as the BUILD's error, never as
    a 429 from a budget the earlier failures used up."""
    try:
        resp = await client.get(url, headers=headers)
    except _BuildFailed:
        return  # the test transport re-raises the unhandled build error: the expected outcome
    assert resp.status_code != 429, "a failed build spent the export budget"
    assert resp.status_code >= 500, resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "builder"),
    [
        ("backup", "create_backup_archive"),
        ("archive", "build_portable_archive"),
        ("export", "export_family"),
    ],
)
async def test_a_failed_build_does_not_consume_the_export_budget(
    client, fake_redis, monkeypatch, path, builder
):
    _pin_clock(monkeypatch)
    token, unit = await _ctx(client, f"budget-{path}@example.com")
    url = f"/families/{unit}/{path}"

    headers = await proof_headers(client, _auth(token), unit)
    before = dict(fake_redis.counts)  # sign-up's own rate-limit buckets
    real_builder = getattr(data_api, builder)
    monkeypatch.setattr(data_api, builder, _fail)
    for _ in range(_HOURLY_CAP + 1):
        await _failing_attempt(client, url, headers)
    # Restore only the builder: a blanket undo() would drop the clock pin too.
    monkeypatch.setattr(data_api, builder, real_builder)

    # The budget is intact: the build the user retries once the server recovers is served.
    resp = await client.get(url, headers=headers)
    assert resp.status_code == 200, resp.text
    # ...and the refunds left no negative counter behind: the served build is the one charge.
    spent = [v for k, v in fake_redis.counts.items() if before.get(k) != v]
    assert spent == [1]


@pytest.mark.asyncio
async def test_the_cap_still_stops_the_seventh_build_before_it_runs(
    client, fake_redis, monkeypatch
):
    """The refund must not turn into "charge after success": an over-limit caller is refused
    BEFORE the whole-corpus build starts, not after it has run."""
    _pin_clock(monkeypatch)
    token, unit = await _ctx(client, "budget-cap@example.com")
    builds = 0

    async def _counting_build(*_args, **_kwargs):
        nonlocal builds
        builds += 1
        spool = tempfile.SpooledTemporaryFile(max_size=1024)
        spool.write(b"stub")
        spool.seek(0)
        return spool, "dossiermd-backup.zip"

    monkeypatch.setattr(data_api, "create_backup_archive", _counting_build)
    for _ in range(_HOURLY_CAP):
        resp = await client.get(
            f"/families/{unit}/backup", headers=await proof_headers(client, _auth(token), unit)
        )
        assert resp.status_code == 200, resp.text
    resp = await client.get(f"/families/{unit}/backup", headers=_auth(token))
    assert resp.status_code == 429
    assert builds == _HOURLY_CAP


@pytest.mark.asyncio
async def test_a_failed_demo_build_gives_back_both_demo_buckets():
    """The public demo login is charged against a per-IP AND a global bucket; a failed build
    returns both, or one visitor's failures would eat the whole demo's hourly allowance."""
    fake = _FakeRedis()
    current = SimpleNamespace(user=SimpleNamespace(is_demo=True, id="demo"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})

    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            assert sorted(fake.counts.values()) == [1, 1]  # both charged up front
            raise _BuildFailed("build died")
    assert sorted(fake.counts.values()) == [0, 0]

    # A build that succeeds keeps its charge.
    async with data_api._export_budget(current, request, fake):
        pass
    assert sorted(fake.counts.values()) == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize(("is_demo", "charged"), [(False, [1]), (True, [1, 1])])
async def test_a_cancelled_build_keeps_its_charge(is_demo, charged):
    """A client hang-up cancels the build (CancelledError, a BaseException). That is NOT a failed
    build: refunding it would let a request-and-disconnect loop run unbounded whole-corpus
    builds. `_export_budget` refunds only under `except Exception` — widening it to
    BaseException / CancelledError fails this test."""
    fake = _FakeRedis()
    current = SimpleNamespace(user=SimpleNamespace(is_demo=is_demo, id="u-cancel"))
    request = Request({"type": "http", "client": ("192.0.2.9", 1234), "headers": []})

    with pytest.raises(asyncio.CancelledError):
        async with data_api._export_budget(current, request, fake):
            raise asyncio.CancelledError
    assert sorted(fake.counts.values()) == charged


@pytest.mark.asyncio
async def test_a_refund_after_the_bucket_expired_leaves_no_negative_counter():
    """A build that outlives its window finds the bucket already expired. The refund must not
    recreate it at -1: DECR on a missing key makes one with no TTL, which never expires."""
    fake = _FakeRedis()
    current = SimpleNamespace(user=SimpleNamespace(is_demo=False, id="u1"))
    request = Request({"type": "http", "client": ("198.51.100.1", 1234), "headers": []})

    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            fake.counts.clear()  # the window rolled over mid-build
            raise _BuildFailed("build died")
    assert fake.counts == {}


@pytest.mark.parametrize("mode,expected_network", [("direct", True), ("unverified_proxy", False)])
async def test_demo_refunds_the_exact_optional_hmac_and_global_keys(
    monkeypatch, mode, expected_network
):
    from app.config import get_settings
    from app.services import ratelimit as rl

    _pin_clock(monkeypatch)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    fake = _FakeRedis()
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    current = SimpleNamespace(user=SimpleNamespace(is_demo=True, id="demo"))
    expected = {f"rl:demoexport:all:{_PINNED_NOW // 3600}": 1}
    if expected_network:
        bucket = rl.network_bucket(rl.client_identity(request))
        expected[f"rl:demoexport:ip:{bucket}:{_PINNED_NOW // 600}"] = 1
    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            assert fake.counts == expected
            raise _BuildFailed("synthetic build failure")
    assert fake.counts == dict.fromkeys(expected, 0)
    assert all(
        "203.0.113.7" not in key and "None" not in key and "unknown" not in key
        for key in fake.counts
    )


@pytest.mark.parametrize("mode,boundary", [("direct", 600), ("unverified_proxy", 3600)])
async def test_failed_demo_build_refunds_charged_keys_across_window_rollover(
    monkeypatch, mode, boundary
):
    from app.config import get_settings
    from app.services import ratelimit as rl

    samples = 0

    def now():
        nonlocal samples
        samples += 1
        return boundary - 0.001 if samples == 1 else boundary + 0.001

    clock = SimpleNamespace(time=now)
    monkeypatch.setattr(rl, "time", clock)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    fake = _FakeRedis()
    current = SimpleNamespace(user=SimpleNamespace(is_demo=True, id="demo"))
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})

    with pytest.raises(_BuildFailed):
        async with data_api._export_budget(current, request, fake):
            charged = dict(fake.counts)
            assert sorted(charged.values()) == ([1, 1] if mode == "direct" else [1])
            raise _BuildFailed("build died across rollover")
    assert fake.counts == dict.fromkeys(charged, 0)


# --- Build admission refuses before any build work ---------------------------


@pytest.mark.asyncio
async def test_a_saturated_kdf_lane_refuses_a_protected_archive_before_any_build(
    client, fake_redis, monkeypatch
):
    """The passphrase key is prepared BEFORE the ZIP lease and the build, so a busy
    security-check lane costs no build work, no ZIP slot and no export budget."""
    import threading

    from app.services import cost_admission

    _pin_clock(monkeypatch)
    token, unit = await _ctx(client, "budget-kdf@example.com")
    headers = await proof_headers(client, _auth(token), unit)
    builds: list[object] = []
    slots: list[object] = []

    async def _counting_build(*args, **_kwargs):
        builds.append(args)
        raise AssertionError("no build may start")

    real_slot = data_api.zip_build_slot

    def _observed_slot(*args, **kwargs):
        slots.append(args)
        return real_slot(*args, **kwargs)

    monkeypatch.setattr(data_api, "build_portable_archive", _counting_build)
    monkeypatch.setattr(data_api, "zip_build_slot", _observed_slot)
    stop, entered = threading.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def hold():
        loop.call_soon_threadsafe(entered.set)
        stop.wait(30)

    holders = []
    for _ in range(2):
        entered.clear()
        holders.append(asyncio.create_task(cost_admission.run_kdf(hold)))
        await asyncio.wait_for(entered.wait(), 10)
    before = {k: v for k, v in fake_redis.counts.items() if v}
    try:
        resp = await client.get(
            f"/families/{unit}/archive",
            headers={**headers, "X-Archive-Passphrase": "correct horse battery"},
        )
    finally:
        stop.set()
        await asyncio.gather(*holders)
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"]["code"] == "kdf_busy"
    assert builds == [] and slots == []
    # The charge was given back: every bucket is where it started (a refunded one at 0).
    assert {k: v for k, v in fake_redis.counts.items() if v} == before


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["backup", "archive"])
async def test_full_zip_slots_refuse_before_any_build_and_refund(
    client, fake_redis, monkeypatch, path
):
    import threading

    from app.backup import archive as backup_archive
    from app.services import zip_build

    _pin_clock(monkeypatch)
    token, unit = await _ctx(client, f"budget-zip-{path}@example.com")
    headers = await proof_headers(client, _auth(token), unit)
    reads: list[object] = []
    real_preflight = backup_archive.preflight_backup

    async def _counting_preflight(*args, **kwargs):
        reads.append(args)
        return await real_preflight(*args, **kwargs)

    async def _counting_build(*args, **_kwargs):
        reads.append(args)
        raise AssertionError("no build may start")

    monkeypatch.setattr(backup_archive, "preflight_backup", _counting_preflight)
    monkeypatch.setattr(data_api, "build_portable_archive", _counting_build)
    monkeypatch.setattr(zip_build, "_ZIP_SLOTS", threading.BoundedSemaphore(1))
    assert zip_build._ZIP_SLOTS.acquire(blocking=False)  # the process is full
    before = {k: v for k, v in fake_redis.counts.items() if v}
    resp = await client.get(f"/families/{unit}/{path}", headers=headers)
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"]["code"] == "zip_busy"
    assert resp.headers["retry-after"] == "1"
    assert reads == []
    assert {k: v for k, v in fake_redis.counts.items() if v} == before
