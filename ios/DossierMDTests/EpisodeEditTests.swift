import XCTest
@testable import DossierMD

/// Typed durations and what an edit sends. TWIN: web lib/episodes.test.ts and Android
/// EpisodeEditTest.kt, the same cases.
@MainActor final class EpisodeEditTests: XCTestCase {
    private var previousZone: String?

    override func setUp() async throws {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "Europe/Athens"
    }
    override func tearDown() async throws { DateFormatPrefs.timeZone = previousZone }

    private func episode(_ started: String, _ ended: String? = nil, kind: String = "migraine", notes: String? = nil,
                         fields: [String: String]? = nil) -> EpisodeOut {
        EpisodeOut(id: "e", member_id: "m", started_at: started, ended_at: ended, kind: kind, severity: 5, notes: notes, fields: fields)
    }
    /// 23:30:20 on 7 September in Athens, for two hours.
    private func stored(_ fields: [String: String]? = ["supplement_id": "s1", "aura": "yes"]) -> EpisodeOut {
        episode("2026-09-07T20:30:20Z", "2026-09-07T22:30:20Z", notes: "Bad", fields: fields)
    }
    /// The changes, with instants in one spelling.
    private func changed(_ e: EpisodeOut? = nil, _ change: (inout EpisodeDraft) -> Void = { _ in }) -> [String: JSONValue] {
        let e = e ?? stored()
        var draft = episodeDraft(e)
        change(&draft)
        let iso = ISO8601DateFormatter()
        return episodeChanges(e, draft).mapValues { value in
            guard case let .string(text) = value, let millis = isoMillis(text) else { return value }
            return .string(iso.string(from: Date(timeIntervalSince1970: Double(millis) / 1000)))
        }
    }

    func testTypedDurationsAreWholeMinutesUpToThirtyDays() {
        XCTAssertEqual(episodeMinutes("20", "minutes"), 20)
        XCTAssertEqual(episodeMinutes("6,2", "hours"), 372)
        XCTAssertEqual(episodeMinutes("720", "hours"), 43_200)
        for (raw, unit) in [("720.1", "hours"), ("1000000000000", "hours"), ("9999999999999999999999", "hours"), ("43201", "minutes")] {
            XCTAssertNil(episodeMinutes(raw, unit), raw)
            XCTAssertEqual(episodeDurationError(raw, unit), "Enter 720 hours (30 days) or less.")
        }
        for raw in ["0", "0.1", "-5", "1e3", "abc"] {
            XCTAssertNil(episodeMinutes(raw, "minutes"), raw)
            XCTAssertEqual(episodeDurationError(raw, "minutes"), "Enter a positive duration.")
        }
        XCTAssertNil(episodeDurationError("", "hours"))
        XCTAssertNil(episodeDurationError("20", "minutes"))
    }

    func testADraftShowsWholeHoursAsHoursAndAnythingElseAsMinutes() {
        XCTAssertEqual(episodeDraft(stored()), EpisodeDraft(kind: "migraine", date: "2026-09-07", time: "23:30", ongoing: false,
            duration: "2", unit: "hours", severity: 5, notes: "Bad", aura: true))
        let uneven = episodeDraft(episode("2026-09-07T20:00:00Z", "2026-09-07T21:30:00Z"))
        XCTAssertEqual(uneven.duration, "90")
        XCTAssertEqual(uneven.unit, "minutes")
        XCTAssertTrue(episodeDraft(episode("2026-09-07T20:00:00Z")).ongoing)
    }

    func testAValuePutBackAfterASaveWithoutAnAnswerIsSentAsItWas() {
        let e = stored()
        XCTAssertEqual(episodeResend(e, [], [:]), [:])
        XCTAssertEqual(episodeResend(e, ["severity", "ended_at", "notes"], ["notes": .string("New")]),
            ["severity": .number(5), "ended_at": .string("2026-09-07T22:30:20Z"), "notes": .string("New")])
    }

    func testAnEditSendsOnlyWhatChanged() {
        XCTAssertEqual(changed(), [:])
        XCTAssertEqual(changed { $0.severity = nil; $0.notes = " " }, ["severity": .null, "notes": .null])
        XCTAssertEqual(changed { $0.duration = "120"; $0.unit = "minutes" }, [:])
        XCTAssertEqual(changed { $0.kind = "headache" }, ["kind": .string("headache")])
        XCTAssertEqual(changed { $0.duration = "20"; $0.unit = "minutes" }, ["ended_at": .string("2026-09-07T20:50:20Z")])
        XCTAssertEqual(changed { $0.time = "22:00" },
            ["started_at": .string("2026-09-07T19:00:00Z"), "ended_at": .string("2026-09-07T21:00:00Z")])
        XCTAssertEqual(changed { $0.ongoing = true }, ["ended_at": .null])
        XCTAssertEqual(changed(episode("2026-09-07T20:00:00Z")) { $0.ongoing = false; $0.duration = "1"; $0.unit = "hours" },
            ["ended_at": .string("2026-09-07T21:00:00Z")])
    }

    func testAnEditKeepsTheFieldsItDoesNotKnow() {
        let linked = JSONValue.object(["supplement_id": .string("s1")])
        XCTAssertEqual(changed { $0.aura = false }, ["fields": linked])
        XCTAssertEqual(changed { $0.kind = "flu" }, ["kind": .string("flu"), "fields": linked])
        XCTAssertEqual(changed(stored(["supplement_id": "s1"])) { $0.aura = true },
            ["fields": .object(["supplement_id": .string("s1"), "aura": .string("yes")])])
        XCTAssertEqual(changed(stored(["aura": "yes"])) { $0.aura = false }, ["fields": .null])
    }

    func testAClearedValueReachesTheServerAsNull() throws {
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(changed { $0.notes = "" })) as? [String: Any]
        XCTAssertEqual(body?.count, 1)
        XCTAssertTrue(body?["notes"] is NSNull)
    }

    func testAStoredLengthLongerThanCanBeTypedStays() {
        let long = episode("2026-01-01T00:00:00Z", "2026-03-02T00:00:00Z")
        XCTAssertTrue(keepsEpisodeLength(long, episodeDraft(long)))
        var longer = episodeDraft(long)
        longer.duration = "721"
        XCTAssertFalse(keepsEpisodeLength(long, longer))
        XCTAssertEqual(changed(long) { $0.notes = "x" }, ["notes": .string("x")])
    }

    func testGlucoseIsLookedForAnHourAroundTheEpisodeOrToNow() throws {
        let around = episodeSurroundings(stored())
        XCTAssertEqual(around.start, isoMillis("2026-09-07T19:30:20Z"))
        XCTAssertEqual(around.end, isoMillis("2026-09-07T23:30:20Z"))
        let now = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-09-07T20:10:00Z"))
        XCTAssertEqual(episodeSurroundings(episode("2026-09-07T20:00:00Z"), now: now).end, isoMillis("2026-09-07T20:10:00Z"))
    }

    func testAListedKindIsStoredAsItsOwnValue() {
        XCTAssertEqual(episodeKindValue("ibd flare "), "ibd_flare")
        XCTAssertEqual(episodeKindValue("Cluster  headache"), "cluster_headache")
    }

    func testMonthsShowTheYearWhereItBeginsAndSpeakEveryYear() {
        XCTAssertEqual(["2026-12", "2027-01"].map(episodeMonthLabel), ["Dec", "Jan 2027"])
        XCTAssertEqual(episodeMonthsSpoken([("2026-05", 0), ("2026-06", 1)]), "May 2026: 0 episodes, Jun 2026: 1 episode")
    }

    func testAReadingCountsOnTheAccountsDayLikeAnEpisode() {
        func at(_ time: String, _ value: Double) -> MeasurementOut {
            MeasurementOut(id: time, member_id: "m", metric_type: "heart_rate", unit: "bpm", measured_at: time, value: value)
        }
        let series = [at("2026-06-30T21:30:00Z", 60), at("2026-07-01T04:30:00Z", 80)]
        // 23:30 ahead of UTC, and 00:30 behind it.
        for zone in ["Europe/Berlin", "America/New_York"] {
            DateFormatPrefs.timeZone = zone
            XCTAssertEqual(dailySeriesMap(series, false), ["2026-06-30": 60, "2026-07-01": 80], zone)
        }
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        XCTAssertEqual(dailySeriesMap(series, false), ["2026-06-30": 70])
    }

    func testMetricsWithTooManyReadingsAreNamed() {
        XCTAssertEqual(tooManyReadings(["steps", "hrv", "other:mood"]), "Steps, HRV (RMSSD) and Mood had too many readings to include in this analysis.")
        XCTAssertEqual(tooManyReadings(["steps"]), "Steps had too many readings to include in this analysis.")
        XCTAssertNil(tooManyReadings([]))
    }
}
