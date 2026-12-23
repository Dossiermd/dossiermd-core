import Foundation
import HealthKit

// Near-real-time glucose ingest — the iOS answer to the Android CGM broadcast receiver.
//
// iOS has no cross-app broadcasts and no long-running background service, so a periodic
// BGAppRefreshTask floors freshness at its scheduling interval — and iOS runs those
// opportunistically, so even that interval is a hope rather than a cadence. The platform's genuine
// equivalent is HealthKit background delivery: an HKObserverQuery + enableBackgroundDelivery wakes
// THIS app whenever ANY app (Dexcom, LibreLink, Sugarmate, Shuggah, …) writes a blood-glucose
// sample. Freshness then follows the CGM's own write cadence (~1 min) and is event-driven rather
// than scheduled.
//
// Scope is deliberately glucose ONLY. It is the metric whose value decays in minutes; waking the
// app for every step count would spend battery on data nobody reads in real time. The windowed
// sync (DossierMDRepository.syncHealth) still owns every other metric and all history — this path
// only shortens the delay on the one series where the delay matters. It is also the safety net
// under everything here: any reading this path drops is still in HealthKit, and the sync's
// three-day backfill re-imports it.
//
// LOCAL-FIRST, BATCHED WRITES — the same shape as the Android twin, for the same reason. A
// one-minute feed is ~1,440 readings a day; a POST each would be indefensible in battery, data and
// server load. So a delivery patches the widgets/complications immediately with NO network
// (WidgetRefresh.applyGlucoseReadings) and the POST is debounced behind [shouldFlushGlucose].
//
// Requires the `com.apple.developer.healthkit.background-delivery` entitlement (Xcode's HealthKit
// capability calls it "Background Delivery"). There is NO UIBackgroundModes value for HealthKit —
// the entitlement is the whole mechanism, which is why Info.plist is untouched by this feature.

enum GlucoseObserver {
    // Its own HKHealthStore instance: [start] runs from DossierMDApp.init, which is before
    // MainViewModel — and therefore before the repository's HealthKitManager — exists. A HealthKit
    // background launch calls the observer's handler during launch, so registration cannot wait
    // for the view tree to be built.
    private static let store = HKHealthStore()

    // Keys sit beside HealthKitManager's own `healthkit_*` markers in UserDefaults rather than in
    // TokenStore: like the authorization marker they describe THIS device's relationship with
    // HealthKit, so they must survive a logout the way the granted permission does (TokenStore's
    // clear() wipes every health pref).
    private static let defaults = UserDefaults.standard
    private static let enabledKey = "healthkit_glucose_observer_enabled"
    private static let anchorKey = "healthkit_glucose_anchor"
    private static let floorKey = "healthkit_glucose_floor"
    // Readings waiting to post are health data: they live in a protected file excluded from
    // backups (`bufferFile`), never in UserDefaults, whose plist is readable in a device backup.
    // This key only names the copy older builds left there, deleted on sight.
    private static let legacyBufferKey = "healthkit_glucose_buffer"
    private static let bufferSinceKey = "healthkit_glucose_buffer_since"
    private static let reconcileKey = "healthkit_glucose_last_reconcile"

    /// How far back a re-based anchored read may look. A nil anchor with no predicate returns the
    /// person's ENTIRE glucose history — years of CGM samples materialised at once, in a
    /// background-launched process with a small memory budget. Three days matches the windowed
    /// sync's BACKFILL_LOOKBACK_DAYS, so the worst case is readings that sync would have re-posted
    /// anyway (idempotently, via `overwrite`).
    private static let FIRST_READ_LOOKBACK_DAYS: TimeInterval = 3

    /// Hard cap on one delivery's read. The floor bounds a re-based read, but an anchor that has
    /// sat unused for months (delivery throttled by iOS, app rarely opened) would otherwise return
    /// everything since it, unbounded. With a limit the surplus simply drains over the next few
    /// deliveries — which, on a live feed, are a minute apart.
    private static let GLUCOSE_READ_LIMIT = 500

    /// Reconcile the glanceable surfaces against the server at most this often. The local patch
    /// has already moved them; this only repairs drift (e.g. a reading the server rejected).
    private static let RECONCILE_MIN_INTERVAL_MS: Int64 = 15 * 60 * 1000

    /// How long the ingest may run before the observer's completion handler fires regardless.
    private static let WATCHDOG_SECONDS: TimeInterval = 20

    private static var query: HKObserverQuery?
    // Resolved once per process. loadSession is four API calls; paying that per delivery would
    // cost more than the ingest it enables — WidgetRefresh.refreshMeasurements is documented as
    // affordable at CGM cadence precisely because it is two. Guarded by [bufferLock], and cleared
    // with the buffer, so it never outlives the login it was loaded for.
    private static var session: Session?

    /// Whether background glucose updates are wanted on this device. Absent ⇒ ON.
    ///
    /// Default-on is the honest default here even though the Android broadcast receiver defaults
    /// off: background delivery can only ever surface data the user has already granted us read
    /// access to, so that grant IS the consent. The Android receiver accepts unauthenticated
    /// writes from any app on the device — a different threat model, which earns its own opt-in.
    static var enabled: Bool {
        get { defaults.object(forKey: enabledKey) as? Bool ?? true }
        set {
            defaults.set(newValue, forKey: enabledKey)
            if newValue { start() } else { stop() }
        }
    }

    /// Register the long-lived observer and ask HealthKit to wake us on new glucose. Idempotent —
    /// safe to call at launch, on sign-in, and again after the permission sheet is accepted.
    static func start(credentials: CredentialLoadState? = nil) {
        // TWIN: Android GlucoseBroadcastReceiver preserves its buffer when credentials cannot
        // be read. Only checked absence, or an explicit stop, owns signed-out cleanup.
        switch credentials ?? repository().tokens.credentialState() {
        case .absent: stop(); return
        case .unavailable: return
        case .locked, .present, .refreshOnly: break
        }
        guard enabled,
              HKHealthStore.isHealthDataAvailable(),
              let type = HealthKitManager.bloodGlucoseType() else { return }

        if query == nil {
            let q = HKObserverQuery(sampleType: type, predicate: nil) { _, completionHandler, error in
                // The completion handler MUST fire on EVERY path — error, no session, nothing new.
                // iOS keeps the app running until it does and STOPS DELIVERING ALTOGETHER for an
                // app that repeatedly misses its window; that is the classic "background delivery
                // worked for a day and then died" bug.
                //
                // The watchdog bounds it: URLSession's per-request timeout is 30 s, so one stalled
                // request could outlast the window on its own. Firing early is safe — the buffer is
                // persisted BEFORE the POST, so being suspended mid-flight retries the batch, and
                // `overwrite` makes a duplicated POST idempotent.
                let gate = CompletionGate(completionHandler)
                DispatchQueue.global().asyncAfter(deadline: .now() + WATCHDOG_SECONDS) { gate.fire() }
                guard error == nil else {
                    gate.fire()
                    return
                }
                Task {
                    defer { gate.fire() }
                    await ingest()
                }
            }
            query = q
            store.execute(q)
        }

        // Re-asserted on EVERY start, not just first registration: the launch-time call fails when
        // Apple Health access hasn't been granted yet, so it has to run again once the user
        // accepts the permission sheet (VitalsScreen's request closure calls back into here).
        // A failure is never fatal — the observer still fires while the app is foregrounded.
        store.enableBackgroundDelivery(for: type, frequency: .immediate) { _, _ in }
    }

    /// Stop observing — logout, duress, or the toggle turned off.
    ///
    /// Clears the anchor and the pending buffer as well as the query. The buffer is keyed to ONE
    /// person, so carrying it across a sign-out could aim it at whoever signs in next; and a stale
    /// anchor left to age for months would eventually return months of samples in a single read.
    /// Dropping both is safe precisely because the windowed sync's three-day backfill re-imports
    /// anything left unposted.
    static func stop() {
        if let q = query {
            store.stop(q)
            query = nil
        }
        bufferLock.withLock {
            removeBuffer()
            for key in [anchorKey, floorKey, reconcileKey] { defaults.removeObject(forKey: key) }
        }
        guard let type = HealthKitManager.bloodGlucoseType() else { return }
        store.disableBackgroundDelivery(for: type) { _, _ in }
    }

    // MARK: - Ingest

    /// The repository to ingest through.
    ///
    /// Normally the app's shared one, injected at launch by MainViewModel.init. But a HealthKit
    /// background launch need never render a scene, and `@StateObject` is only created on first
    /// render — so in a process iOS woke purely to deliver a reading, MainViewModel (and with it
    /// `Reminders.configure`) may never run at all. Building the default repository here is what
    /// stops that delivery from silently no-opping; it reads the same Keychain/UserDefaults state,
    /// and handing it to Reminders keeps the process on one instance.
    private static func repository() -> DossierMDRepository {
        if let existing = Reminders.repository { return existing }
        let built = MainViewModel.makeDefaultRepository()
        Reminders.configure(repository: built)
        return built
    }

    /// Read what HealthKit gained since our anchor, move the glanceable surfaces locally, and POST
    /// once the batch is due.
    private static func ingest() async {
        let repo = repository()
        let epoch = bufferEpoch()
        // Cheap gate first: loadSession is four API calls and must not run for a locked or
        // signed-out app. The authoritative decision is [glucoseIngestTarget] below — pure and
        // unit-tested, which is why it re-asks the same question rather than trusting this one.
        guard repo.hasSession() else { return }
        guard let session = await resolveSession(repo, epoch: epoch) else { return }
        guard let target = glucoseIngestTarget(
            hasSession: repo.hasSession(),
            canEdit: canEdit(session),
            familyId: session.activeFamilyId,
            memberId: session.selfMemberId
        ) else { return }

        let (samples, newAnchor) = await readNewSamples()
        let drafts = DossierMDRepository.buildHealthDrafts(
            samples: samples, memberId: target.memberId, overwrite: true
        )
        guard !drafts.isEmpty else {
            // Nothing to ingest, but the anchor still moved (HealthKit fires on writes the floor
            // filters out) — persist it or we re-read them on every delivery.
            if let newAnchor {
                bufferLock.withLock { if epoch == clears { saveAnchor(newAnchor) } }
            }
            return
        }

        guard epoch == bufferEpoch() else { return }

        // 1. The wrist and the home screen, immediately and LOCALLY — no network. This is what
        //    makes a debounced path still feel live.
        WidgetRefresh.applyGlucoseReadings(drafts, context: resolveFormatContext(accountFormatPreferences(session.me), deviceDisplayRuntime()))

        // 2. + 3. Buffer them, and POST once the batch is due.
        let now = nowMillis()
        guard await bufferAndFlush(drafts, anchor: newAnchor, now: now, epoch: epoch, post: { batch in
            // HealthKit background delivery: the upload (and a first-run source registration)
            // goes out with no vault keys. TWIN: Reminders.handleSync ↔ Android Network.kt.
            _ = try await ApiService.$backgroundWrite.withValue(true) {
                try await repo.ingestHealthKitReadings(target.familyId, target.memberId, batch)
            }
        }), epoch == bufferEpoch() else { return }

        // 4. Reconcile against the server, rate-limited. Only after a successful flush: before one
        //    the server has nothing new, so refreshing would overwrite the local patch in (1) with
        //    staler data — the widget would visibly go backwards.
        if now - lastReconcileMs() >= RECONCILE_MIN_INTERVAL_MS {
            setLastReconcileMs(now)
            await WidgetRefresh.refreshMeasurements(repo: repo, session: session)
        }
    }

    /// Buffer one delivery's readings, then POST the whole buffer if it is due. True when a POST
    /// succeeded. [post] is a parameter so the overlap of two deliveries is unit-testable.
    ///
    /// [epoch] is `bufferEpoch()` from when the delivery began. A sign-out since then means these
    /// readings belong to a login that ended: they are dropped, never left for the next person.
    static func bufferAndFlush(
        _ drafts: [MeasurementCreate], anchor: HKQueryAnchor?, now: Int64, epoch: Int,
        post: ([MeasurementCreate]) async throws -> Void
    ) async -> Bool {
        // Buffer BEFORE advancing the anchor: from here on the buffer is the durable store, and
        // a crash between the two must not lose readings. (Once buffered, re-reading them from
        // HealthKit would double-count rather than protect.)
        let batch: [MeasurementCreate]? = bufferLock.withLock {
            guard epoch == clears else { return nil }
            let since = bufferSince() ?? now
            let buffered = loadBuffer() + drafts
            saveBuffer(buffered, since: since)
            if let anchor { saveAnchor(anchor) }
            // Deliberately exempt from the Data & background settings: gating a glucose flush on
            // Wi-Fi would silently lose medical data (see the Kotlin twin's comment on
            // `scheduleCgmSync`); the payloads are a few KB.
            guard shouldFlushGlucose(
                pendingCount: buffered.count, bufferedSinceMillis: since, nowMillis: now
            ) else { return nil }
            // Restart the marker as the POST starts, not when it fails: a batch may wait minutes
            // for its answer (longRequestDeadline), and until then the old marker would make every
            // delivery due and send the same buffer again. A failed POST keeps the buffer and
            // retries one debounce after this.
            restartBufferMarker(glucoseMarkerAfterFailedFlush(nowMillis: now))
            return buffered
        }
        guard let sent = batch else { return false }
        do { try await post(sent) } catch { return false }
        clearBuffer(sent: sent, now: nowMillis())
        return true
    }

    private static func resolveSession(_ repo: DossierMDRepository, epoch: Int) async -> Session? {
        if let cached = bufferLock.withLock({ epoch == clears ? session : nil }) { return cached }
        // No vault refresh: see loadSession(refreshVault:) — it would cost ~11 requests and 11
        // encrypted file writes in a process woken to deliver one reading.
        guard let loaded = try? await repo.loadSession(refreshVault: false, background: true) else { return nil }
        return bufferLock.withLock {
            guard epoch == clears else { return nil } // signed out meanwhile: never cache it
            session = loaded
            return loaded
        }
    }

    /// One-shot anchored read of everything new since [loadAnchor], mapped through the SAME
    /// quantityMaps row the windowed sync uses.
    ///
    /// Deleted objects are ignored: the windowed sync doesn't honour them either, and a sample
    /// deleted from HealthKit doesn't imply the person wants the medical record deleted.
    ///
    /// Two concurrent deliveries are safe rather than locked out: both read from the same anchor,
    /// post the same rows (idempotent — every draft carries `overwrite`), and a regressed anchor
    /// simply re-delivers next time. A lock would be code for a problem that can't produce a wrong
    /// result.
    private static func readNewSamples() async -> ([HcSample], HKQueryAnchor?) {
        guard let type = HealthKitManager.bloodGlucoseType() else { return ([], nil) }
        let anchor = loadAnchor()
        let predicate = HKQuery.predicateForSamples(
            withStart: readFloor(hasAnchor: anchor != nil), end: nil, options: .strictStartDate
        )
        return await withCheckedContinuation { cont in
            let q = HKAnchoredObjectQuery(
                type: type, predicate: predicate, anchor: anchor, limit: GLUCOSE_READ_LIMIT
            ) { _, samples, _, newAnchor, _ in
                let mapped = ((samples as? [HKQuantitySample]) ?? [])
                    .compactMap(HealthKitManager.glucoseSample)
                cont.resume(returning: (mapped, newAnchor))
            }
            store.execute(q)
        }
    }

    /// The lower bound for the anchored read.
    ///
    /// Stable while we hold an anchor — an anchor is a position within one query, so the predicate
    /// must not move underneath it. But a nil anchor means that position is already meaningless,
    /// and a floor fixed months ago would then pull months of CGM into a memory-capped background
    /// process — so a nil anchor RE-BASES the floor.
    private static func readFloor(hasAnchor: Bool) -> Date {
        if hasAnchor, let stored = defaults.string(forKey: floorKey).flatMap(Int64.init) {
            return Date(timeIntervalSince1970: TimeInterval(stored) / 1000)
        }
        let floor = Date().addingTimeInterval(-FIRST_READ_LOOKBACK_DAYS * 86_400)
        defaults.set(String(Int64(floor.timeIntervalSince1970 * 1000)), forKey: floorKey)
        return floor
    }

    private static func loadAnchor() -> HKQueryAnchor? {
        defaults.data(forKey: anchorKey).flatMap(decodeQueryAnchor)
    }

    private static func saveAnchor(_ anchor: HKQueryAnchor) {
        guard let data = encodeQueryAnchor(anchor) else { return }
        defaults.set(data, forKey: anchorKey)
    }

    // MARK: - Pending flush buffer
    //
    // Persisted, not held in memory, because this feed is push-only AND because iOS suspends or
    // terminates the process between deliveries far more aggressively than Android does: an
    // in-memory buffer would routinely evaporate before it ever reached its flush threshold.

    /// The pending readings' file: Application Support, encrypted by Data Protection until the
    /// first unlock after boot (a background delivery can flush while the device is locked) and
    /// excluded from backups, like Android's app-private, never-backed-up TokenStore buffer.
    static var bufferFile: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("glucose-pending.json")
    }

    /// Two deliveries can overlap, so every read-change-write of the buffer holds this. Never taken
    /// twice, and nothing under it may take another lock: a sign-out holds its own while clearing.
    private static let bufferLock = NSLock()
    /// How often the buffer was cleared for a sign-out, duress or the toggle. Guarded by [bufferLock].
    private static var clears = 0
    static func bufferEpoch() -> Int { bufferLock.withLock { clears } }

    private static func loadBuffer() -> [MeasurementCreate] {
        defaults.removeObject(forKey: legacyBufferKey)
        let json = (try? Data(contentsOf: bufferFile)).map { String(decoding: $0, as: UTF8.self) }
        return decodeBufferedDrafts(json)
    }

    private static func saveBuffer(_ drafts: [MeasurementCreate], since: Int64) {
        if let json = encodeBufferedDrafts(drafts) {
            writeBufferFile(Data(json.utf8))
        } else {
            try? FileManager.default.removeItem(at: bufferFile)
        }
        defaults.set(String(since), forKey: bufferSinceKey)
    }

    static func writeBufferFile(_ bytes: Data) {
        var file = bufferFile
        do {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try bytes.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            var values = URLResourceValues(); values.isExcludedFromBackup = true
            try file.setResourceValues(values)
        } catch {
            // A reading that cannot be held is re-imported by the windowed sync's backfill.
            try? FileManager.default.removeItem(at: file)
        }
    }

    /// Restart the buffer's debounce marker without touching the buffer itself.
    /// Twin: Kotlin `TokenStore.restartCgmBroadcastDebounce`.
    private static func restartBufferMarker(_ since: Int64) {
        defaults.set(String(since), forKey: bufferSinceKey)
    }

    /// A flush succeeded: drop the readings it [sent], and only those. A delivery during the POST
    /// appended its own and moved the anchor past them, so HealthKit never delivers them again.
    /// What remains arrived during the flush, so its debounce restarts at [now].
    /// Twin: Kotlin `TokenStore.clearCgmBroadcastReadings`.
    private static func clearBuffer(sent: [MeasurementCreate], now: Int64) {
        bufferLock.withLock {
            let remaining = glucoseRemainingAfterFlush(loadBuffer(), sent: sent)
            if remaining.isEmpty { deleteBuffer() } else { saveBuffer(remaining, since: now) }
        }
    }

    /// Drop everything pending (the session-boundary PHI clear).
    static func clearBuffer() { bufferLock.withLock { removeBuffer() } }

    private static func removeBuffer() {
        clears += 1
        session = nil // whoever signs in next must resolve their own
        deleteBuffer()
    }

    private static func deleteBuffer() {
        defaults.removeObject(forKey: legacyBufferKey)
        try? FileManager.default.removeItem(at: bufferFile)
        defaults.removeObject(forKey: bufferSinceKey)
    }

    /// When we RECEIVED the oldest pending reading — see [shouldFlushGlucose].
    private static func bufferSince() -> Int64? {
        defaults.string(forKey: bufferSinceKey).flatMap(Int64.init)
    }

    private static func lastReconcileMs() -> Int64 {
        defaults.string(forKey: reconcileKey).flatMap(Int64.init) ?? 0
    }

    private static func setLastReconcileMs(_ ms: Int64) {
        defaults.set(String(ms), forKey: reconcileKey)
    }

    private static func nowMillis() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
}

/// Calls a completion handler exactly once, from whichever of several racing paths reaches it
/// first. Calling `HKObserverQueryCompletionHandler` twice is undefined; never calling it stops
/// background delivery — so both failure modes have to be impossible, not merely unlikely.
private final class CompletionGate: @unchecked Sendable {
    private let lock = NSLock()
    private var fired = false
    private let handler: () -> Void

    init(_ handler: @escaping () -> Void) { self.handler = handler }

    func fire() {
        lock.lock()
        let already = fired
        fired = true
        lock.unlock()
        if !already { handler() }
    }
}

// MARK: - Pure helpers (unit-tested; everything above needs a device)

/// The family + person a background-delivered reading may be written to.
struct GlucoseTarget: Equatable {
    let familyId: String
    let memberId: String
}

/// The ONE decision about whether a background-delivered reading may be ingested, and for whom.
///
/// Kept pure and out of the observer so "no session ⇒ nothing is ever ingested" is an executable
/// test rather than a claim about device-only code — the observer callback cannot run in CI. Same
/// split, and the same reasoning, as Android's `broadcastTarget(...)` (data/GlucoseBroadcast.kt).
///
/// That twin also takes an explicit opt-in and a stored target, because its path accepts
/// unauthenticated writes from any app on the phone. This one needs neither: the reading comes from
/// HealthKit under a grant the user made, and the person is the account's own "self". What it does
/// share is the refusal to guess — a blank family or member drops the reading rather than filing it
/// against someone, because a misattributed glucose reading is worse than a lost one.
///
/// - Parameter hasSession: a usable token exists; false while the app lock is armed, when the
///   flush could not be authenticated anyway.
/// - Parameter canEdit: false for a read-only viewer, whose batch POST the server would 403.
func glucoseIngestTarget(
    hasSession: Bool,
    canEdit: Bool,
    familyId: String?,
    memberId: String?
) -> GlucoseTarget? {
    if !hasSession || !canEdit { return nil }
    let family = (familyId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let member = (memberId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    if family.isEmpty || member.isEmpty { return nil }
    return GlucoseTarget(familyId: family, memberId: member)
}

/// How many pending readings the buffer holds before the oldest are dropped.
let GLUCOSE_BUFFER_MAX = 60

/// Flush once this many readings are waiting (~10 minutes on a one-minute feed).
let GLUCOSE_FLUSH_COUNT = 10

/// …or once we have been holding the oldest pending reading this long, whichever comes first.
let GLUCOSE_FLUSH_DEBOUNCE_MS: Int64 = 5 * 60 * 1000

/// Whether the pending buffer should be POSTed now, or held for more readings.
///
/// [bufferedSinceMillis] is when the oldest pending reading was **received**, NOT its own
/// timestamp. That distinction is the whole correctness of the debounce: CGM sources re-publish
/// values that are already minutes old (Libre 2 via GlucoDataHandler advances its timestamp only
/// every ~5 minutes while broadcasting every minute, and HealthKit writers behave the same way), so
/// an age test against the reading's own time would be true on arrival and would silently collapse
/// this straight back into a POST per reading.
///
/// The count only decides a buffer with NO marker; with one, the debounce gates it too — a failed
/// flush keeps a full buffer, so an ungated count branch re-POSTed it on every delivery.
///
/// A marker more than one debounce in the FUTURE is stale and the buffer is due: the wall clock
/// stepped back after it was written, and waiting for it to catch up would hold the buffer for as
/// long as the error was. A smaller step back is ordinary and costs at most one extra window.
///
/// Twin: Kotlin `shouldFlush` (data/GlucoseBroadcast.kt) — keep the rules and thresholds in step.
func shouldFlushGlucose(pendingCount: Int, bufferedSinceMillis: Int64?, nowMillis: Int64) -> Bool {
    if pendingCount <= 0 { return false }
    if let since = bufferedSinceMillis, since - nowMillis > GLUCOSE_FLUSH_DEBOUNCE_MS { return true }
    if pendingCount >= GLUCOSE_FLUSH_COUNT {
        return bufferedSinceMillis.map { nowMillis - $0 >= GLUCOSE_FLUSH_DEBOUNCE_MS } ?? true
    }
    // Unknown start (first reading, or a lost pref) — hold; the next delivery will have a marker.
    guard let since = bufferedSinceMillis else { return false }
    return nowMillis - since >= GLUCOSE_FLUSH_DEBOUNCE_MS
}

/// The buffer's marker once a flush starts, kept if it fails: the retry waits one debounce
/// instead of firing on the next delivery.
///
/// Twin: Kotlin `TokenStore.restartCgmBroadcastDebounce`.
func glucoseMarkerAfterFailedFlush(nowMillis: Int64) -> Int64 { nowMillis }

/// The buffer a successful flush leaves behind: everything in it that the flush did NOT send.
/// A corrected value at the same time is a different draft, so it stays.
///
/// Twin: Kotlin `remainingAfterFlush` (data/GlucoseBroadcast.kt).
func glucoseRemainingAfterFlush(_ existing: [MeasurementCreate], sent: [MeasurementCreate]) -> [MeasurementCreate] {
    let sent = Set(sent)
    return existing.filter { !sent.contains($0) }
}

/// Serialise the pending flush buffer. Keeping only the newest [GLUCOSE_BUFFER_MAX] bounds the
/// stored value if flushes keep failing.
func encodeBufferedDrafts(_ drafts: [MeasurementCreate]) -> String? {
    let capped = Array(drafts.suffix(GLUCOSE_BUFFER_MAX))
    guard !capped.isEmpty, let data = try? JSONEncoder().encode(capped) else { return nil }
    return String(decoding: data, as: UTF8.self)
}

/// Read the pending flush buffer back. Never throws — a corrupt value reads as "nothing pending",
/// because losing a few unposted readings (which the windowed sync re-imports anyway) is far better
/// than a decode error that repeats on every delivery.
func decodeBufferedDrafts(_ json: String?) -> [MeasurementCreate] {
    guard let json, !json.isEmpty, let data = json.data(using: .utf8) else { return [] }
    return (try? JSONDecoder().decode([MeasurementCreate].self, from: data)) ?? []
}

/// Archive an [HKQueryAnchor] for UserDefaults. Split out and unit-tested because a silent codec
/// failure here is invisible and expensive: no stored anchor re-bases the floor and re-reads three
/// days of readings on the next delivery.
func encodeQueryAnchor(_ anchor: HKQueryAnchor) -> Data? {
    try? NSKeyedArchiver.archivedData(withRootObject: anchor, requiringSecureCoding: true)
}

func decodeQueryAnchor(_ data: Data) -> HKQueryAnchor? {
    try? NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: data)
}
