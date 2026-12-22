import HealthKit
import XCTest
@testable import DossierMD

/// Startup persistence and pure-logic tests for the HealthKit background-glucose path.
///
/// Startup must preserve stored readings; query delivery and wake-ups still need a real device
/// (the Simulator does not run HealthKit background execution at all). What IS covered is
/// every place a silent mistake would be expensive — the ingest gate that carries the app-lock
/// safety argument, the debounce that keeps this from becoming a POST per reading, the draft shape
/// that makes the batch endpoint replace rather than duplicate, and the two codecs.
final class GlucoseObserverTests: XCTestCase {

    private func isoDate(_ s: String) -> Date { ISO8601DateFormatter().date(from: s)! }

    private func sample(
        _ iso: String,
        _ value: Double,
        custom: String? = nil,
        origin: String? = nil,
        isCgm: Bool = false
    ) -> HcSample {
        HcSample(
            metricType: "blood_glucose",
            value: value,
            unit: "mmol/L",
            measuredAt: isoDate(iso),
            customMetric: custom,
            originApp: origin,
            isCgm: isCgm
        )
    }

    private func drafts(_ samples: [HcSample], overwrite: Bool = true) -> [MeasurementCreate] {
        DossierMDRepository.buildHealthDrafts(samples: samples, memberId: "m1", overwrite: overwrite)
    }

    // TWIN: GlucoseBroadcastReceiverTest.unreadableOrLockedStartupKeepsPopulatedGlucoseBufferAndWatermark.
    func testUnreadableOrLockedStartupKeepsPopulatedGlucoseBufferAndAnchor() throws {
        let tokens = TokenStore()
        let oldRepository = Reminders.repository
        let defaults = UserDefaults.standard
        // The pending readings live in a protected file, never in UserDefaults (keys[0] is the
        // old builds' key, which must stay empty).
        let keys = ["healthkit_glucose_buffer", "healthkit_glucose_anchor", "healthkit_glucose_floor",
                    "healthkit_glucose_buffer_since", "healthkit_glucose_last_reconcile"]
        let original = keys.map { defaults.object(forKey: $0) }
        let originalFile = try? Data(contentsOf: GlucoseObserver.bufferFile)
        tokens.clear()
        defer {
            tokens.beforeCredentialRead = {}
            GlucoseObserver.stop()
            tokens.clear()
            for (key, value) in zip(keys, original) { defaults.set(value, forKey: key) }
            if let originalFile { GlucoseObserver.writeBufferFile(originalFile) }
            Reminders.repository = oldRepository
        }
        // Keep any HealthKit callback on the same locked/unavailable store and isolated transport.
        Reminders.configure(repository: DossierMDRepository(api: ApiService(tokens: tokens, session: RecoveryURLProtocol.session()), tokens: tokens))
        try tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        let buffered = encodeBufferedDrafts(drafts([sample("2024-03-01T09:00:00Z", 5.6)]))!
        let anchor = encodeQueryAnchor(HKQueryAnchor(fromValue: 42))!
        for state in [CredentialLoadState.unavailable, .locked("pin")] {
            GlucoseObserver.writeBufferFile(Data(buffered.utf8)); defaults.set(anchor, forKey: keys[1])
            for key in keys.dropFirst(2) { defaults.set(1234, forKey: key) }
            if state == .unavailable {
                tokens.beforeCredentialRead = { throw CredentialStorageError() }
            } else {
                tokens.beforeCredentialRead = {}
                tokens.loadFlags()
                let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
                try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress())
                tokens.clearMemory()
            }
            let checked = tokens.loadFlags()
            XCTAssertEqual(checked, state)
            GlucoseObserver.start(credentials: checked)
            GlucoseObserver.start() // The later permission/sign-in entry points check the same state.
            XCTAssertEqual(try? Data(contentsOf: GlucoseObserver.bufferFile), Data(buffered.utf8))
            XCTAssertNil(defaults.object(forKey: keys[0]))
            let values = try GlucoseObserver.bufferFile.resourceValues(forKeys: [.isExcludedFromBackupKey])
            XCTAssertEqual(values.isExcludedFromBackup, true)
            XCTAssertEqual(defaults.data(forKey: keys[1]), anchor)
            for key in keys.dropFirst(2) { XCTAssertEqual(defaults.integer(forKey: key), 1234) }
        }
        // Proven absence still owns signed-out cleanup, even on a Simulator without HealthKit.
        tokens.beforeCredentialRead = {}; tokens.clear()
        GlucoseObserver.start(credentials: tokens.loadFlags())
        for key in keys { XCTAssertNil(defaults.object(forKey: key)) }
        XCTAssertFalse(FileManager.default.fileExists(atPath: GlucoseObserver.bufferFile.path))
    }

    // --- glucoseIngestTarget: the gate ------------------------------------------------------
    //
    // This is the executable form of the app-lock safety claim: a locked or signed-out app holds
    // no usable token, and nothing may be written on its behalf.

    func testNoSessionIngestsNothing() {
        XCTAssertNil(glucoseIngestTarget(hasSession: false, canEdit: true, familyId: "f1", memberId: "m1"))
    }

    func testReadOnlyViewerIngestsNothing() {
        XCTAssertNil(glucoseIngestTarget(hasSession: true, canEdit: false, familyId: "f1", memberId: "m1"))
    }

    func testNeverGuessesAMissingTarget() {
        // A misattributed glucose reading is worse than a dropped one — blanks drop, never default.
        XCTAssertNil(glucoseIngestTarget(hasSession: true, canEdit: true, familyId: nil, memberId: "m1"))
        XCTAssertNil(glucoseIngestTarget(hasSession: true, canEdit: true, familyId: "f1", memberId: nil))
        XCTAssertNil(glucoseIngestTarget(hasSession: true, canEdit: true, familyId: "  ", memberId: "m1"))
        XCTAssertNil(glucoseIngestTarget(hasSession: true, canEdit: true, familyId: "f1", memberId: " "))
    }

    func testResolvesAFullTarget() {
        XCTAssertEqual(
            GlucoseTarget(familyId: "f1", memberId: "m1"),
            glucoseIngestTarget(hasSession: true, canEdit: true, familyId: " f1 ", memberId: " m1 ")
        )
    }

    // --- shouldFlushGlucose: the debounce ---------------------------------------------------

    func testHoldsASmallRecentBatch() {
        let now: Int64 = 1_700_000_000_000
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 3, bufferedSinceMillis: now - 60_000, nowMillis: now))
    }

    func testFlushesOnCount() {
        // The count only decides a buffer with NO clock; with a marker the debounce rules (below).
        let now: Int64 = 1_700_000_000_000
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: GLUCOSE_FLUSH_COUNT, bufferedSinceMillis: nil, nowMillis: now
        ))
    }

    func testAFailedFlushDoesNotRetryOnEveryDelivery() {
        // During an outage the buffer stays at or above the count (it is capped at
        // GLUCOSE_BUFFER_MAX, never drained), so a count branch that skipped the debounce re-POSTed
        // the whole batch on every HealthKit delivery.
        let now: Int64 = 1_700_000_000_000
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 12, bufferedSinceMillis: now - 60_000, nowMillis: now))
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: 12, bufferedSinceMillis: now - GLUCOSE_FLUSH_DEBOUNCE_MS, nowMillis: now
        ))
    }

    func testTheMarkerRestartsAfterAFailedFlush() {
        // The flush was due (old marker); it failed. The marker must restart at the failure, or the
        // very next delivery is instantly due again.
        let failedAt: Int64 = 1_700_000_000_000
        let oldSince = failedAt - 2 * GLUCOSE_FLUSH_DEBOUNCE_MS
        XCTAssertTrue(shouldFlushGlucose(pendingCount: 12, bufferedSinceMillis: oldSince, nowMillis: failedAt))

        let restarted = glucoseMarkerAfterFailedFlush(nowMillis: failedAt)
        XCTAssertEqual(failedAt, restarted)
        XCTAssertFalse(shouldFlushGlucose(
            pendingCount: 13, bufferedSinceMillis: restarted, nowMillis: failedAt + 60_000
        ))
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: 13, bufferedSinceMillis: restarted, nowMillis: failedAt + GLUCOSE_FLUSH_DEBOUNCE_MS
        ))
    }

    func testAMarkerFromTheFutureIsDue() {
        // The wall clock stepped back after the marker was written; waiting for it to catch up would
        // hold the buffer for as long as the error was. More than one debounce ahead = stale = due.
        let now: Int64 = 1_700_000_000_000
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: 2, bufferedSinceMillis: now + GLUCOSE_FLUSH_DEBOUNCE_MS + 1, nowMillis: now
        ))
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: 12, bufferedSinceMillis: now + GLUCOSE_FLUSH_DEBOUNCE_MS + 1, nowMillis: now
        ))
        // A small step back (an NTP nudge) is ordinary and just holds.
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 2, bufferedSinceMillis: now + 60_000, nowMillis: now))
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 12, bufferedSinceMillis: now + 60_000, nowMillis: now))
    }

    func testFlushesOnDebounceMeasuredFromRECEIPTNotTheReadingsOwnTimestamp() {
        // The regression this method exists for. A CGM source re-publishes values that are already
        // minutes old (Libre 2 advances its timestamp every ~5 min while publishing every minute),
        // so an age test against the reading's own time is true on arrival and collapses the batch
        // straight back into one POST per reading. `bufferedSinceMillis` is RECEIPT time, so a
        // batch received just now is held no matter how old the readings inside it are.
        let now: Int64 = 1_700_000_000_000
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 2, bufferedSinceMillis: now, nowMillis: now))
        XCTAssertTrue(shouldFlushGlucose(
            pendingCount: 2, bufferedSinceMillis: now - GLUCOSE_FLUSH_DEBOUNCE_MS, nowMillis: now
        ))
    }

    func testEmptyBufferNeverFlushesAndAnUnknownStartHolds() {
        let now: Int64 = 1_700_000_000_000
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 0, bufferedSinceMillis: now - 86_400_000, nowMillis: now))
        XCTAssertFalse(shouldFlushGlucose(pendingCount: 2, bufferedSinceMillis: nil, nowMillis: now))
    }

    // --- buildHealthDrafts ------------------------------------------------------------------

    func testStampsTheAppleHealthSourceAndOverwrites() {
        let out = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
        XCTAssertEqual(1, out.count)
        XCTAssertEqual("m1", out[0].member_id)
        XCTAssertEqual("blood_glucose", out[0].metric_type)
        XCTAssertEqual(5.6, out[0].value)
        XCTAssertEqual("mmol/L", out[0].unit)
        XCTAssertEqual("health_app", out[0].source)
        // The windowed sync re-reads the last three days and re-posts these same readings; without
        // overwrite the batch endpoint would add a twin of every one of them.
        XCTAssertTrue(out[0].overwrite)
        // A different CGM path may already hold this minute even on the first HealthKit pull.
        XCTAssertTrue(drafts([sample("2024-03-01T09:00:00Z", 5.6, isCgm: true)], overwrite: false)[0].overwrite)
    }

    func testStampsWholeSecondIsoSoOverwriteMatchesTheOtherPath() {
        // overwrite matches on the EXACT timestamp, and both paths now share this one builder — a
        // fractional-second string here would double every reading.
        let whole = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
        XCTAssertEqual("2024-03-01T09:00:00Z", whole[0].measured_at)

        let fractional = drafts([
            HcSample(
                metricType: "blood_glucose",
                value: 5.6,
                unit: "mmol/L",
                measuredAt: isoDate("2024-03-01T09:00:00Z").addingTimeInterval(0.4),
                isCgm: true
            ),
        ])
        XCTAssertFalse(fractional[0].measured_at?.contains(".") ?? true)
    }

    func testCgmGlucoseTruncatesToTheMinuteAndPreservesDistinctWriters() {
        let out = drafts([
            sample("2024-03-01T09:00:37Z", 5.6, origin: "Dexcom", isCgm: true),
            sample("2024-03-01T09:00:45Z", 5.6, origin: "Juggluco", isCgm: true),
        ], overwrite: false)
        XCTAssertEqual(2, out.count)
        XCTAssertEqual(["Dexcom", "Juggluco"], out.map(\.source_app))
        XCTAssertEqual(["2024-03-01T09:00:00Z", "2024-03-01T09:00:00Z"], out.map(\.measured_at))
        XCTAssertEqual([5.6, 5.6], out.map(\.value))
        XCTAssertEqual(["mmol/L", "mmol/L"], out.map(\.unit))
        XCTAssertEqual([true, true], out.map(\.overwrite))
    }

    func testCgmGlucoseDeduplicatesSameWriterRepeatsWithinTheMinute() {
        let out = drafts([
            sample("2024-03-01T09:00:37Z", 5.6, origin: "Dexcom", isCgm: true),
            sample("2024-03-01T09:00:45Z", 5.6, origin: "Dexcom", isCgm: true),
        ], overwrite: false)
        XCTAssertEqual(1, out.count)
        XCTAssertEqual("Dexcom", out[0].source_app)
        XCTAssertEqual("2024-03-01T09:00:00Z", out[0].measured_at)
        XCTAssertEqual(5.6, out[0].value)
        XCTAssertEqual("mmol/L", out[0].unit)
        XCTAssertTrue(out[0].overwrite)
    }

    func testNonCgmGlucoseKeepsSecondsAndOverwritesOnAFirstSync() {
        let out = drafts([sample("2024-03-01T09:00:37Z", 5.6, origin: "Apple Health")], overwrite: false)
        XCTAssertEqual("2024-03-01T09:00:37Z", out[0].measured_at)
        // The background observer may have sent it already, before any windowed sync ran.
        XCTAssertTrue(out[0].overwrite)
    }

    func testNonCgmGlucoseKeepsFractionalSeconds() {
        let out = drafts([HcSample(metricType: "blood_glucose", value: 5.6, unit: "mmol/L",
                                  measuredAt: isoDate("2024-03-01T09:00:37Z").addingTimeInterval(0.123))], overwrite: false)
        XCTAssertEqual("2024-03-01T09:00:37.123Z", out[0].measured_at)
        XCTAssertTrue(out[0].overwrite)
    }

    func testCgmAndFingerstickInTheSameMinuteStaySeparate() {
        let out = drafts([
            sample("2024-03-01T09:00:37Z", 5.6, origin: "Dexcom", isCgm: true),
            sample("2024-03-01T09:00:45Z", 5.6, origin: "Apple Health"),
        ], overwrite: false)
        XCTAssertEqual(["2024-03-01T09:00:00Z", "2024-03-01T09:00:45Z"], out.map(\.measured_at))
        XCTAssertEqual([true, true], out.map(\.overwrite))
    }

    func testCgmBundleSetMatchesAndroid() {
        for bundle in ["com.dexcom.G7", "com.dexcom.g6.region1.mmol", "tk.glucodata",
                       "de.michelinside.glucodatahandler", "com.eveningoutpost.dexdrip"] {
            XCTAssertTrue(isCgmGlucoseOrigin(bundle), bundle)
        }
        for bundle in ["com.apple.health", "com.omronhealthcare.omronconnect", "com.dexcom",
                       "tk.glucodata.other", "com.example.meter"] {
            XCTAssertFalse(isCgmGlucoseOrigin(bundle), bundle)
        }
    }

    func testHealthKitGlucoseMappingKeepsNonCgmPrecisionWithoutMealMetadata() {
        let at = isoDate("2024-03-01T09:00:37Z").addingTimeInterval(0.123)
        let unit = HKUnit.moleUnit(with: .milli, molarMass: HKUnitMolarMassBloodGlucose).unitDivided(by: .liter())
        let quantity = HKQuantity(unit: unit, doubleValue: 5.6)
        let raw = HKQuantitySample(type: HealthKitManager.bloodGlucoseType()!, quantity: quantity,
                                   start: at, end: at)
        let mapped = HealthKitManager.glucoseSample(raw)!
        XCTAssertEqual(at, mapped.measuredAt)
        XCTAssertFalse(mapped.isCgm)
    }

    func testHeartRateKeepsItsTimestampAndFirstSyncInsert() {
        let out = drafts([HcSample(metricType: "heart_rate", value: 75, unit: "bpm",
                                  measuredAt: isoDate("2024-03-01T09:00:37Z"))], overwrite: false)
        XCTAssertEqual("2024-03-01T09:00:37Z", out[0].measured_at)
        XCTAssertFalse(out[0].overwrite)
    }

    func testDexcomBundleVariantsShareTheLabel() {
        XCTAssertEqual("Dexcom", healthConnectAppLabel("com.dexcom.G7"))
        XCTAssertEqual("Dexcom", healthConnectAppLabel("com.dexcom.g6.region1.mmol"))
    }

    func testConflictingDuplicatesReachServerValidationBeforeMerging() {
        let at = isoDate("2024-03-01T09:00:37Z")
        let out = drafts([
            HcSample(metricType: "heart_rate", value: 75, unit: "bpm", measuredAt: at),
            HcSample(metricType: "heart_rate", value: 5, unit: "bpm", measuredAt: at),
        ], overwrite: false)
        XCTAssertEqual([75, 5], out.map(\.value))
        XCTAssertTrue(out.allSatisfy(\.overwrite))
    }

    func testCarriesProvenanceAndCustomMetricThrough() {
        let out = drafts([sample("2024-03-01T09:00:00Z", 5.6, custom: "glucose_x", origin: "Dexcom")])
        XCTAssertEqual("Dexcom", out[0].source_app)
        XCTAssertEqual("glucose_x", out[0].custom_metric)
    }

    func testCapsSourceAppSoOneLongLabelCannotDropTheWholeBatch() {
        // source_app is String(120) server-side, and /measurements/batch validates per row and
        // SKIPS while answering 200 — so an over-long label silently drops every reading in the
        // batch and reports success, after which the caller clears its buffer.
        let out = drafts([sample("2024-03-01T09:00:00Z", 5.6, origin: String(repeating: "x", count: 400))])
        XCTAssertEqual(SOURCE_APP_MAX, out[0].source_app?.count)
    }

    func testEmptyInEmptyOut() {
        XCTAssertEqual(0, drafts([]).count)
    }

    // --- Buffer codec -----------------------------------------------------------------------

    func testBufferedDraftsSurviveTheCodec() {
        let out = drafts([
            sample("2024-03-01T09:00:00Z", 5.6, origin: "Dexcom"),
            sample("2024-03-01T09:01:00Z", 5.8),
        ])
        XCTAssertEqual(out, decodeBufferedDrafts(encodeBufferedDrafts(out)))
    }

    func testBufferIsCappedToTheNewestReadings() {
        let many = (0 ..< (GLUCOSE_BUFFER_MAX + 15)).map {
            sample("2024-03-01T09:00:00Z", Double($0))
        }
        let restored = decodeBufferedDrafts(encodeBufferedDrafts(drafts(many)))
        XCTAssertEqual(GLUCOSE_BUFFER_MAX, restored.count)
        // The OLDEST are the ones dropped.
        XCTAssertEqual(Double(GLUCOSE_BUFFER_MAX + 14), restored.last?.value)
    }

    func testCorruptOrEmptyBufferReadsAsNothingPending() {
        XCTAssertEqual(0, decodeBufferedDrafts(nil).count)
        XCTAssertEqual(0, decodeBufferedDrafts("").count)
        XCTAssertEqual(0, decodeBufferedDrafts("{not json").count)
        XCTAssertNil(encodeBufferedDrafts([]))
    }

    // --- Overlapping deliveries ---------------------------------------------------------------

    private struct PostFailed: Error {}

    /// Runs [body] on an empty buffer, restoring what the simulator held.
    private func withEmptyBuffer(_ body: () async throws -> Void) async rethrows {
        let defaults = UserDefaults.standard
        let sinceKey = "healthkit_glucose_buffer_since"
        let since = defaults.object(forKey: sinceKey)
        let file = try? Data(contentsOf: GlucoseObserver.bufferFile)
        GlucoseObserver.clearBuffer()
        defer {
            GlucoseObserver.clearBuffer()
            if let file { GlucoseObserver.writeBufferFile(file) }
            defaults.set(since, forKey: sinceKey)
        }
        try await body()
    }

    private func pending() -> [MeasurementCreate] {
        decodeBufferedDrafts((try? Data(contentsOf: GlucoseObserver.bufferFile)).map { String(decoding: $0, as: UTF8.self) })
    }

    // TWIN: GlucoseBroadcastReceiverTest / GlucoseBroadcastTest `remainingAfterFlush`.
    func testAReadingDeliveredDuringAnUploadIsStillUploadedAfterwards() async {
        await withEmptyBuffer {
            let t0: Int64 = 1_700_000_000_000
            let due = t0 + GLUCOSE_FLUSH_DEBOUNCE_MS
            let first = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
            let second = drafts([sample("2024-03-01T09:05:00Z", 5.8)])
            let late = drafts([sample("2024-03-01T09:06:00Z", 6.1)])
            var posts: [[MeasurementCreate]] = []

            let held = await GlucoseObserver.bufferAndFlush(first, anchor: nil, now: t0, epoch: GlucoseObserver.bufferEpoch()) { posts.append($0) }
            XCTAssertFalse(held)
            let flushed = await GlucoseObserver.bufferAndFlush(second, anchor: nil, now: due, epoch: GlucoseObserver.bufferEpoch()) { batch in
                posts.append(batch)
                // Another delivery lands while this POST waits: it is held, not a second POST.
                let overlapping = await GlucoseObserver.bufferAndFlush(late, anchor: nil, now: due + 60_000, epoch: GlucoseObserver.bufferEpoch()) {
                    posts.append($0)
                }
                XCTAssertFalse(overlapping)
            }
            XCTAssertTrue(flushed)
            XCTAssertEqual(posts, [first + second])
            XCTAssertEqual(pending(), late, "a reading delivered during the upload was dropped")

            let now = Int64(Date().timeIntervalSince1970 * 1000)
            _ = await GlucoseObserver.bufferAndFlush([], anchor: nil, now: now + GLUCOSE_FLUSH_DEBOUNCE_MS, epoch: GlucoseObserver.bufferEpoch()) {
                posts.append($0)
            }
            XCTAssertEqual(posts.last, late)
            XCTAssertEqual(pending(), [])
        }
    }

    func testAFailedUploadKeepsEveryReadingAndWaitsOneDebounce() async {
        await withEmptyBuffer {
            let t0: Int64 = 1_700_000_000_000
            let due = t0 + GLUCOSE_FLUSH_DEBOUNCE_MS
            let first = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
            let late = drafts([sample("2024-03-01T09:06:00Z", 6.1)])
            _ = await GlucoseObserver.bufferAndFlush(first, anchor: nil, now: t0, epoch: GlucoseObserver.bufferEpoch()) { _ in }
            let failed = await GlucoseObserver.bufferAndFlush([], anchor: nil, now: due, epoch: GlucoseObserver.bufferEpoch()) { _ in
                _ = await GlucoseObserver.bufferAndFlush(late, anchor: nil, now: due + 1, epoch: GlucoseObserver.bufferEpoch()) { _ in XCTFail("sent twice") }
                throw PostFailed()
            }
            XCTAssertFalse(failed)
            XCTAssertEqual(pending(), first + late)
            _ = await GlucoseObserver.bufferAndFlush([], anchor: nil, now: due + 60_000, epoch: GlucoseObserver.bufferEpoch()) { _ in XCTFail("retried too soon") }
            var retried: [MeasurementCreate] = []
            _ = await GlucoseObserver.bufferAndFlush([], anchor: nil, now: due + GLUCOSE_FLUSH_DEBOUNCE_MS, epoch: GlucoseObserver.bufferEpoch()) { retried = $0 }
            XCTAssertEqual(retried, first + late)
        }
    }

    /// A delivery that was still reading HealthKit when the person signed out must not leave their
    /// readings on disk, where the next login's flush would send them.
    func testADeliveryThatOutlivesASignOutWritesNothing() async {
        await withEmptyBuffer {
            let epoch = GlucoseObserver.bufferEpoch()
            GlucoseObserver.clearBuffer()
            let late = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
            let sent = await GlucoseObserver.bufferAndFlush(late, anchor: nil, now: 1_700_000_000_000, epoch: epoch) { _ in
                XCTFail("sent after sign-out")
            }
            XCTAssertFalse(sent)
            XCTAssertFalse(FileManager.default.fileExists(atPath: GlucoseObserver.bufferFile.path))
        }
    }

    func testACorrectedValueAtTheSameTimeIsNotTakenForTheSentOne() {
        let sent = drafts([sample("2024-03-01T09:00:00Z", 5.6)])
        let corrected = drafts([sample("2024-03-01T09:00:00Z", 5.9)])
        XCTAssertEqual(corrected, glucoseRemainingAfterFlush(sent + corrected, sent: sent))
    }

    // --- Anchor codec -----------------------------------------------------------------------

    func testQueryAnchorSurvivesTheUserDefaultsCodec() {
        // The failure mode being guarded is a secure-coding mismatch between archive and
        // unarchive. Equality matters as much as non-nil: an anchor that round-tripped to a
        // DIFFERENT position would silently re-read three days of readings on every delivery.
        let anchor = HKQueryAnchor(fromValue: 42)
        let data = encodeQueryAnchor(anchor)
        XCTAssertNotNil(data)
        XCTAssertEqual(anchor, decodeQueryAnchor(data!))
    }

    func testGarbageAnchorDataDecodesToNilRatherThanThrowing() {
        XCTAssertNil(decodeQueryAnchor(Data([0x00, 0x01, 0x02])))
    }
}
