import Foundation

/// One queued quick-log, waiting for the app to perform it.
///
/// Lives in `DossierMDWidgetsShared`, compiled into BOTH targets, because both use it: the widgets'
/// App Intents enqueue (`DossierMDWidgets/WidgetIntents.swift`, `LogDoseIntent.swift`) and the app drains
/// (`Data/WidgetRefresh.swift`). It sat in the extension-only intents file, where the app target
/// could not see it.
public struct PendingWidgetAction: Codable, Equatable {
    public enum Kind: String, Codable { case water, dose }
    public var kind: Kind
    /// Millilitres for `.water`; ignored for `.dose`.
    public var amountMl: Int
    /// Supplement id for `.dose`; empty for `.water`.
    public var supplementId: String
    /// Capture time, stamped in the WIDGET so the reading files under when the user actually
    /// tapped rather than when the app got round to sending it.
    public var at: Date
    public var sessionGeneration: String?
    /// Made at the tap; stable through AppGroup handoff, retries and encrypted replay.
    public var idempotencyKey: String
    /// How many sends of this tap ended without a verdict or a saved copy
    /// (`WidgetActionQueue.recordUndelivered`). nil = none.
    public var undelivered: Int?

    public var isStuck: Bool { (undelivered ?? 0) >= WidgetActionQueue.STUCK_AFTER }

    public init(kind: Kind, amountMl: Int = 0, supplementId: String = "", at: Date = Date(), idempotencyKey: String = UUID().uuidString, generation: String? = WidgetSnapshotStore.read().sessionGeneration) {
        self.kind = kind
        self.amountMl = amountMl
        self.supplementId = supplementId
        self.at = at
        self.idempotencyKey = idempotencyKey
        self.sessionGeneration = generation
    }
}

/// The App Group queue the widget writes into and the app drains.
public enum WidgetActionQueue {
    public static func pending() -> [PendingWidgetAction] {
        WidgetSessionStore.access { state, _ in
            state.actions.filter { widgetGenerationIsCurrent($0.sessionGeneration, state.generation) }
        } ?? []
    }

    @discardableResult
    public static func enqueue(_ action: PendingWidgetAction) -> Bool {
        WidgetSessionStore.access { state, dir in
            guard widgetGenerationIsCurrent(action.sessionGeneration, state.generation), state.actions.count < 32 else { return false }
            state.actions.append(action)
            return true
        } ?? false
    }

    /// How long a dose tap keeps refusing another tap on the same supplement — longer than any
    /// double-tap, shorter than any real gap between two doses of the same thing.
    /// TWIN: Android `WidgetDoseGuard.REPEAT_WINDOW_MS` (android/…/widget/WidgetActions.kt).
    public static let DOSE_REPEAT_WINDOW_MS: Int64 = 10_000

    public static func enqueueDoseIfNotRepeat(_ supplementId: String, nowMs: Int64, generation: String? = WidgetSnapshotStore.read().sessionGeneration) -> Bool {
        WidgetSessionStore.access { state, dir in
            guard widgetGenerationIsCurrent(generation, state.generation), state.actions.count < 32 else { return false }
            state.doseTaps = state.doseTaps.filter { (0 ..< DOSE_REPEAT_WINDOW_MS).contains(nowMs - $0.value) }
            guard state.doseTaps[supplementId] == nil else { return false }
            state.actions.append(PendingWidgetAction(kind: .dose, supplementId: supplementId, generation: generation))
            state.doseTaps[supplementId] = nowMs
            return true
        } ?? false
    }

    /// A tap is shown to the user as stuck from this many undelivered sends on.
    public static let STUCK_AFTER = 3

    /// Count one send that was answered without a verdict on the tap, or that could not be saved on
    /// this device. The tap stays queued under its own key.
    public static func recordUndelivered(_ action: PendingWidgetAction) {
        _ = WidgetSessionStore.access { state, _ in
            guard widgetGenerationIsCurrent(action.sessionGeneration, state.generation),
                  let i = state.actions.firstIndex(where: { $0.idempotencyKey == action.idempotencyKey }) else { return }
            state.actions[i].undelivered = (state.actions[i].undelivered ?? 0) + 1
        }
    }

    /// Take ONE tap off the queue, once its write is settled: performed (`.SYNCED`), handed to the
    /// repository's offline queue (`.CAPTURED` / `.SAVED_OFFLINE` — its replay owns it from there),
    /// refused by DossierMD (said to the user; a captured one stays in that queue, for review), or
    /// discarded by the user.
    /// Everything else leaves it here for the next drain.
    ///
    /// This used to be `drain()`: the whole queue was emptied BEFORE any write was tried, on the
    /// belief that anything that failed would be re-queued by the repository's offline replay. The
    /// repository queues only what it can capture — so a write it threw (no offline queue while
    /// signed out or locked, a timeout it could not capture, a cancelled task) was gone, and so was
    /// every tap behind it when the app was killed mid-drain. Removing one settled tap at a time
    /// means one mechanism owns each write at every moment: this queue until the repository has it.
    public static func remove(_ action: PendingWidgetAction) {
        _ = WidgetSessionStore.access { state, _ in
            guard widgetGenerationIsCurrent(action.sessionGeneration, state.generation),
                  let i = state.actions.firstIndex(where: { $0.idempotencyKey == action.idempotencyKey }) else { return }
            state.actions.remove(at: i)
        }
    }

    public static func clear() {
        _ = WidgetSessionStore.access { state, _ in state.actions = []; state.doseTaps = [:] }
    }
}
