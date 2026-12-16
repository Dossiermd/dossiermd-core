import Combine
import Foundation

// TWIN: Android data/ClientUpgradeState.kt (ADR-0062). Same names: `required`, `raise`, `clear`.

/// App-wide "this build is below the server's minimum version" state. Same singleton pattern as
/// ``OfflineState``.
///
/// MEMORY ONLY: a relaunch asks the server again. Raising it changes nothing else: the session,
/// the Keychain, the offline vault, the offline write queue and temporary exports are untouched,
/// and no session-ending signal fires. While it is set `AppRoot` shows `UpdateRequiredScreen`
/// instead of everything else.
///
/// Raised by: any DossierMD answer that is the JSON 426 `client_upgrade_required` (`ApiService`),
/// the start check (`DossierMDRepository.checkClientPolicy`) and a sign-in server whose `tno_mode`
/// this build does not know (`requireKnownTnoMode`). Cleared only by a "Check again" that finds
/// this build at or above the floor.
///
/// `viewingOffline` (memory only too) lets a signed-in person read the copy saved on this device
/// while the update is required: `AppRoot` then shows the normal app in its known-offline mode,
/// and `ApiService` sends NOTHING but the public `/client-policy` re-check (``offlineOnly``).
/// It ends no session, clears nothing and bypasses no lock: the lock screen still comes first.
@MainActor final class ClientUpgradeState: ObservableObject {
    static let shared = ClientUpgradeState()

    @Published private(set) var required = false
    /// The outcome line of the last "Check again", or nil.
    @Published private(set) var message: String?
    @Published private(set) var checking = false
    /// The person chose "View offline copy". Left as it is by `raise()`; reset by `clear()`.
    @Published private(set) var viewingOffline = false
    private var startCheckRunning = false

    /// The root rule: the blocking screen shows while an update is required and the person is
    /// not viewing the offline copy.
    var blocksApp: Bool { required && !viewingOffline }

    func raise() {
        if !required { required = true }
    }

    func clear() {
        required = false
        message = nil
        setViewingOffline(false)
    }

    /// "View offline copy": the app opens in its existing known-offline mode (reads from the
    /// vault, quick-logs queued), and from here no request but `/client-policy` leaves the device.
    func viewOffline() {
        guard required else { return }
        setViewingOffline(true)
        OfflineState.shared.markOffline(nil)
    }

    /// The banner's "Update": back to the blocking screen. The update is still required.
    func leaveOffline() {
        setViewingOffline(false)
    }

    private func setViewingOffline(_ on: Bool) {
        if viewingOffline != on { viewingOffline = on }
        OfflineOnlyFlag.set(on)
    }

    /// `viewingOffline`, readable off the main actor: `ApiService` refuses every request but the
    /// public policy read while it is true, before anything is dispatched.
    nonisolated static var offlineOnly: Bool { OfflineOnlyFlag.get() }

    /// From the data layer, off the main actor.
    nonisolated static func signal() {
        Task { @MainActor in shared.raise() }
    }

    /// The start / return-to-foreground check. `check` is `repo.checkClientPolicy`: true (below
    /// the floor) raises the state; false or nil (could not tell) does nothing.
    func checkAtStart(_ check: () async -> Bool?) async {
        guard !startCheckRunning else { return }
        startCheckRunning = true
        defer { startCheckRunning = false }
        if await check() == true { raise() }
    }

    /// The screen's "Check again": false (supported) clears the state, true keeps it with
    /// `UPDATE_REQUIRED_STILL`, nil (could not read) shows `UPDATE_REQUIRED_CHECK_FAILED`.
    func checkAgain(_ check: () async -> Bool?) async {
        guard !checking else { return }
        checking = true
        message = nil
        defer { checking = false }
        switch await check() {
        case true?: message = UPDATE_REQUIRED_STILL
        case false?: clear()
        case nil: message = UPDATE_REQUIRED_CHECK_FAILED
        }
    }

    /// Tests only: back to the launch state.
    func reset() {
        clear()
        checking = false
        startCheckRunning = false
    }
}

/// The lock-guarded copy of `ClientUpgradeState.viewingOffline` the data layer reads.
private enum OfflineOnlyFlag {
    private static let lock = NSLock()
    private static var on = false

    static func set(_ value: Bool) {
        lock.lock(); on = value; lock.unlock()
    }

    static func get() -> Bool {
        lock.lock(); defer { lock.unlock() }
        return on
    }
}
