import Foundation

// Port of data/BackgroundPolicy.kt — Data & background settings: when a sync or transfer needs
// the network's blessing before it moves bytes.
//
// Pure, framework-free by design (same OfflinePolicy precedent): a decision that governs battery
// and mobile-data spend must be unit-testable without a device — the numbers are pinned in
// `BackgroundPolicyTests`, the twin of `BackgroundPolicyTest.kt`.
//
// Only the SHARED surface is ported. The Kotlin twin's cadence table (`intervalMinutesFor`) and
// its `BackgroundLevel` enum are **Android-only and deliberately NOT ported**: iOS has no periodic
// background jobs of its own for a level to pace — BGTaskScheduler decides when (and whether) a
// registered task ever runs, and the app declares no UIBackgroundModes, so its BGTasks are
// deliberately inert. `allowBackgroundRun`, `shouldConfirmLargeTransfer` and
// `LARGE_TRANSFER_BYTES` below are byte-identical across the two platforms.

/// Whether a periodic sync may run now, given the "Sync only on Wi-Fi" setting.
func allowBackgroundRun(wifiOnly: Bool, isMetered: Bool) -> Bool { !(wifiOnly && isMetered) }

/// 5 MiB — the threshold [shouldConfirmLargeTransfer] confirms above.
let LARGE_TRANSFER_BYTES: Int64 = 5 * 1024 * 1024

/// Whether a transfer of [sizeBytes] should be confirmed with the user before it runs, given
/// "Sync only on Wi-Fi" and whether the active network is metered.
///
/// A `nil` size counts as large: synchronous archive/backup downloads don't know their size ahead
/// of time, and silently spending an unknown amount of someone's mobile data is worse than asking.
func shouldConfirmLargeTransfer(sizeBytes: Int64?, wifiOnly: Bool, isMetered: Bool) -> Bool {
    wifiOnly && isMetered && (sizeBytes == nil || sizeBytes! >= LARGE_TRANSFER_BYTES)
}
