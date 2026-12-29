import type { Role } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Role rank for the caller's membership in the active family — mirrors the backend's
 * `_ROLE_RANK` in app/deps.py (owner > admin > member > viewer; a viewer is read-only).
 * One definition, reused everywhere a page or component needs "can this user write?"
 * — the server still enforces every rule; this only shapes the UI.
 */
const ROLE_RANK: Record<Role, number> = { viewer: 0, member: 1, admin: 2, owner: 3 };

// Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift; server app/services/units.py.
export function canManageMembership(actor: Role | null, target: Role | null): boolean {
  return actor === "owner" || (actor === "admin" && (target === "member" || target === "viewer"));
}

// Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift; server app/services/invitations.py.
export function canManageInvitation(actor: Role | null, target: Role): boolean {
  return actor === "owner" || (actor === "admin" && target !== "owner");
}

// Friendly role labels; twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift.
export function roleLabel(role: Role): string {
  if (role === "owner") return "Owner";
  if (role === "admin") return "Admin";
  if (role === "member") return "Can edit";
  return "View only";
}

/** What a role may do, in one line. Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift. */
export function membershipAccessSummary(role: Role): string {
  if (role === "owner") return "Full access; manages this family";
  if (role === "admin") return "Manages users and family records";
  if (role === "member") return "Adds and changes family records";
  return "Reads family records";
}

/** Shown before inviting anyone. Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift. */
export const INVITE_ACCESS_NOTE =
  "Everyone who joins can read all of this family's records, including ones marked private. A person's own journal stays private unless they share it.";

// Twins: Android ui/PendingMembership.kt ↔ iOS UI/PendingMembership.swift.
export function pendingMembershipRole(role: Role | null | undefined): "owner" | "admin" | null {
  return role === "owner" || role === "admin" ? role : null;
}

export const PENDING_EMAIL_OWNER_COPY = "Email not verified yet. They need to verify it before you can confirm.";
export const PENDING_EMAIL_COPY = "Email not verified yet.";
export const PENDING_EMAIL_SELF_COPY = "Verify your email address so an owner can confirm it.";
/** An admin raising someone to admin is a request an owner confirms, not a change. */
export const ROLE_SENT_FOR_CONFIRMATION = "Sent to an owner to confirm.";

export interface UnitRole {
  role: Role | null;
  /** member or higher — may create/edit/delete health data (`require_family_member`). */
  canEdit: boolean;
  /** admin or owner — may manage the family itself (`require_family_admin`). */
  canManage: boolean;
  isOwner: boolean;
}

export function useUnitRole(): UnitRole {
  const { activeUnit } = useUnit();
  const role = activeUnit?.role ?? null;
  const rank = role ? ROLE_RANK[role] : -1;
  return {
    role,
    canEdit: rank >= ROLE_RANK.member,
    canManage: rank >= ROLE_RANK.admin,
    isOwner: rank >= ROLE_RANK.owner,
  };
}
