"""Secops schema, audit vocabulary and step-up registration."""

import datetime
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.audit.log import (
    AUDIT_FIXED_REASON,
    AuditDetails,
    _prune_reason,
    read_prune_batch_count,
    read_prune_phase,
    sanitize_audit_fields,
)
from app.models import AdminRole, Base, SecopsEvent
from app.models.admin_security import STEP_UP_PURPOSES
from app.models.audit import _SECURITY_ACTIONS, AuditAction, retention_class_for
from app.schemas.admin_auth import ACCEPTED_STEP_UP_PURPOSES
from app.services.admin_factors import STEP_UP_MIN_ROLE
from app.services.retention import RETENTION_RULES

TABLES = (
    "secops_events",
    "secops_alerts",
    "secops_mutes",
    "secops_blocks",
    "secops_unwrap_hourly",
)
ACTIONS = {
    "secops_alert_transition": (
        "acknowledged",
        "assigned",
        "resolved",
        "reopened",
        "suppressed",
        "auto_resolved",
        "promoted",
    ),
    "secops_entity_view": (
        "alert",
        "lookup_user_report",
        "lookup_incident",
        "lookup_support_ticket",
        "lookup_legal_request",
    ),
    "secops_email_reveal": ("alert",),
    "secops_mute_create": ("rule", "entity"),
    "secops_mute_end": ("lifted", "expired", "creator_removed"),
    "secops_block_create": (
        "network_1h",
        "network_24h",
        "network_7d",
        "coarse_1h",
        "coarse_24h",
        "coarse_7d",
    ),
    "secops_block_lift": ("lifted",),
    "secops_account_secured": ("console", "cli"),
    "secops_test_alert": ("cli",),
    "secops_after_restore": ("marked",),
}
NOW = datetime.datetime(2026, 11, 6, 12, tzinfo=datetime.UTC)
CUTOFFS = (NOW, NOW, None)


def test_no_family_id_and_no_foreign_keys():
    for name in TABLES:
        table = Base.metadata.tables[name]
        assert "family_id" not in table.c, name
        assert table.foreign_keys == set(), name


def test_new_actions_are_security_class_with_fixed_reasons():
    for name, templates in ACTIONS.items():
        action = AuditAction(name)
        assert action.name == name
        assert action in _SECURITY_ACTIONS
        assert retention_class_for(action) == "security"
        assert sanitize_audit_fields(action, None, "not a template").reason == AUDIT_FIXED_REASON
        for template in templates:
            assert sanitize_audit_fields(action, None, template).reason == template


def test_step_up_purpose_is_registered_everywhere():
    assert "security_response" in STEP_UP_PURPOSES
    assert "security_response" in ACCEPTED_STEP_UP_PURPOSES
    assert STEP_UP_MIN_ROLE["security_response"] == AdminRole.admin


def test_retention_rules_cover_every_secops_table():
    for name in TABLES:
        rule = RETENTION_RULES[name]
        assert rule.action == "existing", name
        assert "secops_prune" in rule.reason, name


@pytest.mark.asyncio
async def test_user_id_and_subject_hash_never_share_a_row(db_session):
    db_session.add(
        SecopsEvent(
            bucket=NOW,
            dedupe_key=b"\x00" * 32,
            kind="auth.failed",
            category="account",
            user_id=uuid.uuid4(),
            subject_hash=b"\x01" * 32,
            first_seen_at=NOW,
            last_seen_at=NOW,
            key_id="abcd",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()


def test_read_prune_batch_count():
    batch = _prune_reason(AuditDetails(count=7, phase="batch", cutoffs=CUTOFFS))
    complete = _prune_reason(AuditDetails(count=7, phase="complete", cutoffs=CUTOFFS))
    assert read_prune_batch_count(batch) == 7
    assert read_prune_batch_count(complete) is None
    assert read_prune_batch_count(None) is None


def test_read_prune_phase():
    for phase in ("batch", "complete", "failed"):
        reason = _prune_reason(AuditDetails(count=7, phase=phase, cutoffs=CUTOFFS))
        assert read_prune_phase(reason) == phase
    garbled = _prune_reason(AuditDetails(count=7, phase="batch", cutoffs=CUTOFFS)) + " tampered"
    assert read_prune_phase(garbled) is None
    assert read_prune_phase(None) is None
