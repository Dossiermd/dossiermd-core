package com.dossiermd.ui

import com.dossiermd.data.BreakGlassGrantOut
import com.dossiermd.data.BreakGlassLiveReleaseOut

/*
 * Saving a break-glass grant that leaves out a section, or turns private items off,
 * ends the emergency link already released under it (server rule A, `app/services/breakglass.py`
 * `link_exceeds`, applied only when the sections or the private opt-in change). The grant dialog
 * asks first. Twins: web `web/src/lib/breakGlass.ts` ↔ iOS `UI/BreakGlassLiveLink.swift`, all
 * pinned with the server by `tests/fixtures/break_glass_live_link_v1.json`.
 */

/** A grant's terms: `sections` as the grant stores them (empty = every section except cycle). */
data class BreakGlassTerms(val sections: List<String>, val includePrivate: Boolean)

const val BREAK_GLASS_END_LINK_TITLE = "End the emergency link?"
const val BREAK_GLASS_END_LINK_CONFIRM = "Save and end the link"
const val BREAK_GLASS_END_LINK_CANCEL = "Cancel"

/** "This ends the emergency link already released to {family}." */
fun breakGlassEndLinkBody(family: String?): String {
    val name = family?.trim().takeUnless { it.isNullOrEmpty() } ?: "this family"
    return "This ends the emergency link already released to $name."
}

/** The section a grant's "all sections" never covers (the frozen emergency meaning). */
private const val NOT_IN_ALL = "cycle"

/**
 * The Grant button's decision over the grants list read when the dialog OPENED ([fresh], null until
 * that read lands): null = not known yet, so Save stays off; else whether saving [next] for
 * [memberId] on [connectionId] ends a released link. The panel's own list is read once and not
 * polled, so deciding from it missed a link released while the panel stood open. Twin: iOS
 * `grantEndsReleasedLink`; web decides over its list, which the `break-glass` realtime event refreshes.
 */
fun grantEndsReleasedLink(
    fresh: List<BreakGlassGrantOut>?,
    connectionId: String,
    memberId: String,
    next: BreakGlassTerms,
): Boolean? {
    val grants = fresh ?: return null
    val existing = grants.firstOrNull { it.connection_id == connectionId && it.member_id == memberId } ?: return false
    return editEndsReleasedLink(existing.live_release, BreakGlassTerms(existing.sections, existing.include_private), next)
}

/** Whether saving [next] over the stored [current] ends the live released link. */
fun editEndsReleasedLink(live: BreakGlassLiveReleaseOut?, current: BreakGlassTerms, next: BreakGlassTerms): Boolean {
    if (live == null) return false
    val same = current.includePrivate == next.includePrivate && current.sections.toSet() == next.sections.toSet()
    if (same) return false
    if (live.include_private && !next.includePrivate) return true
    if (live.sections.isEmpty()) return true
    val covered = { s: String -> if (next.sections.isEmpty()) s != NOT_IN_ALL else s in next.sections }
    return !live.sections.all(covered)
}
