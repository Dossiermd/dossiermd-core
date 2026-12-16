import Foundation

// Saving a break-glass grant that leaves out a section, or turns private items off,
// ends the emergency link already released under it (server rule A, `app/services/breakglass.py`
// `link_exceeds`, applied only when the sections or the private opt-in change). The grant dialog
// asks first. Twins: web `web/src/lib/breakGlass.ts` ↔ Android `ui/BreakGlassLiveLink.kt`, all
// pinned with the server by `tests/fixtures/break_glass_live_link_v1.json`.

/// A grant's terms: `sections` as the grant stores them (empty = every section except cycle).
struct BreakGlassTerms: Hashable {
    var sections: [String]
    var includePrivate: Bool
}

let BREAK_GLASS_END_LINK_TITLE = "End the emergency link?"
let BREAK_GLASS_END_LINK_CONFIRM = "Save and end the link"
let BREAK_GLASS_END_LINK_CANCEL = "Cancel"

/// "This ends the emergency link already released to {family}."
func breakGlassEndLinkBody(_ family: String?) -> String {
    let trimmed = family?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let name = trimmed.isEmpty ? "this family" : trimmed
    return "This ends the emergency link already released to \(name)."
}

/// The section a grant's "all sections" never covers (the frozen emergency meaning).
private let breakGlassNotInAll = "cycle"

/// The Grant button's decision over the grants list read when the dialog OPENED (`fresh`, nil until
/// that read lands): nil = not known yet, so Save stays off; else whether saving `next` for
/// `memberId` on `connectionId` ends a released link. The panel's own list is read once and not
/// polled, so deciding from it missed a link released while the panel stood open. Twin: Android
/// `grantEndsReleasedLink`; web decides over its list, which the `break-glass` realtime event refreshes.
func grantEndsReleasedLink(
    _ fresh: [BreakGlassGrantOut]?,
    connectionId: String,
    memberId: String,
    next: BreakGlassTerms
) -> Bool? {
    guard let grants = fresh else { return nil }
    guard let existing = grants.first(where: { $0.connection_id == connectionId && $0.member_id == memberId }) else {
        return false
    }
    return editEndsReleasedLink(
        existing.live_release,
        current: BreakGlassTerms(sections: existing.sections, includePrivate: existing.include_private),
        next: next
    )
}

/// Whether saving `next` over the stored `current` ends the live released link.
func editEndsReleasedLink(_ live: BreakGlassLiveReleaseOut?, current: BreakGlassTerms, next: BreakGlassTerms) -> Bool {
    guard let live else { return false }
    if current.includePrivate == next.includePrivate && Set(current.sections) == Set(next.sections) { return false }
    if live.include_private && !next.includePrivate { return true }
    if live.sections.isEmpty { return true }
    let covered: (String) -> Bool = { s in
        next.sections.isEmpty ? s != breakGlassNotInAll : next.sections.contains(s)
    }
    return !live.sections.allSatisfy(covered)
}
