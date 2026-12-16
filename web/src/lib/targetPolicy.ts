// Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift. This is display copy, never authority.
export const POLICY_DENIED_MESSAGE = "This action is no longer available for this family.";

export function policyDeniedMessage(reason: unknown): string | null {
  return reason === "policy_denied" || reason === "feature not available" || reason === POLICY_DENIED_MESSAGE
    ? POLICY_DENIED_MESSAGE : null;
}
