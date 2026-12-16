"""The one home of row-to-DTO mapping, so panels, read models and the API cannot disagree."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast

from app.models.secops import SecopsAlert, SecopsBlock, SecopsMute
from app.schemas.secops import (
    SecopsAlertDetailOut,
    SecopsAlertOut,
    SecopsBlockOut,
    SecopsEventOut,
    SecopsEvidenceOut,
    SecopsMuteOut,
)
from app.services.secops import blocks, mutes, pseudonym
from app.services.secops.constants import BREACH_DEADLINE_S
from app.services.secops.mutes import as_utc
from app.services.secops.rules import RULE_BY_ID, attack_url
from app.services.secops.signals import SIGNALS, SignalKind

_OPEN_BREACH = ("suspected", "confirmed")
# `exfil.key_sweep` keys its `instance` alerts by these, one alert a namespace.
NAMESPACES = cast(frozenset[str], SIGNALS[SignalKind.KMS_KEY_SWEEP].attrs["namespace"])


def _utc(value: datetime | None) -> datetime | None:
    return None if value is None else as_utc(value)


def entity_label(entity_type: str, entity_key: str) -> str:
    if entity_key.startswith("erased:"):
        return "Erased"
    if entity_key == "cleared":
        return "Cleared"
    if entity_key == "summary":
        return "Summary"
    if entity_type == "instance":
        return f"Namespace {entity_key}" if entity_key in NAMESPACES else "Instance"
    if entity_type in ("network", "coarse"):
        # The hex form of pseudonym.network_label, which a key from a URL may not parse into.
        return "net-" + entity_key[:8]
    return f"{entity_type.capitalize()} {entity_key[:8]}"


def _breach_deadline(row: SecopsAlert) -> datetime | None:
    # breach_aware_at survives not_a_breach, and a deadline there would read as still owed.
    if row.breach_aware_at is None or row.breach_assessment not in _OPEN_BREACH:
        return None
    return as_utc(row.breach_aware_at) + timedelta(seconds=BREACH_DEADLINE_S)


def alert_out(row: SecopsAlert) -> SecopsAlertOut:
    # An alert can outlive its rule by two years, and one such row must not fail the whole board.
    rule = RULE_BY_ID.get(row.rule_id)
    return SecopsAlertOut(
        id=row.id,
        rule_id=row.rule_id,
        title=rule.title if rule else row.rule_id,
        category=row.category,
        severity=row.severity,
        mode=row.mode,
        state=row.state,
        entity_type=row.entity_type,
        entity_key=row.entity_key,
        entity_label=entity_label(row.entity_type, row.entity_key),
        occurrences=row.occurrences,
        first_seen_at=as_utc(row.first_seen_at),
        last_seen_at=as_utc(row.last_seen_at),
        assignee_admin_id=row.assignee_admin_id,
        disposition=row.disposition,
        breach_assessment=row.breach_assessment,
        breach_aware_at=_utc(row.breach_aware_at),
        breach_deadline_at=_breach_deadline(row),
        notify_state=row.notify_state,
        notified_at=_utc(row.notified_at),
        external_ref=row.external_ref,
        attack_id=rule.attack_id if rule else "",
    )


def _resolved_by(row: SecopsAlert) -> str | None:
    if row.resolved_at is None:
        return None
    return "system" if row.resolved_by_admin_id is None else "operator"


def alert_detail_out(row: SecopsAlert, recent_events: list[SecopsEventOut]) -> SecopsAlertDetailOut:
    rule = RULE_BY_ID.get(row.rule_id)
    return SecopsAlertDetailOut(
        **alert_out(row).model_dump(),
        description=rule.description if rule else "",
        runbook=rule.runbook if rule else "",
        attack_url=attack_url(rule.attack_id) if rule else "",
        actions_taken=row.actions_taken,
        checks_performed=row.checks_performed,
        evidence=SecopsEvidenceOut.model_validate(row.evidence),
        recent_events=recent_events,
        resolved_at=_utc(row.resolved_at),
        resolved_by=_resolved_by(row),
    )


def block_out(row: SecopsBlock, now: datetime, *, enforcing: bool = True) -> SecopsBlockOut:
    # A row lifted by SQL alone still verifies, and it refuses nobody. Blocks have no expiry sweep,
    # so a row past its end stays in the panel history and must not read as enforced. `enforcing`
    # is false while the switch is off: a process then loads no refused set at all.
    return SecopsBlockOut(
        id=row.id,
        level=row.level,
        network_key=row.network_hash.hex(),
        label=pseudonym.network_label(row.network_hash),
        alert_id=row.alert_id,
        created_at=as_utc(row.created_at),
        expires_at=as_utc(row.expires_at),
        lifted_at=_utc(row.lifted_at),
        enforced=enforcing
        and row.lifted_at is None
        and as_utc(row.expires_at) > now
        and blocks.is_enforced(row),
    )


def mute_out(row: SecopsMute) -> SecopsMuteOut:
    return SecopsMuteOut(
        id=row.id,
        rule_id=row.rule_id,
        entity_type=row.entity_type,
        entity_key=row.entity_key,
        reason=row.reason,
        created_at=as_utc(row.created_at),
        expires_at=as_utc(row.expires_at),
        enforced=mutes.is_enforced(row),
    )
