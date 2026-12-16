import type { Schemas } from "./schema";

export type Severity = "low" | "medium" | "high" | "critical";
export type RuleCategory = "ato" | "exfil" | "database" | "operator" | "platform";
export type EntityType = "account" | "subject" | "network" | "coarse" | "token" | "family" | "operator" | "instance";
export type AlertState = "open" | "acknowledged" | "suppressed" | "resolved";
export type NotifyState = "none" | "pending" | "sent" | "uncertain" | "undelivered";
export type Disposition = "contained" | "benign" | "duplicate" | "expected_change" | "false_positive" | "no_action";
export type ActionTaken =
  | "blocked_network"
  | "secured_account"
  | "revoked_token"
  | "deactivated_account"
  | "contacted_user"
  | "rotated_secret"
  | "escalated";
export type CheckPerformed =
  | "reviewed_signins"
  | "reviewed_devices"
  | "reviewed_tokens"
  | "reviewed_audit"
  | "contacted_user"
  | "checked_backups"
  | "checked_provider";
export type BreachAssessment = "not_a_breach" | "suspected" | "confirmed";
export type SensorState = "live" | "degraded" | "stale" | "blind" | "unsupported" | "off";
export type PostureStatus = "ok" | "warn" | "fail" | "unknown";
export type BlockLevel = "network" | "coarse";
export type BlockDuration = "1h" | "24h" | "7d";
export type MuteReason = "known_test" | "noisy_rule" | "planned_maintenance" | "false_positive_pattern";
export type LookupReason = "user_report" | "incident" | "support_ticket" | "legal_request";
export type NoticeOutcome = "sent" | "failed" | "not_configured" | "uncertain" | "pending";
export type ExternalRef = string;

export interface SecopsHealthOut {
  enabled: boolean;
  tick_at: string | null;
  tick_age_seconds: number | null;
  tick_stale: boolean;
  blind_sensors: string[];
  open_critical: number;
  open_high: number;
  generated_at: string;
}

export type SecopsSeverityCounts = Schemas["SecopsSeverityCounts"];

export type SecopsTrendPoint = Schemas["SecopsTrendPoint"];

export interface SecopsAlertOut {
  id: string;
  rule_id: string;
  title: string;
  category: RuleCategory;
  severity: Severity;
  mode: "shadow" | "live";
  state: AlertState;
  entity_type: EntityType;
  entity_key: string;
  entity_label: string;
  occurrences: number;
  first_seen_at: string;
  last_seen_at: string;
  assignee_admin_id: string | null;
  disposition: Disposition | null;
  breach_assessment: BreachAssessment | null;
  breach_aware_at: string | null;
  breach_deadline_at: string | null;
  notify_state: NotifyState;
  notified_at: string | null;
  external_ref: string | null;
  attack_id: string;
}

export type SecopsEvidenceOut = Schemas["SecopsEvidenceOut"];

export interface SecopsEventOut {
  bucket: string;
  kind: string;
  category: "account" | "data" | "operator" | "platform";
  route_class: string | null;
  threat_tag: string | null;
  attrs: Record<string, number | string>;
  count: number;
  first_seen_at: string;
  last_seen_at: string;
}

export interface SecopsAlertDetailOut extends SecopsAlertOut {
  description: string;
  runbook: string;
  attack_url: string;
  actions_taken: ActionTaken[];
  checks_performed: CheckPerformed[];
  evidence: SecopsEvidenceOut;
  recent_events: SecopsEventOut[];
  resolved_at: string | null;
  resolved_by: "operator" | "system" | null;
}

export interface SecopsAlertListOut {
  items: SecopsAlertOut[];
  next_offset: number | null;
}

export interface SecopsAlertTransitionRequest {
  action: "acknowledge" | "assign" | "resolve" | "reopen";
  assignee_admin_id?: string | null;
  disposition?: Disposition | null;
  actions_taken?: ActionTaken[];
  checks_performed?: CheckPerformed[];
  external_ref?: ExternalRef | null;
  breach_assessment?: BreachAssessment | null;
}

export interface SecopsSensorOut {
  id: string;
  label: string;
  state: SensorState;
  since: string | null;
  cannot_see: string;
}

export interface SecopsOverviewOut {
  generated_at: string;
  hours: number;
  open_by_severity: SecopsSeverityCounts;
  attention: SecopsAlertOut[];
  trends: SecopsTrendPoint[];
  sensors: SecopsSensorOut[];
  posture_failures: number;
  shadow_fires_24h: number;
}

export type SecopsPostureCheckOut = Schemas["SecopsPostureCheckOut"];

export type SecopsPostureOut = Schemas["SecopsPostureOut"];

export type SecopsActivityOut = Schemas["SecopsActivityOut"];

export interface SecopsEventListOut {
  items: SecopsEventOut[];
  next_offset: number | null;
}

export interface SecopsPasskeyOut {
  id: string;
  created_at: string;
  last_used_at: string | null;
}

export interface SecopsTokenOut {
  id: string;
  last_four: string;
  scope_count: number;
  read_only: boolean;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface SecopsDeviceOut {
  id: string;
  platform: string | null;
  first_seen_at: string;
  last_seen_at: string;
  revoked_at: string | null;
}

export interface SecopsSigninOut {
  at: string;
  network_label: string | null;
  network_key: string | null;
  first_seen: boolean;
  new_device: boolean;
}

export type SecopsCredentialChangeOut = Schemas["SecopsCredentialChangeOut"];

export interface SecopsAccountPanelOut {
  user_id: string;
  email: string | null;
  is_active: boolean;
  totp_enabled: boolean;
  passkeys: SecopsPasskeyOut[];
  tokens: SecopsTokenOut[];
  devices: SecopsDeviceOut[];
  signins: SecopsSigninOut[];
  credential_changes: SecopsCredentialChangeOut[];
}

export interface SecopsBlockOut {
  id: string;
  level: BlockLevel;
  network_key: string;
  label: string;
  alert_id: string | null;
  created_at: string;
  expires_at: string;
  lifted_at: string | null;
  enforced: boolean;
}

export interface SecopsNetworkPanelOut {
  level: BlockLevel;
  network_key: string;
  label: string;
  accounts_seen_lower_bound: number | null;
  successes: number;
  failures: number;
  failure_ratio: number | null;
  first_seen_at: string | null;
  blocks: SecopsBlockOut[];
}

export interface SecopsEntityOut {
  entity_type: EntityType;
  entity_key: string;
  label: string;
  account: SecopsAccountPanelOut | null;
  network: SecopsNetworkPanelOut | null;
  token_id: string | null;
  open_alerts: SecopsAlertOut[];
}

export type SecopsEntityLookupRequest = Schemas["SecopsEntityLookupRequest"];

export interface SecopsMuteOut {
  id: string;
  rule_id: string;
  entity_type: EntityType | null;
  entity_key: string | null;
  reason: MuteReason;
  created_at: string;
  expires_at: string;
  enforced: boolean;
}

export interface SecopsRuleOut {
  id: string;
  title: string;
  category: RuleCategory;
  severity: Severity;
  mode: "shadow" | "live";
  shape: "threshold" | "custom";
  window_seconds: number;
  threshold: number;
  attack_id: string;
  attack_url: string;
  unmutable: boolean;
  entity_unmutable: boolean;
  reported_off: boolean;
  fires_30d: number;
  last_failure_at: string | null;
  description: string;
  runbook: string;
  mutes: SecopsMuteOut[];
}

export interface SecopsRuleListOut {
  items: SecopsRuleOut[];
  attack_version: string;
}

export type SecopsMuteRequest = Schemas["SecopsMuteRequest"];

export interface SecopsFeedOut {
  id: "feodo" | "drop" | "tor";
  enabled: boolean;
  fetched_at: string | null;
  count: number;
  licence: string;
}

export interface SecopsSensorListOut {
  items: SecopsSensorOut[];
  feeds: SecopsFeedOut[];
}

export interface SecopsResponseEventOut {
  at: string;
  action: string;
  reason: string | null;
  resource: string | null;
}

export interface SecopsBlockListOut {
  items: SecopsBlockOut[];
  history: SecopsResponseEventOut[];
}

export interface SecopsBlockPreviewOut {
  level: BlockLevel;
  network_key: string;
  label: string;
  accounts_seen_lower_bound: number | null;
  coverage_days: number;
  coverage_complete: boolean;
  confirmation_phrase: string | null;
}

export type SecopsBlockRequest = Schemas["SecopsBlockRequest"];

export type SecopsSecureAccountRequest = Schemas["SecopsSecureAccountRequest"];

export type SecopsSecureAccountOut = Schemas["SecopsSecureAccountOut"];
export type SecopsPlantedEndedOut = Schemas["SecopsPlantedEndedOut"];

export type SecopsRevokeTokenRequest = Schemas["SecopsRevokeTokenRequest"];

export type SecopsRevokeTokenOut = Schemas["SecopsRevokeTokenOut"];
