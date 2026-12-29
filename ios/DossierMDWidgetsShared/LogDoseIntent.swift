import AppIntents
import Foundation
import WidgetKit

/// Log one intake of a specific medication or supplement — the checklist's tap-to-tick.
///
/// A `LiveActivityIntent`, because the system runs those in the APP's process, launching it in the
/// background when needed: the dose's reminder is the app's own notification, and the extension can't
/// take it down. For that the intent must be compiled into the app as well as the extension.
public struct LogDoseIntent: LiveActivityIntent {
    public static var title: LocalizedStringResource = "Mark dose taken"
    public static var description = IntentDescription("Logs one dose of a medication or supplement.")

    /// It takes the item's id, so it is of no use in the Shortcuts app.
    public static var isDiscoverable = false
    /// Set by the app at launch; what it does once a dose is in the queue.
    static var queued: (@Sendable () async -> Void)?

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
        await Self.queued?()
        return .result()
    }
}
