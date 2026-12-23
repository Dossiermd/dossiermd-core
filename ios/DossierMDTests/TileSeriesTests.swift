import CryptoKit
import XCTest
@testable import DossierMD

/// The rule vectors are shared with web `tileSeries.test.ts` and Android `TileSeriesTest.kt`.
final class TileSeriesTests: XCTestCase {
    private let covered = RollupCoverage(complete: true)

    private func bucket(_ day: String, _ metric: String = "blood_glucose", custom: String? = nil, mean: Double? = 6.0,
                        total: Double? = 1728.0, unit: String? = "mmol/L", count: Int = 288, nTotal: Int? = nil,
                        excluded: Int = 0, unavailable: String? = nil, mixed: Bool = false) throws -> MeasurementDailyOut {
        var json: [String: Any] = ["member_id": "m", "metric_type": metric, "day": day, "grain": "day", "hour": -1,
                                   "count": count, "n_total": nTotal ?? count, "excluded_unconvertible": excluded, "mixed_units": mixed]
        json["custom_metric"] = custom; json["unit"] = unit; json["total"] = total; json["unavailable_reason"] = unavailable
        for key in ["mean", "min", "max"] { json[key] = mean }
        return try JSONDecoder().decode(MeasurementDailyOut.self, from: JSONSerialization.data(withJSONObject: json))
    }

    private func reading(_ metric: String = "blood_glucose", _ value: Double = 6.2, _ unit: String = "mmol/L",
                         custom: String? = nil, at: String = "2026-11-05T08:00:00Z") -> MeasurementOut {
        testReading(metric, unit, value, at: at, member: "m", custom: custom)
    }

    func testTheWindowIsTheRawReadsNinetyDaysAsUtcDates() throws {
        let window = tileFetchWindow(try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-05T23:30:00-05:00")))
        XCTAssertEqual("2026-08-08", window.start)
        XCTAssertEqual("2026-11-06", window.end)
    }

    func testALineIsOnePointADayOfItsOwnSeriesOldestFirst() throws {
        let days = [try bucket("2026-11-05", mean: 7), try bucket("2026-11-05", "weight", mean: 70, unit: "kg"), try bucket("2026-11-04")]
        XCTAssertEqual([6, 7], bucketTileLine(days, reading(), nil).values)
    }

    func testACumulativeLineIsDailyTotals() throws {
        let days = [try bucket("2026-11-04", "steps", mean: 100, total: 8000, unit: "steps"),
                    try bucket("2026-11-05", "steps", mean: 120, total: 9000, unit: "steps")]
        XCTAssertEqual([8000, 9000], bucketTileLine(days, reading("steps", 1, "steps"), nil).values)
    }

    func testEachPointIsConvertedOnce() throws {
        let line = bucketTileLine([try bucket("2026-11-04", mean: 10, total: 2880)], reading(), "mg/dL")
        XCTAssertEqual(180.16, try XCTUnwrap(line.values.first), accuracy: 0.05)
    }

    func testCountsCoverTheWholeWindow() throws {
        let line = bucketTileLine([try bucket("2026-08-20", nTotal: 10, excluded: 2), try bucket("2026-11-05", nTotal: 5)], reading(), nil)
        XCTAssertEqual([15, 2], [line.count, line.excluded])
    }

    func testAnExclusionOnlyDayIsNoPoint() throws {
        let empty = try bucket("2026-11-04", mean: nil, total: nil, unit: nil, count: 0, nTotal: 3, excluded: 3, unavailable: "no_convertible_values")
        let line = bucketTileLine([empty, try bucket("2026-11-05", mean: 7)], reading(), nil)
        XCTAssertEqual([7], line.values)
        XCTAssertEqual(3, line.excluded)
    }

    func testCustomScalesAndLegacySpellingsStayApart() throws {
        let hrv = [try bucket("2026-11-04", "other", custom: "hrv", mean: 40, unit: "ms"), try bucket("2026-11-05", "hrv", mean: 44, unit: "ms")]
        XCTAssertEqual([40], bucketTileLine(hrv, reading("other", 40, "ms", custom: "hrv"), nil).values)
        let mood = [try bucket("2026-11-04", "other", custom: "mood", mean: 7, unit: "/10"), try bucket("2026-11-05", "other", custom: "mood", mean: 70, unit: "%")]
        XCTAssertEqual([7], bucketTileLine(mood, reading("other", 7, "/10", custom: "mood"), nil).values)
    }

    func testBucketsDrawOnlyWhenWholeAndInOneUnit() throws {
        let days = [try bucket("2026-11-05")]
        XCTAssertTrue(tileBucketsDraw(covered, days))
        XCTAssertFalse(tileBucketsDraw(RollupCoverage(complete: false), days))
        XCTAssertFalse(tileBucketsDraw(RollupCoverage(complete: true, rebuilding: true), days))
        XCTAssertFalse(tileBucketsDraw(RollupCoverage(complete: true, truncated: true), days))
        XCTAssertFalse(tileBucketsDraw(covered, days + [try bucket("2026-11-03", mixed: true)]))
        XCTAssertFalse(tileBucketsDraw(nil, days))
    }

    func testASeriesTheIndexHoldsWholeIsDrawnFromItsReadings() throws {
        let rows = [reading(at: "2026-11-04T08:00:00Z"), reading()]
        XCTAssertNil(lineDays(rows, nil))
        XCTAssertNil(lineDays(rows, [try bucket("2026-11-04", count: 1), try bucket("2026-11-05", count: 1)]))
        XCTAssertEqual(1, lineDays(rows, [try bucket("2026-11-05")])?.count)
        XCTAssertEqual([], lineDays(rows, []))
    }

    func testOnlyAWindowInsideTheIndexIsReadFromIt() {
        XCTAssertTrue(indexHolds(measurementFetchBounds(TimeRangeSel(preset: "14d"))))
        XCTAssertTrue(indexHolds(measurementFetchBounds(TimeRangeSel(preset: "90d"))))
        XCTAssertFalse(indexHolds(measurementFetchBounds(TimeRangeSel(preset: "1y"))))
        XCTAssertFalse(indexHolds(measurementFetchBounds(TimeRangeSel(preset: "all"))))
        XCTAssertFalse(indexHolds(measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2020-01-01", end: "2020-01-31"))))
    }

    // MARK: - The person page's one read, and the reads behind it

    private var tmp: URL!
    private var vault: OfflineVault!
    private let key = SymmetricKey(data: Data(repeating: 7, count: 32))

    override func setUp() async throws {
        try await super.setUp()
        AuthStubURLProtocol.reset()
        tmp = FileManager.default.temporaryDirectory.appendingPathComponent("tile-series-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        vault = OfflineVault(baseDir: tmp) { [key] in key }
        vault.setActiveScope("user-1", "family-1")
        await MainActor.run { OfflineState.shared.markOnline() }
    }
    override func tearDown() async throws {
        AuthStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        try? FileManager.default.removeItem(at: tmp)
        try await super.tearDown()
    }

    private func json<T: Encodable>(_ value: T) throws -> String { String(decoding: try JSONEncoder().encode(value), as: UTF8.self) }
    private func index(_ complete: Bool, _ rows: [MeasurementOut]) throws -> String {
        try json(MeasurementIndexOut(complete: complete, readings: rows))
    }
    private func daily(_ coverage: String = #"{"complete":true}"#) throws -> String {
        "{\"coverage\":\(coverage),\"days\":\(try json([try bucket("2026-11-05")]))}"
    }

    private func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        return URLSession(configuration: config)
    }
    private func respond(_ replies: [String: (Int, String)]) {
        AuthStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let reply = replies.first { path.hasSuffix($0.key) }?.value ?? (404, #"{"detail":"no route"}"#)
            return AuthStubURLProtocol.Reply(status: reply.0, contentType: "application/json", body: reply.1)
        }
    }
    private func read() async throws -> PersonReadings {
        let tokens = TokenStore()
        return try await DossierMDRepository(api: ApiService(tokens: tokens, session: session()), tokens: tokens).personReadings("f", "m")
    }
    private func vaultedApi() -> OfflineFallbackApi {
        OfflineFallbackApi(tokens: TokenStore(), session: session(), vault: vault)
    }
    private let rawPath = "/measurements", indexPath = "/measurements/index", dailyPath = "/measurements/daily"
    private let tooLarge = (422, #"{"detail":{"code":"raw_window_too_large"}}"#)

    func testASmallHistoryIsOneRead() async throws {
        respond([indexPath: (200, try index(true, [reading()]))])
        let got = try await read()
        XCTAssertEqual(PersonReadings(readings: [reading()]), got)
        XCTAssertEqual(1, AuthStubURLProtocol.requests.count)
    }

    func testADenseHistoryIsNeverReadInFull() async throws {
        respond([indexPath: (200, try index(false, [reading()])), dailyPath: (200, try daily())])
        let got = try await read()
        XCTAssertEqual([reading()], got.readings)
        XCTAssertEqual([288], got.days?.map { $0.count })
        XCTAssertEqual(0, AuthStubURLProtocol.count(pathSuffix: rawPath))
    }

    func testBucketsThatCannotDrawLeaveTheRawRead() async throws {
        let whole = [reading(at: "2026-11-04T08:00:00Z"), reading()]
        respond([indexPath: (200, try index(false, [reading()])),
                 dailyPath: (200, try daily(#"{"complete":true,"rebuilding":true}"#)), rawPath: (200, try json(whole))])
        let got = try await read()
        XCTAssertEqual(PersonReadings(readings: whole), got)
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: rawPath))
    }

    func testWithoutBucketsOrTheRawWindowTheLatestFiguresStay() async throws {
        respond([indexPath: (200, try index(false, [reading()])), dailyPath: (500, "{}"), rawPath: tooLarge])
        let got = try await read()
        XCTAssertEqual(PersonReadings(readings: [reading()], days: []), got)
    }

    func testARefusalOfTheRawWindowIsNotHidden() async throws {
        respond([indexPath: (200, try index(false, [reading()])), dailyPath: (500, "{}"), rawPath: (403, #"{"detail":"no"}"#)])
        do {
            _ = try await read()
            XCTFail("expected the refusal")
        } catch { XCTAssertEqual(403, (error as? ApiError)?.status) }
    }

    func testDayTotalsAreDrawnByTheHourAndNeverAddedTogether() throws {
        let zone = try XCTUnwrap(TimeZone(identifier: "Pacific/Auckland"))
        let now = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-06T02:00:00Z")) // 15:00 on 6 Nov
        let dates = try ["2026-11-05", "2026-11-06"].map { day in
            let point = try XCTUnwrap(cardBucketPoint(try bucket(day, "steps", unit: "steps"), cumulative: true, zone: zone, now: now))
            return isoDate(try XCTUnwrap(ISO8601DateFormatter().date(from: point.measured_at)), in: zone)
        }
        XCTAssertEqual(["2026-11-05", "2026-11-06"], dates)
        // 20:00 on 5 Nov in New York: tomorrow's UTC bucket holds this evening.
        let evening = try XCTUnwrap(cardBucketPoint(try bucket("2026-11-06", "steps", unit: "steps"), cumulative: true,
            zone: try XCTUnwrap(TimeZone(identifier: "America/New_York")), now: try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-06T01:00:00Z"))))
        XCTAssertEqual("2026-11-05T17:00:00Z", evening.measured_at)
        // An old day keeps its own time.
        XCTAssertEqual("2024-06-05T12:00:00Z", cardBucketPoint(try bucket("2024-06-05"), cumulative: false, zone: zone, now: now)?.measured_at)
        let year = measurementFetchBounds(TimeRangeSel(preset: "1y"), zone: zone, now: now)
        XCTAssertEqual(90, cardHourWindow(year, cumulative: true)?.calendarDays)
        XCTAssertNil(cardHourWindow(year, cumulative: false))
        let fortnight = measurementFetchBounds(TimeRangeSel(preset: "14d"), zone: zone, now: now)
        XCTAssertEqual(14, cardHourWindow(fortnight, cumulative: false)?.calendarDays)
    }

    func testAShortWindowOfADenseSeriesIsReadByTheHour() async throws {
        let window = measurementFetchBounds(TimeRangeSel(preset: "14d"), zone: TimeZone(identifier: "UTC")!,
                                            now: try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-05T09:00:00Z")))
        let hour = #"{"member_id":"m","metric_type":"blood_glucose","day":"2026-11-05","grain":"hour","hour":8,"count":12,"n_total":12,"mean":6,"min":5,"max":7,"total":72,"unit":"mmol/L"}"#
        respond([dailyPath: (200, #"{"coverage":{"complete":true},"days":[\#(hour)]}"#)])
        let drawn = try await hourBuckets(vaultedApi(), "family-1", reading(), window)
        XCTAssertEqual([8], drawn?.map(\.hour))
        respond([dailyPath: (200, #"{"coverage":{"complete":false},"days":[\#(hour)]}"#)])
        let unbuilt = try await hourBuckets(vaultedApi(), "family-1", reading(), window)
        XCTAssertNil(unbuilt)
    }

    func testAFewReadingsAreDrawnAsReadings() async throws {
        let now = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-05T09:00:00Z"))
        let window = measurementFetchBounds(TimeRangeSel(preset: "14d"), zone: TimeZone(identifier: "UTC")!, now: now)
        let rows = [reading(at: "2026-11-04T08:00:00Z"), reading()]
        respond([rawPath: (200, try json(rows))])
        let line = try await cardLine(vaultedApi(), "family-1", reading(), [try bucket("2026-11-05", count: 30)], window, cumulative: false, now: now)
        XCTAssertEqual(rows, line.readings)
        XCTAssertNil(line.hours)
        XCTAssertEqual(1, AuthStubURLProtocol.requests.count)
        // A window older than the card's days is counted by the hour first; unread, those days never stand for it.
        let old = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-06-01", end: "2026-08-09"), zone: TimeZone(identifier: "UTC")!, now: now)
        let unread = try? await cardLine(vaultedApi(), "family-1", reading(), [try bucket("2026-08-09", count: 30)], old, cumulative: false, now: now)
        XCTAssertNil(unread)
        XCTAssertFalse(AuthStubURLProtocol.requests.dropFirst().contains { $0.url?.path.hasSuffix(rawPath) == true })
        // An unreadable reading is an answer, not a reason to draw the buckets.
        respond([rawPath: (409, #"{"detail":{"code":"measurement_data_unreadable"}}"#)])
        do {
            _ = try await cardLine(vaultedApi(), "family-1", reading(), [try bucket("2026-11-05", count: 30)], window, cumulative: false, now: now)
            XCTFail("the refusal was drawn over")
        } catch { XCTAssertEqual(409, (error as? ApiError)?.status) }
    }

    func testTheNewestDayStaysOnTheChartWhereItsUtcMiddayIsTomorrow() throws {
        for (zoneId, at) in [("America/New_York", "2026-11-06T01:00:00Z"), // 20:00 the evening before
                             ("Pacific/Auckland", "2026-11-06T02:00:00Z")] { // 15:00 the same day
            let zone = try XCTUnwrap(TimeZone(identifier: zoneId))
            let now = try XCTUnwrap(ISO8601DateFormatter().date(from: at))
            let shown = measurementFetchBounds(TimeRangeSel(preset: "14d"), zone: zone, now: now)
            let day = try bucket("2026-11-06")
            let plain = try XCTUnwrap(bucketToPoint(day))
            let kept = try XCTUnwrap(bucketToPoint(day, within: cardBucketWindow(zone: zone, now: now)))
            XCTAssertFalse(measurementContains(plain.measured_at, shown), zoneId)
            XCTAssertTrue(measurementContains(kept.measured_at, shown), zoneId)
        }
    }

    func testTheIndexFallsBackWhereTheServerCannotGiveIt() async throws {
        let rows = (200, try json([reading()]))
        respond([indexPath: (503, #"{"detail":{"code":"security_store_unavailable"}}"#), rawPath: rows])
        let thinned = try await vaultedApi().measurementIndex("family-1", memberId: "m")
        XCTAssertEqual(MeasurementIndexOut(complete: false, readings: [reading()]), thinned)
        // A server from before the index existed.
        respond([indexPath: (405, #"{"detail":"Method Not Allowed"}"#), rawPath: rows])
        let older = try await vaultedApi().measurementIndex("family-1", memberId: "m")
        XCTAssertEqual(thinned, older)
        respond([indexPath: tooLarge, rawPath: rows])
        // The person page cannot name the other series then, so it says the read failed.
        do {
            _ = try await read()
            XCTFail("expected the refusal")
        } catch { XCTAssertTrue(isRawWindowRefusal(error)) }
    }

    func testOfflineTheSavedReadingsAreTheWholeIndexOfThatPerson() async throws {
        let other = testReading("weight", "kg", 70, member: "someone-else")
        vault.write("user-1", "family-1", VaultDatasets.MEASUREMENTS, try json([reading(), other]))
        AuthStubURLProtocol.respond { _ in AuthStubURLProtocol.Reply(status: 0, contentType: nil, body: "", error: URLError(.notConnectedToInternet)) }
        let got = try await vaultedApi().measurementIndex("family-1", memberId: "m")
        XCTAssertEqual(MeasurementIndexOut(complete: true, readings: [reading()]), got)
    }
}
