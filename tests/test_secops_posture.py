"""Posture says what is missing or broken, in fixed text that names no one."""

import asyncio
import json
import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import get_settings
from app.models.admin_security import AdminWebauthnCredential
from app.models.admin_user import AdminRole, AdminUser
from app.models.instance_setting import InstanceSetting
from app.models.secops import SecopsEvent
from app.schemas.secops import SecopsPostureCheckOut
from app.services.secops import db_sensors, deadman, notify, posture, pseudonym, state
from app.services.secops.constants import EVENTS_SIZE_BUDGET_BYTES, TICK_STALE_S
from app.services.secops.sensors import SENSORS
from app.services.secops.signals import SignalKind, category_of

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
GOOD_URL = "https://hooks.example.com/secret-capability"
GOOD_SECRET = "s" * 32
READINGS = replace(
    db_sensors._UNSUPPORTED,
    unsupported=False,
    activity_visible=True,
    copy_visible=True,
    stats_visible=True,
    decoy_live=5,
)


class Redis:
    def __init__(self, *, down=False):
        self.down = down

    async def ping(self):
        if self.down:
            raise ConnectionError("redis down")
        return True


@pytest.fixture
def settings(secops_on):
    return get_settings()


@pytest.fixture(autouse=True)
def no_held_host_verdicts(monkeypatch):
    monkeypatch.setattr(posture, "_host_verdicts", {})


@pytest.fixture
def public_hosts(monkeypatch):
    resolved = []
    monkeypatch.setattr(posture, "validate_public_url", resolved.append)
    return resolved


async def run(session, redis=None) -> dict[str, SecopsPostureCheckOut]:
    out = await posture.posture(session, redis=redis, now=NOW)
    assert out.generated_at == NOW
    return {check.id: check for check in out.checks}


def catalogs(monkeypatch, readings) -> None:
    async def read(_session, _now):
        return readings

    monkeypatch.setattr(db_sensors, "read_catalogs", read)


def tick_map(**overrides) -> dict:
    states = {spec.id: "live" for spec in SENSORS} | overrides
    return {key: {"state": value, "since": NOW.isoformat()} for key, value in states.items()}


async def fresh_tick(session, **fields) -> None:
    tick = {"last_tick_at": (NOW - timedelta(seconds=30)).isoformat(), "sensors": tick_map()}
    await state.write_tick(session, tick | fields)


async def test_every_check_is_present_in_order(db_session, settings):
    checks = await run(db_session)

    declared = SecopsPostureCheckOut.model_fields["id"].annotation.__args__
    assert tuple(checks) == declared
    assert all(check.label and check.detail for check in checks.values())


async def test_client_identity_unverified_proxy_fails_and_says_blocks_refuse_nobody(
    db_session, settings, monkeypatch
):
    monkeypatch.setattr(settings, "client_ip_mode", "unverified_proxy")

    check = (await run(db_session))["client_identity"]

    assert check.status == "fail"
    assert "block" in check.detail


async def test_client_identity_app_platform_warns_naming_the_attestation(
    db_session, settings, monkeypatch
):
    monkeypatch.setattr(settings, "client_ip_mode", "app_platform")

    check = (await run(db_session))["client_identity"]

    assert check.status == "warn"
    assert "attestation" in check.detail


async def test_client_identity_direct_is_ok(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "client_ip_mode", "direct")

    assert (await run(db_session))["client_identity"].status == "ok"


def identity_blind_row(at: datetime) -> SecopsEvent:
    kind = SignalKind.SENSOR_IDENTITY_BLIND.value
    return SecopsEvent(
        bucket=at.replace(second=0, microsecond=0),
        dedupe_key=secrets.token_bytes(32),
        kind=kind,
        category=category_of(kind),
        attrs={},
        count=1,
        first_seen_at=at,
        last_seen_at=at,
        key_id=pseudonym.key_id(),
    )


async def test_client_identity_fails_when_a_process_reported_blind(
    db_session, settings, monkeypatch
):
    """The mode can read fine while a process behind it still sees no verified client."""
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    await fresh_tick(db_session)
    db_session.add(identity_blind_row(NOW - timedelta(minutes=1)))
    await db_session.flush()

    check = (await run(db_session))["client_identity"]

    assert check.status == "fail"
    assert "block" in check.detail


async def test_client_identity_reported_blind_survives_a_dead_tick(
    db_session, settings, monkeypatch
):
    """The flushers outlive the worker, and an outage is when an operator reaches for a block."""
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    last = NOW - timedelta(seconds=TICK_STALE_S + 1)
    await state.write_tick(db_session, {"last_tick_at": last.isoformat(), "sensors": tick_map()})
    db_session.add(identity_blind_row(NOW - timedelta(minutes=1)))
    await db_session.flush()

    check = (await run(db_session))["client_identity"]

    assert check.status == "fail"
    assert "block" in check.detail


async def test_client_identity_forgets_an_old_report(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    db_session.add(identity_blind_row(NOW - timedelta(hours=1)))
    await db_session.flush()

    assert (await run(db_session))["client_identity"].status == "ok"


@pytest.mark.parametrize(("mode", "status"), [("prepare", "warn"), ("enforce", "ok")])
async def test_session_mode(db_session, settings, monkeypatch, mode, status):
    monkeypatch.setattr(settings, "session_mode", mode)

    assert (await run(db_session))["session_mode"].status == status


async def test_mail_delivery_console_backend_fails(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "console")

    assert (await run(db_session))["mail_delivery"].status == "fail"


@pytest.fixture
def smtp(settings, monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "relay.example.com")


async def test_mail_delivery_real_relay_is_ok(db_session, smtp):
    assert (await run(db_session))["mail_delivery"].status == "ok"


@pytest.mark.parametrize("field", ["last_denied_at", "last_digest_failed_at"])
async def test_mail_delivery_recent_failure_fails(db_session, smtp, field):
    await state.write_notify(
        db_session,
        {
            "last_digest_at": (NOW - timedelta(hours=2)).isoformat(),
            field: (NOW - timedelta(minutes=5)).isoformat(),
        },
    )

    assert (await run(db_session))["mail_delivery"].status == "fail"


async def test_mail_delivery_recovers_after_a_later_digest(db_session, smtp):
    await state.write_notify(
        db_session,
        {
            "last_denied_at": (NOW - timedelta(hours=2)).isoformat(),
            "last_digest_at": (NOW - timedelta(minutes=5)).isoformat(),
        },
    )

    assert (await run(db_session))["mail_delivery"].status == "ok"


@pytest.mark.parametrize(
    ("outcomes", "settled"), [(["sent", "failed"], "sent"), (["uncertain"], "uncertain")]
)
async def test_mail_failure_makes_no_claim_about_the_queue(db_session, smtp, outcomes, settled):
    """One delivered recipient settles the alert, and an uncertain send never retries."""
    await notify._record_posture(db_session, outcomes, None, True, NOW - timedelta(minutes=5))

    check = (await run(db_session))["mail_delivery"]

    assert notify._settled_state(outcomes, None, True) == settled
    assert check.status == "fail"
    assert "waiting" not in check.detail


async def test_recipients_none_fails(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_alert_emails", [])

    assert (await run(db_session))["recipients"].status == "fail"


async def test_recipients_env_or_operator_is_ok(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_alert_emails", ["oncall@example.com"])

    check = (await run(db_session))["recipients"]

    assert check.status == "ok"
    assert "oncall" not in check.detail


async def test_webhook_unset_warns(db_session, settings):
    assert (await run(db_session))["webhook"].status == "warn"


async def test_heartbeat_unset_warns(db_session, settings):
    assert (await run(db_session))["heartbeat"].status == "warn"


@pytest.fixture
def webhook(settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr(GOOD_URL))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(GOOD_SECRET))


@pytest.fixture
def heartbeat(settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr(GOOD_URL))


async def test_webhook_good_is_ok_and_detail_never_holds_the_url(db_session, webhook, public_hosts):
    check = (await run(db_session))["webhook"]

    assert check.status == "ok"
    assert public_hosts == [GOOD_URL]
    assert "hooks.example.com" not in check.detail


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("http://hooks.example.com/x", GOOD_SECRET),
        ("https://user:pass@hooks.example.com/x", GOOD_SECRET),
        (GOOD_URL, "short"),
        (GOOD_URL, " " * 40),
    ],
)
async def test_webhook_configured_but_unusable_fails(
    db_session, settings, monkeypatch, public_hosts, url, secret
):
    """`validate_for_production` skips a self-hosted install, and the sender refuses these."""
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr(url))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(secret))

    check = (await run(db_session))["webhook"]

    assert check.status == "fail"
    assert "hooks.example.com" not in check.detail


def refusing(monkeypatch) -> None:
    def refuse(_url):
        raise ValueError("import URL resolves to a non-public address (10.0.0.1) — blocked")

    monkeypatch.setattr(posture, "validate_public_url", refuse)


async def test_webhook_host_refused_by_the_ssrf_guard_fails(db_session, webhook, monkeypatch):
    refusing(monkeypatch)

    check = (await run(db_session))["webhook"]

    assert check.status == "fail"
    assert "10.0.0.1" not in check.detail


async def test_heartbeat_host_refused_by_the_ssrf_guard_fails(db_session, heartbeat, monkeypatch):
    refusing(monkeypatch)

    check = (await run(db_session))["heartbeat"]

    assert check.status == "fail"
    assert "10.0.0.1" not in check.detail


async def test_a_stalled_resolver_is_unknown_and_bounded(db_session, webhook, monkeypatch):
    monkeypatch.setattr(posture, "_RESOLVE_TIMEOUT_S", 0.01)
    release = asyncio.Event()

    async def stalled(_url):
        await release.wait()

    monkeypatch.setattr(posture.asyncio, "to_thread", lambda _fn, url: stalled(url))

    assert (await run(db_session))["webhook"].status == "unknown"


async def test_probes_run_with_no_transaction_open(db_session, webhook, monkeypatch):
    """The auth reads leave one open, and a resolver stall must not hold its pooled connection."""
    await db_session.execute(select(1))
    assert db_session.in_transaction()
    during_probe = []
    monkeypatch.setattr(
        posture,
        "validate_public_url",
        lambda _url: during_probe.append(db_session.in_transaction()),
    )

    await run(db_session)

    assert during_probe == [False]


async def test_polls_of_a_stalled_resolver_share_one_thread(webhook, monkeypatch):
    """A timeout abandons the thread and does not stop it, so each poll would strand another."""
    monkeypatch.setattr(posture, "_RESOLVE_TIMEOUT_S", 0.01)
    started = []
    release = asyncio.Event()

    async def stalled(url):
        started.append(url)
        await release.wait()

    monkeypatch.setattr(posture.asyncio, "to_thread", lambda _fn, url: stalled(url))

    together = await asyncio.gather(*[posture._host_status(GOOD_URL) for _ in range(5)])
    afterwards = await posture._host_status(GOOD_URL)

    assert started == [GOOD_URL]
    assert together == ["unknown"] * 5
    assert afterwards == "unknown"


async def test_a_host_verdict_is_held_and_then_expires(public_hosts, monkeypatch):
    held = [await posture._host_status(GOOD_URL) for _ in range(2)]
    assert held == ["ok", "ok"]
    assert public_hosts == [GOOD_URL]

    monkeypatch.setattr(posture, "_HOST_VERDICT_TTL_S", 0.0)
    await posture._host_status("https://other.example.com/x")
    await posture._host_status("https://other.example.com/x")

    assert public_hosts == [GOOD_URL, *["https://other.example.com/x"] * 2]


async def test_webhook_last_delivery_failed_fails(db_session, webhook, public_hosts):
    await state.write_notify(
        db_session,
        {
            "last_webhook_ok_at": (NOW - timedelta(hours=1)).isoformat(),
            "last_webhook_failed_at": (NOW - timedelta(minutes=1)).isoformat(),
        },
    )

    assert (await run(db_session))["webhook"].status == "fail"


async def test_heartbeat_http_url_fails(db_session, settings, monkeypatch, public_hosts):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("http://beat.example.com/x"))

    assert (await run(db_session))["heartbeat"].status == "fail"
    assert public_hosts == []


async def test_heartbeat_good_is_ok(db_session, heartbeat, public_hosts):
    await fresh_tick(db_session, last_heartbeat_ok_at=NOW.isoformat())

    assert (await run(db_session))["heartbeat"].status == "ok"


async def test_heartbeat_last_ping_failed_fails(db_session, heartbeat, public_hosts):
    await fresh_tick(
        db_session,
        last_heartbeat_ok_at=(NOW - timedelta(hours=1)).isoformat(),
        last_heartbeat_failed_at=(NOW - timedelta(minutes=1)).isoformat(),
    )

    assert (await run(db_session))["heartbeat"].status == "fail"


async def test_heartbeat_failure_stamp_means_nothing_with_the_url_unset(db_session, settings):
    await fresh_tick(db_session, last_heartbeat_failed_at=NOW.isoformat())

    assert (await run(db_session))["heartbeat"].status == "warn"


async def test_heartbeat_on_a_dead_tick_is_unknown(db_session, heartbeat, public_hosts):
    last = NOW - timedelta(seconds=TICK_STALE_S + 1)
    await state.write_tick(db_session, {"last_tick_at": last.isoformat()})

    assert (await run(db_session))["heartbeat"].status == "unknown"


async def test_redis_none_fails(db_session, settings):
    assert (await run(db_session, redis=None))["redis"].status == "fail"


async def test_redis_outage_fails(db_session, settings):
    assert (await run(db_session, redis=Redis(down=True)))["redis"].status == "fail"


async def test_redis_answering_is_ok(db_session, settings):
    assert (await run(db_session, redis=Redis()))["redis"].status == "ok"


async def test_tick_fresh_stale_fails(db_session, settings):
    last = NOW - timedelta(seconds=TICK_STALE_S + 1)
    await state.write_tick(db_session, {"last_tick_at": last.isoformat()})

    assert (await run(db_session))["tick_fresh"].status == "fail"


async def test_tick_fresh_no_tick_ever_fails_after_the_grace(db_session, settings, monkeypatch):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - timedelta(seconds=TICK_STALE_S + 1))

    assert (await run(db_session))["tick_fresh"].status == "fail"


async def test_tick_fresh_no_tick_yet_is_unknown_during_the_grace(
    db_session, settings, monkeypatch, heartbeat, public_hosts
):
    """A restart's grace is no proof that anything ran, so it must not read as a running tick."""
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - timedelta(seconds=TICK_STALE_S - 1))

    checks = await run(db_session)

    assert checks["tick_fresh"].status == "unknown"
    assert "running" not in checks["tick_fresh"].detail
    assert "stopped" not in checks["heartbeat"].detail


async def test_tick_fresh_recent_tick_is_ok(db_session, settings):
    await fresh_tick(db_session)

    assert (await run(db_session))["tick_fresh"].status == "ok"


async def test_tick_fresh_disabled_is_unknown(db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    check = (await run(db_session))["tick_fresh"]

    assert check.status == "unknown"


async def test_feeds_off_is_ok_with_a_detail(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", [])

    check = (await run(db_session))["feeds"]

    assert check.status == "ok"
    assert check.detail


async def test_feeds_configured_but_never_fetched_warns(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", ["tor"])

    assert (await run(db_session))["feeds"].status == "warn"


async def test_feeds_fresh_is_ok(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", ["tor"])
    await state.write_feed(db_session, "tor", {"fetched_at": NOW.isoformat(), "count": 1})

    assert (await run(db_session))["feeds"].status == "ok"


@pytest.fixture
def registered_decoy(monkeypatch):
    """The decoy table is one an extension registers; the core alone has none."""
    monkeypatch.setattr(posture, "decoys", lambda: SimpleNamespace(table="registered_decoy"))


async def test_no_registered_decoy_is_ok(db_session, settings, monkeypatch):
    monkeypatch.setattr(posture, "decoys", lambda: None)
    catalogs(monkeypatch, replace(READINGS, decoy_live=None, audit_live=5))

    check = (await run(db_session))["decoy"]

    assert check.status == "ok"
    assert "No decoy table" in check.detail


@pytest.mark.usefixtures("registered_decoy")
async def test_decoy_unsupported_on_sqlite_is_unknown(db_session, settings):
    assert (await run(db_session))["decoy"].status == "unknown"


@pytest.mark.usefixtures("registered_decoy")
@pytest.mark.parametrize(("live", "status"), [(5, "ok"), (0, "warn"), (None, "unknown")])
async def test_decoy_rows(db_session, settings, monkeypatch, live, status):
    catalogs(monkeypatch, replace(READINGS, decoy_live=live))

    assert (await run(db_session))["decoy"].status == status


@pytest.mark.usefixtures("registered_decoy")
async def test_decoy_gone_while_statistics_read_fails(db_session, settings, monkeypatch):
    """A dropped or renamed table has no statistics row, and that absence is the signal."""
    catalogs(monkeypatch, replace(READINGS, decoy_live=None, audit_live=5))

    check = (await run(db_session))["decoy"]

    assert check.status == "fail"
    assert "missing" in check.detail


@pytest.mark.parametrize(("visible", "status"), [(True, "ok"), (False, "warn"), (None, "unknown")])
async def test_db_role_visibility_reads_the_catalogs(
    db_session, settings, monkeypatch, visible, status
):
    """No stats privilege means another role's COPY is invisible, which is a limit, not a fault."""
    catalogs(monkeypatch, replace(READINGS, stats_visible=visible))

    assert (await run(db_session))["db_role_visibility"].status == status


async def _operator(session, email, *, active=True, passkey=False) -> AdminUser:
    row = AdminUser(
        email=email,
        password_hash="x",
        display_name="x",
        role=AdminRole.admin,
        is_active=active,
    )
    session.add(row)
    await session.flush()
    if passkey:
        session.add(
            AdminWebauthnCredential(
                admin_user_id=row.id, credential_id=email, public_key=b"k", sign_count=0
            )
        )
        await session.flush()
    return row


async def test_operator_passkeys_active_operator_with_none_warns(db_session, settings):
    await _operator(db_session, "a@example.com", passkey=True)
    await _operator(db_session, "b@example.com")

    check = (await run(db_session))["operator_passkeys"]

    assert check.status == "warn"
    assert "example.com" not in check.detail


async def test_operator_passkeys_all_enrolled_is_ok(db_session, settings):
    await _operator(db_session, "a@example.com", passkey=True)
    await _operator(db_session, "b@example.com", active=False)

    assert (await run(db_session))["operator_passkeys"].status == "ok"


@pytest.mark.parametrize(
    ("size", "status"),
    [
        (EVENTS_SIZE_BUDGET_BYTES + 1, "warn"),
        (EVENTS_SIZE_BUDGET_BYTES, "ok"),
        (None, "unknown"),
    ],
)
async def test_table_size_against_budget(db_session, settings, monkeypatch, size, status):
    async def measured(_session):
        return size

    monkeypatch.setattr(posture, "_events_size_bytes", measured)

    assert (await run(db_session))["table_size"].status == status


async def test_table_size_is_unknown_on_sqlite(db_session, settings):
    assert (await run(db_session))["table_size"].status == "unknown"


async def test_no_detail_holds_a_configured_value(
    db_session, settings, monkeypatch, webhook, heartbeat, public_hosts
):
    monkeypatch.setattr(settings, "secops_alert_emails", ["oncall@example.com"])
    await _operator(db_session, "operator@example.com")

    body = (await posture.posture(db_session, redis=Redis(), now=NOW)).model_dump(mode="json")

    text = json.dumps(body)
    for value in (GOOD_URL, "hooks.example.com", GOOD_SECRET, "oncall", "operator@"):
        assert value not in text


# --- Key custody and the tripwires ------------------------------------------------------------

FULL_KEY_POSTURE = {
    "split_tokens": True,
    "canaries_configured": True,
    "spread_alert_on": True,
    "spread_limit_on": False,
}


async def tripwire_row(session, *, age=30, block=FULL_KEY_POSTURE):
    await state.write_kms(
        session,
        {"taken_at": (NOW - timedelta(seconds=age)).isoformat(), "posture": block},
    )


@pytest.mark.parametrize(
    ("backend", "status"), [("service", "ok"), ("vault", "ok"), ("local", "warn")]
)
async def test_key_custody(db_session, settings, monkeypatch, backend, status):
    monkeypatch.setattr(settings, "kms_backend", backend)

    assert (await run(db_session))["key_custody"].status == status


@pytest.mark.parametrize("backend", ["local", "vault"])
async def test_key_tripwires_are_unknown_off_the_key_service(
    db_session, settings, monkeypatch, webhook, backend
):
    monkeypatch.setattr(settings, "kms_backend", backend)
    await tripwire_row(db_session)

    assert (await run(db_session))["key_tripwires"].status == "unknown"


async def test_key_tripwires_are_unknown_with_no_reading(
    db_session, settings, monkeypatch, webhook
):
    monkeypatch.setattr(settings, "kms_backend", "service")

    assert (await run(db_session))["key_tripwires"].status == "unknown"


async def test_key_tripwires_are_unknown_on_a_stale_reading(
    db_session, settings, monkeypatch, webhook
):
    monkeypatch.setattr(settings, "kms_backend", "service")
    await tripwire_row(db_session, age=TICK_STALE_S + 1)

    assert (await run(db_session))["key_tripwires"].status == "unknown"


async def test_key_tripwires_ok(db_session, settings, monkeypatch, webhook, public_hosts):
    """`public_hosts` stubs the resolver: a real lookup fails on a network with no DNS."""
    monkeypatch.setattr(settings, "kms_backend", "service")
    await tripwire_row(db_session)

    assert (await run(db_session))["key_tripwires"].status == "ok"


@pytest.mark.parametrize(
    "block",
    [
        {"split_tokens": False},
        FULL_KEY_POSTURE | {"canaries_configured": False},
        FULL_KEY_POSTURE | {"spread_alert_on": False},
    ],
    ids=["shared token", "no canary", "alert off"],
)
async def test_key_tripwires_fail(db_session, settings, monkeypatch, webhook, block, public_hosts):
    monkeypatch.setattr(settings, "kms_backend", "service")
    await tripwire_row(db_session, block=block)

    assert (await run(db_session))["key_tripwires"].status == "fail"


async def test_key_tripwires_fail_with_no_webhook(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "kms_backend", "service")
    await tripwire_row(db_session)

    check = (await run(db_session))["key_tripwires"]

    assert check.status == "fail"
    assert "off-host" in check.detail


async def test_key_tripwires_fail_on_a_refused_webhook_host(
    db_session, settings, monkeypatch, webhook
):
    monkeypatch.setattr(settings, "kms_backend", "service")
    refusing(monkeypatch)
    await tripwire_row(db_session)

    check = (await run(db_session))["key_tripwires"]

    assert check.status == "fail"
    assert "off-host" in check.detail
    assert "10.0.0.1" not in check.detail


@pytest.mark.parametrize("value", [[1], "edited", 5, None], ids=repr)
async def test_key_tripwires_are_unknown_on_a_row_that_is_no_object(
    db_session, settings, monkeypatch, webhook, value
):
    monkeypatch.setattr(settings, "kms_backend", "service")
    db_session.add(InstanceSetting(key="secops_kms_baseline", value=value))
    await db_session.commit()

    assert (await run(db_session))["key_tripwires"].status == "unknown"


async def test_key_tripwires_fail_on_an_unusable_webhook(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "kms_backend", "service")
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr("http://hooks.example.com/x"))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(GOOD_SECRET))
    await tripwire_row(db_session)

    assert (await run(db_session))["key_tripwires"].status == "fail"
