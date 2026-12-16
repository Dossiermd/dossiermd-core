"""The closed rule catalog: what each detection fires on and what an operator does about it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from app.extensions import extension_secops_rules
from app.models.audit import AuditAction

Severity = Literal["low", "medium", "high", "critical"]
GroupField = Literal["user_id", "admin_id", "network_hash", "coarse_hash", "token_hash"]
Metric = Literal["sum", "distinct_principal", "distinct_target", "custom"]
ENTITY_FOR_GROUP: Mapping[GroupField, str] = MappingProxyType(
    {
        "user_id": "account",
        "admin_id": "operator",
        "network_hash": "network",
        "coarse_hash": "coarse",
        "token_hash": "token",
    }
)


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    category: Literal["ato", "exfil", "database", "operator", "platform"]
    severity: Severity
    mode: Literal["shadow", "live"]
    attack_id: str
    entity_type: str
    shape: Literal["threshold", "custom"]
    kinds: tuple[str, ...]
    window_seconds: int
    threshold: int
    metric: Metric = "sum"
    group_by: tuple[GroupField, ...] = ()
    attr_filter: tuple[tuple[str, str], ...] = ()
    threat_tags: tuple[str, ...] = ()
    unmutable: bool = False
    entity_unmutable: bool = False
    requires_enforce: bool = False
    # The `DbDeltas` fields a custom rule reads. A delta waits until every rule that reads it ran.
    reads_db: tuple[str, ...] = ()
    description: str = ""
    runbook: str = ""


ATTACK_VERSION = "v17.1"
ATTACK_IDS: frozenset[str] = frozenset(
    {
        "T1048",
        "T1059",
        "T1070",
        "T1078",
        "T1087",
        "T1098",
        "T1110",
        "T1110.001",
        "T1110.003",
        "T1110.004",
        "T1190",
        "T1213",
        "T1213.006",
        "T1531",
        "T1550.001",
        "T1555.006",
        "T1562.001",
        "T1565.001",
        "T1565.002",
        "T1589.002",
        "T1595.003",
        "T1606",
        "T1608.001",
    }
)

CORE_RULES: tuple[Rule, ...] = (
    Rule(
        id="ato.credential_stuffing",
        title="Credential stuffing",
        category="ato",
        severity="high",
        mode="live",
        attack_id="T1110.004",
        entity_type="network",
        shape="threshold",
        kinds=("login.failed",),
        window_seconds=900,
        threshold=10,
        metric="distinct_principal",
        group_by=("network_hash", "coarse_hash"),
        description="one network or coarse network fails on ≥ 10 distinct accounts in 15 min",
        runbook=(
            "One network is trying many different accounts, which usually means a list of "
            "passwords leaked elsewhere. Open the network panel to compare its successes with "
            "its failures, and check whether the volume is still rising. Block the network for "
            "a short period. The panel names no accounts, so secure the accounts on any sign-in "
            "alert open at the same time."
        ),
    ),
    Rule(
        id="ato.brute_force",
        title="Brute force on one account",
        category="ato",
        severity="medium",
        mode="live",
        attack_id="T1110.001",
        entity_type="account",
        shape="threshold",
        kinds=("login.failed",),
        window_seconds=900,
        threshold=10,
        metric="sum",
        group_by=("user_id",),
        description="one account fails ≥ 10 times in 15 min",
        runbook=(
            "One account took many wrong passwords in a short time. It may be the owner "
            "locked out on a new device, or someone guessing. Open the account panel and "
            "check for a later success or a new device. Secure the account if a success "
            "followed from an unfamiliar network; otherwise no action is usually needed."
        ),
    ),
    Rule(
        id="ato.refresh_reuse",
        title="Refresh token replayed",
        category="ato",
        severity="high",
        mode="live",
        attack_id="T1550.001",
        entity_type="account",
        shape="threshold",
        kinds=("audit.session_reuse",),
        window_seconds=300,
        threshold=1,
        metric="sum",
        group_by=("user_id",),
        requires_enforce=True,
        description="refresh token replayed; reported off when session_mode=prepare",
        runbook=(
            "A refresh token that had already been used was presented again, so two parties "
            "may hold the same session. A flaky phone connection can do this once, but it can "
            "also mean a stolen token. Check the account's devices and recent networks, and "
            "secure the account if the replay does not match a device the person owns."
        ),
    ),
    Rule(
        id="ato.second_factor_burst",
        title="Second-factor failures",
        category="ato",
        severity="high",
        mode="live",
        attack_id="T1110",
        entity_type="account",
        shape="threshold",
        kinds=("twofa.failed",),
        window_seconds=900,
        threshold=5,
        metric="sum",
        group_by=("user_id",),
        description="≥ 5 2FA failures on an account in 15 min",
        runbook=(
            "Reaching the second factor means the password was right, so repeated failures "
            "here suggest that someone else holds the password. A person with a badly set "
            "clock can also trigger it. Check the network and whether it is one the account "
            "has used. Secure the account when the network is unfamiliar."
        ),
    ),
    Rule(
        id="ato.recovery_used",
        title="Recovery phrase used",
        category="ato",
        severity="medium",
        mode="live",
        attack_id="T1078",
        entity_type="account",
        shape="threshold",
        kinds=("recovery.used",),
        window_seconds=300,
        threshold=1,
        metric="sum",
        group_by=("user_id",),
        description="a recovery phrase reset the account",
        runbook=(
            "The account's recovery phrase was used, which is rare and usually means a person "
            "lost their password. Whoever holds the phrase also holds the family's key. Check "
            "for a support conversation and for a new device or network. Secure the account "
            "if neither explains it, and ask the owner to reissue the phrase."
        ),
    ),
    Rule(
        id="exfil.link_enumeration",
        title="Share-link enumeration",
        category="exfil",
        severity="high",
        mode="live",
        attack_id="T1595.003",
        entity_type="network",
        shape="threshold",
        kinds=("link.probe",),
        window_seconds=600,
        threshold=30,
        metric="sum",
        group_by=("network_hash",),
        description="a network gets ≥ 30 link refusals in 10 min",
        runbook=(
            "One network is guessing public share links and getting refusals. Link tokens are "
            "far too long to guess, so this is noise unless something else is wrong, but it "
            "does show someone looking. Check whether the refusals continue, and block the "
            "network for a short period."
        ),
    ),
    Rule(
        id="exfil.key_canary",
        title="Canary unit's key unwrapped",
        category="exfil",
        severity="critical",
        mode="live",
        attack_id="T1555.006",
        entity_type="instance",
        shape="custom",
        kinds=("kms.canary_unwrap",),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        description=(
            "the key service unwrapped a canary unit's key; high when every unwrap in the "
            "reading is the worker's"
        ),
        runbook=(
            "A canary unit has no members and no data, so nothing in the product asks for its "
            "key. The only benign cause is rewrap-master, which runs from the worker and reads "
            "every key, so find who ran it and the ticket that asked for it. A high alert means "
            "only the worker's token asked. A critical alert means the api's token asked, or one "
            "shared token did, and the app caller cannot tell the api from background work, so "
            "split the tokens. With no ticket, treat the api as compromised: rotate the key "
            "service tokens and the database credentials, keep the key service log, and record a "
            "breach assessment."
        ),
    ),
    Rule(
        id="insider.audit_tamper",
        title="Audit log tampering",
        category="operator",
        severity="critical",
        mode="live",
        attack_id="T1070",
        entity_type="instance",
        shape="custom",
        kinds=("audit.audit_retention_change", "audit.audit_prune_request"),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        entity_unmutable=True,
        reads_db=("unexplained_deletes",),
        description=(
            "unexplained audit deletes, retention lowered, or an operator-initiated prune. "
            "The nightly job is excluded"
        ),
        runbook=(
            "Audit evidence was removed, its retention was lowered, or a stored mute or block "
            "failed its integrity check. Ask the operator named on the alert, if there is one, "
            "and ask a second operator to review it. With no operator named, assume someone "
            "wrote to the database directly: rotate the database credentials and keep any "
            "off-host alert copies, since they may now be the only record."
        ),
    ),
    Rule(
        id="insider.cli_unwrap",
        title="Key unwrap from the shell",
        category="operator",
        severity="high",
        mode="live",
        attack_id="T1555.006",
        entity_type="instance",
        shape="custom",
        kinds=(),
        window_seconds=3600,
        threshold=1,
        metric="custom",
        unmutable=True,
        entity_unmutable=True,
        description=(
            "any unwrap by worker:cli; critical at ≥ 3 families in 60 min. This is the real "
            "operator path to plaintext"
        ),
        runbook=(
            "A family key was unwrapped from the command line, which is the real operator path "
            "to plaintext. Exports, restores and key rotation all do it, so find the ticket "
            "that asked for this one. If there is none, treat the shell as compromised, rotate "
            "host access and record a breach assessment. Several families in one hour is far "
            "harder to explain."
        ),
    ),
    Rule(
        id="insider.unknown_worker",
        title="Unwrap by an unknown worker",
        category="operator",
        severity="high",
        mode="live",
        attack_id="T1078",
        entity_type="instance",
        shape="custom",
        kinds=(),
        window_seconds=3600,
        threshold=1,
        metric="custom",
        unmutable=True,
        entity_unmutable=True,
        description=(
            "an unwrap by a worker name outside the registry constant, which a drift test pins "
            "to the code"
        ),
        runbook=(
            "A family key was unwrapped under a worker name this release does not know. An old "
            "container during a deploy can cause it, so check whether a rollout was running. "
            "If not, code that was never reviewed may be reading data: inspect the running "
            "images, rotate host access, and record a breach assessment."
        ),
    ),
    Rule(
        id="insider.operator_signin_failures",
        title="Operator sign-in failures",
        category="operator",
        severity="high",
        mode="live",
        attack_id="T1110",
        entity_type="instance",
        shape="threshold",
        kinds=("admin_login.failed",),
        window_seconds=900,
        threshold=5,
        metric="sum",
        unmutable=True,
        entity_unmutable=True,
        description="≥ 5 operator sign-in failures in 15 min",
        runbook=(
            "Someone failed to sign in to the operator console repeatedly. Check with the "
            "operators first, since a mistyped password is the likely cause on a private "
            "network. The console is not public, so an attempt nobody claims means someone is "
            "already inside that network: check who can reach it and rotate the credential."
        ),
    ),
    Rule(
        id="insider.operator_session_reuse",
        title="Operator refresh token replayed",
        category="operator",
        severity="critical",
        mode="live",
        attack_id="T1550.001",
        entity_type="operator",
        shape="threshold",
        kinds=("audit.session_reuse",),
        window_seconds=300,
        threshold=1,
        metric="sum",
        group_by=("admin_id",),
        unmutable=True,
        entity_unmutable=True,
        description="an operator refresh token replayed",
        runbook=(
            "An operator's used refresh token was presented again, so that session may be held "
            "by two parties. Ask the operator whether a browser restored an old tab. Unless it "
            "is explained at once, have a second operator end the session, reset that "
            "operator's factors, and review what the account did during the last hour."
        ),
    ),
    Rule(
        id="insider.privileged_change",
        title="Operator account changed",
        category="operator",
        severity="high",
        mode="live",
        attack_id="T1098",
        entity_type="operator",
        shape="custom",
        kinds=(
            "audit.admin_account_create",
            "audit.admin_account_update",
            "audit.admin_account_delete",
        ),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        entity_unmutable=True,
        description="an operator created, deleted, deactivated, role changed, or factor reset",
        runbook=(
            "An operator account was created, removed or changed in role or factors. Confirm "
            "the change against a ticket or with the person who made it. A change with no "
            "operator on the alert came from the shell, so check who holds host access. Undo "
            "anything nobody claims, and review what the changed account has done since."
        ),
    ),
    Rule(
        id="insider.detection_muted",
        title="Detection muted",
        category="operator",
        severity="high",
        mode="live",
        attack_id="T1562.001",
        entity_type="operator",
        shape="custom",
        kinds=(),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        entity_unmutable=True,
        description="a high or critical rule was muted",
        runbook=(
            "An operator muted a high or critical rule, which turns off a detection for a time. "
            "Check the mute's reason and length against a ticket. If nobody else knew, end the "
            "mute from the Detection tab and ask a second operator to review what the rule "
            "would have raised while it was muted."
        ),
    ),
    Rule(
        id="platform.key_integrity",
        title="Key or ciphertext integrity failure",
        category="platform",
        severity="high",
        mode="live",
        attack_id="T1565.001",
        entity_type="instance",
        shape="custom",
        kinds=("cipher.auth_failed", "kms.integrity", "vault.key_commitment_mismatch"),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        description=(
            "any cipher.auth_failed, kms.integrity or vault.key_commitment_mismatch; "
            "critical at ≥ 3 rows or ≥ 2 families"
        ),
        runbook=(
            "Stored ciphertext or a wrapped key failed authentication, so data was altered, "
            "moved between records, or read with the wrong key, or a device sent keys that do not "
            "match the family's recorded key commitments. A botched restore or an "
            "interrupted key rotation can cause it, so check recent maintenance first. If "
            "there was none, treat it as tampering with stored data: stop further writes to "
            "the affected family and compare against the last good backup."
        ),
    ),
    Rule(
        id="platform.sensor_blind",
        title="Sensor went blind",
        category="platform",
        severity="high",
        mode="live",
        attack_id="T1562.001",
        entity_type="instance",
        shape="custom",
        kinds=("sensor.collector_degraded", "sensor.identity_blind"),
        window_seconds=300,
        threshold=1,
        metric="custom",
        unmutable=True,
        description="a sensor moved from live to blind, degraded, stale or unsupported",
        runbook=(
            "A sensor stopped reporting, so the console now sees less than it says. Redis or "
            "database strain, a full buffer or a proxy change that hides client addresses all "
            "do this, and so does an attacker switching detection off. A database sensor that "
            "reads unsupported after live lost a view, a grant or the decoy table, or a read of "
            "it failed once. The key service sensor reads it once the worker stops using the "
            "key service. Open the Detection tab, fix the named cause, and treat the gap as "
            "unknown rather than quiet."
        ),
    ),
    Rule(
        id="platform.malware_upload",
        title="Malware upload blocked",
        category="platform",
        severity="medium",
        mode="live",
        attack_id="T1608.001",
        entity_type="instance",
        shape="threshold",
        kinds=("audit.document_malware_blocked", "audit.member_photo_malware_blocked"),
        window_seconds=300,
        threshold=1,
        metric="sum",
        description="any malware block",
        runbook=(
            "The scanner refused an uploaded file. Patients usually upload an infected file "
            "by accident and the file was never served, so for one block no containment is "
            "needed. Check whether blocks repeat. Several in a row suggest someone testing the "
            "upload path. This alert names no account, so secure the account on any alert open "
            "at the same time, and otherwise keep watching."
        ),
    ),
)

# `secops test-alert` writes this rule's alerts directly; the tick never runs it.
# Its ATT&CK id only keeps the alert's link valid.
TEST_RULE = Rule(
    id="secops.test",
    title="Test alert",
    category="operator",
    severity="critical",
    mode="live",
    attack_id="T1562.001",
    entity_type="instance",
    shape="custom",
    kinds=(),
    window_seconds=0,
    threshold=1,
    metric="custom",
    description="an operator ran the test-alert command",
    runbook=(
        "This alert was raised on purpose to prove that alerts reach the console, the mailbox "
        "and any webhook. Nothing happened and there is nothing to contain. Confirm that the "
        "mail or webhook arrived, then resolve it with no action."
    ),
)

# The basic tier's edition manifest (ADR-0063): every rule the core defines, reviewed by id. A
# rule an extension adds is the extension's, and it declares its own. Each one here runs live.
PUBLIC_RULE_IDS: frozenset[str] = frozenset(
    {
        "ato.credential_stuffing",
        "ato.brute_force",
        "ato.refresh_reuse",
        "ato.second_factor_burst",
        "ato.recovery_used",
        "exfil.link_enumeration",
        "exfil.key_canary",
        "insider.audit_tamper",
        "insider.cli_unwrap",
        "insider.unknown_worker",
        "insider.operator_signin_failures",
        "insider.operator_session_reuse",
        "insider.privileged_change",
        "insider.detection_muted",
        "platform.key_integrity",
        "platform.sensor_blind",
        "platform.malware_upload",
        "secops.test",
    }
)

# The core's rules, then each loaded extension's (`Extension.secops_rules`).
RULES: tuple[Rule, ...] = (
    *CORE_RULES,
    *extension_secops_rules(frozenset(rule.id for rule in (*CORE_RULES, TEST_RULE))),
)
RULE_BY_ID: Mapping[str, Rule] = MappingProxyType({rule.id: rule for rule in (*RULES, TEST_RULE)})

# The console's boards read these from rediscovered events; no rule does.
BOARD_AUDIT_KINDS: tuple[str, ...] = ("audit.secops_after_restore",)

_AUDIT_PREFIX = "audit."


def rediscovery_actions() -> tuple[AuditAction, ...]:
    kinds = {kind for rule in RULES for kind in rule.kinds if kind.startswith(_AUDIT_PREFIX)}
    return tuple(
        AuditAction(kind.removeprefix(_AUDIT_PREFIX))
        for kind in sorted(kinds | set(BOARD_AUDIT_KINDS))
    )


def attack_url(attack_id: str) -> str:
    return f"https://attack.mitre.org/techniques/{attack_id.replace('.', '/')}/"
