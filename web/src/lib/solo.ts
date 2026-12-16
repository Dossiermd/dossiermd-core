/** Pure solo-declutter predicates, split out of `capabilities.ts` (which stays impure —
 *  React/TanStack) so this module can be imported anywhere without pulling those in.
 *  `capabilities.ts` re-exports these; see it for the full "why" and the twin
 *  cross-reference (Android `ui/Capabilities.kt` ↔ iOS `UI/Capabilities.swift`).
 */

/** The subset of `Schemas["UsageOut"]` (web/src/lib/types.ts `UnitUsage`) these predicates
 *  need — kept minimal here so this module imports nothing but types. */
export type UnitUsage = {
  member_seats: number | null;
  members_used: number;
  user_seats?: number | null;
  users_used: number;
};

/** Only 1 tracked person allowed AND present — People management is meaningless. */
export function soloMembers(u: UnitUsage | undefined): boolean {
  return !!u && u.member_seats === 1 && u.members_used <= 1;
}

/** Only 1 login allowed AND present — invite/give-login-access affordances are dead ends. */
export function soloUsers(u: UnitUsage | undefined): boolean {
  return !!u && u.user_seats === 1 && u.users_used <= 1;
}
