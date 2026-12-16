// Twins: Android ui/SecurityActivity.kt ↔ iOS UI/SecurityActivity.swift.
// Exact copy: tests/fixtures/security_activity_v1.json. The server's closed action list is
// SECURITY_ACTIVITY_ACTIONS; an action a newer server adds reads as the fallback.
export const SECURITY_ACTIVITY_FALLBACK = "Account activity";
export const SECURITY_ACTIVITY_LABELS: Readonly<Record<string, string>> = {
  login: "Signed in",
  login_unknown_device: "Signed in on a new device",
  login_failed: "Failed sign-in attempt",
  twofa_verify_failed: "Failed second sign-in step",
  twofa_enable: "Turned on authenticator app",
  twofa_disable: "Turned off authenticator app",
  twofa_recovery_reissue: "Created new recovery codes",
  passkey_create: "Added a passkey",
  passkey_delete: "Removed a passkey",
  logout: "Signed out",
  device_revoke: "Signed out a device",
  session_reuse: "Signed out for your safety",
  password_change: "Changed password",
  email_change: "Changed email address",
  password_reset_held: "Password reset put on hold",
  password_reset_hold_released: "Held password reset took effect",
  password_reset_hold_cancelled: "Cancelled a password reset",
  account_rescued: "Secured account from an email link",
  api_token_create: "Created an API token",
  api_token_revoke: "Removed an API token",
  invitation_create: "Invited someone to your family",
  invitation_resend: "Sent an invitation again",
  share_link_create: "Shared a document link",
  report_link_create: "Shared a report link",
  intake_link_create: "Created a form link",
  report_schedule_create: "Scheduled a report email",
  share_create: "Shared a record with another family",
  connection_request: "Asked to connect with a family",
  connection_respond: "Answered a connection request",
  claim_grant_create: "Let someone claim a person",
  break_glass_grant: "Set up emergency access",
};

export function securityActivityLabel(action: string): string {
  return Object.prototype.hasOwnProperty.call(SECURITY_ACTIVITY_LABELS, action) ? SECURITY_ACTIVITY_LABELS[action] : SECURITY_ACTIVITY_FALLBACK;
}
