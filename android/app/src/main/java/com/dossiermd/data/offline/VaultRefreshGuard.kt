package com.dossiermd.data.offline

/** Cancelling an owner waits for its current disk publication, and prevents every later one.
 * Logout invalidates this before wiping, so a delayed recovery cannot recreate its snapshot.
 * The repository holds one per sign-in that EVERY vault write goes through, on top of the caller's
 * own, retired by `wipeOfflineVault` before it deletes anything — so the wipe waits out a write
 * already sealing rather than being undone by it.
 * TWIN: iOS Data/Offline/VaultRefreshGuard.swift. */
class VaultRefreshGuard {
    @Volatile var active: Boolean = true
        private set

    @Synchronized fun cancel() { active = false }
    @Synchronized fun publish(write: () -> Unit) { if (active) write() }
}
