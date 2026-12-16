/**
 * Saving a break-glass grant that leaves out a section, or turns private items off,
 * ends the emergency link already released under it (server rule A, `app/services/breakglass.py`
 * `link_exceeds`, applied only when the sections or the private opt-in change). The grant dialog
 * asks first. Twins: Android `ui/BreakGlassLiveLink.kt` ↔ iOS `UI/BreakGlassLiveLink.swift`, all
 * pinned with the server by `tests/fixtures/break_glass_live_link_v1.json`.
 */

/** A grant's terms: `sections` as the grant stores them (empty = every section except cycle). */
export interface BreakGlassTerms {
  sections: readonly string[];
  include_private: boolean;
}

/** `BreakGlassGrantOut.live_release`: what the live released link(s) carry. `sections` empty =
 *  a scope the server no longer knows, which any change of terms ends. */
export interface BreakGlassLiveRelease {
  sections: readonly string[];
  include_private: boolean;
}

export const BREAK_GLASS_END_LINK_TITLE = "End the emergency link?";
export const BREAK_GLASS_END_LINK_CONFIRM = "Save and end the link";
export const BREAK_GLASS_END_LINK_CANCEL = "Cancel";

/** "This ends the emergency link already released to {family}." */
export function breakGlassEndLinkBody(family: string | null | undefined): string {
  const name = family?.trim() || "this family";
  return `This ends the emergency link already released to ${name}.`;
}

/** The section a grant's "all sections" never covers (the frozen emergency meaning). */
const NOT_IN_ALL = "cycle";

/** Whether saving `next` over the stored `current` ends the live released link. */
export function editEndsReleasedLink(
  live: BreakGlassLiveRelease | null | undefined,
  current: BreakGlassTerms,
  next: BreakGlassTerms,
): boolean {
  if (!live) return false;
  const same =
    current.include_private === next.include_private &&
    new Set(current.sections).size === new Set(next.sections).size &&
    current.sections.every((s) => next.sections.includes(s));
  if (same) return false;
  if (live.include_private && !next.include_private) return true;
  if (live.sections.length === 0) return true;
  const covered = (s: string) => (next.sections.length === 0 ? s !== NOT_IN_ALL : next.sections.includes(s));
  return !live.sections.every(covered);
}
