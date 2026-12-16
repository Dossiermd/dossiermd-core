"""The closed signal catalog: every kind a row may hold, and what it may carry."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, get_args

from app.security import exec_guard

if TYPE_CHECKING:
    from app.models.audit import AuditAction


class SignalKind(str, enum.Enum):
    LOGIN_FAILED = "login.failed"
    LOGIN_SUCCESS = "login.success"
    PASSKEY_FAILED = "passkey.failed"
    TWOFA_FAILED = "twofa.failed"
    RESET_REQUESTED = "reset.requested"
    RESET_COMPLETED = "reset.completed"
    RECOVERY_USED = "recovery.used"
    SESSION_NETWORK_CHANGE = "session.network_change"
    ADMIN_LOGIN_FAILED = "admin_login.failed"
    TOKEN_INVALID = "token.invalid"  # noqa: S105 - signal name, not a secret
    PAT_INVALID = "pat.invalid"
    PAT_USED = "pat.used"
    PAT_DENIED = "pat.denied"
    PAT_LIMITED = "pat.limited"
    ACCESS_FOREIGN_FAMILY = "access.foreign_family"
    RATE_LIMIT_TRIPPED = "rate_limit.tripped"
    LINK_PROBE = "link.probe"
    PROBE_UNMATCHED = "probe.unmatched"
    WEBHOOK_FORGED = "webhook.forged"
    KMS_INTEGRITY = "kms.integrity"
    CIPHER_AUTH_FAILED = "cipher.auth_failed"
    VAULT_KEY_COMMITMENT_MISMATCH = "vault.key_commitment_mismatch"
    SENSOR_COLLECTOR_DEGRADED = "sensor.collector_degraded"
    SENSOR_IDENTITY_BLIND = "sensor.identity_blind"
    FEED_TOR_SEEN = "feed.tor_seen"
    SENSOR_FLUSHER_ALIVE = "sensor.flusher_alive"
    KMS_CANARY_UNWRAP = "kms.canary_unwrap"
    KMS_KEY_SWEEP = "kms.key_sweep"
    EXEC_UNEXPECTED = "exec.unexpected"
    RUNTIME_UNEXPECTED = "runtime.unexpected"


class RouteClass(str, enum.Enum):
    auth = "auth"
    public_link = "public_link"
    family_read = "family_read"
    family_write = "family_write"
    api_v1 = "api_v1"
    admin = "admin"
    other = "other"


class ProbeClass(str, enum.Enum):
    dotfile = "dotfile"
    php = "php"
    admin_panel = "admin_panel"
    traversal = "traversal"
    backup_file = "backup_file"


AttrSpec = frozenset[str] | Literal["flag"]


@dataclass(frozen=True)
class SignalSpec:
    kind: SignalKind
    category: Literal["account", "data", "operator", "platform"]
    priority: Literal["high", "low"]
    retention_days: Literal[90, 14]
    attrs: Mapping[str, AttrSpec]
    bucket_seconds: int = 60
    stores_network: bool = True


_K = SignalKind
SIGNALS: Mapping[SignalKind, SignalSpec] = MappingProxyType(
    {
        spec.kind: spec
        for spec in (
            SignalSpec(_K.LOGIN_FAILED, "account", "high", 90, {}),
            SignalSpec(_K.LOGIN_SUCCESS, "account", "high", 90, {"new_device": "flag"}),
            SignalSpec(_K.PASSKEY_FAILED, "account", "high", 90, {}),
            SignalSpec(_K.TWOFA_FAILED, "account", "high", 90, {}),
            SignalSpec(_K.RESET_REQUESTED, "account", "low", 14, {}),
            SignalSpec(_K.RESET_COMPLETED, "account", "high", 90, {}),
            SignalSpec(_K.RECOVERY_USED, "account", "high", 90, {}),
            SignalSpec(_K.SESSION_NETWORK_CHANGE, "account", "high", 90, {}),
            SignalSpec(
                _K.ADMIN_LOGIN_FAILED,
                "operator",
                "high",
                90,
                {"stage": frozenset({"password", "factor"})},
            ),
            SignalSpec(
                _K.TOKEN_INVALID,
                "platform",
                "low",
                14,
                {"reason": frozenset({"signature", "realm"})},
            ),
            SignalSpec(_K.PAT_INVALID, "account", "low", 14, {}),
            SignalSpec(_K.PAT_USED, "account", "low", 90, {}, bucket_seconds=3600),
            SignalSpec(_K.PAT_DENIED, "data", "low", 14, {}),
            SignalSpec(_K.PAT_LIMITED, "data", "low", 14, {}),
            SignalSpec(_K.ACCESS_FOREIGN_FAMILY, "data", "high", 90, {}),
            SignalSpec(_K.RATE_LIMIT_TRIPPED, "platform", "low", 14, {}, stores_network=False),
            SignalSpec(_K.LINK_PROBE, "data", "low", 14, {}),
            SignalSpec(
                _K.PROBE_UNMATCHED,
                "platform",
                "low",
                14,
                {"probe_class": frozenset(probe.value for probe in ProbeClass)},
                stores_network=False,
            ),
            SignalSpec(
                _K.WEBHOOK_FORGED,
                "platform",
                "low",
                14,
                {"provider": frozenset({"postmark"})},
            ),
            SignalSpec(_K.KMS_INTEGRITY, "platform", "high", 90, {}, stores_network=False),
            SignalSpec(_K.CIPHER_AUTH_FAILED, "platform", "high", 90, {}, stores_network=False),
            SignalSpec(
                _K.VAULT_KEY_COMMITMENT_MISMATCH, "platform", "high", 90, {}, stores_network=False
            ),
            SignalSpec(
                _K.SENSOR_COLLECTOR_DEGRADED, "platform", "high", 14, {}, stores_network=False
            ),
            SignalSpec(_K.SENSOR_IDENTITY_BLIND, "platform", "high", 14, {}, stores_network=False),
            SignalSpec(
                _K.FEED_TOR_SEEN,
                "platform",
                "low",
                14,
                {},
                bucket_seconds=3600,
                stores_network=False,
            ),
            SignalSpec(
                _K.SENSOR_FLUSHER_ALIVE,
                "platform",
                "high",
                14,
                {"role": frozenset({"api", "worker"})},
                bucket_seconds=3600,
                stores_network=False,
            ),
            SignalSpec(
                _K.KMS_CANARY_UNWRAP,
                "platform",
                "high",
                90,
                {"caller": frozenset({"api", "worker", "app"})},
                stores_network=False,
            ),
            SignalSpec(
                _K.KMS_KEY_SWEEP,
                "platform",
                "high",
                90,
                {
                    "namespace": frozenset({"family", "totp", "inbound_address", "other"}),
                    "limit_hit": "flag",
                },
                stores_network=False,
            ),
            SignalSpec(
                _K.EXEC_UNEXPECTED,
                "platform",
                "high",
                90,
                {
                    "role": frozenset(get_args(exec_guard.Role)),
                    "event": exec_guard._EVENTS,
                    "binary_class": frozenset(get_args(exec_guard.BinaryClass)),
                },
                stores_network=False,
            ),
            SignalSpec(
                _K.RUNTIME_UNEXPECTED,
                "platform",
                "high",
                90,
                {
                    "role": frozenset(get_args(exec_guard.Role)),
                    "sign": frozenset(get_args(exec_guard.Sign)),
                    "detail": frozenset(get_args(exec_guard.Detail)),
                },
                stores_network=False,
            ),
        )
    }
)

AUDIT_RETENTION_DAYS = 90
_AUDIT_PREFIX = "audit."
# Any audit kind not named here is an operator action.
AUDIT_CATEGORIES: Mapping[str, str] = MappingProxyType(
    {
        "audit.session_reuse": "account",
        "audit.password_change": "account",
        "audit.email_change": "account",
        "audit.twofa_disable": "account",
        "audit.passkey_create": "account",
        "audit.api_token_create": "account",
        "audit.twofa_recovery_reissue": "account",
        "audit.bulk_egress_download": "data",
        "audit.rag_query": "data",
        "audit.document_malware_blocked": "platform",
        "audit.member_photo_malware_blocked": "platform",
    }
)


def audit_kind(action: AuditAction) -> str:
    return _AUDIT_PREFIX + action.value


def retention_days(kind: str) -> int:
    if kind.startswith(_AUDIT_PREFIX):
        return AUDIT_RETENTION_DAYS
    return SIGNALS[SignalKind(kind)].retention_days


def category_of(kind: str) -> str:
    if kind.startswith(_AUDIT_PREFIX):
        return AUDIT_CATEGORIES.get(kind, "operator")
    return SIGNALS[SignalKind(kind)].category
