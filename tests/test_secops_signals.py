"""The closed signal catalog, pinned row by row."""

import subprocess
import sys

import pytest

from app.models.audit import AuditAction
from app.models.secops import EVENT_CATEGORIES, ROUTE_CLASSES
from app.services.secops import signals
from app.services.secops.signals import (
    AUDIT_CATEGORIES,
    AUDIT_RETENTION_DAYS,
    SIGNALS,
    ProbeClass,
    RouteClass,
    SignalKind,
    audit_kind,
    category_of,
    retention_days,
)

STAGES = frozenset({"password", "factor"})
REASONS = frozenset({"signature", "realm"})
PROBES = frozenset({"dotfile", "php", "admin_panel", "traversal", "backup_file"})
PROVIDERS = frozenset({"postmark"})

# member, value, category, priority, keep, bucket, stores network, attrs
TABLE = [
    ("LOGIN_FAILED", "login.failed", "account", "high", 90, 60, True, {}),
    ("LOGIN_SUCCESS", "login.success", "account", "high", 90, 60, True, {"new_device": "flag"}),
    ("PASSKEY_FAILED", "passkey.failed", "account", "high", 90, 60, True, {}),
    ("TWOFA_FAILED", "twofa.failed", "account", "high", 90, 60, True, {}),
    ("RESET_REQUESTED", "reset.requested", "account", "low", 14, 60, True, {}),
    ("RESET_COMPLETED", "reset.completed", "account", "high", 90, 60, True, {}),
    ("RECOVERY_USED", "recovery.used", "account", "high", 90, 60, True, {}),
    ("SESSION_NETWORK_CHANGE", "session.network_change", "account", "high", 90, 60, True, {}),
    (
        "ADMIN_LOGIN_FAILED",
        "admin_login.failed",
        "operator",
        "high",
        90,
        60,
        True,
        {"stage": STAGES},
    ),
    ("TOKEN_INVALID", "token.invalid", "platform", "low", 14, 60, True, {"reason": REASONS}),
    ("PAT_INVALID", "pat.invalid", "account", "low", 14, 60, True, {}),
    ("PAT_USED", "pat.used", "account", "low", 90, 3600, True, {}),
    ("PAT_DENIED", "pat.denied", "data", "low", 14, 60, True, {}),
    ("PAT_LIMITED", "pat.limited", "data", "low", 14, 60, True, {}),
    ("ACCESS_FOREIGN_FAMILY", "access.foreign_family", "data", "high", 90, 60, True, {}),
    ("RATE_LIMIT_TRIPPED", "rate_limit.tripped", "platform", "low", 14, 60, False, {}),
    ("LINK_PROBE", "link.probe", "data", "low", 14, 60, True, {}),
    (
        "PROBE_UNMATCHED",
        "probe.unmatched",
        "platform",
        "low",
        14,
        60,
        False,
        {"probe_class": PROBES},
    ),
    ("WEBHOOK_FORGED", "webhook.forged", "platform", "low", 14, 60, True, {"provider": PROVIDERS}),
    ("KMS_INTEGRITY", "kms.integrity", "platform", "high", 90, 60, False, {}),
    ("CIPHER_AUTH_FAILED", "cipher.auth_failed", "platform", "high", 90, 60, False, {}),
    (
        "VAULT_KEY_COMMITMENT_MISMATCH",
        "vault.key_commitment_mismatch",
        "platform",
        "high",
        90,
        60,
        False,
        {},
    ),
    (
        "SENSOR_COLLECTOR_DEGRADED",
        "sensor.collector_degraded",
        "platform",
        "high",
        14,
        60,
        False,
        {},
    ),
    ("SENSOR_IDENTITY_BLIND", "sensor.identity_blind", "platform", "high", 14, 60, False, {}),
    ("FEED_TOR_SEEN", "feed.tor_seen", "platform", "low", 14, 3600, False, {}),
    (
        "SENSOR_FLUSHER_ALIVE",
        "sensor.flusher_alive",
        "platform",
        "high",
        14,
        3600,
        False,
        {"role": {"api", "worker"}},
    ),
    (
        "KMS_CANARY_UNWRAP",
        "kms.canary_unwrap",
        "platform",
        "high",
        90,
        60,
        False,
        {"caller": {"api", "worker", "app"}},
    ),
    (
        "KMS_KEY_SWEEP",
        "kms.key_sweep",
        "platform",
        "high",
        90,
        60,
        False,
        {"namespace": {"family", "totp", "inbound_address", "other"}, "limit_hit": "flag"},
    ),
    (
        "EXEC_UNEXPECTED",
        "exec.unexpected",
        "platform",
        "high",
        90,
        60,
        False,
        {
            "role": {"api", "worker"},
            "event": {
                "subprocess.Popen",
                "os.system",
                "os.exec",
                "os.posix_spawn",
                "os.spawn",
                "_posixsubprocess.fork_exec",
            },
            "binary_class": {"shell", "fetcher", "interpreter", "other"},
        },
    ),
    (
        "RUNTIME_UNEXPECTED",
        "runtime.unexpected",
        "platform",
        "high",
        90,
        60,
        False,
        {
            "role": {"api", "worker"},
            "sign": {"outbound", "code", "library", "secret_file"},
            "detail": {
                "name",
                "loopback",
                "private",
                "public",
                "text",
                "extension",
                "ctypes",
                "process",
                "env_file",
                "mounted_secret",
                "credential_file",
            },
        },
    ),
]


def test_catalog_matches_the_table():
    assert len(TABLE) == 30
    assert len(SIGNALS) == 30
    assert set(SIGNALS) == set(SignalKind)
    for member, value, category, priority, keep, bucket, network, attrs in TABLE:
        kind = SignalKind[member]
        assert kind.value == value
        assert member == value.upper().replace(".", "_")
        spec = SIGNALS[kind]
        assert spec.kind is kind
        assert (spec.category, spec.priority, spec.retention_days) == (category, priority, keep)
        assert (spec.bucket_seconds, spec.stores_network) == (bucket, network)
        assert dict(spec.attrs) == attrs


def test_only_closed_attrs():
    for spec in SIGNALS.values():
        for allowed in spec.attrs.values():
            assert allowed == "flag" or isinstance(allowed, frozenset)


def test_probe_class_attr_is_exactly_the_probe_enum():
    assert SIGNALS[SignalKind.PROBE_UNMATCHED].attrs["probe_class"] == {p.value for p in ProbeClass}


def test_route_classes_are_a_str_enum():
    assert RouteClass.family_read == "family_read"
    assert ProbeClass.admin_panel == "admin_panel"


def test_audit_kind_retention_is_90():
    assert AUDIT_RETENTION_DAYS == 90
    assert audit_kind(AuditAction.password_change) == "audit.password_change"
    for action in AuditAction:
        assert retention_days(audit_kind(action)) == 90


def test_signal_retention_comes_from_the_catalog():
    assert retention_days("login.failed") == 90
    assert retention_days("probe.unmatched") == 14


def test_pat_used_buckets_hourly():
    assert SIGNALS[SignalKind.PAT_USED].bucket_seconds == 3600


@pytest.mark.parametrize(
    ("action", "category"),
    [
        (AuditAction.session_reuse, "account"),
        (AuditAction.password_change, "account"),
        (AuditAction.email_change, "account"),
        (AuditAction.twofa_disable, "account"),
        (AuditAction.passkey_create, "account"),
        (AuditAction.api_token_create, "account"),
        (AuditAction.twofa_recovery_reissue, "account"),
        (AuditAction.bulk_egress_download, "data"),
        (AuditAction.rag_query, "data"),
        (AuditAction.document_malware_blocked, "platform"),
        (AuditAction.member_photo_malware_blocked, "platform"),
        (AuditAction.audit_prune_request, "operator"),
    ],
)
def test_audit_category(action, category):
    assert category_of(audit_kind(action)) == category


def test_every_named_audit_category_is_a_real_action():
    values = {audit_kind(action) for action in AuditAction}
    assert set(AUDIT_CATEGORIES) <= values
    assert len(AUDIT_CATEGORIES) == 11


def test_signal_category_comes_from_the_catalog():
    assert category_of("admin_login.failed") == "operator"
    assert category_of("kms.integrity") == "platform"


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        retention_days("nonsense")
    with pytest.raises(ValueError):
        category_of("nonsense")


def test_the_catalog_is_read_only():
    with pytest.raises(TypeError):
        signals.SIGNALS[SignalKind.LOGIN_FAILED] = SIGNALS[SignalKind.LOGIN_SUCCESS]


def test_closed_values_fit_the_table_checks():
    """A value outside a CHECK constraint would fail its whole flush batch."""
    assert {route.value for route in RouteClass} == set(ROUTE_CLASSES)
    assert {spec.category for spec in SIGNALS.values()} <= set(EVENT_CATEGORIES)
    assert set(AUDIT_CATEGORIES.values()) <= set(EVENT_CATEGORIES)


def test_hook_side_modules_stay_import_light():
    """emit() is imported from auth dependencies and the crypto layer's except path."""
    probe = (
        "import sys\n"
        "import app.services.secops\n"
        "import app.services.secops.constants\n"
        "import app.services.secops.pseudonym\n"
        "import app.services.secops.route_class\n"
        "import app.services.secops.signals\n"
        "import app.services.secops.threat_ranges\n"
        "heavy = [m for m in sys.modules if m.split('.')[0] in ('fastapi', 'sqlalchemy')]\n"
        "heavy += [m for m in sys.modules if m.startswith('app.models')]\n"
        "sys.exit(repr(heavy) if heavy else 0)\n"
    )
    run = subprocess.run(  # noqa: S603 - fixed argv, this interpreter
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=60, check=False
    )
    assert run.returncode == 0, run.stderr
