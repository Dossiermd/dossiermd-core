import CryptoKit
import XCTest
@testable import DossierMD

// NB: this target compiles `DossierMDWidgetsShared` itself (project.yml) AND imports DossierMD,
// which compiles it too. A module's own declarations shadow the ones it imports, so
// `WidgetSnapshot` / `WidgetSnapshotStore` / `WidgetActionQueue` below are this module's copies —
// the same source, reading and writing the same App Group keys the app and the extension do.

/// What the widget snapshot may claim about its own age. The same instants
/// Android pins in `WidgetDataTest.kt` — a figure a watch face hides must go on the same instant on
/// both platforms.
final class WidgetFreshnessTests: XCTestCase {
    func testWidgetWaterUsesTheCapturedKathmanduWindow() throws {
        let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-16", end: "2026-10-16"), zone: TimeZone(identifier: "Asia/Kathmandu")!)
        let rows = try ["2026-10-15T18:14:59.999999Z", "2026-10-15T20:00:00Z", "2026-10-16T18:14:59.999999Z", "2026-10-16T18:15:00Z"].enumerated().map { i, at in
            try JSONDecoder().decode(MeasurementOut.self, from: Data("{\"id\":\"water-\(i)\",\"member_id\":\"mem-1\",\"metric_type\":\"other\",\"custom_metric\":\"hydration\",\"unit\":\"ml\",\"value\":250,\"canonical_status\":\"custom\",\"canonical_version\":1,\"measured_at\":\"\(at)\"}".utf8))
        }
        XCTAssertEqual(WidgetRefresh.waterSnap(rows, window: window, targetMl: 2000, imperial: false).loggedMl, 500)
        var excluded = rows[1]; excluded.id = "excluded"; excluded.unit = "cups"; excluded.value = 999
        var pending = rows[1]; pending.id = "pending:water"; pending.canonical_status = nil; pending.canonical_version = nil
        XCTAssertEqual(WidgetRefresh.waterSnap(rows + [excluded, pending], window: window, targetMl: 2000, imperial: false).loggedMl, 500)
        XCTAssertEqual(WidgetRefresh.waterSnap([excluded], window: window, targetMl: 2000, imperial: false).display, "Unavailable")
    }

    private let utc = TimeZone(identifier: "UTC")!

    private func ms(_ iso: String) -> Int64 {
        widgetEpochMs(ISO8601DateFormatter().date(from: iso)!)
    }

    private func snapshot(
        syncedAt: Int64? = nil,
        readingsSyncedAt: Int64? = nil,
        latestReadingAt: Int64? = nil,
        latestReadingMetric: String? = nil,
        zone: String? = nil
    ) -> WidgetSnapshot {
        var s = WidgetSnapshot()
        s.familyId = "fam-1"
        s.syncedAt = syncedAt
        s.readingsSyncedAt = readingsSyncedAt
        s.latestReadingAt = latestReadingAt
        s.latestReadingMetric = latestReadingMetric
        s.zone = zone
        return s
    }

    /// The snapshot outlives the network: when the phone cannot reach DossierMD the refresh stops,
    /// and the cached blob is rendered as it stands. Without the stamps nothing downstream can tell
    /// a figure fetched a minute ago from one fetched yesterday.
    func testTheSnapshotCarriesItsSyncTime() throws {
        let snap = snapshot(
            syncedAt: 1_758_614_400_000, readingsSyncedAt: 1_758_618_000_000,
            latestReadingAt: 1_758_617_400_000, latestReadingMetric: "blood_glucose", zone: "Europe/London"
        )

        let data = try JSONEncoder().encode(snap)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])

        // The Kotlin twin's field names, so the two snapshots read the same.
        XCTAssertEqual((json["syncedAt"] as? NSNumber)?.int64Value, 1_758_614_400_000, "when the day's figures were fetched")
        XCTAssertEqual((json["readingsSyncedAt"] as? NSNumber)?.int64Value, 1_758_618_000_000, "when the readings were fetched")
        XCTAssertEqual((json["latestReadingAt"] as? NSNumber)?.int64Value, 1_758_617_400_000, "when the latest reading was TAKEN")
        XCTAssertEqual(json["latestReadingMetric"] as? String, "blood_glucose")
        XCTAssertEqual(json["zone"] as? String, "Europe/London")
        XCTAssertEqual(try JSONDecoder().decode(WidgetSnapshot.self, from: data), snap)
    }

    /// The cached blob outlives an app update. Synthesized `Decodable` fails on a missing
    /// non-optional key whatever its default, and `read()` turns that failure into an EMPTY
    /// snapshot — so a stamp added as `Int64 = 0` blanked every widget on the first render after
    /// upgrading. An older blob reads as "age unknown", never as "just now" and never as nothing.
    func testAnOlderBlobWithoutSyncedAtStillDecodes() throws {
        var current = snapshot(syncedAt: 1, readingsSyncedAt: 1, latestReadingAt: 1, latestReadingMetric: "weight", zone: "UTC")
        current.agenda = [WidgetItem(title: "Cardiology review", sub: "appointment", time: "10:30")]
        var legacy = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(current)) as? [String: Any]
        )
        // What a build from before the stamps wrote: every key it knew, none of these.
        for key in ["syncedAt", "readingsSyncedAt", "latestReadingAt", "latestReadingMetric", "zone"] {
            legacy.removeValue(forKey: key)
        }
        let defaults = try XCTUnwrap(UserDefaults(suiteName: dossierAppGroup))
        let blob = try JSONSerialization.data(withJSONObject: legacy)
        WidgetSnapshotStore.clear()
        defaults.set(blob, forKey: "widget_snapshot_v1") // WidgetSnapshotStore's key
        defer { WidgetSnapshotStore.clear() }

        let read = WidgetSnapshotStore.read()

        XCTAssertEqual(read.familyId, "fam-1", "an older blob must not decode to an empty snapshot")
        XCTAssertEqual(read.agenda.map(\.title), ["Cardiology review"])
        XCTAssertNil(read.syncedAt)
        XCTAssertNil(read.readingsSyncedAt)
        XCTAssertNil(read.latestReadingAt)
        XCTAssertFalse(widgetFreshness(read, nowMs: widgetEpochMs(Date()), zone: utc).day,
                       "an undated day vouches for nothing")
    }

    /// Past its deadline the home screen's head figure says when it was taken. Same cases as Android
    /// `WidgetFreshnessTest` `staleReadingNote`.
    func testAnOldHeadReadingSaysWhenItWasTaken() {
        let now = ms("2026-09-23T12:00:00Z")
        var glucose = snapshot(readingsSyncedAt: now - 60_000, latestReadingAt: now - 31 * 60_000,
                               latestReadingMetric: GLUCOSE_METRIC, zone: "UTC")
        glucose.latestReadingTime = "11:29"
        XCTAssertEqual(staleReadingNote(glucose, nowMs: now, zone: utc), "at 11:29")
        glucose.latestReadingAt = now - 10 * 60_000
        XCTAssertNil(staleReadingNote(glucose, nowMs: now, zone: utc))
        glucose.latestReadingAt = ms("2026-09-22T07:00:00Z")
        XCTAssertEqual(staleReadingNote(glucose, nowMs: now, zone: utc), "No recent reading")
        XCTAssertEqual(staleReadingNote(WidgetSnapshot(), nowMs: now, zone: utc), "No recent reading")
    }

    func testStandByAndTheIPadLockScreenCountAsTheLockScreen() {
        XCTAssertTrue(widgetOnLockScreen(accessory: true, showsBackground: true, accented: false))
        XCTAssertTrue(widgetOnLockScreen(accessory: false, showsBackground: false, accented: false))
        XCTAssertFalse(widgetOnLockScreen(accessory: false, showsBackground: true, accented: false))
        XCTAssertFalse(widgetOnLockScreen(accessory: false, showsBackground: false, accented: true), "a tinted Home Screen")
    }

    /// The accessory families are the lock screen and the watch face, and a reading there shows no
    /// date: a glucose stands for 30 minutes from when it was TAKEN, any other reading for its day.
    func testAStaleReadingYieldsNoValue() {
        let taken = ms("2026-09-23T07:55:00Z")
        let glucose = snapshot(latestReadingAt: taken, latestReadingMetric: "blood_glucose")
        XCTAssertEqual(GLUCOSE_FRESH_MS, 30 * 60_000, "30 minutes")
        XCTAssertEqual(wearDeadlines(glucose, zone: utc).latestReading, taken + GLUCOSE_FRESH_MS)
        XCTAssertTrue(latestReadingFresh(glucose, nowMs: taken + GLUCOSE_FRESH_MS - 1, zone: utc))
        XCTAssertFalse(latestReadingFresh(glucose, nowMs: taken + GLUCOSE_FRESH_MS, zone: utc),
                       "a half-hour-old glucose must not stand on a wrist as the wearer's glucose")

        let weight = snapshot(latestReadingAt: taken, latestReadingMetric: "weight")
        XCTAssertEqual(wearDeadlines(weight, zone: utc).latestReading, ms("2026-09-24T00:00:00Z"))
        XCTAssertTrue(latestReadingFresh(weight, nowMs: ms("2026-09-23T23:59:59Z"), zone: utc))
        XCTAssertFalse(latestReadingFresh(weight, nowMs: ms("2026-09-24T00:00:00Z"), zone: utc))

        // Taken when, nobody knows: not shown.
        XCTAssertFalse(latestReadingFresh(snapshot(latestReadingMetric: "blood_glucose"), nowMs: taken, zone: utc))
    }

    /// The widgets have no clock of their own, and a phone that cannot reach DossierMD stops
    /// rebuilding: the Meds widget went on showing yesterday's "✓" and "1/1" the next morning, which
    /// reads as today's dose already taken.
    func testYesterdaysSnapshotIsNotToday() {
        let built = ms("2026-09-23T21:00:00Z")
        let snap = snapshot(syncedAt: built, readingsSyncedAt: built, zone: "UTC")
        let midnight = ms("2026-09-24T00:00:00Z")

        XCTAssertEqual(widgetFreshness(snap, nowMs: midnight - 1, zone: utc), WidgetFreshness(day: true, water: true))
        XCTAssertEqual(widgetFreshness(snap, nowMs: midnight, zone: utc), WidgetFreshness(day: false, water: false))
        // Each stamp governs its own figures, and an unknown one vouches for nothing.
        var readingsUnknown = snap
        readingsUnknown.readingsSyncedAt = nil
        XCTAssertEqual(widgetFreshness(readingsUnknown, nowMs: midnight - 1, zone: utc), WidgetFreshness(day: true, water: false))
        XCTAssertEqual(widgetFreshness(WidgetSnapshot(), nowMs: built, zone: utc), WidgetFreshness(day: false, water: false))
    }

    /// Built at 22:30 UTC on 23 Sep: 23:30 the same day in London (BST), so the figures go at
    /// London's midnight, 23:00 UTC; already 10:30 on the 24th in Auckland, so they stand until
    /// Auckland's midnight at the END of the 24th.
    func testTheDaysFiguresStandUntilMidnightOfTheDayTheyWereBuilt() {
        let built = ms("2026-09-23T22:30:00Z")
        let snap = snapshot(syncedAt: built, readingsSyncedAt: built)

        let london = wearDeadlines(snap, zone: TimeZone(identifier: "Europe/London")!)
        let londonMidnight = ms("2026-09-23T23:00:00Z")
        XCTAssertEqual(london.readiness, londonMidnight)
        XCTAssertEqual(london.doses, londonMidnight)
        XCTAssertEqual(london.nextItem, londonMidnight)
        XCTAssertEqual(london.water, londonMidnight)

        let auckland = wearDeadlines(snap, zone: TimeZone(identifier: "Pacific/Auckland")!)
        XCTAssertEqual(auckland.doses, ms("2026-09-24T12:00:00Z"))
    }

    /// Built at 21:00 in New York on 23 Sep. The extension reads the DEVICE zone — here a
    /// traveller's London — and would end "today" at London's midnight at the end of the 24th:
    /// most of a day of yesterday's tally shown as today's. The snapshot says which zone its day was.
    func testASnapshotsDayEndsAtTheMidnightOfTheZoneItWasBuiltIn() throws {
        let built = ms("2026-09-24T01:00:00Z") // 21:00 EDT on the 23rd
        let snap = snapshot(syncedAt: built, readingsSyncedAt: built, zone: "America/New_York")
        let newYorkMidnight = ms("2026-09-24T04:00:00Z")
        let london = TimeZone(identifier: "Europe/London")!

        let readInLondon = wearDeadlines(snap, zone: london)
        XCTAssertEqual(readInLondon.doses, newYorkMidnight)
        XCTAssertEqual(readInLondon.water, newYorkMidnight)
        // A snapshot cached before it said falls back to the reader's zone.
        var unzoned = snap
        unzoned.zone = nil
        XCTAssertEqual(wearDeadlines(unzoned, zone: london).doses, ms("2026-09-24T23:00:00Z"))
    }

    /// A blob cached before the stamps existed, or a read that failed: nothing vouches for these
    /// figures, so nothing may present them as current — and each stamp governs only its own.
    func testAFigureOfUnknownAgeHasNoDeadline() {
        XCTAssertEqual(
            wearDeadlines(WidgetSnapshot(), zone: utc),
            WearDeadlines(readiness: nil, doses: nil, nextItem: nil, water: nil, latestReading: nil)
        )
        let dayOnly = wearDeadlines(snapshot(syncedAt: 1), zone: utc)
        XCTAssertNil(dayOnly.water)
        XCTAssertNil(dayOnly.latestReading)
    }

    /// WidgetKit renders only the entries it was given, and an offline phone never reloads the
    /// timelines, so the provider hands over one entry per deadline — or the check above had nothing
    /// to run it until the network came back.
    func testTheWidgetsRenderAgainAtEachDeadline() {
        let built = ms("2026-09-23T21:00:00Z")
        let snap = snapshot(syncedAt: built, readingsSyncedAt: built, zone: "UTC")
        let midnight = ms("2026-09-24T00:00:00Z")
        XCTAssertEqual(nextWidgetDeadline(snap, nowMs: built, zone: utc), midnight)
        XCTAssertEqual(widgetTimelineDeadlines(snap, nowMs: built, zone: utc), [midnight], "one midnight, not two entries")

        // With the day's figures gone, the next change is the readings' own midnight.
        var readingsToday = snap
        readingsToday.readingsSyncedAt = midnight + 1_800_000
        XCTAssertEqual(nextWidgetDeadline(readingsToday, nowMs: midnight + 3_600_000, zone: utc), midnight + 86_400_000)

        // The accessory families' glucose expires on its own clock, and gets its own entry.
        var glucose = snap
        glucose.latestReadingAt = built - 60_000
        glucose.latestReadingMetric = GLUCOSE_METRIC
        XCTAssertEqual(
            widgetTimelineDeadlines(glucose, nowMs: built, zone: utc),
            [built - 60_000 + GLUCOSE_FRESH_MS, midnight]
        )

        // Taken a day after the last sync, it has its own midnight: "at 23:00" must not outlive its day.
        glucose.latestReadingAt = midnight + 23 * 3_600_000
        XCTAssertEqual(
            widgetTimelineDeadlines(glucose, nowMs: midnight + 23 * 3_600_000, zone: utc),
            [midnight + 23 * 3_600_000 + GLUCOSE_FRESH_MS, midnight + 86_400_000]
        )

        // Nothing left to expire, or nothing dated: nothing to wake for.
        XCTAssertNil(nextWidgetDeadline(snap, nowMs: midnight + 3_600_000, zone: utc))
        XCTAssertTrue(widgetTimelineDeadlines(WidgetSnapshot(), nowMs: built, zone: utc).isEmpty)
    }

    /// A tap leaves the App Group only when its write is settled — and only that tap: one queued
    /// while the app drained the others is still there afterwards.
    func testASettledTapLeavesTheQueueAndNothingElseDoes() {
        WidgetActionQueue.clear()
        defer { WidgetActionQueue.clear() }
        let water = PendingWidgetAction(kind: .water, amountMl: 250, at: Date(timeIntervalSince1970: 1_790_000_000))
        let dose = PendingWidgetAction(kind: .dose, supplementId: "s-1", at: Date(timeIntervalSince1970: 1_790_000_060))
        WidgetActionQueue.enqueue(water)
        WidgetActionQueue.enqueue(dose)

        WidgetActionQueue.remove(water)

        XCTAssertEqual(WidgetActionQueue.pending(), [dose])
        WidgetActionQueue.remove(water) // already gone: nothing else moves
        XCTAssertEqual(WidgetActionQueue.pending(), [dose])
    }

    /// Unowned legacy widget taps are refused,
    /// so only a tap bound to the current session may retain its replay key.
    func testCurrentSessionWidgetTapReceivesOnePersistedReplayKey() throws {
        WidgetActionQueue.clear()
        defer { WidgetActionQueue.clear() }
        let generation = try XCTUnwrap(WidgetSnapshotStore.read().sessionGeneration)
        let action = PendingWidgetAction(kind: .water, amountMl: 250, generation: generation)
        XCTAssertTrue(WidgetActionQueue.enqueue(action))
        let first = try XCTUnwrap(WidgetActionQueue.pending().first)
        let key = first.idempotencyKey
        XCTAssertNotNil(UUID(uuidString: key))
        XCTAssertEqual(first.sessionGeneration, generation)
        XCTAssertEqual(key, action.idempotencyKey)
        let directory = try XCTUnwrap(WidgetSessionStore.directory)
        let persisted = try JSONDecoder().decode(WidgetSessionState.self,
            from: Data(contentsOf: directory.appendingPathComponent("session.json")))
        XCTAssertEqual(persisted.actions.first?.idempotencyKey, key)
        XCTAssertEqual(WidgetActionQueue.pending(), [first], "a second persisted read keeps the original key")
        WidgetActionQueue.remove(first)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
    }

    func testLegacyWidgetTapWithoutASessionGenerationIsDropped() throws {
        WidgetActionQueue.clear()
        defer { WidgetActionQueue.clear() }
        let store = try XCTUnwrap(UserDefaults(suiteName: dossierAppGroup))
        store.set(Data(#"[{"kind":"water","amountMl":250,"supplementId":"","at":0}]"#.utf8), forKey: "widget_pending_actions_v1")
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
        XCTAssertNil(store.data(forKey: "widget_pending_actions_v1"))
    }

    // MARK: - the dose tap. Twin: Android `WidgetDataTest` "a dose logged on the widget ticks
    // off only the dose it logged" — the same fixture and the same answers.

    /// One tap used to tick the row AND add one to the tally whatever the regimen: a twice-daily dose
    /// read as done after the first, and a weekly one inflated the daily tally. A tap is counted in as
    /// the rebuild counts it.
    func testADoseLoggedOnTheWidgetTicksOffOnlyTheDoseItLogged() {
        var snap = WidgetSnapshot()
        snap.doses = DosesSnap(taken: 1, target: 4)
        snap.meds = [
            MedSnap(id: "once", time: "08:00", name: "Metformin", taken: false, dosesToday: 0, perDay: 1),
            MedSnap(id: "twice", time: "08:00", name: "Amoxicillin", taken: false, dosesToday: 0, perDay: 2),
            MedSnap(id: "weekly", time: "", name: "Vitamin D", taken: false, dosesToday: 0, perDay: nil),
            MedSnap(id: "legacy", time: "", name: "Aspirin", taken: false),
        ]

        let once = snap.withDoseLogged("once")
        XCTAssertTrue(once.meds.first { $0.id == "once" }!.taken, "its only dose today is ticked off")
        XCTAssertEqual(once.doses, DosesSnap(taken: 2, target: 4))

        let twice = snap.withDoseLogged("twice")
        XCTAssertFalse(twice.meds.first { $0.id == "twice" }!.taken, "one tap does not finish a twice-daily dose")
        XCTAssertEqual(twice.meds.first { $0.id == "twice" }!.dosesToday, 1)
        XCTAssertEqual(twice.doses, DosesSnap(taken: 2, target: 4))
        XCTAssertTrue(twice.withDoseLogged("twice").meds.first { $0.id == "twice" }!.taken, "the second tap does")
        var otherSkipped = snap
        otherSkipped.meds[1].skippedToday = 1
        XCTAssertTrue(otherSkipped.withDoseLogged("twice").meds.first { $0.id == "twice" }!.taken, "nor is a second one due once the other was skipped")

        let weekly = snap.withDoseLogged("weekly")
        XCTAssertTrue(weekly.meds.first { $0.id == "weekly" }!.taken)
        XCTAssertEqual(weekly.doses, snap.doses, "a regimen with no daily target is not in the daily tally")

        XCTAssertEqual(snap.withDoseLogged("legacy"), snap, "progress cached before it was recorded is never guessed at")
        XCTAssertEqual(snap.withDoseLogged("not-on-the-widget"), snap)
    }

    /// The cached blob outlives an app update: a checklist row written before the dose progress
    /// existed still reads — as progress unknown — rather than blanking the Meds widget.
    func testAnOlderSnapshotWithoutDoseProgressStillDecodes() throws {
        var current = snapshot(syncedAt: 1)
        current.meds = [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false, dosesToday: 0, perDay: 2)]
        var legacy = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(current)) as? [String: Any]
        )
        var row = try XCTUnwrap((legacy["meds"] as? [[String: Any]])?.first)
        XCTAssertEqual(row["perDay"] as? Int, 2, "the Kotlin twin's field names")
        row.removeValue(forKey: "dosesToday")
        row.removeValue(forKey: "perDay")
        legacy["meds"] = [row]

        let read = try JSONDecoder().decode(WidgetSnapshot.self, from: JSONSerialization.data(withJSONObject: legacy))

        XCTAssertEqual(read.meds, [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false)])
        XCTAssertNil(read.meds.first?.dosesToday)
        XCTAssertEqual(read.withDoseLogged("s-1"), read, "unknown progress: the tap is queued, the tile is not guessed at")
    }

    /// The checklist row is a button, and a double-tap ran the intent twice: two doses queued, two
    /// intakes recorded. A second tap on the same supplement within the window queues nothing; water
    /// is not guarded (every "+250 ml" is a glass of its own). Twin: Android `WidgetDoseGuard`.
    func testADoubleTapQueuesOneDose() {
        WidgetActionQueue.clear()
        defer { WidgetActionQueue.clear() }
        let t0: Int64 = 1_790_000_000_000
        XCTAssertEqual(WidgetActionQueue.DOSE_REPEAT_WINDOW_MS, 10_000)

        XCTAssertTrue(WidgetActionQueue.enqueueDoseIfNotRepeat("s", nowMs: t0))
        XCTAssertFalse(WidgetActionQueue.enqueueDoseIfNotRepeat("s", nowMs: t0 + 1_000), "the second half of a double-tap")
        XCTAssertEqual(WidgetActionQueue.pending().filter { $0.kind == .dose }.map(\.supplementId), ["s"])
        XCTAssertTrue(WidgetActionQueue.enqueueDoseIfNotRepeat("other", nowMs: t0 + 1_000), "another row is another dose")

        // Drained, and past the window: a deliberate next dose is logged.
        WidgetActionQueue.pending().forEach(WidgetActionQueue.remove)
        XCTAssertTrue(WidgetActionQueue.enqueueDoseIfNotRepeat("s", nowMs: t0 + WidgetActionQueue.DOSE_REPEAT_WINDOW_MS))
        XCTAssertEqual(WidgetActionQueue.pending().map(\.supplementId), ["s"])
        // A clock set back must not shut the row until the clock catches up.
        XCTAssertTrue(WidgetActionQueue.enqueueDoseIfNotRepeat("s", nowMs: t0 - 3_600_000))
    }
}

/// The widget refreshes and the widget-tap drain, driven for real: the real repository, ApiService
/// and (where a case needs one) encrypted offline queue, over `RepoStubURLProtocol`
/// (QuickLogCaptureTests.swift). Twin of Android `WidgetFreshnessTest.kt` for the refreshes, and
/// the drain is iOS-only, which Android does not have (its widget taps write in the app process).
final class WidgetRefreshTests: XCTestCase {
    private var tokens: TokenStore!
    private var directory: URL?

    private static let glucoseAt = "2026-09-23T11:50:00Z"
    private static let json = "application/json"

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        WidgetSnapshotStore.clear()
        WidgetActionQueue.clear()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        await MainActor.run {
            OfflineState.shared.markOnline()
            OfflineState.shared.toast = nil
        }
    }

    override func tearDown() async throws {
        tokens?.clear()
        WidgetSnapshotStore.clear()
        WidgetActionQueue.clear()
        // A captured tap's send can outlive its test.
        await RepoStubURLProtocol.cancelAll()
        RepoStubURLProtocol.reset()
        await MainActor.run {
            OfflineState.shared.markOnline()
            OfflineState.shared.toast = nil
        }
        if let directory { try? FileManager.default.removeItem(at: directory) }
    }

    // MARK: - fixtures

    /// The repository. [capture] wires an encrypted offline queue in, as production does; without
    /// one a write that cannot reach DossierMD cannot be captured either (signed out, locked).
    /// [knownOfflineScreens] makes `repo.api` — the screens' client — refuse everything, as it does
    /// once the app is known offline, while `repo.rawApi` still reaches the stub. [vaultKeyGone]
    /// leaves the queue in place but unable to seal (the vault's Keychain key is unavailable), so a
    /// capture throws.
    private func makeRepo(capture: Bool = false, knownOfflineScreens: Bool = false, vaultKeyGone: Bool = false) -> DossierMDRepository {
        let raw = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let api = knownOfflineScreens
            ? ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), honorKnownOffline: true)
            : raw
        guard capture else { return DossierMDRepository(api: api, rawApi: raw, tokens: tokens) }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        directory = dir
        let key: SymmetricKey? = vaultKeyGone ? nil : SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: dir) { key }
        vault.setActiveScope("user-1", "family-1")
        return DossierMDRepository(api: api, rawApi: raw, tokens: tokens, vault: vault)
    }

    private func session(selfMemberId: String? = "member-1") -> Session {
        let me = try! JSONDecoder().decode(Me.self, from: Data(
            #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#.utf8
        ))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: selfMemberId, flagResolution: .resolved)
    }

    private static let badGateway = RepoStubURLProtocol.Reply(status: 502, contentType: "text/html", body: "<html>Bad Gateway</html>")

    /// The server. Every read answers unless its status says otherwise; the two widget writes answer
    /// [write] (a created row by default).
    private static func server(
        events: Int = 200, supplements: Int = 200, measurements: Int = 200,
        write: RepoStubURLProtocol.Reply? = nil
    ) -> (URLRequest) -> RepoStubURLProtocol.Reply {
        let today = isoDate(Date(), in: displayZone())
        return { request in
            let path = request.url?.path ?? ""
            let get = request.httpMethod == "GET"
            func read(_ status: Int, _ body: String) -> RepoStubURLProtocol.Reply {
                status == 200 ? .init(status: 200, contentType: Self.json, body: body) : Self.badGateway
            }
            if get, path.hasSuffix("/families/family-1/supplements") {
                return read(supplements, #"[{"id":"s-1","member_id":"member-1","name":"Metformin","frequency":"daily","doses_today":0,"target_per_day":1,"reminder_times":["08:00"]}]"#)
            }
            if get, path.hasSuffix("/families/family-1/events") {
                return read(events, #"[{"id":"e-1","member_id":"member-1","event_type":"appointment","scheduled_for":"\#(today)","scheduled_time":"23:59","status":"scheduled","title":"Cardiology review"}]"#)
            }
            if get, path.hasSuffix("/families/family-1/measurements") {
                // Two series, glucose the more recent, so the head is chosen by measured_at.
                return read(measurements, #"[{"id":"m-1","member_id":"member-1","metric_type":"blood_glucose","unit":"mmol/L","value":6.1,"measured_at":"\#(Self.glucoseAt)"},{"id":"m-2","member_id":"member-1","metric_type":"weight","unit":"kg","value":82.4,"measured_at":"2026-09-22T07:00:00Z"}]"#)
            }
            if get, path.hasSuffix("/families/family-1/nutrition-goal") {
                return .init(status: 200, contentType: Self.json, body: #"{"member_id":"member-1","water_target_ml":2000}"#)
            }
            if get { return .init(status: 200, contentType: Self.json, body: "[]") } // ranges, sleep, check-ins
            if path.hasSuffix("/families/family-1/measurements") {
                return write ?? .init(status: 201, contentType: Self.json,
                                      body: #"{"id":"m-9","member_id":"member-1","metric_type":"other","measured_at":"2026-09-23T12:00:00Z","value":250}"#)
            }
            if path.hasSuffix("/families/family-1/supplements/s-1/log") {
                return write ?? .init(status: 201, contentType: Self.json,
                                      body: #"{"id":"i-1","supplement_id":"s-1","member_id":"member-1","taken_on":"2026-09-23"}"#)
            }
            return .init(status: 404, contentType: Self.json, body: #"{"detail":"not stubbed"}"#)
        }
    }

    /// A cached snapshot whose day figures are today's, with readings in it — what a failed read
    /// must leave exactly as it is.
    private func cachedSnapshot(syncedAt: Int64 = widgetEpochMs(Date())) -> WidgetSnapshot {
        var s = WidgetSnapshotStore.read()
        s.familyId = "family-1"
        s.memberId = "member-1"
        s.syncedAt = syncedAt
        s.zone = displayZone().identifier
        s.agenda = [WidgetItem(title: "Dr. Rowe", sub: "appointment", time: "10:30", tone: "primary")]
        s.events = s.agenda
        s.eventsTotal = 1
        s.doses = DosesSnap(taken: 0, target: 1)
        s.meds = [MedSnap(id: "s-1", time: "08:00", name: "Warfarin", taken: false)]
        s.measurements = [WidgetItem(title: "Blood glucose", sub: "6.1 mmol/L · 23 Sep 2026")]
        s.measurementsTotal = 1
        s.vitals = [VitalSnap(
            key: "blood_glucose", label: "BLOOD GLUCOSE", value: "6.1", unit: "mmol/L", delta: "",
            deltaTone: "muted", status: "IN RANGE", tone: "steel", series: [5.9, 6.1], bandLow: 3.9, bandHigh: 10, latest: 6.1
        )]
        s.water = WaterSnap(loggedMl: 750, targetMl: 2000, display: "750 ml", unit: "2000 ml", quickAddMl: 250, quickAddLabel: "+250 ml")
        s.readingsSyncedAt = syncedAt - 3_600_000
        s.latestReadingAt = syncedAt - 3_660_000
        s.latestReadingMetric = "blood_glucose"
        return s
    }

    private func ms(_ iso: String) -> Int64 { widgetEpochMs(ISO8601DateFormatter().date(from: iso)!) }

    /// The toast once the drain's main-actor hop has landed; nil if none within a second.
    private func toastSoon() async throws -> String? {
        var toast: String?
        for _ in 0 ..< 50 where toast == nil {
            try await Task.sleep(nanoseconds: 20_000_000)
            toast = await MainActor.run { OfflineState.shared.toast }
        }
        return toast
    }

    // MARK: - the full rebuild

    @MainActor func testNamedSelfViewDoesNotContaminateRefreshOrNotificationDelivery() async throws {
        let owner = session()
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let body: String
            if path.hasSuffix("/members") {
                body = #"[{"id":"member-1","display_name":"Maya","is_self":true}]"#
            } else if path.hasSuffix("/usage") { body = "{}" }
            else if path.hasSuffix("/events") {
                body = #"[{"id":"e1","member_id":"member-1","supplement_id":"m1","event_type":"supplement","title":"Medication reminder","scheduled_for":"2026-09-07","status":"scheduled"}]"#
            } else if path.hasSuffix("/supplements") {
                body = #"""
                [{"id":"m1","member_id":"member-1","kind":"medication","name":"Zinnia private name","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
                 {"id":"s1","member_id":"member-1","kind":"supplement","name":"SECRET-SUPPLEMENT","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
                 {"id":"p1","member_id":"member-1","name":"Public control","frequency":"daily","active":true}]
                """#
            } else { return fallback(request) }
            return .init(status: 200, contentType: Self.json, body: body)
        }
        let repo = makeRepo()
        let host = DecimalFormHost(RemindersScreen(repo: repo, session: owner, todayDate: "2026-09-07"))
        defer { host.close() }
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Take Zinnia private name") } }
        let frozen = ms("2026-09-07T12:00:00Z")
        let published = await WidgetRefresh.refresh(repo: repo, session: owner, nowMs: frozen)
        XCTAssertTrue(published)
        let snapshot = WidgetSnapshotStore.read()
        XCTAssertEqual(Set(snapshot.meds.map(\.name)), Set(["Medication reminder", "Supplement reminder", "Public control"]))
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: true,
                                  lockScreenDetail: true, lockDueAtMs: frozen - 1, nowMs: frozen), .LOCKED)
        XCTAssertEqual(widgetMode(lockArmed: false, hasSession: true, onKeyguard: true, lockScreenDetail: false), .REDACTED)
        let note = try JSONDecoder().decode(NotificationOut.self, from: Data(
            #"{"id":"n1","kind":"reminder","member_id":"member-1","supplement_id":"m1","event_type":"supplement","title":"Medication reminder","scheduled_for":"2026-09-07"}"#.utf8))
        let request = Reminders.notificationRequest(note, familyId: "family-1", lockArmed: false, ownerStamp: "opaque-owner")
        XCTAssertEqual(request.content.title, "Medication reminder")
        XCTAssertEqual(request.content.userInfo["supplement_id"] as? String, "m1")
        XCTAssertEqual(request.content.userInfo["family_id"] as? String, "family-1")
        let serialized = String(decoding: try JSONEncoder().encode(snapshot), as: UTF8.self)
        let outward = serialized + request.content.title + request.content.body + String(describing: request.content.userInfo)
        for sentinel in ["Zinnia private name", "SECRET-SUPPLEMENT", "7.5", "Zinnia private reason"] {
            XCTAssertFalse(outward.contains(sentinel))
        }
        XCTAssertFalse(RepoStubURLProtocol.requests.contains { ["POST", "PATCH", "DELETE"].contains($0.request.httpMethod ?? "") })
    }

    @MainActor func testPreparedStringsUseCapturedOwnerContextAndRetainDisclosureFences() async throws {
        let frozen = ms("2026-06-22T12:00:00Z")
        DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", timezone: "UTC"))
        defer { DateFormatPrefs.clear() }
        let visible = DateFormatPrefs.context
        var me = session().me
        me.country = "US"; me.timezone = "Asia/Kathmandu"
        let owner = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1", flagResolution: .resolved)
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if request.httpMethod == "GET", path.hasSuffix("/events") {
                return .init(status: 200, contentType: Self.json, body: #"""
                [
                    {"id":"e1","member_id":"member-1","event_type":"appointment","title":"Follow-up","scheduled_for":"2026-06-23","scheduled_time":"08:05","status":"scheduled"},
                    {"id":"e2","member_id":"member-1","event_type":"appointment","title":"No clock","scheduled_for":"2026-06-24","status":"scheduled"},
                    {"id":"e3","member_id":"member-1","event_type":"appointment","title":"Invalid clock","scheduled_for":"2026-06-25","scheduled_time":"bad","status":"scheduled"}
                ]
                """#)
            }
            if request.httpMethod == "GET", path.hasSuffix("/measurements") {
                return .init(status: 200, contentType: Self.json, body: #"[{"id":"m1","member_id":"member-1","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-06-22T23:30:00Z"}]"#)
            }
            return fallback(request)
        }
        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: owner, nowMs: frozen)
        XCTAssertTrue(published)
        let out = WidgetSnapshotStore.read()
        XCTAssertEqual(out.events.first?.time, "8:05 AM")
        XCTAssertTrue(out.events.first?.sub.contains("06/23/2026 · 8:05 AM") == true)
        XCTAssertEqual(out.events[1].time, "")
        XCTAssertEqual(out.events[2].time, "Time unavailable")
        XCTAssertTrue(out.measurements.first?.sub.hasSuffix("06/23/2026") == true)
        XCTAssertEqual(out.zone, "Asia/Kathmandu")
        XCTAssertEqual(DateFormatPrefs.context, visible)
        XCTAssertTrue(widgetFreshness(out, nowMs: frozen, zone: TimeZone(identifier: "Asia/Kathmandu")!).day)
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: false, onKeyguard: true, lockScreenDetail: true), .LOCKED)
    }

    func testARebuildStampsWhenItSyncedAndWhenTheLatestReadingWasTaken() async {
        RepoStubURLProtocol.respond(Self.server())
        let before = widgetEpochMs(Date())

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        let after = widgetEpochMs(Date())
        let out = WidgetSnapshotStore.read()
        XCTAssertTrue(published)
        let syncedAt = out.syncedAt ?? 0
        XCTAssertTrue((before...after).contains(syncedAt), "the rebuild must stamp when it synced, got \(syncedAt)")
        XCTAssertEqual(out.readingsSyncedAt, syncedAt, "the readings were fetched by the same rebuild")
        // The reading's OWN time, not the sync's: a glucose synced a minute ago may have been taken
        // an hour ago, and it is the reading's age a lock screen must not misstate.
        XCTAssertEqual(out.latestReadingAt, ms(Self.glucoseAt))
        XCTAssertEqual(out.latestReadingMetric, "blood_glucose")
        XCTAssertEqual(out.zone, displayZone().identifier, "the zone its day was built in")
        XCTAssertEqual(out.agenda.map(\.title), ["Cardiology review"])
    }

    /// TWIN: Android WidgetFreshnessTest `aRebuildShortOfPrivateMedicationsPublishesNoTally`.
    func testARebuildShortOfPrivateMedicationsPublishesNoTally() async {
        PrivateOmitted.shared.clear()
        defer { PrivateOmitted.shared.clear() }
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/families/family-1/supplements") == true {
                PrivateOmitted.shared.note("/families/family-1/supplements?member_id=member-1", omitted: true)
            }
            return answer(request)
        }

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        let out = WidgetSnapshotStore.read()
        XCTAssertTrue(published)
        XCTAssertNil(out.doses, "a tally short of the private ones would call the day done")
        XCTAssertNil(out.adherencePct)
        XCTAssertEqual(out.meds.map(\.name), ["Metformin"])
        XCTAssertEqual(out.medsLeftOut, true)
        XCTAssertEqual(out.eventsLeftOut, false)
    }

    /// The accessory families show `vitals.first` and age it by `latestReadingAt`, so the two must
    /// skip hydration by ONE predicate: a newer glass of water must not become the stamp of a
    /// glucose the slot is showing.
    func testTheLatestReadingStampIsTheHeadOfTheVitalsNotANewerGlassOfWater() async {
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            guard request.httpMethod == "GET", request.url?.path.hasSuffix("/families/family-1/measurements") == true else {
                return answer(request)
            }
            return .init(status: 200, contentType: Self.json, body: #"[{"id":"m-3","member_id":"member-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":250,"measured_at":"2026-09-23T12:30:00Z"},{"id":"m-1","member_id":"member-1","metric_type":"blood_glucose","unit":"mmol/L","value":6.1,"measured_at":"\#(Self.glucoseAt)"}]"#)
        }

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        let out = WidgetSnapshotStore.read()
        XCTAssertEqual(out.vitals.first?.key, "blood_glucose")
        XCTAssertEqual(out.latestReadingMetric, out.vitals.first?.key, "the stamp is the head of the vitals")
        XCTAssertEqual(out.latestReadingAt, ms(Self.glucoseAt))
        XCTAssertFalse(out.vitals.contains { $0.key.contains("hydration") }, "hydration is never a vital")
    }

    /// The next item was picked against a GMT clock while the day and `scheduled_time` are the
    /// account zone's: at UTC+12, 09:00 read as 21:00 and everything still due that day was skipped.
    /// Twin: Android `nowClock()` = `LocalTime.now(displayZone())`.
    func testTheNextItemClockIsTheAccountZonesWallClock() {
        let instant = ISO8601DateFormatter().date(from: "2026-09-23T21:30:00Z")!
        // Auckland is on NZST (+12) until the last Sunday of September.
        XCTAssertEqual(WidgetRefresh.clock(instant, in: TimeZone(identifier: "Pacific/Auckland")!), "09:30")
        XCTAssertEqual(WidgetRefresh.clock(instant, in: TimeZone(identifier: "America/New_York")!), "17:30")
    }

    /// Once the app is known offline, `repo.api` answers from the vault (or not at all) without
    /// asking the server — and a rebuild reading through it stamped whatever it got as synced now.
    /// The widget reads the server.
    func testARebuildReadsTheServerNotTheScreensOfflineClient() async {
        RepoStubURLProtocol.respond(Self.server())
        await MainActor.run { OfflineState.shared.markOffline(nil) }

        let published = await WidgetRefresh.refresh(repo: makeRepo(knownOfflineScreens: true), session: session())

        let unasked = ["supplements", "events", "measurements", "nutrition-goal", "sleep-entries", "assessments"]
            .filter { RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/\($0)", method: "GET").isEmpty }
        XCTAssertEqual(unasked, [], "the rebuild must ask the server, not the screens' offline client")
        XCTAssertTrue(published)
        XCTAssertEqual(WidgetSnapshotStore.read().agenda.map(\.title), ["Cardiology review"])
    }

    /// The day's figures carry one stamp, so they stand or fall together: a failed events read
    /// published an empty agenda under a fresh stamp — "nothing scheduled", vouched for.
    func testAFailedEventsReadDoesNotBlankTheCachedAgenda() async {
        RepoStubURLProtocol.respond(Self.server(events: 502))
        let cached = cachedSnapshot()
        WidgetSnapshotStore.write(cached)

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertFalse(published)
        XCTAssertEqual(WidgetSnapshotStore.read(), cached, "a rebuild that could not read the day keeps the last good snapshot")
    }

    /// The same for the medications: an empty checklist under a fresh stamp says nothing is due.
    func testAFailedMedicationsReadKeepsTheLastGoodSnapshot() async {
        RepoStubURLProtocol.respond(Self.server(supplements: 502))
        let cached = cachedSnapshot()
        WidgetSnapshotStore.write(cached)

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertFalse(published)
        XCTAssertEqual(WidgetSnapshotStore.read(), cached)
    }

    /// The 400-point readings read is the one a slow link times out. Its placeholder — no readings,
    /// 0 ml of water — blanked the reading widgets. The day was read, so it is rebuilt; the readings
    /// and their stamps stand.
    func testARebuildWhoseReadingsReadFailedKeepsTheCachedReadings() async {
        RepoStubURLProtocol.respond(Self.server(measurements: 502))
        let cached = cachedSnapshot()
        WidgetSnapshotStore.write(cached)
        let before = widgetEpochMs(Date())

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        let out = WidgetSnapshotStore.read()
        XCTAssertTrue(published)
        XCTAssertGreaterThanOrEqual(out.syncedAt ?? 0, before, "the day's figures were read, so they are rebuilt")
        XCTAssertEqual(out.agenda.map(\.title), ["Cardiology review"])
        XCTAssertEqual(out.measurements, cached.measurements, "the readings were not, so the cached ones stand")
        XCTAssertEqual(out.vitals, cached.vitals)
        XCTAssertEqual(out.water, cached.water)
        XCTAssertEqual(out.readingsSyncedAt, cached.readingsSyncedAt, "and so do their stamps")
        XCTAssertEqual(out.latestReadingAt, cached.latestReadingAt)
    }

    /// Recomputed without the readings, a score that needed HRV or a resting heart rate went to nil
    /// under the fresh stamp, and the Readiness widget said "Not enough signal yet." as today's
    /// answer: a failed read shown as none. Today's score stands.
    func testARebuildWhoseReadingsReadFailedKeepsTodaysReadiness() async {
        RepoStubURLProtocol.respond(Self.server(measurements: 502))
        var cached = cachedSnapshot()
        cached.readiness = ReadinessSnap(score: 78, band: "good", headline: "Primed")
        WidgetSnapshotStore.write(cached)

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertTrue(published)
        XCTAssertEqual(WidgetSnapshotStore.read().readiness, cached.readiness)
    }

    /// Only TODAY's: yesterday's score under today's stamp is the very lie the stamps exist to stop.
    func testARebuildWhoseReadingsReadFailedDoesNotCarryYesterdaysReadiness() async {
        RepoStubURLProtocol.respond(Self.server(measurements: 502))
        var cached = cachedSnapshot(syncedAt: widgetEpochMs(Date()) - 2 * 86_400_000)
        cached.readiness = ReadinessSnap(score: 78, band: "good", headline: "Primed")
        WidgetSnapshotStore.write(cached)

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertNil(WidgetSnapshotStore.read().readiness, "no readings, no sleep, no check-in: no score today")
    }

    /// URLSession's 10 s timeout is an inactivity timer, reset by every byte, and the reminder poll
    /// awaits this rebuild inline, single-flight: the 400-point read trickling in over a slow link
    /// held the rebuild — and every poll behind it — for as long as it took. Each read is bounded,
    /// and one that runs out of time is a failed read.
    func testAReadThatDoesNotFinishDoesNotHoldTheRebuild() async {
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            var reply = answer(request)
            if request.httpMethod == "GET", request.url?.path.hasSuffix("/families/family-1/measurements") == true {
                reply.delay = OfflinePolicy.readDeadline + 15
            }
            return reply
        }
        let cached = cachedSnapshot()
        WidgetSnapshotStore.write(cached)
        let started = Date()

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertLessThan(Date().timeIntervalSince(started), OfflinePolicy.readDeadline + 5,
                          "the rebuild must not wait out a read that does not finish")
        XCTAssertTrue(published)
        XCTAssertEqual(WidgetSnapshotStore.read().measurements, cached.measurements, "a read that ran out of time is a failed read")
    }

    // MARK: - the fast path

    func testAFastRefreshWhoseReadFailedKeepsTheLastGoodReadings() async {
        RepoStubURLProtocol.respond(Self.server(measurements: 502))
        let cached = cachedSnapshot()
        WidgetSnapshotStore.write(cached)

        await WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())

        XCTAssertEqual(WidgetSnapshotStore.read(), cached, "a failed read must leave the last good snapshot alone")
    }

    /// Past its day the widgets say "Not synced today", and the fast path only patches readings in —
    /// so opening the app could never put that right. Over an expired day it rebuilds.
    func testAFastRefreshOverAnExpiredDayRebuildsTheDaysFigures() async {
        RepoStubURLProtocol.respond(Self.server())
        WidgetSnapshotStore.write(cachedSnapshot(syncedAt: widgetEpochMs(Date()) - 2 * 86_400_000))
        let before = widgetEpochMs(Date())

        await WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())

        let syncedAt = WidgetSnapshotStore.read().syncedAt ?? 0
        XCTAssertGreaterThanOrEqual(syncedAt, before, "the day's figures must be rebuilt, not re-dated")
    }

    /// A rebuild that cannot read the day publishes nothing; the readings are still patched in under
    /// their own stamp, or every sync's fresh glucose froze beside the expired day.
    func testAFastRefreshWhoseDayCouldNotBeRebuiltStillPatchesTheReadings() async {
        RepoStubURLProtocol.respond(Self.server(events: 502))
        let twoDaysAgo = widgetEpochMs(Date()) - 2 * 86_400_000
        WidgetSnapshotStore.write(cachedSnapshot(syncedAt: twoDaysAgo))
        let before = widgetEpochMs(Date())

        await WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())

        let out = WidgetSnapshotStore.read()
        XCTAssertEqual(out.syncedAt, twoDaysAgo, "the day could not be read, so its figures are not re-dated")
        XCTAssertEqual(out.measurementsTotal, 2, "the readings could, so they are patched in")
        XCTAssertGreaterThanOrEqual(out.readingsSyncedAt ?? 0, before, "under their own stamp")
        XCTAssertEqual(out.latestReadingAt, ms(Self.glucoseAt))
    }

    /// The HealthKit delivery path patches glucose locally with no network, so it is the one place
    /// that knows the new reading's time — and the lock screen's deadline must move with it.
    func testAPushedGlucoseRestampsTheLatestReading() {
        WidgetSnapshotStore.write(cachedSnapshot())
        let at = "2026-09-23T12:05:00Z"

        let context = resolveFormatContext(AccountFormatPreferences(country: "US", date_style: "ymd", timezone: "UTC"),
            DisplayRuntime(locale: "en-GB", timezone: "Asia/Tokyo"))
        WidgetRefresh.applyGlucoseReadings([
            MeasurementCreate(member_id: "member-1", metric_type: "blood_glucose", value: 110, unit: "mg/dL", measured_at: at),
        ], context: context)

        let out = WidgetSnapshotStore.read()
        XCTAssertEqual(out.latestReadingAt, ms(at))
        XCTAssertEqual(out.latestReadingMetric, "blood_glucose")
        XCTAssertTrue(out.measurements.first?.sub.contains("2026-09-23") == true)
    }

    // TWIN: Android TokenStoreWidgetLockTest.unavailableHeadlessCredentialsKeepWidgetsLocked.
    func testUnavailableHeadlessCredentialsKeepWidgetsLocked() throws {
        let pin = "246813"
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: pin)
        WidgetSnapshotStore.write(cachedSnapshot())
        let headless = TokenStore(credentialReader: { _ in .unavailable })
        XCTAssertEqual(headless.loadFlags(), .unavailable)
        // Exactly the background-only launch inputs used by DossierMDApp.init.
        let armed = headless.biometricEnabled() || headless.pinLockEnabled()
        WidgetRefresh.setLockState(lockArmed: armed,
            hasSession: widgetSessionOnLaunch(lockArmed: armed, hasTokens: headless.hasSession()))
        let snapshot = WidgetSnapshotStore.read()
        XCTAssertEqual(snapshot.mode(at: widgetEpochMs(Date()), onLockScreen: true), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: widgetEpochMs(Date())))
        let reminder = reminderDeliveryText(lockArmed: armed, title: "Private fixture", body: "Person fixture")
        XCTAssertEqual(reminder.title, "DossierMD")
        XCTAssertEqual(reminder.body, "1 reminder due")
    }

    /// A dose ticked on the widget launches the app. While the lock timeout still runs, that launch must
    /// not lock the widget under the tap; once it is over, or on any doubt, it does.
    func testALaunchKeepsARunningLockTimeout() {
        func launched(_ deadline: AppLockDeadline?, hasSession: Bool = true) -> WidgetSnapshot {
            WidgetSnapshotStore.write(cachedSnapshot())
            WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: hasSession, lockDeadline: deadline)
            WidgetRefresh.setLockStateOnLaunch(lockArmed: true, hasTokens: false)
            return WidgetSnapshotStore.read()
        }
        let now = widgetEpochMs(Date())
        let running = appLockDeadline(.now(), timeoutMinutes: 5)
        let kept = launched(running)
        XCTAssertTrue(kept.canWrite(at: now))
        XCTAssertEqual(kept.lockDeadline, running, "it still ends when it would have")
        XCTAssertFalse(kept.canWrite(at: now + 6 * 60_000))
        for locked in [launched(appLockDeadline(.now(), timeoutMinutes: 0)), launched(nil), launched(running, hasSession: false)] {
            XCTAssertFalse(locked.canWrite(at: now))
            XCTAssertNil(locked.lockDeadline)
        }
    }

    // MARK: - the widget-tap drain

    // TWIN: Android firstHeadlessRenderHonoursLegacyLocksBeforeMigration. The extension has
    // no TokenStore/init: a populated snapshot without the app's published policy fails closed.
    func testExtensionWithoutPublishedLockPolicyKeepsRetainedSnapshotLocked() {
        WidgetSnapshotStore.write(cachedSnapshot())
        let snapshot = WidgetSnapshotStore.read()
        XCTAssertFalse(snapshot.meds.isEmpty)
        XCTAssertNil(snapshot.lockArmed)
        XCTAssertEqual(snapshot.mode(at: widgetEpochMs(Date()), onLockScreen: true), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: widgetEpochMs(Date())))
    }

    /// The drain used to empty the App Group before trying any write, each behind `try?`: a write
    /// the repository could neither send nor capture (no offline queue — signed out or locked) was
    /// gone. It stays queued for the next drain.
    func testUnlockedInstantForegroundLeaseDoesNotBlockAppDrain() async {
        RepoStubURLProtocol.respond(Self.server())
        let tap = PendingWidgetAction(kind: .water, amountMl: 250)
        XCTAssertTrue(WidgetActionQueue.enqueue(tap))
        tokens.setMemoryTokens("access", "refresh")
        try! tokens.enablePinLock("fixture-seal", "fixture-duress")
        WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: true,
                                         foregroundLease: appLockDeadline(.now(), timeoutMinutes: 0))
        XCTAssertFalse(WidgetSnapshotStore.read().canWrite(at: widgetEpochMs(Date())))
        await WidgetRefresh.refresh(repo: makeRepo(), session: session())
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST").count, 1)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
    }

    func testAFailedDrainWriteIsRequeued() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>")))
        let tap = PendingWidgetAction(kind: .water, amountMl: 250, at: Date(timeIntervalSince1970: 1_790_150_400))
        WidgetActionQueue.enqueue(tap)

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST").count, 1)
        XCTAssertEqual(WidgetActionQueue.pending().map(\.idempotencyKey), [tap.idempotencyKey], "a tap that reached neither DossierMD nor the offline queue was lost")
    }

    /// Captured by the repository's offline queue, the tap is that queue's now: it leaves the App
    /// Group, or it would be sent a second time by the next drain AND replayed.
    func testACapturedDrainWriteMovesToTheOfflineQueue() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>")))
        let repo = makeRepo(capture: true)
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))

        await WidgetRefresh.refresh(repo: repo, session: session())

        XCTAssertEqual(WidgetActionQueue.pending(), [])
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.kind), ["measurement"], "one owner at a time: the offline queue")
        XCTAssertNotNil(queued.first?.dayStartMs, "a glass belongs to its day")
    }

    /// Sent through the offline queue and accepted: the drain waits for that, so the tile is rebuilt now.
    func testATapTheServerTookThroughTheOfflineQueueRebuildsAtOnce() async {
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            var reply = answer(request)
            if request.httpMethod == "POST" { reply.delay = 0.4 }
            return reply
        }
        let repo = makeRepo(capture: true)
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))

        let published = await WidgetRefresh.refresh(repo: repo, session: session())

        XCTAssertTrue(published)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
        let waiting = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertTrue(waiting.isEmpty)
        XCTAssertEqual(WidgetSnapshotStore.read().eventsTotal, 1)
    }

    /// DossierMD refused the dose: the offline queue keeps it for review, and no tile shows it as taken.
    func testARefusedTapInTheOfflineQueueLeavesTheTile() async throws {
        for fast in [false, true] {
            await MainActor.run { OfflineState.shared.toast = nil }
            RepoStubURLProtocol.respond(Self.server(write: .init(status: 422, contentType: Self.json, body: #"{"detail":"Refused"}"#)))
            let repo = makeRepo(capture: true)
            var cached = cachedSnapshot()
            cached.meds = [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false, dosesToday: 0, perDay: 1)]
            WidgetSnapshotStore.write(cached.withDoseLogged("s-1"))
            WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))

            if fast { await WidgetRefresh.refreshMeasurements(repo: repo, session: session()) }
            else { await WidgetRefresh.refresh(repo: repo, session: session()) }

            XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
            let kept = await repo.offlineQueue()?.snapshot() ?? []
            XCTAssertEqual(kept.map(\.failureStatus), [422], "kept for review")
            let snap = WidgetSnapshotStore.read()
            XCTAssertEqual(snap.meds.first?.taken, false, "fast: \(fast)")
            XCTAssertEqual(snap.doses, DosesSnap(taken: 0, target: 1))
            XCTAssertTrue(widgetFreshness(snap, nowMs: widgetEpochMs(Date()), zone: displayZone()).day)
            let toast = try await toastSoon()
            XCTAssertEqual(toast, "Entry couldn't sync (422). It is saved on this device and needs review.", "the one message")
        }
    }

    /// Refused, and then the day can't be read: the tick can't be taken back, so it isn't shown.
    func testARefusedTapIsNotShownWhenTheRebuildFails() async {
        for capture in [true, false] {
            RepoStubURLProtocol.respond(Self.server(events: 502, write: .init(status: 422, contentType: Self.json, body: #"{"detail":"Refused"}"#)))
            WidgetSnapshotStore.write(cachedSnapshot().withDoseLogged("s-1"))
            WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))

            await WidgetRefresh.refresh(repo: makeRepo(capture: capture), session: session())

            XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
            XCTAssertFalse(widgetFreshness(WidgetSnapshotStore.read(), nowMs: widgetEpochMs(Date()), zone: displayZone()).day)
        }
    }

    func testAFastWidgetRefreshDoesNotFetchAfterAnOfflineCapture() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "down")))
        let repo = makeRepo(capture: true)
        WidgetSnapshotStore.write(cachedSnapshot(syncedAt: widgetEpochMs(Date()) - 2 * 86_400_000))
        let tap = PendingWidgetAction(kind: .water, amountMl: 250)
        WidgetActionQueue.enqueue(tap)
        await WidgetRefresh.refreshMeasurements(repo: repo, session: session())
        XCTAssertTrue(RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "GET" }.isEmpty)
        let captured = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(captured.first?.idempotencyKey, tap.idempotencyKey)
    }

    // TWIN: Android WidgetActionDeadlineTest: release after capture, no post-capture GET, same replay key.
    func testACapturedWidgetTapSkipsServerRefreshAndReplaysItsOriginalKey() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "down")))
        let repo = makeRepo(capture: true)
        let tap = PendingWidgetAction(kind: .water, amountMl: 250)
        WidgetActionQueue.enqueue(tap)
        let began = Date()
        let published = await WidgetRefresh.refresh(repo: repo, session: session())
        XCTAssertFalse(published)
        XCTAssertLessThan(Date().timeIntervalSince(began), 15)
        XCTAssertTrue(RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "GET" }.isEmpty)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
        let queue = try XCTUnwrap(repo.offlineQueue())
        let captured = await queue.snapshot()
        XCTAssertEqual(captured.first?.idempotencyKey, tap.idempotencyKey)
        let deadline = Date().addingTimeInterval(30)
        while RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST").isEmpty {
            if Date() > deadline { XCTFail("sender never tried the captured tap"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        await queue.sender.acquire(); await queue.sender.release()
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 200, contentType: "application/json", body: #"{"id":"water-1","member_id":"member-1","metric_type":"other","value":250,"measured_at":"2026-10-08T12:00:00Z"}"#)))
        await ReplayWorker.drain(repo)
        // The capture's own send got the 503. A replay that `OfflineReplay.schedule()` started can
        // also have sent before the answer changed (it runs whenever an earlier test left
        // `Reminders.repository` set), so the count is two or three: every one is the same tap.
        let posts = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST")
        XCTAssertGreaterThanOrEqual(posts.count, 2)
        for post in posts {
            XCTAssertEqual(post.request.value(forHTTPHeaderField: "Idempotency-Key"), tap.idempotencyKey)
            XCTAssertEqual(post.body, posts.first?.body)
        }
        let left = await queue.snapshot()
        XCTAssertTrue(left.isEmpty, "the 200 replay cleared the captured tap")
    }

    /// The drain also runs in a background launch (the glucose observer's), a process with no
    /// MainViewModel and so no recovery loop: a capture that marked the app known-offline there
    /// latched it, and every later `repo.api` call in the process short-circuited. The drain's
    /// writes are headless, as Android's widget writes are.
    func testACapturedDrainWriteDoesNotLatchTheAppOffline() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>")))
        let repo = makeRepo(capture: true)
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))

        await WidgetRefresh.refresh(repo: repo, session: session())

        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.kind), ["measurement", "supplement_intake"], "both captured")
        let offline = await MainActor.run { OfflineState.shared.offline }
        XCTAssertFalse(offline, "a widget drain must not latch the process offline")
    }

    /// A tap DossierMD refused (the supplement was deleted on another device) gets the same answer
    /// every time: kept, it was re-sent on every refresh, and 32 of them blocked every later tap. It
    /// is dropped — and said so.
    func testARefusedDrainWriteIsDroppedAndSaidSo() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 404, contentType: Self.json, body: #"{"detail":"Supplement not found"}"#)))
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertEqual(WidgetActionQueue.pending(), [])
        let toast = try await toastSoon()
        XCTAssertEqual(toast, WidgetRefresh.DOSE_NOT_LOGGED)
    }

    /// A 4xx that is not DossierMD's JSON is an appliance's page — a WAF block, a proxy's 404 while
    /// the server redeploys — and says nothing about the tap (the offline replay's rule). Only
    /// DossierMD's own refusal drops one.
    func testAnAppliancesRefusalKeepsTheTap() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 404, contentType: "text/html", body: "<html>Not Found</html>")))
        let tap = PendingWidgetAction(kind: .dose, supplementId: "s-1", at: Date(timeIntervalSince1970: 1_790_150_400))
        WidgetActionQueue.enqueue(tap)

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertEqual(WidgetActionQueue.pending().map(\.idempotencyKey), [tap.idempotencyKey])
        let toast = try await toastSoon()
        XCTAssertNil(toast)
    }

    /// Held behind pages that are not DossierMD's, a tap used to wait in silence. From the third
    /// answer on the shell shows it, until it is delivered or the user discards it.
    @MainActor func testATapStuckBehindAnotherPageIsShownUntilItClears() async throws {
        for page in [404, 200, 502] {
            WidgetRefresh.clear()
            RepoStubURLProtocol.respond(Self.server(write: .init(status: page, contentType: "text/html", body: "<html>Sign in</html>")))
            let repo = makeRepo()
            let tap = PendingWidgetAction(kind: .water, amountMl: 250)
            XCTAssertTrue(WidgetActionQueue.enqueue(tap))

            await WidgetRefresh.refresh(repo: repo, session: session())
            await WidgetRefresh.refresh(repo: repo, session: session())
            XCTAssertTrue(StuckWidgetTaps.shared.taps.isEmpty, "\(page): not shown before the bound")
            await WidgetRefresh.refresh(repo: repo, session: session())
            XCTAssertEqual(StuckWidgetTaps.shared.taps.map(\.idempotencyKey), [tap.idempotencyKey], "\(page)")

            RepoStubURLProtocol.respond(Self.server())
            await WidgetRefresh.refresh(repo: repo, session: session())
            XCTAssertTrue(WidgetActionQueue.pending().isEmpty, "\(page): delivered in the end")
            XCTAssertTrue(StuckWidgetTaps.shared.taps.isEmpty, "\(page)")
        }
        let keys = Set(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST")
            .compactMap { $0.request.value(forHTTPHeaderField: "Idempotency-Key") })
        XCTAssertEqual(keys.count, 3, "every send of one tap carries that tap's key")
    }

    /// Whether DossierMD has a discarded tap is unknown, so only the figures it is in are withheld.
    @MainActor func testDiscardRemovesOnlyTheStuckTaps() {
        for (stuck, freshness) in [
            (PendingWidgetAction(kind: .dose, supplementId: "s-1"), WidgetFreshness(day: false, water: true)),
            (PendingWidgetAction(kind: .water, amountMl: 500), WidgetFreshness(day: true, water: false)),
        ] {
            WidgetActionQueue.clear()
            let fresh = PendingWidgetAction(kind: .water, amountMl: 250)
            WidgetActionQueue.enqueue(stuck)
            WidgetActionQueue.enqueue(fresh)
            var cached = cachedSnapshot()
            cached.readingsSyncedAt = cached.syncedAt
            WidgetSnapshotStore.write(cached)
            for _ in 0 ..< WidgetActionQueue.STUCK_AFTER { WidgetActionQueue.recordUndelivered(stuck) }
            StuckWidgetTaps.shared.reload()

            StuckWidgetTaps.shared.discard()

            XCTAssertEqual(WidgetActionQueue.pending(), [fresh])
            XCTAssertTrue(StuckWidgetTaps.shared.taps.isEmpty)
            XCTAssertEqual(widgetFreshness(WidgetSnapshotStore.read(), nowMs: widgetEpochMs(Date()), zone: displayZone()), freshness)
        }
    }

    /// A tap that stays queued used to stop every rebuild, so all the widgets froze behind it. The
    /// rebuild runs, with the tap counted in: shown un-ticked, the dose would be tapped again.
    func testAHeldTapDoesNotStopTheRebuildAndIsCountedIn() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 404, contentType: "text/html", body: "<html>Not Found</html>")))
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))
        // Yesterday's tap is still owed to DossierMD, but it is not one of today's figures.
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 500, at: Date().addingTimeInterval(-2 * 86_400)))

        let published = await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        XCTAssertTrue(published)
        let snap = WidgetSnapshotStore.read()
        XCTAssertEqual(snap.eventsTotal, 1)
        XCTAssertEqual(snap.doses, DosesSnap(taken: 1, target: 1))
        XCTAssertEqual(snap.meds.first?.taken, true)
        XCTAssertEqual(snap.water?.loggedMl, 250)
        XCTAssertEqual(snap.water?.display, formatWater(250, false))
        XCTAssertEqual(WidgetActionQueue.pending().count, 3)
    }

    /// The fast path keeps the cached doses, which already carry the tap's bump: only water is added.
    func testAFastRefreshCountsAHeldDoseOnce() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 404, contentType: "text/html", body: "<html>Not Found</html>")))
        var cached = cachedSnapshot()
        cached.doses = DosesSnap(taken: 1, target: 2)
        cached.meds = [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false, dosesToday: 1, perDay: 2)]
        WidgetSnapshotStore.write(cached)
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1"))
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))

        await WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())

        let snap = WidgetSnapshotStore.read()
        XCTAssertEqual(snap.doses, DosesSnap(taken: 1, target: 2))
        XCTAssertEqual(snap.water?.loggedMl, 250)
    }

    /// A dose ticked on the widget while the fast path was reading was written back over un-ticked.
    func testADoseTappedDuringAFastRefreshKeepsItsTick() async throws {
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            var reply = answer(request)
            if request.httpMethod == "GET", request.url?.path.hasSuffix("/measurements") == true { reply.delay = 0.6 }
            return reply
        }
        var cached = cachedSnapshot()
        cached.meds = [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false, dosesToday: 0, perDay: 1)]
        WidgetSnapshotStore.write(cached)

        async let refreshing: Void = WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertTrue(WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1")))
        WidgetSnapshotStore.write(WidgetSnapshotStore.read().withDoseLogged("s-1"))
        await refreshing

        let snap = WidgetSnapshotStore.read()
        XCTAssertEqual(snap.doses, DosesSnap(taken: 1, target: 1))
        XCTAssertEqual(snap.meds.first?.taken, true)
        XCTAssertEqual(snap.measurementsTotal, 2, "the readings are patched in")
    }

    /// The full rebuild read the doses, then another refresh's drain handed the tap to the offline
    /// queue: neither read nor held any more, the dose was published un-ticked.
    func testADoseSettledDuringARebuildKeepsItsTick() async throws {
        let answer = Self.server(write: Self.badGateway)
        RepoStubURLProtocol.respond { request in
            var reply = answer(request)
            if request.httpMethod == "GET", request.url?.path.hasSuffix("/measurements") == true { reply.delay = 0.8 }
            return reply
        }
        var cached = cachedSnapshot()
        cached.meds = [MedSnap(id: "s-1", time: "08:00", name: "Metformin", taken: false, dosesToday: 0, perDay: 1)]
        WidgetSnapshotStore.write(cached)
        let repo = makeRepo(capture: true)

        async let rebuilding: Bool = WidgetRefresh.refresh(repo: repo, session: session())
        try await Task.sleep(nanoseconds: 400_000_000)
        XCTAssertTrue(WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1")))
        WidgetSnapshotStore.write(WidgetSnapshotStore.read().withDoseLogged("s-1"))
        await WidgetRefresh.refreshMeasurements(repo: repo, session: session())
        let published = await rebuilding

        XCTAssertTrue(published, "the rest of the day is still published")
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty, "the offline queue has it")
        let snap = WidgetSnapshotStore.read()
        XCTAssertEqual(snap.agenda.map(\.title), ["Cardiology review"])
        XCTAssertEqual(snap.meds.first?.taken, true)
        XCTAssertEqual(snap.doses, DosesSnap(taken: 1, target: 1))
    }

    /// A tap saved during the reads is kept as the larger count: the read may already hold it.
    func testATapSavedDuringTheReadsIsNeverAddedTwice() {
        var current = cachedSnapshot()
        current.readingsSyncedAt = current.syncedAt
        current.doses = DosesSnap(taken: 1, target: 2)
        current.meds = [MedSnap(id: "s-1", time: "", name: "Metformin", taken: false, dosesToday: 1, perDay: 2)]
        let taps = [PendingWidgetAction(kind: .dose, supplementId: "s-1"), PendingWidgetAction(kind: .water, amountMl: 250)]
        func keep(_ read: WidgetSnapshot, _ current: WidgetSnapshot) -> WidgetSnapshot {
            WidgetRefresh.keepingTapCounts(read, of: taps, in: current, zone: displayZone(), imperial: false)
        }

        XCTAssertEqual(keep(current, current), current, "the reads held both")

        var read = current
        read.doses?.taken = 0
        read.meds[0].dosesToday = 0
        read.water?.loggedMl = 500
        let kept = keep(read, current)
        XCTAssertEqual(kept.doses, current.doses)
        XCTAssertEqual(kept.meds, current.meds)
        XCTAssertEqual(kept.water?.loggedMl, 750)
        XCTAssertEqual(kept.water?.display, formatWater(750, false))

        var yesterday = current
        yesterday.syncedAt = current.syncedAt.map { $0 - 2 * 86_400_000 }
        yesterday.readingsSyncedAt = yesterday.syncedAt
        XCTAssertEqual(keep(read, yesterday), read, "yesterday's counts are not today's")
    }

    /// Overlapping refreshes both publish, so a slow one must not put its older readings back.
    func testASlowRefreshDoesNotReplaceNewerReadings() async throws {
        let answer = Self.server()
        RepoStubURLProtocol.respond { request in
            var reply = answer(request)
            if request.httpMethod == "GET", request.url?.path.hasSuffix("/measurements") == true { reply.delay = 0.6 }
            return reply
        }
        WidgetSnapshotStore.write(cachedSnapshot())

        async let refreshing: Void = WidgetRefresh.refreshMeasurements(repo: makeRepo(), session: session())
        try await Task.sleep(nanoseconds: 300_000_000)
        var newer = WidgetSnapshotStore.read()
        newer.measurements = [WidgetItem(title: "Blood glucose", sub: "9.9 mmol/L")]
        newer.readingsSyncedAt = widgetEpochMs(Date())
        WidgetSnapshotStore.write(newer)
        await refreshing

        XCTAssertEqual(WidgetSnapshotStore.read().measurements, newer.measurements)
        XCTAssertEqual(WidgetSnapshotStore.read().readingsSyncedAt, newer.readingsSyncedAt)
    }

    /// The drain works from a copy of the queue, and sent taps the user had discarded meanwhile.
    func testATapDiscardedDuringADrainIsNotSent() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(
            status: 201, contentType: Self.json,
            body: #"{"id":"m-9","member_id":"member-1","metric_type":"other","measured_at":"2026-09-23T12:00:00Z","value":250}"#,
            delay: 0.6
        )))
        let discarded = PendingWidgetAction(kind: .dose, supplementId: "s-1")
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))
        WidgetActionQueue.enqueue(discarded)

        async let refreshing: Bool = WidgetRefresh.refresh(repo: makeRepo(), session: session())
        try await Task.sleep(nanoseconds: 300_000_000)
        WidgetActionQueue.remove(discarded)
        _ = await refreshing

        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/supplements/s-1/log", method: "POST").isEmpty)
    }

    /// Cancelling one refresh stopped the drain another was waiting on, and its taps went unsent.
    func testACancelledRefreshDoesNotStopAnothersDrain() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(
            status: 201, contentType: Self.json,
            body: #"{"id":"m-9","member_id":"member-1","metric_type":"other","measured_at":"2026-09-23T12:00:00Z","value":250}"#,
            delay: 0.6
        )))
        let repo = makeRepo()
        let owner = session()
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))

        let cancelled = Task { await WidgetRefresh.refresh(repo: repo, session: owner) }
        try await Task.sleep(nanoseconds: 200_000_000)
        async let live: Bool = WidgetRefresh.refresh(repo: repo, session: owner)
        try await Task.sleep(nanoseconds: 100_000_000)
        cancelled.cancel()
        let published = await live
        _ = await cancelled.value

        XCTAssertTrue(published)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
    }

    /// A key re-sent with another body is refused (409). A morning glass carried the time of the
    /// send, so its second send was refused and the user was told to log it again.
    func testAWaterTapsBodyDependsOnlyOnTheTap() {
        let morning = ISO8601DateFormatter().date(from: "2026-09-23T06:15:00Z")!
        XCTAssertEqual(hydrationMeasuredAt("2026-09-23", now: morning), "2026-09-23T06:15:00Z")
        let evening = ISO8601DateFormatter().date(from: "2026-09-23T18:15:00Z")!
        XCTAssertEqual(hydrationMeasuredAt("2026-09-23", now: evening), "2026-09-23T12:00:00Z")
    }

    /// The extension and the app write one file. Neither side's change may undo the other's.
    func testConcurrentEnqueueAndRemoveNeitherLoseNorDuplicateATap() async {
        let old = (0 ..< 12).map { PendingWidgetAction(kind: .water, amountMl: 100 + $0) }
        let new = (0 ..< 12).map { PendingWidgetAction(kind: .water, amountMl: 200 + $0) }
        old.forEach { WidgetActionQueue.enqueue($0) }

        await withTaskGroup(of: Void.self) { group in
            group.addTask { for tap in old { WidgetActionQueue.remove(tap) } }
            group.addTask { for tap in new { WidgetActionQueue.enqueue(tap) } }
        }

        XCTAssertEqual(WidgetActionQueue.pending(), new)
    }

    /// The repository could not reach DossierMD and could not capture the write either — the vault's
    /// key is unavailable, or a sign-out racing the drain retired the queue — so it throws the
    /// capture's error. The drain read that as DossierMD refusing the tap and dropped it: a tap in
    /// neither place.
    func testATapTheOfflineQueueCouldNotTakeStaysQueued() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>")))
        let tap = PendingWidgetAction(kind: .dose, supplementId: "s-1", at: Date(timeIntervalSince1970: 1_790_150_400))
        WidgetActionQueue.enqueue(tap)

        await WidgetRefresh.refresh(repo: makeRepo(capture: true, vaultKeyGone: true), session: session())

        XCTAssertTrue(RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "POST" }.isEmpty, "capture failure must happen before the tap is sent")
        XCTAssertEqual(WidgetActionQueue.pending().map(\.idempotencyKey), [tap.idempotencyKey], "it reached neither DossierMD nor the offline queue")
        let toast = try await toastSoon()
        XCTAssertNil(toast)
    }

    /// The tap is captured before sending. A page answering in DossierMD's place neither confirms nor
    /// refuses it: the entry stays in the offline queue and is sent again under the same key.
    func testAPageAnsweringInsteadOfDossierMDIsNotASilentDrop() async throws {
        RepoStubURLProtocol.respond(Self.server(write: .init(status: 200, contentType: "text/html", body: "<html>Sign in</html>")))
        let repo = makeRepo(capture: true)
        let tap = PendingWidgetAction(kind: .water, amountMl: 250)
        WidgetActionQueue.enqueue(tap)

        await WidgetRefresh.refresh(repo: repo, session: session())

        let deadline = Date().addingTimeInterval(30)
        while RepoStubURLProtocol.requests.filter({ $0.request.httpMethod == "POST" }).isEmpty {
            if Date() > deadline { XCTFail("the captured tap was never sent"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        // Long enough for the answer to be read: a refusal would replace the receipt.
        try await Task.sleep(nanoseconds: 500_000_000)
        let toast = try await toastSoon()
        XCTAssertEqual(toast, CAPTURE_RECEIPT)
        XCTAssertEqual(WidgetActionQueue.pending(), [])
        let queue = try XCTUnwrap(repo.offlineQueue())
        let rows = await queue.snapshot()
        let kept = try XCTUnwrap(rows.first)
        XCTAssertTrue(kept.willReplay)
        XCTAssertEqual(kept.idempotencyKey, tap.idempotencyKey)
        XCTAssertEqual(try JSONDecoder().decode(MeasurementCreate.self, from: Data(kept.bodyJson.utf8)).value, 250)
        XCTAssertTrue(RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "GET" }.isEmpty)
    }

    /// A dose ticked at 08:00 and drained at noon was recorded at noon: the repository stamps the
    /// drain time when the body carries none. It carries the tap's own instant.
    func testAWidgetDoseKeepsItsTapTime() async throws {
        RepoStubURLProtocol.respond(Self.server())
        let tappedAt = ISO8601DateFormatter().date(from: "2026-09-23T08:00:00Z")!
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .dose, supplementId: "s-1", at: tappedAt))

        await WidgetRefresh.refresh(repo: makeRepo(), session: session())

        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/supplements/s-1/log", method: "POST")
        XCTAssertEqual(sent.count, 1)
        let body = try XCTUnwrap(sent.first?.body)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(json["taken_at"] as? String, "2026-09-23T08:00:00Z", "the dose must be filed at the tap, not the drain")
        XCTAssertEqual(WidgetActionQueue.pending(), [], "a written tap leaves the queue")
    }

    /// With no person to write for, the taps used to be taken off the queue first and then
    /// abandoned. They wait.
    func testTheDrainWaitsForAPersonToWriteFor() async {
        RepoStubURLProtocol.respond(Self.server())
        let tap = PendingWidgetAction(kind: .water, amountMl: 250)
        WidgetActionQueue.enqueue(tap)

        await WidgetRefresh.refresh(repo: makeRepo(), session: session(selfMemberId: nil))

        XCTAssertEqual(WidgetActionQueue.pending(), [tap])
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST").isEmpty)
    }

    /// The foreground starts two refreshes at once (the reminder poll and the fast path, which
    /// rebuilds on a new day). A tap now leaves the queue only once written, so without the
    /// single-flight both drains sent it. The second waits for the first and rebuilds too: it used
    /// to give up, and the widgets kept their old figures.
    func testOverlappingRefreshesSendEachTapOnceAndBothRebuild() async {
        RepoStubURLProtocol.respond(Self.server(write: .init(
            status: 201, contentType: Self.json,
            body: #"{"id":"m-9","member_id":"member-1","metric_type":"other","measured_at":"2026-09-23T12:00:00Z","value":250}"#,
            delay: 0.5
        )))
        let repo = makeRepo()
        WidgetActionQueue.enqueue(PendingWidgetAction(kind: .water, amountMl: 250))

        async let first: Bool = WidgetRefresh.refresh(repo: repo, session: session())
        async let second: Bool = WidgetRefresh.refresh(repo: repo, session: session())
        let published = await (first, second)
        XCTAssertTrue(published.0)
        XCTAssertTrue(published.1)

        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST").count, 1)
        XCTAssertEqual(WidgetActionQueue.pending(), [])
    }
}
