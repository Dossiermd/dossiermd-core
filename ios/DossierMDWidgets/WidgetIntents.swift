import AppIntents
import Foundation
import WidgetKit

// The widgets' write actions — log a glass of water, tick a dose off. Twin of android
// `app/…/widget/WidgetActions.kt`; the two must offer the same taps.
//
// iOS 17's interactive widgets run an `AppIntent` in the **extension's** process, not the app's.
// That is a real difference from Android, where `ActionCallback` lands back in the app process
// with the whole repository available. Here the extension has no repository, no Keychain access to
// the session token and no way to prompt for Face ID — so an intent CANNOT write directly.
//
// Instead it queues the write into the shared App Group and asks the app to drain the queue. The
// app performs it through the same offline-capable repository wrappers the UI uses
// (`logMeasurement` / `logSupplementIntake`), which is what keeps ONE definition of a quick-log
// and preserves the offline replay guarantee.
//
// The consequence, stated plainly: a tap is optimistic. It records intent immediately and the
// write lands when the app next runs (a background refresh, or the user opening it). The widget
// shows the pending state so a tap is never silently swallowed.
//
// A tap stays in the App Group queue (`PendingWidgetAction` / `WidgetActionQueue`, in
// `DossierMDWidgetsShared/WidgetActionQueue.swift` because the app drains it) until its write is
// settled: performed, captured by the repository's offline queue, or refused by DossierMD or
// answered with a body the app could not read (both said to the user). A write that reached
// neither the server nor the offline queue stays here for the next drain — see
// `WidgetActionQueue.remove` and `WidgetRefresh.drainPendingActions`.

/// Log one quick-add of water.
public struct LogWaterIntent: AppIntent {
    public static var title: LocalizedStringResource = "Log water"
    public static var description = IntentDescription("Adds a glass of water to today's hydration.")

    @Parameter(title: "Millilitres")
    public var amountMl: Int

    public init() { amountMl = 0 }
    public init(amountMl: Int) { self.amountMl = amountMl }

    public func perform() async throws -> some IntentResult {
        var snap = WidgetSnapshotStore.read()
        guard amountMl > 0, snap.canWrite(at: widgetEpochMs(Date())) else { return .result() }
        guard WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: amountMl, generation: snap.sessionGeneration)) else { return .result() }
        // Optimistic local bump so the ring moves under the user's finger. The app overwrites the
        // whole snapshot with the server's own total on its next refresh, which is authoritative.
        if var water = snap.water {
            water.loggedMl += amountMl
            snap.water = water
            WidgetSnapshotStore.write(snap)
        }
        WidgetCenter.shared.reloadAllTimelines()
        return .result()
    }
}

/// Log one intake of a specific medication or supplement — the checklist's tap-to-tick.
public struct LogDoseIntent: AppIntent {
    public static var title: LocalizedStringResource = "Mark dose taken"
    public static var description = IntentDescription("Logs one dose of a medication or supplement.")

    @Parameter(title: "Supplement")
    public var supplementId: String

    public init() { supplementId = "" }
    public init(supplementId: String) { self.supplementId = supplementId }

    public func perform() async throws -> some IntentResult {
        let snap = WidgetSnapshotStore.read()
        guard !supplementId.isEmpty, snap.canWrite(at: widgetEpochMs(Date())) else { return .result() }
        // The second half of a double-tap queues nothing and bumps nothing (see the guard).
        guard WidgetActionQueue.enqueueDoseIfNotRepeat(supplementId, nowMs: widgetEpochMs(Date()), generation: snap.sessionGeneration) else {
            return .result()
        }
        // Counted in as the rebuild counts it — a twice-daily dose is not ticked off after one tap,
        // and a regimen with no daily target does not move the tally.
        WidgetSnapshotStore.write(snap.withDoseLogged(supplementId))
        WidgetCenter.shared.reloadAllTimelines()
        return .result()
    }
}
