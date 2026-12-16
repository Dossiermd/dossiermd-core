"""The basic tier's rule catalog, pinned row by row. The advanced tier's rows are pinned in the
hosted extension's own tests."""

import dataclasses
import re

import pytest

from app.models.audit import AuditAction
from app.models.secops import ENTITY_TYPES, RULE_CATEGORIES, RULE_MODES, SEVERITIES
from app.services.secops.rules import (
    ATTACK_IDS,
    ATTACK_VERSION,
    BOARD_AUDIT_KINDS,
    CORE_RULES,
    ENTITY_FOR_GROUP,
    PUBLIC_RULE_IDS,
    RULE_BY_ID,
    RULES,
    TEST_RULE,
    attack_url,
    rediscovery_actions,
)
from app.services.secops.signals import SignalKind
from tests.edition import hosted

NET = ("network_hash",)
BOTH_NETS = ("network_hash", "coarse_hash")
USER = ("user_id",)
ADMIN = ("admin_id",)
MUTE_RULE = "R"
MUTE_BOTH = "R+E"

# id, title, severity, mode, unmutable, attack id, entity, shape, window, threshold, metric, group,
# kinds
TABLE = [
    (
        "ato.credential_stuffing",
        "Credential stuffing",
        "high",
        "live",
        "",
        "T1110.004",
        "network",
        "threshold",
        900,
        10,
        "distinct_principal",
        BOTH_NETS,
        ("login.failed",),
    ),
    (
        "ato.brute_force",
        "Brute force on one account",
        "medium",
        "live",
        "",
        "T1110.001",
        "account",
        "threshold",
        900,
        10,
        "sum",
        USER,
        ("login.failed",),
    ),
    (
        "ato.refresh_reuse",
        "Refresh token replayed",
        "high",
        "live",
        "",
        "T1550.001",
        "account",
        "threshold",
        300,
        1,
        "sum",
        USER,
        ("audit.session_reuse",),
    ),
    (
        "ato.second_factor_burst",
        "Second-factor failures",
        "high",
        "live",
        "",
        "T1110",
        "account",
        "threshold",
        900,
        5,
        "sum",
        USER,
        ("twofa.failed",),
    ),
    (
        "ato.recovery_used",
        "Recovery phrase used",
        "medium",
        "live",
        "",
        "T1078",
        "account",
        "threshold",
        300,
        1,
        "sum",
        USER,
        ("recovery.used",),
    ),
    (
        "exfil.link_enumeration",
        "Share-link enumeration",
        "high",
        "live",
        "",
        "T1595.003",
        "network",
        "threshold",
        600,
        30,
        "sum",
        NET,
        ("link.probe",),
    ),
    (
        "exfil.key_canary",
        "Canary unit's key unwrapped",
        "critical",
        "live",
        MUTE_RULE,
        "T1555.006",
        "instance",
        "custom",
        300,
        1,
        "custom",
        (),
        ("kms.canary_unwrap",),
    ),
    (
        "insider.audit_tamper",
        "Audit log tampering",
        "critical",
        "live",
        MUTE_BOTH,
        "T1070",
        "instance",
        "custom",
        300,
        1,
        "custom",
        (),
        ("audit.audit_retention_change", "audit.audit_prune_request"),
    ),
    (
        "insider.cli_unwrap",
        "Key unwrap from the shell",
        "high",
        "live",
        MUTE_BOTH,
        "T1555.006",
        "instance",
        "custom",
        3600,
        1,
        "custom",
        (),
        (),
    ),
    (
        "insider.unknown_worker",
        "Unwrap by an unknown worker",
        "high",
        "live",
        MUTE_BOTH,
        "T1078",
        "instance",
        "custom",
        3600,
        1,
        "custom",
        (),
        (),
    ),
    (
        "insider.operator_signin_failures",
        "Operator sign-in failures",
        "high",
        "live",
        MUTE_BOTH,
        "T1110",
        "instance",
        "threshold",
        900,
        5,
        "sum",
        (),
        ("admin_login.failed",),
    ),
    (
        "insider.operator_session_reuse",
        "Operator refresh token replayed",
        "critical",
        "live",
        MUTE_BOTH,
        "T1550.001",
        "operator",
        "threshold",
        300,
        1,
        "sum",
        ADMIN,
        ("audit.session_reuse",),
    ),
    (
        "insider.privileged_change",
        "Operator account changed",
        "high",
        "live",
        MUTE_BOTH,
        "T1098",
        "operator",
        "custom",
        300,
        1,
        "custom",
        (),
        (
            "audit.admin_account_create",
            "audit.admin_account_update",
            "audit.admin_account_delete",
        ),
    ),
    (
        "insider.detection_muted",
        "Detection muted",
        "high",
        "live",
        MUTE_BOTH,
        "T1562.001",
        "operator",
        "custom",
        300,
        1,
        "custom",
        (),
        (),
    ),
    (
        "platform.key_integrity",
        "Key or ciphertext integrity failure",
        "high",
        "live",
        MUTE_RULE,
        "T1565.001",
        "instance",
        "custom",
        300,
        1,
        "custom",
        (),
        ("cipher.auth_failed", "kms.integrity", "vault.key_commitment_mismatch"),
    ),
    (
        "platform.sensor_blind",
        "Sensor went blind",
        "high",
        "live",
        MUTE_RULE,
        "T1562.001",
        "instance",
        "custom",
        300,
        1,
        "custom",
        (),
        ("sensor.collector_degraded", "sensor.identity_blind"),
    ),
    (
        "platform.malware_upload",
        "Malware upload blocked",
        "medium",
        "live",
        "",
        "T1608.001",
        "instance",
        "threshold",
        300,
        1,
        "sum",
        (),
        ("audit.document_malware_blocked", "audit.member_photo_malware_blocked"),
    ),
]

PINNED_ATTACK_IDS = {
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

# The rule catalogue's "Fires when" column, without the marks that plain console text cannot show.
DESCRIPTIONS = {
    "ato.credential_stuffing": "one network or coarse network fails on ≥ 10 distinct accounts in 15 min",
    "ato.brute_force": "one account fails ≥ 10 times in 15 min",
    "ato.refresh_reuse": "refresh token replayed; reported off when session_mode=prepare",
    "ato.second_factor_burst": "≥ 5 2FA failures on an account in 15 min",
    "ato.recovery_used": "a recovery phrase reset the account",
    "exfil.link_enumeration": "a network gets ≥ 30 link refusals in 10 min",
    "exfil.key_canary": "the key service unwrapped a canary unit's key; high when every unwrap in the reading is the worker's",
    "insider.audit_tamper": "unexplained audit deletes, retention lowered, or an operator-initiated prune. The nightly job is excluded",
    "insider.cli_unwrap": "any unwrap by worker:cli; critical at ≥ 3 families in 60 min. This is the real operator path to plaintext",
    "insider.unknown_worker": "an unwrap by a worker name outside the registry constant, which a drift test pins to the code",
    "insider.operator_signin_failures": "≥ 5 operator sign-in failures in 15 min",
    "insider.operator_session_reuse": "an operator refresh token replayed",
    "insider.privileged_change": "an operator created, deleted, deactivated, role changed, or factor reset",
    "insider.detection_muted": "a high or critical rule was muted",
    "platform.key_integrity": "any cipher.auth_failed, kms.integrity or vault.key_commitment_mismatch; critical at ≥ 3 rows or ≥ 2 families",
    "platform.sensor_blind": "a sensor moved from live to blind, degraded, stale or unsupported",
    "platform.malware_upload": "any malware block",
}


def audit_kinds(rules) -> set[str]:
    return {kind for rule in rules for kind in rule.kinds if kind.startswith("audit.")}


def test_the_basic_tier_has_17_rules_and_ids_are_unique():
    assert len(TABLE) == 17
    assert len(CORE_RULES) == 17
    assert len({rule.id for rule in RULES}) == len(RULES)


def test_rules_keep_table_order():
    assert [rule.id for rule in CORE_RULES] == [row[0] for row in TABLE]
    assert RULES[: len(CORE_RULES)] == CORE_RULES


def test_the_shape_split_is_9_threshold_and_8_custom():
    assert sum(rule.shape == "threshold" for rule in CORE_RULES) == 9
    assert sum(rule.shape == "custom" for rule in CORE_RULES) == 8


def test_every_core_rule_is_in_the_public_edition():
    """The reviewed manifest names every rule the core defines, and nothing else."""
    assert {rule.id for rule in (*CORE_RULES, TEST_RULE)} == PUBLIC_RULE_IDS


def test_every_loaded_rule_has_an_edition():
    """A rule the core does not define came from an extension, which declares its own edition."""
    extension_rules = RULES[len(CORE_RULES) :]
    assert not {rule.id for rule in extension_rules} & PUBLIC_RULE_IDS
    if not hosted():
        assert RULES == CORE_RULES


def test_no_public_rule_is_in_shadow_mode():
    """The basic tier runs every rule it ships: none waits in shadow for a promotion."""
    assert [rule.id for rule in (*CORE_RULES, TEST_RULE) if rule.mode != "live"] == []


@pytest.mark.parametrize("row", TABLE, ids=[row[0] for row in TABLE])
def test_table_values(row):
    (
        rule_id,
        title,
        severity,
        mode,
        unmutable,
        attack_id,
        entity_type,
        shape,
        window,
        threshold,
        metric,
        group,
        kinds,
    ) = row
    rule = RULE_BY_ID[rule_id]
    assert rule.id == rule_id
    assert rule.title == title
    assert (rule.severity, rule.mode, rule.shape) == (severity, mode, shape)
    assert (rule.window_seconds, rule.threshold) == (window, threshold)
    assert (rule.entity_type, rule.metric, rule.group_by) == (entity_type, metric, group)
    assert rule.kinds == kinds
    assert rule.attack_id == attack_id
    assert rule.unmutable is (unmutable in (MUTE_RULE, MUTE_BOTH))
    assert rule.entity_unmutable is (unmutable == MUTE_BOTH)


def test_only_refresh_reuse_requires_enforce():
    assert [rule.id for rule in RULES if rule.requires_enforce] == ["ato.refresh_reuse"]


def test_no_basic_tier_rule_filters_on_an_attr():
    assert [rule.id for rule in CORE_RULES if rule.attr_filter] == []


def test_categories_follow_the_id_prefix():
    prefixes = {"db": "database", "insider": "operator"}
    for rule in RULES:
        prefix = rule.id.split(".")[0]
        assert rule.category == prefixes.get(prefix, prefix)


def test_attack_ids_are_on_the_pinned_list():
    assert ATTACK_VERSION == "v17.1"
    assert set(ATTACK_IDS) == PINNED_ATTACK_IDS
    assert {rule.attack_id for rule in RULES} <= PINNED_ATTACK_IDS
    assert TEST_RULE.attack_id in ATTACK_IDS


@pytest.mark.parametrize(
    ("attack_id", "url"),
    [
        ("T1110.004", "https://attack.mitre.org/techniques/T1110/004/"),
        ("T1190", "https://attack.mitre.org/techniques/T1190/"),
    ],
)
def test_attack_url(attack_id, url):
    assert attack_url(attack_id) == url


def test_unmutable_families():
    fixed = {"exfil.key_canary", "platform.key_integrity", "platform.sensor_blind"}
    for rule in CORE_RULES:
        family = rule.id.split(".")[0]
        assert rule.unmutable is (family in ("insider", "db") or rule.id in fixed)
        assert rule.entity_unmutable is (family == "insider")


@pytest.mark.parametrize(
    "phrase",
    ["rewrap-master", "who ran it", "ticket", "cannot tell the api from background work"],
)
def test_the_canary_runbook_names_its_one_benign_cause(phrase):
    assert phrase in RULE_BY_ID["exfil.key_canary"].runbook


def test_every_rule_has_text():
    for rule in (*RULES, TEST_RULE):
        assert rule.title
        assert rule.description
        assert rule.runbook
        assert "@" not in rule.runbook
        assert "http://" not in rule.runbook
        assert re.search(r"\d\.\d", rule.runbook) is None
        assert "\n" not in rule.runbook


def test_descriptions_are_the_spec_text():
    assert {rule.id: rule.description for rule in CORE_RULES} == DESCRIPTIONS


def test_no_runbook_asks_for_per_network_data_the_console_lacks():
    """Activity holds totals, and only a network panel shows one network's sign-ins."""
    for rule in RULES:
        assert "Activity" not in rule.runbook, rule.id
        assert "same network" not in rule.runbook, rule.id


def test_the_stuffing_runbook_reads_the_network_panel():
    assert "network panel" in RULE_BY_ID["ato.credential_stuffing"].runbook


def test_no_instance_runbook_offers_a_block_it_cannot_reach():
    for rule in RULES:
        if rule.entity_type == "instance":
            runbook = rule.runbook.lower()
            assert "block the network" not in runbook, rule.id
            assert "block that network" not in runbook, rule.id


@pytest.mark.parametrize(
    ("rule_id", "containment"),
    [
        ("platform.malware_upload", "no containment is needed"),
        ("platform.malware_upload", "secure the account"),
    ],
)
def test_the_runbook_names_its_containment(rule_id, containment):
    assert containment in RULE_BY_ID[rule_id].runbook


def test_threshold_rules_name_kinds():
    for rule in RULES:
        if rule.shape == "threshold":
            assert rule.kinds, rule.id
            assert rule.metric != "custom", rule.id


def test_custom_rules_carry_the_custom_metric_and_no_group():
    for rule in RULES:
        if rule.shape == "custom":
            assert (rule.metric, rule.group_by) == ("custom", ()), rule.id


def test_a_threshold_entity_comes_from_its_first_group():
    for rule in RULES:
        if rule.shape == "threshold":
            group = rule.group_by[:1]
            expected = ENTITY_FOR_GROUP[group[0]] if group else "instance"
            assert rule.entity_type == expected, rule.id


def test_rediscovery_actions_never_include_key_unwrap():
    actions = rediscovery_actions()
    assert AuditAction.key_unwrap not in actions
    expected = audit_kinds(RULES) | set(BOARD_AUDIT_KINDS)
    assert {f"audit.{action.value}" for action in actions} == expected
    assert len(actions) == len(expected)
    assert list(actions) == sorted(actions, key=lambda action: action.value)


def test_the_blind_sensor_runbook_names_a_lost_view():
    """A live database sensor reading `unsupported` lost a view, a grant or the decoy table."""
    runbook = RULE_BY_ID["platform.sensor_blind"].runbook
    assert "unsupported" in runbook
    assert "decoy table" in runbook


def test_descriptions_name_no_spec_section():
    assert "(9)" not in RULE_BY_ID["insider.audit_tamper"].description


def test_the_board_kind_is_read_by_no_rule():
    assert BOARD_AUDIT_KINDS == ("audit.secops_after_restore",)
    assert not audit_kinds(RULES) & set(BOARD_AUDIT_KINDS)
    assert AuditAction.secops_after_restore in rediscovery_actions()


def test_kinds_are_known():
    signal_values = {kind.value for kind in SignalKind}
    audit_values = {action.value for action in AuditAction}
    for rule in RULES:
        for kind in rule.kinds:
            if kind.startswith("audit."):
                assert kind.removeprefix("audit.") in audit_values, kind
            else:
                assert kind in signal_values, kind


def test_no_basic_tier_rule_reads_a_threat_feed():
    assert [rule.id for rule in CORE_RULES if rule.threat_tags] == []


def test_the_test_rule():
    assert RULE_BY_ID["secops.test"] is TEST_RULE
    assert TEST_RULE not in RULES
    assert (TEST_RULE.title, TEST_RULE.severity) == ("Test alert", "critical")
    assert (TEST_RULE.mode, TEST_RULE.category) == ("live", "operator")
    assert (TEST_RULE.entity_type, TEST_RULE.shape) == ("instance", "custom")
    assert TEST_RULE.kinds == ()


def test_rules_fit_the_alert_table_checks():
    """A value outside a CHECK constraint would fail the rule's whole tick."""
    for rule in (*RULES, TEST_RULE):
        assert rule.severity in SEVERITIES
        assert rule.category in RULE_CATEGORIES
        assert rule.mode in RULE_MODES
        assert rule.entity_type in ENTITY_TYPES
    assert set(ENTITY_FOR_GROUP.values()) <= set(ENTITY_TYPES)


def test_rules_are_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        RULES[0].threshold = 1  # type: ignore[misc]
    with pytest.raises(TypeError):
        RULE_BY_ID["secops.test"] = RULES[0]  # type: ignore[index]
    with pytest.raises(TypeError):
        ENTITY_FOR_GROUP["user_id"] = "network"  # type: ignore[index]
