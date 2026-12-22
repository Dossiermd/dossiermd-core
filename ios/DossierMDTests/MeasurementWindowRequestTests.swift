import XCTest
@testable import DossierMD

/// Actual transport and offline membership.
final class MeasurementWindowRequestTests: XCTestCase {
    func testIncompleteEditableMeasurementDatesHaveNoWindow() {
        let zone = TimeZone(identifier: "Asia/Kathmandu")!
        let dates: [String?] = [nil, "", "2026-10-", "2026-02-30"]
        for date in dates {
            XCTAssertNil(editableMeasurementWindow(TimeRangeSel(preset: "custom", start: date, end: "2026-10-16"), zone: zone))
            XCTAssertNil(editableMeasurementWindow(TimeRangeSel(preset: "custom", start: "2026-10-16", end: date), zone: zone))
        }
        let valid = editableMeasurementWindow(TimeRangeSel(preset: "custom", start: "2026-10-16", end: "2026-10-15"), zone: zone)
        XCTAssertEqual(valid?.start, "2026-10-14T18:15:00Z")
        XCTAssertEqual(valid?.end, "2026-10-16T18:15:00Z")
    }

    private let tokens = TokenStore()
    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
    }
    override func tearDown() { tokens.clear(); AuthStubURLProtocol.reset() }

    func testCalendarReadSummaryAndLimitOnlyProbe() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-16", end: "2026-10-16"), zone: TimeZone(identifier: "Asia/Kathmandu")!)
        _ = try? await api.measurements("f", start: w.start, end: w.end, tz: w.tz)
        _ = try? await api.measurementsSummary("f", start: w.start, end: w.end,
            bands: "3,3.9,10,13.9", threshold_unit: "mmol/L", tz: w.tz)
        _ = try? await api.measurements("f", limit: 1, tz: w.tz)
        let urls = AuthStubURLProtocol.requests.compactMap { $0.url }
        XCTAssertEqual(3, urls.count)
        for url in urls.prefix(2) {
            let q = URLComponents(url: url, resolvingAgainstBaseURL: false)!.queryItems!
            XCTAssertEqual("2026-10-15T18:15:00Z", q.first { $0.name == "start" }?.value)
            XCTAssertEqual("2026-10-16T18:15:00Z", q.first { $0.name == "end" }?.value)
            XCTAssertEqual(w.tz, q.first { $0.name == "tz" }?.value)
        }
        let summary = URLComponents(url: try XCTUnwrap(urls.dropFirst().first), resolvingAgainstBaseURL: false)!.queryItems!
        XCTAssertEqual("3,3.9,10,13.9", summary.first { $0.name == "bands" }?.value)
        XCTAssertEqual("mmol/L", summary.first { $0.name == "threshold_unit" }?.value)
        let probe = URLComponents(url: try XCTUnwrap(urls.last), resolvingAgainstBaseURL: false)!.queryItems!
        XCTAssertFalse(probe.contains { $0.name == "start" || $0.name == "end" })
        XCTAssertEqual(w.tz, probe.first { $0.name == "tz" }?.value)
    }

    func testDashboardNinetyDaysUseExactAccountWindowAndOnlyWholeUtcBuckets() async throws {
        let w = measurementFetchBounds(TimeRangeSel(preset: "90d"), zone: TimeZone(identifier: "Asia/Kathmandu")!, now: measurementInstant("2026-10-16T12:00:00Z")!)
        XCTAssertEqual("2026-07-18T18:15:00Z", w.start)
        XCTAssertEqual("2026-10-16T18:15:00Z", w.end)
        XCTAssertNil(measurementBucketBounds(w))
        let utc = measurementFetchBounds(TimeRangeSel(preset: "90d"), zone: TimeZone(secondsFromGMT: 0)!, now: measurementInstant("2026-10-16T12:00:00Z")!)
        XCTAssertEqual("2026-07-19", measurementBucketBounds(utc)?.start)
        let exact = try measurementRequestBounds(start: "2026-10-16T12:00:00.123456Z", end: "2026-10-16T12:30:00.654321Z", tz: "Asia/Kathmandu")
        XCTAssertEqual("2026-10-16T12:00:00.123456Z", exact.start)
        XCTAssertEqual("2026-10-16T12:30:00.654321Z", exact.end)
    }

    func testDenseDstChartAndSparseExclusiveLabel() {
        let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-12", end: "2026-10-25"), zone: TimeZone(identifier: "Europe/London")!)
        let first = Int64(measurementInstant("2026-10-11T23:05:00Z")!.timeIntervalSince1970 * 1000)
        let last = Int64(measurementInstant("2026-10-25T23:30:00Z")!.timeIntervalSince1970 * 1000)
        let domain = ChartDomain(startMs: Int64(w.startInstant.timeIntervalSince1970 * 1000), endMs: Int64(w.endExclusiveInstant.timeIntervalSince1970 * 1000))
        let dense = chartWindow(first, last, 5, TimeRangeSel(preset: "14d"), nil, domain, measurementWindow: w)
        // Twin of web MeasurementChart: max(window start, first reading), never the empty floor.
        XCTAssertEqual(first, dense.winMin)
        XCTAssertEqual(last, dense.winMax)
        let sparse = chartWindow(first, last, 2, TimeRangeSel(preset: "14d"), nil, domain, measurementWindow: w)
        XCTAssertEqual(domain.endMs - 1, sparse.labelMax)
        // A dense custom window follows its readings too (Android MeasurementWindowRequestTest).
        let k = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-02", end: "2026-10-16"), zone: TimeZone(identifier: "Asia/Kathmandu")!)
        let kStart = Int64(k.startInstant.timeIntervalSince1970 * 1000)
        let kEnd = Int64(k.endExclusiveInstant.timeIntervalSince1970 * 1000)
        let kFirst = kStart + 3 * 86_400_000
        let kLast = kEnd - 2 * 86_400_000
        let custom = chartWindow(kFirst, kLast, 5, TimeRangeSel(preset: "custom", start: "2026-10-02", end: "2026-10-16"), nil,
                                 ChartDomain(startMs: kStart, endMs: kEnd), measurementWindow: k)
        XCTAssertEqual(kFirst, custom.winMin)
        XCTAssertEqual(kLast, custom.winMax)
        XCTAssertEqual(kLast, custom.labelMax)
    }

    func testReportWindowMetadataRemainsOptional() throws {
        let old = Data(#"{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z","expires_at":"2026-10-17T10:00:00Z"}"#.utf8)
        XCTAssertNil(try JSONDecoder().decode(ReportOut.self, from: old).measurement_window)
        let data = Data(#"{"start":"2026-10-09T11:00:00Z","end_exclusive":"2026-10-16T10:00:00Z","tz":"Pacific/Auckland","assumed_utc":false}"#.utf8)
        XCTAssertEqual("Pacific/Auckland", try JSONDecoder().decode(MeasurementWindowOut.self, from: data).tz)
        let combined = Data(#"{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z","expires_at":"2026-10-17T10:00:00Z","measurement_excluded_unconvertible":2,"measurement_unavailable_reason":"no_convertible_values","measurement_window":{"start":"2026-10-15T18:15:00Z","end_exclusive":"2026-10-16T18:15:00Z","tz":"Asia/Kathmandu","assumed_utc":false}}"#.utf8)
        let report = try JSONDecoder().decode(ReportOut.self, from: combined)
        XCTAssertEqual(2, report.measurement_excluded_unconvertible)
        XCTAssertEqual("no_convertible_values", report.measurement_unavailable_reason)
        XCTAssertEqual("Asia/Kathmandu", report.measurement_window?.tz)
    }

    func testWindowRefusalSettlesAsReadFailureWithoutEndingTheSession() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: #"{"detail":{"code":"measurement_window_invalid","message":"Choose valid measurement dates and a time zone."}}"#) }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let state = await LoadState<[MeasurementOut]>.bounded { try await api.measurements("f", limit: 1) }
        XCTAssertNotNil(state?.error, "422 must render the existing read-failure state")
        XCTAssertNil(state?.value)
        XCTAssertEqual("access", tokens.accessToken())
        XCTAssertEqual("refresh", tokens.refreshToken())
    }

    func testUnreadableBoundsFailTheReadInsteadOfTrapping() async throws {
        for bad in ["2026-10-16T01:00:00", "2026-10-16T01:00:00+0000", "2026-02-30"] {
            XCTAssertThrowsError(try measurementRequestBounds(start: bad, end: "2026-10-16T08:00:00Z"))
        }
        XCTAssertThrowsError(try measurementRequestBounds(tz: "Not/AZone"))
        XCTAssertNil(measurementExclusiveEnd("2026-10-16T01:00:00"))
        // A legacy naive sleep span read back from a decrypted night (SleepScreen's overnight
        // reads): the read settles as a failure, nothing is sent and the session is intact.
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let state = await LoadState<[MeasurementOut]>.bounded {
            try await api.measurements("f", memberId: "m", metricType: "heart_rate",
                                       start: "2026-10-15T23:00:00", end: "2026-10-16T07:00:00")
        }
        XCTAssertNotNil(state?.error)
        XCTAssertNil(state?.value)
        XCTAssertTrue(AuthStubURLProtocol.requests.isEmpty)
        XCTAssertEqual("access", tokens.accessToken())
    }

    func testClosedHubBoundaryAdapterKeepsItsLastMicrosecond() {
        XCTAssertEqual("1969-12-31T23:59:59.123457Z", measurementExclusiveEnd("1969-12-31T23:59:59.123456Z"))
        XCTAssertEqual("2026-10-26T00:00:00Z", measurementExclusiveEnd("2026-10-25T23:59:59.999999Z"))
        XCTAssertEqual("2026-10-25T12:00:00.123457Z", measurementExclusiveEnd("2026-10-25T12:00:00.123456Z"))
    }

    func testOfflineMembershipAndReadRefusal() {
        let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-25", end: "2026-10-25"), zone: TimeZone(identifier: "Europe/London")!)
        for at in ["2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00Z", "2026-10-25T23:59:59.999999Z"] {
            XCTAssertTrue(inMeasurementWindow(at, w.start, w.end))
        }
        XCTAssertFalse(inMeasurementWindow(w.end, w.start, w.end))
        let error = ApiError.http(status: 422, body: "{\"detail\":{\"code\":\"measurement_window_invalid\"}}", contentType: "application/json")
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        XCTAssertFalse(OfflinePolicy.isUnreachable(error))
    }
}
