import Foundation

// The counted warning every voluntary sign-out shows before it deletes entries that have not reached
// DossierMD. Signing out wipes the vault, and the offline write queue lives
// under it, so entries captured offline went with it without a count or a question. Foundation only,
// so it is unit-tested without a view (DossierMDTests/SignOutCopyTests.swift).
// TWIN: Android ui/AuthScreens.kt (`SignOutConfirmDialog` and the lock screen's password confirm).

/// The line a sign-out confirmation shows for `count` unsent entries, or nil when nothing would be
/// lost: an empty queue keeps sign-out a single tap, so callers confirm only on a non-nil copy.
func signOutConfirmCopy(count: Int) -> String? {
    if count <= 0 { return nil }
    if count == 1 { return "1 entry saved on this device has not been sent yet. Signing out deletes it." }
    return "\(count) entries saved on this device have not been sent yet. Signing out deletes them."
}

/// The same line from what opening the queue found. A queue that cannot be opened is not an empty
/// one, and an entry this build cannot read has not been sent either: a sign-out deletes both.
/// TWIN: Android `rememberQueuedWriteCount` + `SignOutQueueNote`.
func signOutConfirmCopy(_ queue: QueueOpen) -> String? {
    switch queue {
    case .empty: return nil
    case .cannotOpen: return QUEUE_CANNOT_OPEN_SIGN_OUT
    case .entries(let live, let unreadable): return signOutConfirmCopy(count: live.count + unreadable.count)
    }
}
