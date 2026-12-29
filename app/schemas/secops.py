"""The security operations wire contract. Closed vocabularies mirror app/models/secops.py."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Severity = Literal["low", "medium", "high", "critical"]
RuleCategory = Literal["ato", "exfil", "database", "operator", "platform"]
EntityType = Literal[
    "account", "subject", "network", "coarse", "token", "family", "operator", "instance"
]
AlertState = Literal["open", "acknowledged", "suppressed", "resolved"]
NotifyState = Literal["none", "pending", "sent", "uncertain", "undelivered"]
Disposition = Literal[
    "contained", "benign", "duplicate", "expected_change", "false_positive", "no_action"
]
ActionTaken = Literal[
    "blocked_network",
    "secured_account",
    "revoked_token",
    "deactivated_account",
    "contacted_user",
    "rotated_secret",
    "escalated",
]
CheckPerformed = Literal[
    "reviewed_signins",
    "reviewed_devices",
    "reviewed_tokens",
    "reviewed_audit",
    "contacted_user",
    "checked_backups",
    "checked_provider",
]
BreachAssessment = Literal["not_a_breach", "suspected", "confirmed"]
SensorState = Literal["live", "degraded", "stale", "blind", "unsupported", "off"]
PostureStatus = Literal["ok", "warn", "fail", "unknown"]
BlockLevel = Literal["network", "coarse"]
BlockDuration = Literal["1h", "24h", "7d"]
MuteReason = Literal["known_test", "noisy_rule", "planned_maintenance", "false_positive_pattern"]
LookupReason = Literal["user_report", "incident", "support_ticket", "legal_request"]
NoticeOutcome = Literal["sent", "failed", "not_configured", "uncertain", "pending"]
ExternalRef = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]{1,15}-[0-9]{1,10}$")]
NetworkKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

_UUID_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_HASH_KEY = re.compile(r"[0-9a-f]{64}")
_ENTITY_KEY_FORMS: dict[str, re.Pattern[str]] = {
    "account": _UUID_KEY,
    "subject": _HASH_KEY,
    "network": _HASH_KEY,
    "coarse": _HASH_KEY,
    "token": _HASH_KEY,
    "family": _HASH_KEY,
    "operator": _UUID_KEY,
    # `exfil.key_sweep` keeps one alert per namespace, so each can be muted on its own.
    "instance": re.compile("instance|totp|inbound_address|other"),
}


class SecopsHealthOut(BaseModel):
    enabled: bool
    tick_at: datetime | None = None
    tick_age_seconds: int | None = None
    tick_stale: bool
    blind_sensors: list[str] = []
    open_critical: int
    open_high: int
    generated_at: datetime


class SecopsSeverityCounts(BaseModel):
    critical: int
    high: int
    medium: int
    low: int


class SecopsTrendPoint(BaseModel):
    bucket: datetime
    account: int
    data: int
    operator: int
    platform: int


class SecopsAlertOut(BaseModel):
    id: UUID
    rule_id: str
    title: str
    category: RuleCategory
    severity: Severity
    mode: Literal["shadow", "live"]
    state: AlertState
    entity_type: EntityType
    entity_key: str
    entity_label: str
    occurrences: int
    first_seen_at: datetime
    last_seen_at: datetime
    assignee_admin_id: UUID | None = None
    disposition: Disposition | None = None
    breach_assessment: BreachAssessment | None = None
    breach_aware_at: datetime | None = None
    breach_deadline_at: datetime | None = None
    notify_state: NotifyState
    notified_at: datetime | None = None
    external_ref: str | None = None
    attack_id: str


class SecopsEvidenceOut(BaseModel):
    observed: int
    threshold: int
    window_seconds: int


class SecopsEventOut(BaseModel):
    bucket: datetime
    kind: str
    category: Literal["account", "data", "operator", "platform"]
    route_class: str | None = None
    threat_tag: str | None = None
    attrs: dict[str, int | str] = {}
    count: int
    first_seen_at: datetime
    last_seen_at: datetime


class SecopsAlertDetailOut(SecopsAlertOut):
    description: str
    runbook: str
    attack_url: str
    actions_taken: list[ActionTaken] = []
    checks_performed: list[CheckPerformed] = []
    evidence: SecopsEvidenceOut
    recent_events: list[SecopsEventOut] = []
    resolved_at: datetime | None = None
    resolved_by: Literal["operator", "system"] | None = None


class SecopsAlertListOut(BaseModel):
    items: list[SecopsAlertOut]
    next_offset: int | None = None


class SecopsAlertTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # `annotate` merges checks_performed only; the console offers it to no one.
    action: Literal["acknowledge", "assign", "resolve", "reopen", "annotate"]
    assignee_admin_id: UUID | None = None
    disposition: Disposition | None = None
    actions_taken: list[ActionTaken] = []
    checks_performed: list[CheckPerformed] = []
    external_ref: ExternalRef | None = None
    breach_assessment: BreachAssessment | None = None


class SecopsPostureCheckOut(BaseModel):
    id: Literal[
        "client_identity",
        "mail_delivery",
        "recipients",
        "webhook",
        "heartbeat",
        "redis",
        "tick_fresh",
        "feeds",
        "decoy",
        "db_role_visibility",
        "operator_passkeys",
        "table_size",
        "key_custody",
        "key_tripwires",
    ]
    label: str
    status: PostureStatus
    detail: str


class SecopsPostureOut(BaseModel):
    checks: list[SecopsPostureCheckOut]
    generated_at: datetime


class SecopsActivityOut(BaseModel):
    generated_at: datetime
    hours: int
    logins_ok: int
    logins_failed: int
    new_device_logins: int
    passkey_failed: int
    twofa_failed: int
    resets_requested: int
    resets_completed: int
    network_changes: int
    foreign_family_refusals: int
    link_probes: int
    bulk_downloads: int
    pat_invalid: int
    pat_denied: int
    pat_limited: int
    token_invalid: int
    webhook_forged: int
    tor_exit_seen: int
    rate_limited_by_route: dict[str, int] = {}
    probes_by_class: dict[str, int] = {}


class SecopsEventListOut(BaseModel):
    items: list[SecopsEventOut]
    next_offset: int | None = None


class SecopsPasskeyOut(BaseModel):
    id: UUID
    created_at: datetime
    last_used_at: datetime | None = None


class SecopsTokenOut(BaseModel):
    id: UUID
    last_four: str
    scope_count: int
    read_only: bool
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class SecopsDeviceOut(BaseModel):
    id: UUID
    platform: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    revoked_at: datetime | None = None


class SecopsSigninOut(BaseModel):
    at: datetime
    network_label: str | None = None
    network_key: str | None = None
    first_seen: bool
    new_device: bool


class SecopsCredentialChangeOut(BaseModel):
    at: datetime
    action: str


class SecopsAccountPanelOut(BaseModel):
    user_id: UUID
    email: str | None = None  # only on the audited reveal
    is_active: bool
    totp_enabled: bool
    passkeys: list[SecopsPasskeyOut] = []
    tokens: list[SecopsTokenOut] = []
    devices: list[SecopsDeviceOut] = []
    signins: list[SecopsSigninOut] = []
    credential_changes: list[SecopsCredentialChangeOut] = []


class SecopsEntityLookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: UUID  # client-minted; the step-up receipt binds it
    kind: Literal["email", "ip"]
    value: str = Field(min_length=3, max_length=320)
    reason: LookupReason


class SecopsMuteOut(BaseModel):
    id: UUID
    rule_id: str
    entity_type: EntityType | None = None
    entity_key: str | None = None
    reason: MuteReason
    created_at: datetime
    expires_at: datetime
    enforced: bool


class SecopsRuleOut(BaseModel):
    id: str
    title: str
    category: RuleCategory
    severity: Severity
    mode: Literal["shadow", "live"]
    shape: Literal["threshold", "custom"]
    window_seconds: int
    threshold: int
    attack_id: str
    attack_url: str
    unmutable: bool
    entity_unmutable: bool
    fires_30d: int
    last_failure_at: datetime | None = None
    description: str
    runbook: str
    mutes: list[SecopsMuteOut] = []


class SecopsRuleListOut(BaseModel):
    items: list[SecopsRuleOut]
    attack_version: str


class SecopsMuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: UUID  # becomes the mute id
    rule_id: str = Field(max_length=48)
    entity_type: EntityType | None = None
    entity_key: str | None = Field(default=None, max_length=80)
    days: int = Field(ge=1, le=30)
    reason: MuteReason

    # The key is stored and joined into the row's MAC, and erasure finds it by its exact form.
    @model_validator(mode="after")
    def _entity_key_has_its_form(self) -> Self:
        if self.entity_type is None or self.entity_key is None:
            if self.entity_type != self.entity_key:
                raise ValueError("entity_type and entity_key go together")
        elif _ENTITY_KEY_FORMS[self.entity_type].fullmatch(self.entity_key) is None:
            raise ValueError("entity_key does not fit entity_type")
        return self


class SecopsSensorOut(BaseModel):
    id: str
    label: str
    state: SensorState
    since: datetime | None = None
    cannot_see: str


class SecopsOverviewOut(BaseModel):
    generated_at: datetime
    hours: int
    open_by_severity: SecopsSeverityCounts
    attention: list[SecopsAlertOut]  # at most 20, highest severity first
    trends: list[SecopsTrendPoint]
    sensors: list[SecopsSensorOut]
    posture_failures: int
    shadow_fires_24h: int


class SecopsFeedOut(BaseModel):
    id: Literal["feodo", "drop", "tor"]
    enabled: bool
    fetched_at: datetime | None = None
    count: int
    licence: str


class SecopsSensorListOut(BaseModel):
    items: list[SecopsSensorOut]
    feeds: list[SecopsFeedOut] = []


class SecopsBlockOut(BaseModel):
    id: UUID
    level: BlockLevel
    network_key: str
    label: str
    alert_id: UUID | None = None
    created_at: datetime
    expires_at: datetime
    lifted_at: datetime | None = None
    enforced: bool


class SecopsNetworkPanelOut(BaseModel):
    level: BlockLevel
    network_key: str
    label: str
    accounts_seen_lower_bound: int | None = None
    successes: int
    failures: int
    failure_ratio: float | None = None
    first_seen_at: datetime | None = None
    blocks: list[SecopsBlockOut] = []


class SecopsEntityOut(BaseModel):
    entity_type: EntityType
    entity_key: str
    label: str
    account: SecopsAccountPanelOut | None = None
    network: SecopsNetworkPanelOut | None = None
    token_id: UUID | None = None  # set when a token entity resolves; account is its owner
    open_alerts: list[SecopsAlertOut] = []


class SecopsResponseEventOut(BaseModel):
    at: datetime
    action: str
    reason: str | None = None
    resource: UUID | None = None


class SecopsBlockListOut(BaseModel):
    items: list[SecopsBlockOut]
    history: list[SecopsResponseEventOut] = []


class SecopsBlockPreviewOut(BaseModel):
    level: BlockLevel
    network_key: str
    label: str
    accounts_seen_lower_bound: int | None = None
    coverage_days: int
    coverage_complete: bool
    confirmation_phrase: str | None = None  # non-null when coverage_complete is False


class SecopsBlockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: UUID  # alert id or client-minted UUID; binds the receipt, never the block id
    alert_id: UUID | None = None
    level: BlockLevel
    network_key: NetworkKey
    duration: BlockDuration
    confirmation: str | None = Field(default=None, max_length=32)


class SecopsSecureAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: UUID  # must be user_id: the step-up receipt binds the account it acts on
    alert_id: UUID | None = None
    user_id: UUID


class SecopsEmergencyChangeOut(BaseModel):
    """Emergency access another admin set up and the secured account changed. It stays as the
    account left it, and the family's admins get a notice to check it."""

    family_id: UUID
    grant_id: UUID
    state: Literal["on", "off", "deleted"]
    changed_at: datetime


class SecopsPlantedEndedOut(BaseModel):
    """What securing ended that works without a session. `failed` means some of it may still
    work: the secure stands, and the operator checks the rest by hand."""

    document_links: int
    report_links: int
    intake_links: int
    connection_codes: int
    claim_grants: int
    invitations: int
    schedules_paused: int
    emergency_grants: int
    emergency_requests: int
    failed: bool
    emergency_changes: list[SecopsEmergencyChangeOut] | None  # None: it could not be read


class SecopsSecureAccountOut(BaseModel):
    user_id: UUID
    sessions_revoked: bool
    tokens_revoked: int
    passkeys_removed: int
    password_invalidated: bool
    notice: NoticeOutcome
    planted: SecopsPlantedEndedOut


class SecopsRevokeTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: UUID  # must be token_id: the step-up receipt binds the token it acts on
    alert_id: UUID | None = None
    token_id: UUID


class SecopsRevokeTokenOut(BaseModel):
    token_id: UUID
    revoked_at: datetime
    notice: NoticeOutcome


class ShadowFireOut(BaseModel):
    """What a shadow rule would have raised over a window; `fires` is a lower bound."""

    rule_id: str
    title: str
    fires: int
    alerts: int
    last_seen_at: datetime
