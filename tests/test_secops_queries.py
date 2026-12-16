"""The read models behind the console: aggregates and non-personal fields, from stored state."""

import json
import re
import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import text as raw_sql
from sqlalchemy.exc import DBAPIError

from app import db
from app.audit.log import record_audit
from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.secops import SecopsAlert, SecopsEvent
from app.schemas.secops import SecopsHealthOut
from app.services.secops import deadman, entities, posture, pseudonym, queries, sensors, state
from app.services.secops.actors import CLI_ACTOR, console_actor
from app.services.secops.blocks import create_block
from app.services.secops.constants import BREACH_DEADLINE_S, TICK_STALE_S
from app.services.secops.mutes import create_mute
from app.services.secops.rules import ATTACK_VERSION, RULE_BY_ID, RULES, TEST_RULE
from app.services.secops.sensors import SENSORS
from app.services.secops.signals import SIGNALS, SignalKind, category_of
from tests.operator_cases import operator_bearer, password_hash
from tests.test_secops_drift import advanced_tier_kinds

NOW = datetime(2026, 11, 6, 12, 30, 5, tzinfo=UTC)
HASH = bytes(range(32))
OTHER_HASH = bytes(range(1, 33))
SUBJECT_HASH = bytes(range(2, 34))
TOKEN_HASH = bytes(range(3, 35))
TARGET_HASH = bytes(range(4, 36))
ROTATED = SecretStr("rotated-" * 8)
STUFFING = RULE_BY_ID["ato.credential_stuffing"]
# Every basic-tier rule runs live: a rule an operator has not promoted yet stands in. It is
# not STUFFING, so a shadow fire never adds to STUFFING's own fire count.
SHADOW = replace(RULE_BY_ID["ato.refresh_reuse"], mode="shadow")
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def event(kind, *, at=None, count=1, category=None, **overrides) -> SecopsEvent:
    if isinstance(kind, SignalKind):
        kind = kind.value
    seen = at or NOW - timedelta(minutes=5)
    return SecopsEvent(
        bucket=seen.replace(second=0, microsecond=0),
        dedupe_key=secrets.token_bytes(32),
        kind=kind,
        category=category or category_of(kind),
        attrs=overrides.pop("attrs", {}),
        count=count,
        first_seen_at=seen,
        last_seen_at=seen,
        key_id=pseudonym.key_id(),
        **overrides,
    )


def alert(rule=STUFFING, **overrides) -> SecopsAlert:
    values = {
        "id": uuid4(),
        "rule_id": rule.id,
        "category": rule.category,
        "severity": rule.severity,
        "mode": rule.mode,
        "state": "open",
        "entity_type": "network",
        "entity_key": HASH.hex(),
        "occurrences": 1,
        "first_seen_at": NOW - timedelta(minutes=10),
        "last_seen_at": NOW - timedelta(minutes=1),
        "evidence": {"observed": 30, "threshold": 10, "window_seconds": 900},
        "actions_taken": [],
        "checks_performed": [],
        "notify_state": "none",
        "key_id": pseudonym.key_id(),
    }
    return SecopsAlert(**(values | overrides))


def sensor_map(**overrides) -> dict:
    states = {spec.id: "live" for spec in SENSORS} | overrides
    return {key: {"state": value, "since": NOW.isoformat()} for key, value in states.items()}


async def fresh_tick(session, **fields) -> None:
    tick = {"last_tick_at": (NOW - timedelta(seconds=30)).isoformat(), "sensors": sensor_map()}
    await state.write_tick(session, tick | fields)


async def overview(session, hours=24, redis=None):
    return await queries.overview(session, hours, redis=redis, now=NOW)


async def test_health_has_no_identifiers(db_session, secops_on):
    user = uuid4()
    db_session.add_all(
        [
            alert(severity="critical", entity_type="account", entity_key=str(user)),
            alert(entity_key=OTHER_HASH.hex()),
        ]
    )
    await fresh_tick(db_session, sensors=sensor_map(kms="blind", collector="degraded"))
    await db_session.flush()

    out = await queries.health(db_session, now=NOW)

    body = out.model_dump(mode="json")
    assert set(body) == set(SecopsHealthOut.model_fields)
    assert body["enabled"] is True
    assert body["tick_stale"] is False
    assert body["tick_age_seconds"] == 30
    assert out.tick_at == NOW - timedelta(seconds=30)
    assert out.generated_at == NOW
    assert sorted(body["blind_sensors"]) == ["collector", "kms"]
    assert (body["open_critical"], body["open_high"]) == (1, 1)
    text = json.dumps(body)
    assert str(user) not in text
    assert OTHER_HASH.hex() not in text


async def test_health_when_disabled(db_session):
    assert get_settings().secops_enabled is False

    out = await queries.health(db_session, now=NOW)

    assert out.enabled is False
    assert out.tick_stale is False
    assert out.tick_at is None
    assert out.blind_sensors == []


async def test_health_reads_no_tick_while_switched_off(db_session, monkeypatch):
    # A rollback or a deliberate switch-off leaves the last tick behind: no outage to report.
    assert get_settings().secops_enabled is False
    long_ago = NOW - timedelta(hours=2)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", long_ago)
    await state.write_tick(db_session, {"last_tick_at": long_ago.isoformat()})

    out = await queries.health(db_session, now=NOW)

    assert (out.tick_at, out.tick_age_seconds, out.tick_stale) == (None, None, False)


async def test_health_says_stale_when_no_tick_ever_ran(db_session, secops_on, monkeypatch):
    long_ago = NOW - timedelta(seconds=TICK_STALE_S + 1)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", long_ago)

    out = await queries.health(db_session, now=NOW)

    assert out.tick_stale is True
    assert out.tick_at is None
    assert sorted(out.blind_sensors) == sorted(spec.id for spec in SENSORS)


async def test_health_gives_a_new_process_its_grace(db_session, secops_on, monkeypatch):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - timedelta(seconds=TICK_STALE_S - 1))

    out = await queries.health(db_session, now=NOW)

    assert out.tick_stale is False


@pytest.mark.parametrize(
    ("reading", "listed"),
    [("blind", True), ("degraded", True), ("stale", True), ("off", False), ("unsupported", False)],
)
async def test_health_lists_a_failing_sensor_and_not_an_absent_one(
    db_session, secops_on, reading, listed
):
    await fresh_tick(db_session, sensors=sensor_map(mail=reading))

    out = await queries.health(db_session, now=NOW)

    assert out.blind_sensors == (["mail"] if listed else [])


async def test_open_counts_hold_only_live_unresolved_alerts(db_session, secops_on):
    shadow = SHADOW
    db_session.add_all(
        [
            alert(severity="critical", state="acknowledged", entity_key="a"),
            alert(severity="critical", state="suppressed", entity_key="b"),
            alert(severity="critical", state="resolved", entity_key="c"),
            alert(severity="high", notify_state="pending", state="resolved", entity_key="d"),
            alert(shadow, severity="high", entity_key="e"),
            alert(severity="medium", entity_key="f"),
        ]
    )
    await fresh_tick(db_session)
    await db_session.flush()

    out = await queries.health(db_session, now=NOW)
    board = await overview(db_session)

    assert (out.open_critical, out.open_high) == (1, 0)
    assert board.open_by_severity.model_dump() == {
        "critical": 1,
        "high": 0,
        "medium": 1,
        "low": 0,
    }
    assert sorted(item.entity_key for item in board.attention) == ["a", "f"]


async def test_overview_orders_attention_by_severity(db_session, secops_on):
    for index in range(25):
        db_session.add(alert(severity="low", entity_key=f"low-{index}"))
    db_session.add(alert(severity="medium", entity_key="medium"))
    db_session.add(alert(severity="high", entity_key="old", last_seen_at=NOW - timedelta(hours=9)))
    db_session.add(alert(severity="high", entity_key="new", last_seen_at=NOW - timedelta(hours=1)))
    db_session.add(alert(severity="critical", entity_key="critical"))
    await db_session.flush()

    board = await overview(db_session)

    assert len(board.attention) == 20
    assert [item.entity_key for item in board.attention[:4]] == [
        "critical",
        "new",
        "old",
        "medium",
    ]
    assert board.open_by_severity.low == 25
    assert board.generated_at == NOW
    assert board.hours == 24


async def test_overview_posture_failures_match_posture(db_session, secops_on):
    class Up:
        async def ping(self):
            return True

    class Down:
        async def ping(self):
            raise ConnectionError("redis down")

    counted = []
    for redis in (None, Down(), Up()):
        board = await overview(db_session, redis=redis)
        report = await posture.posture(db_session, redis=redis, now=NOW)

        expected = sum(check.status == "fail" for check in report.checks)
        assert expected > 0
        assert board.posture_failures == expected
        counted.append(expected)

    assert counted[2] == counted[0] - 1


async def test_overview_counts_shadow_fires_in_the_last_day(db_session, secops_on):
    shadow = SHADOW
    db_session.add_all(
        [
            alert(shadow, entity_key="a", occurrences=3),
            alert(shadow, entity_key="b", state="resolved", occurrences=2),
            alert(shadow, entity_key="c", occurrences=9, last_seen_at=NOW - timedelta(hours=25)),
            alert(entity_key="live", occurrences=50),
        ]
    )
    await db_session.flush()

    board = await overview(db_session)

    assert board.shadow_fires_24h == 5


async def test_a_long_lived_alert_never_reports_its_history_as_this_windows_fires(
    db_session, secops_on
):
    """One running total per row: only a row born in the window can vouch for all of it."""
    shadow = SHADOW
    db_session.add_all(
        [
            alert(
                shadow,
                entity_key="old",
                occurrences=10_000,
                first_seen_at=NOW - timedelta(days=45),
                last_seen_at=NOW - timedelta(hours=1),
            ),
            alert(shadow, entity_key="new", occurrences=3, first_seen_at=NOW - timedelta(hours=2)),
        ]
    )
    await db_session.flush()

    board = await overview(db_session)
    rules = await queries.list_rules(db_session, now=NOW)

    assert board.shadow_fires_24h == 4
    assert {item.id: item.fires_30d for item in rules.items}[shadow.id] == 4


async def test_trends_bucket_hourly_by_category(db_session, secops_on):
    hour = NOW.replace(minute=0, second=0)
    db_session.add_all(
        [
            event(SignalKind.LOGIN_FAILED, at=hour + timedelta(minutes=5), count=2),
            event(SignalKind.TWOFA_FAILED, at=hour + timedelta(minutes=20), count=3),
            event(SignalKind.LINK_PROBE, at=hour + timedelta(minutes=5), count=4),
            event(SignalKind.ADMIN_LOGIN_FAILED, at=hour - timedelta(hours=1), count=5),
            event(SignalKind.WEBHOOK_FORGED, at=hour - timedelta(hours=2), count=6),
            event(SignalKind.LOGIN_FAILED, at=hour - timedelta(hours=3), count=7),
            event(
                SignalKind.SENSOR_FLUSHER_ALIVE,
                at=hour + timedelta(minutes=5),
                attrs={"role": "api"},
            ),
        ]
    )
    await db_session.flush()

    board = await overview(db_session, hours=3)

    points = [point.model_dump() for point in board.trends]
    assert points == [
        {
            "bucket": hour - timedelta(hours=2),
            "account": 0,
            "data": 0,
            "operator": 0,
            "platform": 6,
        },
        {
            "bucket": hour - timedelta(hours=1),
            "account": 0,
            "data": 0,
            "operator": 5,
            "platform": 0,
        },
        {"bucket": hour, "account": 5, "data": 4, "operator": 0, "platform": 0},
    ]


async def test_activity_aggregates_only(db_session, secops_on):
    user = uuid4()
    login = {"user_id": user, "network_hash": HASH, "coarse_hash": OTHER_HASH}
    db_session.add_all(
        [
            event(SignalKind.LOGIN_SUCCESS, count=4, attrs={"new_device": 0}, **login),
            event(SignalKind.LOGIN_SUCCESS, count=2, attrs={"new_device": 1}, **login),
            event(SignalKind.LOGIN_FAILED, count=3, subject_hash=SUBJECT_HASH),
            event(SignalKind.PASSKEY_FAILED, count=5),
            event(SignalKind.TWOFA_FAILED, count=6),
            event(SignalKind.RESET_REQUESTED, count=7),
            event(SignalKind.RESET_COMPLETED, count=8),
            event(SignalKind.SESSION_NETWORK_CHANGE, count=9),
            event(SignalKind.ACCESS_FOREIGN_FAMILY, count=10, target_hash=TARGET_HASH),
            event(SignalKind.LINK_PROBE, count=11),
            event("audit.bulk_egress_download", count=12),
            event(SignalKind.PAT_INVALID, count=13, token_hash=TOKEN_HASH),
            event(SignalKind.PAT_DENIED, count=14),
            event(SignalKind.PAT_LIMITED, count=15),
            event(SignalKind.TOKEN_INVALID, count=16, attrs={"reason": "signature"}),
            event(SignalKind.WEBHOOK_FORGED, count=17, attrs={"provider": "postmark"}),
            event(SignalKind.FEED_TOR_SEEN, count=18),
            event(SignalKind.RATE_LIMIT_TRIPPED, count=19, route_class="auth"),
            event(SignalKind.RATE_LIMIT_TRIPPED, count=20, route_class="auth"),
            event(SignalKind.RATE_LIMIT_TRIPPED, count=21, route_class="api_v1"),
            event(SignalKind.PROBE_UNMATCHED, count=22, attrs={"probe_class": "php"}),
            event(SignalKind.PROBE_UNMATCHED, count=23, attrs={"probe_class": "php"}),
            event(SignalKind.PROBE_UNMATCHED, count=24, attrs={"probe_class": "dotfile"}),
            event(SignalKind.SENSOR_FLUSHER_ALIVE, count=99, attrs={"role": "api"}),
            event(SignalKind.LOGIN_FAILED, count=1000, at=NOW - timedelta(hours=25)),
        ]
    )
    await db_session.flush()

    out = await queries.activity(db_session, 24, now=NOW)

    body = out.model_dump(mode="json")
    generated = body.pop("generated_at")
    assert generated.startswith("2026-11-06T12:30:05")
    assert body == {
        "hours": 24,
        "logins_ok": 6,
        "logins_failed": 3,
        "new_device_logins": 2,
        "passkey_failed": 5,
        "twofa_failed": 6,
        "resets_requested": 7,
        "resets_completed": 8,
        "network_changes": 9,
        "foreign_family_refusals": 10,
        "link_probes": 11,
        "bulk_downloads": 12,
        "pat_invalid": 13,
        "pat_denied": 14,
        "pat_limited": 15,
        "token_invalid": 16,
        "webhook_forged": 17,
        "tor_exit_seen": 18,
        "rate_limited_by_route": {"auth": 39, "api_v1": 21},
        "probes_by_class": {"php": 45, "dotfile": 24},
    }
    text = json.dumps(body)
    assert str(user) not in text
    for value in (HASH, OTHER_HASH, SUBJECT_HASH, TOKEN_HASH, TARGET_HASH):
        assert value.hex() not in text


async def test_activity_names_a_rate_limit_row_with_no_route_class(db_session, secops_on):
    db_session.add(event(SignalKind.RATE_LIMIT_TRIPPED, count=2))
    await db_session.flush()

    out = await queries.activity(db_session, 24, now=NOW)

    assert out.rate_limited_by_route == {"other": 2}


class _Cancelled(Exception):
    def __init__(self, sqlstate: str) -> None:
        self.sqlstate = sqlstate


def _failing_execute(sqlstate: str):
    async def execute(*_args, **_kwargs):
        raise DBAPIError("SELECT", {}, _Cancelled(sqlstate))

    return execute


@pytest.mark.parametrize(
    "read",
    [
        lambda session: queries.activity(session, 168, now=NOW),
        lambda session: queries._trends(session, 168, NOW),
    ],
    ids=["activity", "trends"],
)
async def test_a_wide_read_past_its_deadline_answers_503(db_session, secops_on, monkeypatch, read):
    monkeypatch.setattr(db_session, "execute", _failing_execute("57014"))

    with pytest.raises(HTTPException) as refused:
        await read(db_session)

    assert refused.value.status_code == 503
    assert refused.value.detail["code"] == "secops_read_timeout"
    assert refused.value.headers == {"Retry-After": "5"}


async def test_a_wide_read_lets_any_other_database_error_through(
    db_session, secops_on, monkeypatch
):
    monkeypatch.setattr(db_session, "execute", _failing_execute("XX000"))

    with pytest.raises(DBAPIError):
        await queries.activity(db_session, 24, now=NOW)


async def test_events_explorer_returns_only_non_personal_fields(db_session, secops_on):
    user = uuid4()
    admin = uuid4()
    db_session.add_all(
        [
            event(
                SignalKind.LOGIN_SUCCESS,
                user_id=user,
                network_hash=HASH,
                coarse_hash=OTHER_HASH,
                threat_tag="feodo",
                attrs={"new_device": 1},
            ),
            event(SignalKind.LOGIN_FAILED, subject_hash=SUBJECT_HASH, count=2),
            event(
                SignalKind.ACCESS_FOREIGN_FAMILY,
                user_id=user,
                target_hash=TARGET_HASH,
                route_class="family_read",
            ),
            event(SignalKind.PAT_DENIED, token_hash=TOKEN_HASH),
            event("audit.secops_after_restore", admin_id=admin, source_audit_id=uuid4()),
        ]
    )
    await db_session.flush()

    out = await queries.list_events(
        db_session,
        hours=24,
        kind=None,
        category=None,
        route_class=None,
        limit=100,
        offset=0,
        now=NOW,
    )

    body = out.model_dump(mode="json")
    assert len(body["items"]) == 5
    assert set(body["items"][0]) == {
        "bucket",
        "kind",
        "category",
        "route_class",
        "threat_tag",
        "attrs",
        "count",
        "first_seen_at",
        "last_seen_at",
    }
    text = json.dumps(body)
    assert not UUID_TEXT.search(text)
    for value in (HASH, OTHER_HASH, SUBJECT_HASH, TOKEN_HASH, TARGET_HASH):
        assert value.hex() not in text
    assert body["items"][0]["first_seen_at"].endswith("Z")


async def test_events_filter_and_page(db_session, secops_on):
    newest = NOW - timedelta(minutes=1)
    db_session.add_all(
        [
            event(SignalKind.LOGIN_FAILED, at=newest),
            event(SignalKind.LOGIN_FAILED, at=newest - timedelta(minutes=1)),
            event(SignalKind.LOGIN_FAILED, at=newest - timedelta(minutes=2)),
            event(SignalKind.LOGIN_FAILED, at=NOW - timedelta(hours=2)),
            event(SignalKind.RATE_LIMIT_TRIPPED, route_class="auth"),
            event(SignalKind.LINK_PROBE, route_class="public_link"),
        ]
    )
    await db_session.flush()
    window = {"hours": 1, "now": NOW}
    filters = {"kind": None, "category": None, "route_class": None}

    first = await queries.list_events(
        db_session, **window, **filters | {"kind": "login.failed"}, limit=2, offset=0
    )
    second = await queries.list_events(
        db_session, **window, **filters | {"kind": "login.failed"}, limit=2, offset=2
    )
    data = await queries.list_events(
        db_session, **window, **filters | {"category": "data"}, limit=10, offset=0
    )
    routed = await queries.list_events(
        db_session, **window, **filters | {"route_class": "auth"}, limit=10, offset=0
    )

    assert [item.first_seen_at for item in first.items] == [
        newest,
        newest - timedelta(minutes=1),
    ]
    assert first.next_offset == 2
    assert len(second.items) == 1
    assert second.next_offset is None
    assert [item.kind for item in data.items] == ["link.probe"]
    assert [item.kind for item in routed.items] == ["rate_limit.tripped"]


async def test_events_never_list_the_flusher_keepalive(db_session, secops_on):
    db_session.add(event(SignalKind.SENSOR_FLUSHER_ALIVE, attrs={"role": "api"}))
    await db_session.flush()
    filters = {"category": None, "route_class": None, "limit": 10, "offset": 0, "now": NOW}

    everything = await queries.list_events(db_session, hours=24, kind=None, **filters)
    asked = await queries.list_events(db_session, hours=24, kind="sensor.flusher_alive", **filters)

    assert everything.items == []
    assert asked.items == []


async def test_a_retired_kind_renders_raw(db_session, secops_on):
    """Rows outlive the catalog, and `category_of` raises on a kind it no longer knows."""
    db_session.add(event("login.retired", category="account", count=2))
    await db_session.flush()

    out = await queries.list_events(
        db_session,
        hours=24,
        kind=None,
        category=None,
        route_class=None,
        limit=10,
        offset=0,
        now=NOW,
    )

    assert [(item.kind, item.category, item.count) for item in out.items] == [
        ("login.retired", "account", 2)
    ]
    assert (await overview(db_session)).trends[-1].account == 2


async def test_alert_filters_and_paging(db_session, secops_on):
    admin = uuid4()
    db_session.add_all(
        [
            alert(severity="critical", entity_key="a", assignee_admin_id=admin),
            alert(severity="high", entity_key="b"),
            alert(severity="medium", entity_key="c", state="resolved"),
            alert(
                RULE_BY_ID["platform.key_integrity"],
                severity="low",
                entity_type="instance",
                entity_key="instance",
            ),
        ]
    )
    await db_session.flush()
    nothing = {"state": None, "severity": None, "category": None, "assignee": None}

    first = await queries.list_alerts(db_session, **nothing, limit=2, offset=0)
    rest = await queries.list_alerts(db_session, **nothing, limit=2, offset=2)
    resolved = await queries.list_alerts(
        db_session, **nothing | {"state": "resolved"}, limit=10, offset=0
    )
    high = await queries.list_alerts(
        db_session, **nothing | {"severity": "high"}, limit=10, offset=0
    )
    platform = await queries.list_alerts(
        db_session, **nothing | {"category": "platform"}, limit=10, offset=0
    )
    assigned = await queries.list_alerts(
        db_session, **nothing | {"assignee": admin}, limit=10, offset=0
    )

    assert [item.entity_key for item in first.items] == ["a", "b"]
    assert first.next_offset == 2
    assert [item.entity_key for item in rest.items] == ["c", "instance"]
    assert rest.next_offset is None
    assert [item.entity_key for item in resolved.items] == ["c"]
    assert [item.entity_key for item in high.items] == ["b"]
    assert [item.entity_key for item in platform.items] == ["instance"]
    assert [item.entity_key for item in assigned.items] == ["a"]


async def test_alert_listing_serialises_aware_utc(db_session, secops_on):
    db_session.add(alert())
    await db_session.commit()
    db_session.expire_all()

    out = await queries.list_alerts(
        db_session, state=None, severity=None, category=None, assignee=None, limit=1, offset=0
    )

    assert out.items[0].first_seen_at.utcoffset() == timedelta(0)


async def test_alert_detail_lists_only_this_entitys_recent_events(db_session, secops_on):
    row = alert()
    db_session.add_all(
        [
            row,
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=2),
            event(SignalKind.LOGIN_FAILED, network_hash=OTHER_HASH, count=3),
            event(SignalKind.LOGIN_SUCCESS, network_hash=HASH, count=4),
            event(
                SignalKind.LOGIN_FAILED,
                network_hash=HASH,
                count=5,
                at=NOW - timedelta(hours=3),
            ),
        ]
    )
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [(item.kind, item.count) for item in detail.recent_events] == [("login.failed", 2)]
    assert detail.description == STUFFING.description
    assert detail.evidence.threshold == 10


@pytest.mark.parametrize(
    ("entity_type", "column"),
    [("network", "network_hash"), ("coarse", "coarse_hash"), ("family", "target_hash")],
)
async def test_alert_detail_finds_events_by_every_pseudonymous_entity_form(
    db_session, secops_on, entity_type, column
):
    row = alert(entity_type=entity_type, entity_key=HASH.hex())
    db_session.add_all([row, event(SignalKind.LOGIN_FAILED, count=2, **{column: HASH})])
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [2]


@pytest.mark.parametrize("state", ["open", "acknowledged", "suppressed", "resolved"])
@pytest.mark.parametrize(
    ("entity_type", "column", "value"),
    [
        ("account", "user_id", "uuid"),
        ("operator", "admin_id", "uuid"),
        ("token", "token_hash", TOKEN_HASH),
        ("subject", "subject_hash", SUBJECT_HASH),
    ],
)
async def test_alert_detail_never_lists_a_principals_events(
    db_session, secops_on, entity_type, column, value, state
):
    value = uuid4() if value == "uuid" else value
    key = str(value) if isinstance(value, UUID) else value.hex()
    row = alert(entity_type=entity_type, entity_key=key, state=state)
    db_session.add_all([row, event(SignalKind.LOGIN_FAILED, count=2, **{column: value})])
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert detail.recent_events == []


async def test_alert_detail_window_ends_at_the_alerts_own_last_seen(db_session, secops_on):
    closed = NOW - timedelta(hours=2)
    row = alert(state="resolved", first_seen_at=closed, last_seen_at=closed, resolved_at=closed)
    db_session.add_all(
        [
            row,
            event(
                SignalKind.LOGIN_FAILED,
                network_hash=HASH,
                count=2,
                at=closed - timedelta(minutes=5),
            ),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=3, at=closed),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=4),
        ]
    )
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert sorted(item.count for item in detail.recent_events) == [2, 3]


async def _transition_at(session, row, reason, at, actor_type=ActorType.admin):
    audit = await record_audit(
        session,
        actor_type=actor_type,
        actor_id=str(uuid4()),
        action=AuditAction.secops_alert_transition,
        resource=str(row.id),
        reason=reason,
    )
    audit.created_at = at


async def _reopened_network_alert(session, *, closed_at, seen_since=None):
    """Evidence at NOW-3h; closed; activity while closed; reopened at NOW-30m."""
    evidence_at = NOW - timedelta(hours=3)
    reopened = NOW - timedelta(minutes=30)
    row = alert(first_seen_at=evidence_at, last_seen_at=seen_since or reopened)
    session.add_all(
        [
            row,
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=2, at=evidence_at),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=3, at=NOW - timedelta(hours=1)),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=4, at=reopened),
        ]
    )
    await _transition_at(session, row, "resolved", closed_at)
    await _transition_at(session, row, "reopened", reopened)
    await session.flush()
    return row


async def test_a_reopened_alert_lists_its_evidence_and_nothing_from_while_it_was_closed(
    db_session, secops_on
):
    row = await _reopened_network_alert(db_session, closed_at=NOW - timedelta(hours=2, minutes=55))

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [2]


async def test_an_auto_closed_then_reopened_alert_lists_the_evidence_before_its_quiet_spell(
    db_session, secops_on
):
    evidence_at = NOW - timedelta(days=15)
    closed_at = evidence_at + timedelta(days=14, minutes=1)
    reopened = NOW - timedelta(minutes=30)
    row = alert(first_seen_at=evidence_at, last_seen_at=reopened)
    db_session.add_all(
        [
            row,
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=2, at=evidence_at),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=3, at=closed_at),
            event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=4, at=reopened),
        ]
    )
    await _transition_at(db_session, row, "auto_resolved", closed_at, ActorType.system)
    await _transition_at(db_session, row, "reopened", reopened)
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [2]


async def test_a_second_reopen_lists_nothing_from_before_the_first(db_session, secops_on):
    first_reopen = NOW - timedelta(hours=2, minutes=50)
    row = alert(first_seen_at=NOW - timedelta(hours=3), last_seen_at=NOW - timedelta(minutes=30))
    db_session.add_all(
        [
            row,
            event(
                SignalKind.LOGIN_FAILED,
                network_hash=HASH,
                count=3,
                at=first_reopen - timedelta(minutes=2),
            ),
            event(
                SignalKind.LOGIN_FAILED,
                network_hash=HASH,
                count=6,
                at=first_reopen + timedelta(minutes=2),
            ),
        ]
    )
    await _transition_at(db_session, row, "resolved", NOW - timedelta(hours=2, minutes=55))
    await _transition_at(db_session, row, "reopened", first_reopen)
    await _transition_at(db_session, row, "resolved", NOW - timedelta(hours=2, minutes=45))
    await _transition_at(db_session, row, "reopened", NOW - timedelta(minutes=30))
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [6]


async def test_a_reopened_alert_that_fired_again_lists_its_new_evidence(db_session, secops_on):
    refired = NOW - timedelta(minutes=5)
    row = await _reopened_network_alert(
        db_session, closed_at=NOW - timedelta(hours=2, minutes=55), seen_since=refired
    )
    db_session.add(event(SignalKind.LOGIN_FAILED, network_hash=HASH, count=5, at=refired))
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [5]


async def test_a_closed_account_alert_lists_no_later_sign_in_over_http(client, secops_on):
    now = datetime.now(UTC)
    closed = now - timedelta(days=40)
    user_id = uuid4()
    email = f"admin-{uuid4().hex[:10]}@example.com"
    async with db.SessionLocal() as session:
        session.add(
            AdminUser(
                email=email, password_hash=password_hash(), display_name="ops", role=AdminRole.admin
            )
        )
        row = alert(
            RULE_BY_ID["ato.brute_force"],
            entity_type="account",
            entity_key=str(user_id),
            state="resolved",
            first_seen_at=closed,
            last_seen_at=closed,
            resolved_at=closed,
        )
        session.add_all(
            [
                row,
                event(SignalKind.LOGIN_FAILED, user_id=user_id, at=closed - timedelta(minutes=1)),
                event(SignalKind.LOGIN_FAILED, user_id=user_id, at=now - timedelta(minutes=2)),
            ]
        )
        await session.commit()
    headers = {"Authorization": f"Bearer {await operator_bearer(client, email=email)}"}

    reply = await client.get(f"/admin/secops/alerts/{row.id}", headers=headers)

    assert reply.status_code == 200, reply.text
    assert reply.json()["state"] == "resolved"
    assert reply.json()["recent_events"] == []


async def test_instance_alert_lists_the_rules_kinds(db_session, secops_on):
    rule = RULE_BY_ID["platform.key_integrity"]
    row = alert(rule, entity_type="instance", entity_key="instance")
    db_session.add_all(
        [
            row,
            event(SignalKind.KMS_INTEGRITY, count=6),
            event(SignalKind.LOGIN_FAILED, count=7),
        ]
    )
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [6]


@pytest.mark.parametrize(
    ("entity_type", "entity_key"),
    [
        ("account", f"erased:{'0' * 32}"),
        ("network", "cleared"),
        ("account", "not-a-uuid"),
        ("network", "not-hex"),
    ],
)
async def test_alert_detail_survives_a_key_that_names_nobody(
    db_session, secops_on, entity_type, entity_key
):
    row = alert(entity_type=entity_type, entity_key=entity_key)
    db_session.add_all([row, event(SignalKind.LOGIN_FAILED, network_hash=HASH)])
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert detail.recent_events == []


async def test_alert_detail_serialises_a_retired_rule_and_the_test_alert(db_session, secops_on):
    retired = alert(rule_id="ato.retired_rule", entity_key="a")
    test = alert(
        TEST_RULE,
        severity="critical",
        entity_type="instance",
        entity_key="instance",
        evidence={"observed": 1, "threshold": 1, "window_seconds": 0},
    )
    db_session.add_all([retired, test])
    await db_session.flush()

    assert (await queries.alert_detail(db_session, retired.id, now=NOW)).recent_events == []
    assert (await queries.alert_detail(db_session, test.id, now=NOW)).title == TEST_RULE.title


async def test_missing_alert_is_a_string_code(db_session, secops_on):
    with pytest.raises(HTTPException) as refused:
        await queries.alert_detail(db_session, uuid4(), now=NOW)

    assert refused.value.status_code == 404
    assert refused.value.detail == "alert_not_found"


async def test_rule_list_reports_off_in_prepare(db_session, secops_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")

    prepared = await queries.list_rules(db_session, now=NOW)

    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    enforced = await queries.list_rules(db_session, now=NOW)

    assert [item.id for item in prepared.items] == [rule.id for rule in RULES]
    assert prepared.attack_version == ATTACK_VERSION
    assert [item.id for item in prepared.items if item.reported_off] == ["ato.refresh_reuse"]
    assert not any(item.reported_off for item in enforced.items)


async def test_fires_30d(db_session, secops_on):
    days = timedelta(days=1)
    db_session.add_all(
        [
            alert(entity_key="a", occurrences=3, last_seen_at=NOW - 10 * days),
            alert(entity_key="b", occurrences=2, state="resolved", last_seen_at=NOW - days),
            alert(entity_key="c", occurrences=7, last_seen_at=NOW - 31 * days),
        ]
    )
    await db_session.flush()

    out = await queries.list_rules(db_session, now=NOW)

    fires = {item.id: item.fires_30d for item in out.items}
    assert fires[STUFFING.id] == 5
    assert fires["ato.brute_force"] == 0


async def test_rule_list_shows_the_last_failure_after_recovery(db_session, secops_on):
    failed_at = NOW - timedelta(days=2)
    await fresh_tick(
        db_session,
        rule_failures={STUFFING.id: failed_at.isoformat(), "ato.brute_force": "garbage"},
    )

    out = await queries.list_rules(db_session, now=NOW)

    failures = {item.id: item.last_failure_at for item in out.items}
    assert failures[STUFFING.id] == failed_at
    assert failures["ato.brute_force"] is None
    assert failures["ato.recovery_used"] is None


async def _mute(session, **overrides):
    values = {
        "mute_id": uuid4(),
        "rule_id": STUFFING.id,
        "entity_type": "network",
        "entity_key": HASH.hex(),
        "days": 7,
        "reason": "noisy_rule",
        "admin_id": uuid4(),
        "now": NOW,
    }
    return await create_mute(session, **(values | overrides))


async def test_mutes_show_enforced_false_after_rotation(db_session, secops_on, monkeypatch):
    mute = await _mute(db_session)
    await db_session.flush()

    before = await queries.list_rules(db_session, now=NOW)
    monkeypatch.setattr(get_settings(), "jwt_secret", ROTATED)
    after = await queries.list_rules(db_session, now=NOW)

    held = {item.id: item for item in before.items}[STUFFING.id].mutes
    rotated = {item.id: item for item in after.items}[STUFFING.id].mutes
    assert [(item.id, item.enforced) for item in held] == [(mute.id, True)]
    assert [(item.id, item.enforced) for item in rotated] == [(mute.id, False)]


async def test_rule_list_leaves_out_ended_and_expired_mutes(db_session, secops_on):
    ended = await _mute(db_session)
    ended.ended_at = NOW
    ended.end_reason = "lifted"
    await _mute(db_session, now=NOW - timedelta(days=8))
    await db_session.flush()

    out = await queries.list_rules(db_session, now=NOW)

    assert {item.id: item for item in out.items}[STUFFING.id].mutes == []


async def test_sensor_state_comes_from_the_server(db_session, secops_on, monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("a console poll must not probe")

    monkeypatch.setattr(sensors, "evaluate", forbidden)
    await fresh_tick(db_session, sensors=sensor_map(kms="blind"))

    listed = await queries.list_sensors(db_session, now=NOW)
    board = await overview(db_session)

    states = {item.id: item.state for item in listed.items}
    assert [item.id for item in listed.items] == [spec.id for spec in SENSORS]
    assert states["kms"] == "blind"
    assert states["collector"] == "live"
    assert listed.items[0].since == NOW
    assert listed.items[0].cannot_see == SENSORS[0].cannot_see
    assert {item.id: item.state for item in board.sensors} == states


async def test_a_dead_tick_reads_stale_on_every_sensor(db_session, secops_on):
    last = NOW - timedelta(seconds=TICK_STALE_S + 1)
    await state.write_tick(db_session, {"last_tick_at": last.isoformat(), "sensors": sensor_map()})

    listed = await queries.list_sensors(db_session, now=NOW)

    assert {item.state for item in listed.items} == {"stale"}


async def test_sensor_list_reports_feeds(db_session, secops_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_feeds", ["feodo", "tor"])
    fetched_at = NOW - timedelta(hours=1)
    await state.write_feed(
        db_session,
        "feodo",
        {"fetched_at": fetched_at.isoformat(), "count": 12, "entries": ["203.0.113.0/24"]},
    )

    out = await queries.list_sensors(db_session, now=NOW)

    feeds = {item.id: item for item in out.feeds}
    assert list(feeds) == ["feodo", "drop", "tor"]
    assert (feeds["feodo"].enabled, feeds["feodo"].fetched_at) == (True, fetched_at)
    assert feeds["feodo"].count == 12
    assert feeds["feodo"].licence
    assert (feeds["drop"].enabled, feeds["drop"].fetched_at) == (False, None)
    assert (feeds["tor"].enabled, feeds["tor"].count) == (True, 0)
    assert "203.0.113" not in out.model_dump_json()


async def test_breach_deadline_is_72_hours_after_awareness(db_session, secops_on):
    aware = NOW - timedelta(hours=1)
    row = alert(breach_assessment="suspected", breach_aware_at=aware)
    db_session.add(row)
    await db_session.flush()

    detail = await queries.alert_detail(db_session, row.id, now=NOW)

    assert detail.breach_deadline_at == aware + timedelta(seconds=BREACH_DEADLINE_S)
    assert BREACH_DEADLINE_S == 72 * 3600


async def _block(session, level="network", key=HASH, now=NOW):
    return await create_block(
        session,
        level=level,
        network_hash=key,
        duration="24h",
        actor=CLI_ACTOR,
        alert_id=None,
        now=now,
    )


class _NoSketch:
    async def pfcount(self, *keys):
        return 0


async def test_block_preview_ignores_a_networks_rows_under_a_rotated_secret(db_session, secops_on):
    # A mature install under the current secret, and a network seen only before the rotation.
    old = event(SignalKind.LOGIN_FAILED, at=NOW - timedelta(days=20), network_hash=HASH)
    old.key_id = "0" * 16
    db_session.add_all(
        [event(SignalKind.PAT_USED, at=NOW - timedelta(days=30), network_hash=OTHER_HASH), old]
    )
    await db_session.flush()

    preview = await entities.block_preview(
        db_session, "network", HASH.hex(), redis=_NoSketch(), now=NOW
    )

    assert (preview.coverage_days, preview.coverage_complete) == (0, False)
    assert preview.confirmation_phrase == entities.COVERAGE_PHRASE


async def test_response_view_lists_active_blocks(db_session, secops_on):
    live = await _block(db_session)
    await _block(db_session, key=OTHER_HASH, now=NOW - timedelta(days=2))
    await db_session.flush()

    out = await queries.response_view(db_session, now=NOW)

    assert [(item.id, item.enforced) for item in out.items] == [(live.id, True)]


async def test_response_view_lists_history_without_identifiers(db_session, secops_on):
    admin = uuid4()
    user = uuid4()
    token = uuid4()
    operator = console_actor(admin)
    block = await _block(db_session)
    mute = await _mute(db_session, admin_id=admin)
    await record_audit(
        db_session,
        actor_type=operator.actor_type,
        actor_id=operator.actor_id,
        action=AuditAction.secops_account_secured,
        resource=str(user),
        reason="console",
    )
    await record_audit(
        db_session,
        actor_type=operator.actor_type,
        actor_id=operator.actor_id,
        action=AuditAction.api_token_revoke,
        resource=str(token),
    )
    await record_audit(
        db_session,
        actor_type=CLI_ACTOR.actor_type,
        actor_id=CLI_ACTOR.actor_id,
        action=AuditAction.api_token_revoke,
        resource=str(uuid4()),
    )
    await record_audit(
        db_session,
        actor_type=CLI_ACTOR.actor_type,
        actor_id=CLI_ACTOR.actor_id,
        action=AuditAction.secops_after_restore,
        reason="marked",
    )
    await db_session.flush()

    out = await queries.response_view(db_session, now=NOW)

    body = out.model_dump(mode="json")
    history = [(row["action"], row["reason"]) for row in body["history"]]
    assert sorted(action for action, _ in history) == [
        "api_token_revoke",
        "api_token_revoke",
        "secops_account_secured",
        "secops_after_restore",
        "secops_block_create",
        "secops_mute_create",
    ]
    assert ("secops_account_secured", "console") in history
    assert ("secops_after_restore", "marked") in history
    resources = {row["action"]: row["resource"] for row in body["history"]}
    assert resources["secops_block_create"] == str(block.id)
    assert resources["secops_mute_create"] == str(mute.id)
    assert resources["secops_account_secured"] is None
    assert resources["api_token_revoke"] is None
    text = json.dumps(body["history"])
    for value in (str(user), str(token), str(admin), HASH.hex(), "net-", "cli"):
        assert value not in text


async def test_response_history_leaves_out_a_patient_revoking_their_own_token(
    db_session, secops_on
):
    await record_audit(
        db_session,
        actor_type=ActorType.user,
        actor_id=str(uuid4()),
        action=AuditAction.api_token_revoke,
        resource=str(uuid4()),
    )
    await db_session.flush()

    out = await queries.response_view(db_session, now=NOW)

    assert out.history == []


async def test_response_history_is_newest_first_and_bounded(db_session, secops_on):
    for _ in range(queries.HISTORY_LIMIT + 1):
        await _block(db_session, key=secrets.token_bytes(32))
    await db_session.flush()

    out = await queries.response_view(db_session, now=NOW)

    assert len(out.history) == queries.HISTORY_LIMIT
    times = [row.at for row in out.history]
    assert times == sorted(times, reverse=True)
    assert all(row.at.utcoffset() == timedelta(0) for row in out.history)


@pytest.mark.pg
async def test_read_models_and_posture_on_postgres(pg_client, secops_pg_clean, secops_on):
    """The two-path JSON group-by, the severity CASE, the fire sum and the catalog reads."""
    now = datetime.now(UTC)
    at = now - timedelta(minutes=5)
    seen = {"first_seen_at": at, "last_seen_at": at}
    async with db.SessionLocal() as session:
        session.add_all(
            [
                event(SignalKind.PROBE_UNMATCHED, at=at, count=3, attrs={"probe_class": "php"}),
                event(SignalKind.PROBE_UNMATCHED, at=at, count=4, attrs={"probe_class": "dotfile"}),
                event(SignalKind.PROBE_UNMATCHED, at=at, count=2, attrs={"probe_class": "php"}),
                alert(severity="low", entity_key="low", occurrences=7, **seen),
                alert(severity="critical", entity_key="critical", **seen),
                alert(
                    SHADOW,
                    entity_key="shadow",
                    occurrences=9,
                    **seen,
                ),
            ]
        )
        await session.commit()

    async with db.SessionLocal() as session:
        activity = await queries.activity(session, 24, now=now)
        board = await queries.overview(session, 24, redis=None, now=now)
        alerts = await queries.list_alerts(
            session, state=None, severity=None, category=None, assignee=None, limit=2, offset=0
        )
        rules = await queries.list_rules(session, now=now)
        report = await posture.posture(session, redis=None, now=now)

    assert activity.probes_by_class == {"php": 5, "dotfile": 4}
    assert board.shadow_fires_24h == 9
    assert [item.entity_key for item in alerts.items] == ["critical", "shadow"]
    assert {item.id: item.fires_30d for item in rules.items}[STUFFING.id] == 8
    checks = {check.id: check.status for check in report.checks}
    assert checks["table_size"] == "ok"
    assert checks["decoy"] != "unknown"
    assert checks["db_role_visibility"] != "unknown"


@pytest.mark.pg
async def test_a_reopened_alert_lists_its_evidence_on_postgres(
    pg_client, secops_pg_clean, secops_on
):
    async with db.SessionLocal() as session:
        row = await _reopened_network_alert(session, closed_at=NOW - timedelta(hours=2, minutes=55))
        await session.commit()

    async with db.SessionLocal() as session:
        detail = await queries.alert_detail(session, row.id, now=NOW)

    assert [item.count for item in detail.recent_events] == [2]


@pytest.mark.pg
async def test_wide_console_reads_carry_a_statement_timeout_on_postgres(
    pg_client, secops_pg_clean, secops_on
):
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        session.add(event(SignalKind.LOGIN_FAILED, at=now - timedelta(minutes=5), count=2))
        await session.commit()

    for read in (
        lambda session: queries.activity(session, 168, now=now),
        lambda session: queries._trends(session, 168, now),
    ):
        async with db.SessionLocal() as session:
            await read(session)
            assert await session.scalar(raw_sql("SHOW statement_timeout")) == "5s"
        async with db.SessionLocal() as session:
            assert await session.scalar(raw_sql("SHOW statement_timeout")) != "5s"


async def test_board_kinds_cover_every_signal_no_rule_reads():
    read_by_rules = {kind for rule in RULES for kind in rule.kinds} | advanced_tier_kinds()
    carved_out = {SignalKind.SENSOR_FLUSHER_ALIVE.value}

    assert {kind.value for kind in SIGNALS} - read_by_rules - carved_out <= queries.BOARD_KINDS
    assert "audit.secops_after_restore" in queries.BOARD_KINDS
    assert SignalKind.SENSOR_FLUSHER_ALIVE.value not in queries.BOARD_KINDS
