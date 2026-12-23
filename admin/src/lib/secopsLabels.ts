// TWIN: the operator app shows the same words (android/operator SecurityLabels.kt, whose test reads this file).
import type { ComponentProps } from "react";
import type { Badge } from "@/components/ui";
import type {
  ActionTaken,
  AlertState,
  BlockDuration,
  CheckPerformed,
  Disposition,
  PostureStatus,
  SensorState,
  Severity,
} from "./secopsTypes";

type Tone = NonNullable<ComponentProps<typeof Badge>["tone"]>;

export const SEVERITY_TONE: Record<Severity, Tone> = {
  critical: "destructive",
  high: "warning",
  medium: "primary",
  low: "muted",
};

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
};

export const STATE_LABEL: Record<AlertState, string> = {
  open: "Open",
  acknowledged: "Acknowledged",
  suppressed: "Suppressed",
  resolved: "Resolved",
};

export const SENSOR_LABEL: Record<SensorState, string> = {
  live: "Live",
  degraded: "Degraded",
  stale: "Stale",
  blind: "Blind",
  unsupported: "Unsupported",
  off: "Off",
};

export const SENSOR_TONE: Record<SensorState, Tone> = {
  live: "success",
  degraded: "warning",
  stale: "destructive",
  blind: "destructive",
  unsupported: "muted",
  off: "muted",
};

/** `/health` names sensors by id only. Mirrors `SENSORS` in app/services/secops/sensors.py. */
export const SENSOR_NAME: Record<string, string> = {
  collector: "Signal collector",
  client_identity: "Client network",
  http: "HTTP sensor",
  audit_tail: "Audit rediscovery",
  unwrap_rollup: "Decrypting requests",
  session_reuse: "Refresh replay",
  db_activity: "Database clients",
  db_copy: "Database COPY",
  db_roles: "Database roles",
  db_stats: "Decoy and audit counters",
  audit_deletes: "Audit deletes",
  decoy: "Decoy table",
  feeds: "Threat feeds",
  kms: "Key service",
  kms_tripwires: "Key service tripwires",
  mail: "Alert mail",
  webhook: "Alert webhook",
  heartbeat: "Off-host heartbeat",
};

export const POSTURE_LABEL: Record<PostureStatus, string> = {
  ok: "OK",
  warn: "Warning",
  fail: "Failing",
  unknown: "Unknown",
};

export const POSTURE_TONE: Record<PostureStatus, Tone> = {
  ok: "success",
  warn: "warning",
  fail: "destructive",
  unknown: "muted",
};

export const DISPOSITION_LABEL: Record<Disposition, string> = {
  contained: "Contained",
  benign: "Benign",
  duplicate: "Duplicate",
  expected_change: "Expected change",
  false_positive: "False positive",
  no_action: "No action needed",
};

export const ACTION_LABEL: Record<ActionTaken, string> = {
  blocked_network: "Blocked a network",
  secured_account: "Secured the account",
  revoked_token: "Revoked a token",
  deactivated_account: "Deactivated the account",
  contacted_user: "Contacted the person",
  rotated_secret: "Rotated a secret",
  escalated: "Escalated",
};

export const CHECK_LABEL: Record<CheckPerformed, string> = {
  reviewed_signins: "Reviewed sign-ins",
  reviewed_devices: "Reviewed devices",
  reviewed_tokens: "Reviewed tokens",
  reviewed_audit: "Reviewed the audit log",
  contacted_user: "Contacted the person",
  checked_backups: "Checked backups",
  checked_provider: "Checked with the provider",
};

export const REFUSAL_COPY: Record<string, string> = {
  alert_not_found: "That alert no longer exists.",
  entity_not_reachable: "Open this from an open alert that names it, or look it up with a reason.",
  mute_not_found: "That mute no longer exists.",
  block_not_found: "That block no longer exists.",
  account_not_found: "No matching account.",
  token_not_found: "That token no longer exists.",
  rule_not_found: "That rule no longer exists.",
  own_alert_refused: "This alert is about you, so another operator has to handle it.",
  operator_step_up_required: "That confirmation can't be used any more. Use your passkey again.",
  secops_disabled: "Security monitoring is switched off here, so this action is unavailable.",
  rule_unmutable: "This rule can't be muted.",
  entity_unmutable: "This rule can't be muted for a single entity.",
  block_active: "This network is already blocked.",
  demo_account: "This is a demo account, so this action doesn't apply.",
  erasure_pending: "This account is being erased, so this action can't run.",
  token_already_revoked: "That token is already revoked.",
  token_expired: "That token has already expired, so there's nothing to revoke.",
  invalid_transition: "This alert has changed.",
  breach_assessment_required: "Choose a breach assessment before closing this alert.",
  disposition_required: "Choose a disposition before closing this alert.",
  coverage_confirmation_required: "Type the confirmation phrase to block with incomplete data.",
  invalid_lookup: "Enter a valid email address or IP address.",
  invalid_assignee: "Only an active admin can work security alerts. Choose another operator.",
  secops_read_timeout: "This read took too long. Try a shorter window.",
  alert_entity_mismatch: "That alert is about something else, so it can't be the reason for this action.",
  target_mismatch: "That confirmation was for something else. Use your passkey again.",
  security_store_unavailable:
    "Redis isn't answering, and security actions need it. Try again shortly, or act from the server with python -m app.cli secops.",
};

export const DURATION_LABEL: Record<BlockDuration, string> = {
  "1h": "1 hour",
  "24h": "24 hours",
  "7d": "7 days",
};

/** The kinds the entity panel's response actions use, which differ from the wire names. */
export type SuggestedKind = "block" | "secure" | "revoke";
/** Shared admission refusals arrive as a sentence or `Request failed (503)`, so unmapped text passes through. */
export function refusalMessage(e: unknown): string {
  if (!(e instanceof Error)) return "Something went wrong. Try again.";
  // An `ApiError`'s dict-detail code, read by shape so this module needs no import of the api client.
  const code = (e as { code?: unknown }).code;
  return (typeof code === "string" && REFUSAL_COPY[code]) || (REFUSAL_COPY[e.message] ?? e.message);
}

export function windowLabel(seconds: number): string {
  if (seconds >= 3600) return `${seconds / 3600} h`;
  if (seconds >= 60) return `${seconds / 60} min`;
  return `${seconds} s`;
}

const TIME_UNAVAILABLE = "Time unavailable";

export function formatUtc(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return TIME_UNAVAILABLE;
  return `${d.toISOString().slice(0, 19).replace("T", " ")} UTC`;
}

export function formatLocal(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return TIME_UNAVAILABLE;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: "short",
  });
}
