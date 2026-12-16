"""One home for row-to-DTO mapping, so the panels, the read models and the API cannot drift."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.models.secops import SecopsAlert, SecopsBlock
from app.schemas.secops import SecopsEventOut
from app.services.secops import pseudonym, views
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.blocks import create_block, lift_block
from app.services.secops.constants import BREACH_DEADLINE_S
from app.services.secops.mutes import as_utc, create_mute
from app.services.secops.rules import RULE_BY_ID, TEST_RULE, attack_url

NOW = datetime(2026, 11, 6, 12, 0, 5, 123456, tzinfo=UTC)
HASH = bytes(range(32))
ROTATED = SecretStr("rotated-" * 8)
RULE = RULE_BY_ID["ato.credential_stuffing"]


def alert(**overrides) -> SecopsAlert:
    values = {
        "id": uuid4(),
        "rule_id": RULE.id,
        "category": RULE.category,
        "severity": RULE.severity,
        "mode": RULE.mode,
        "state": "open",
        "entity_type": "network",
        "entity_key": HASH.hex(),
        "occurrences": 3,
        "first_seen_at": NOW,
        "last_seen_at": NOW,
        "evidence": {"observed": 30, "threshold": 20, "window_seconds": 600},
        "actions_taken": [],
        "checks_performed": [],
        "notify_state": "none",
        "key_id": pseudonym.key_id(),
    }
    return SecopsAlert(**(values | overrides))


def test_entity_label_rules():
    assert views.entity_label("network", HASH.hex()) == pseudonym.network_label(HASH)
    assert views.entity_label("coarse", HASH.hex()) == pseudonym.network_label(HASH)
    user = str(uuid4())
    assert views.entity_label("account", user) == f"Account {user[:8]}"
    assert views.entity_label("token", HASH.hex()) == f"Token {HASH.hex()[:8]}"
    assert views.entity_label("operator", user) == f"Operator {user[:8]}"
    assert views.entity_label("subject", HASH.hex()) == f"Subject {HASH.hex()[:8]}"
    assert views.entity_label("family", HASH.hex()) == f"Family {HASH.hex()[:8]}"
    assert views.entity_label("instance", "instance") == "Instance"
    assert views.entity_label("instance", "summary") == "Summary"
    tombstone = pseudonym.tombstone(user)
    for entity_type in ("account", "network", "token"):
        assert views.entity_label(entity_type, tombstone) == "Erased"
        assert views.entity_label(entity_type, "cleared") == "Cleared"


@pytest.mark.parametrize("namespace", ["family", "totp", "inbound_address", "other"])
def test_a_sweep_alert_names_its_namespace(namespace):
    assert views.entity_label("instance", namespace) == f"Namespace {namespace}"


def test_an_instance_key_outside_the_namespaces_reads_instance():
    assert views.entity_label("instance", "retired") == "Instance"


def test_entity_label_never_raises_on_a_key_that_is_not_hex():
    assert views.entity_label("network", "not-hex") == "net-not-hex"


def test_alert_out_carries_rule_fields_and_deadline():
    aware = NOW - timedelta(hours=1)
    row = alert(breach_aware_at=aware, breach_assessment="suspected")

    out = views.alert_out(row)

    assert out.title == RULE.title
    assert out.attack_id == RULE.attack_id
    assert out.entity_label == pseudonym.network_label(HASH)
    assert out.breach_deadline_at == aware + timedelta(seconds=BREACH_DEADLINE_S)
    assert views.alert_out(alert()).breach_deadline_at is None


@pytest.mark.parametrize("assessment", [None, "not_a_breach"])
def test_a_withdrawn_assessment_shows_no_deadline(assessment):
    """`breach_aware_at` survives `not_a_breach`, and a deadline would then read as still owed."""
    row = alert(breach_aware_at=NOW, breach_assessment=assessment)

    out = views.alert_out(row)

    assert out.breach_aware_at == NOW
    assert out.breach_deadline_at is None


def test_confirmed_keeps_the_deadline():
    row = alert(breach_aware_at=NOW, breach_assessment="confirmed")

    assert views.alert_out(row).breach_deadline_at == NOW + timedelta(seconds=BREACH_DEADLINE_S)


def test_alert_out_survives_a_retired_rule():
    """An alert outlives its rule by up to two years, and one such row must not 500 the board."""
    row = alert(rule_id="ato.retired_rule")

    out = views.alert_out(row)
    detail = views.alert_detail_out(row, [])

    assert out.title == "ato.retired_rule"
    assert out.attack_id == ""
    assert (detail.description, detail.runbook, detail.attack_url) == ("", "", "")


def test_datetimes_read_back_naive_are_serialised_as_utc():
    naive = NOW.replace(tzinfo=None)
    row = alert(
        first_seen_at=naive,
        last_seen_at=naive,
        breach_aware_at=naive,
        breach_assessment="suspected",
        notified_at=naive,
        resolved_at=naive,
    )

    detail = views.alert_detail_out(row, [])

    for value in (
        detail.first_seen_at,
        detail.last_seen_at,
        detail.breach_aware_at,
        detail.breach_deadline_at,
        detail.notified_at,
        detail.resolved_at,
    ):
        assert value is not None
        assert value.utcoffset() == timedelta(0)
    assert detail.model_dump(mode="json")["first_seen_at"].endswith("Z")


async def test_alert_detail_out_serialises_the_test_alert(db_session):
    row = alert(
        rule_id=TEST_RULE.id,
        category=TEST_RULE.category,
        severity="critical",
        entity_type="instance",
        entity_key="instance",
        notify_state="pending",
        evidence={"observed": 1, "threshold": 1, "window_seconds": 0},
    )
    db_session.add(row)
    await db_session.flush()
    await db_session.refresh(row)
    event = SecopsEventOut(
        bucket=NOW,
        kind="login.failed",
        category="account",
        count=2,
        first_seen_at=NOW,
        last_seen_at=NOW,
    )

    detail = views.alert_detail_out(row, [event])
    body = detail.model_dump(mode="json")

    assert body["title"] == TEST_RULE.title
    assert body["entity_label"] == "Instance"
    assert body["evidence"] == {"observed": 1, "threshold": 1, "window_seconds": 0}
    assert body["description"] == TEST_RULE.description
    assert body["runbook"] == TEST_RULE.runbook
    assert body["attack_url"] == attack_url(TEST_RULE.attack_id)
    assert [item["kind"] for item in body["recent_events"]] == ["login.failed"]
    assert body["resolved_by"] is None


def test_resolved_by_says_who_closed_it():
    open_row = alert()
    system = alert(state="resolved", resolved_at=NOW)
    operator = alert(state="resolved", resolved_at=NOW, resolved_by_admin_id=uuid4())

    assert views.alert_detail_out(open_row, []).resolved_by is None
    assert views.alert_detail_out(system, []).resolved_by == "system"
    assert views.alert_detail_out(operator, []).resolved_by == "operator"


def test_alert_detail_lists_what_the_operator_recorded():
    row = alert(
        actions_taken=["blocked_network"],
        checks_performed=["reviewed_signins"],
        external_ref="INC-42",
        disposition="contained",
    )

    detail = views.alert_detail_out(row, [])

    assert detail.actions_taken == ["blocked_network"]
    assert detail.checks_performed == ["reviewed_signins"]
    assert detail.external_ref == "INC-42"
    assert detail.disposition == "contained"


async def block(session) -> SecopsBlock:
    return await create_block(
        session,
        level="coarse",
        network_hash=HASH,
        duration="24h",
        actor=CLI_ACTOR,
        alert_id=None,
        now=NOW,
    )


async def test_block_out_and_mute_out_report_enforced(db_session, monkeypatch):
    row = await block(db_session)
    mute = await create_mute(
        db_session,
        mute_id=uuid4(),
        rule_id=RULE.id,
        entity_type="network",
        entity_key=HASH.hex(),
        days=7,
        reason="noisy_rule",
        admin_id=uuid4(),
        now=NOW,
    )
    await db_session.flush()
    await db_session.refresh(row)
    await db_session.refresh(mute)

    block_view = views.block_out(row, NOW)
    mute_view = views.mute_out(mute)

    assert block_view.enforced is True
    assert mute_view.enforced is True
    assert block_view.network_key == HASH.hex()
    assert block_view.label == pseudonym.network_label(HASH)
    assert block_view.level == "coarse"
    assert block_view.lifted_at is None
    assert mute_view.entity_key == HASH.hex()
    assert mute_view.reason == "noisy_rule"
    for value in (
        block_view.created_at,
        block_view.expires_at,
        mute_view.created_at,
        mute_view.expires_at,
    ):
        assert value.utcoffset() == timedelta(0)

    monkeypatch.setattr(get_settings(), "jwt_secret", ROTATED)

    assert views.block_out(row, NOW).enforced is False
    assert views.mute_out(mute).enforced is False


async def test_a_lifted_block_is_never_reported_enforced(db_session):
    row = await block(db_session)
    await db_session.flush()
    await lift_block(db_session, row.id, actor=CLI_ACTOR, now=NOW)

    assert views.block_out(row, NOW).enforced is False


async def test_a_block_lifted_by_sql_is_not_reported_enforced(db_session):
    """Its active MAC still verifies, and it refuses nobody all the same."""
    row = await block(db_session)
    row.lifted_at = NOW

    assert views.block_out(row, NOW).enforced is False


async def test_an_expired_block_is_never_reported_enforced(db_session):
    row = await block(db_session)
    await db_session.flush()
    await db_session.refresh(row)
    ends = as_utc(row.expires_at)

    assert views.block_out(row, ends - timedelta(seconds=1)).enforced is True
    assert views.block_out(row, ends).enforced is False


async def test_block_out_reports_a_lift_in_utc(db_session):
    row = await block(db_session)
    row.lifted_at = NOW.replace(tzinfo=None)

    assert views.block_out(row, NOW).lifted_at == NOW
