import XCTest
@testable import DossierMD

/// TWIN: Android data/MeasurementCanonicalContractTest.kt and web measurementCanonicalContract.test.ts.
final class MeasurementCanonicalContractTests: XCTestCase {
    private let old = #"{"id":"m","member_id":"p","metric_type":"blood_glucose","value":90.091,"unit":"mg/dL","measured_at":"2026-10-16T08:15:00Z","source":"device"}"#

    func testOldVaultResponseHasNullCanonicalFields() throws {
        let out = try JSONDecoder().decode(MeasurementOut.self, from: Data(old.utf8))
        XCTAssertNil(out.canonical_value)
        XCTAssertNil(out.canonical_value2)
        XCTAssertNil(out.canonical_unit)
        XCTAssertNil(out.canonical_status)
        XCTAssertNil(out.canonical_version)
        XCTAssertEqual(out.value, 90.091)
        XCTAssertEqual(out.unit, "mg/dL")
    }

    func testNewResponsePreservesBothRepresentationsAndUnknownStatus() throws {
        for status in ["ready", "future_status"] {
            let json = String(old.dropLast()) + #", "canonical_value":5.0,"canonical_value2":null,"canonical_unit":"mmol/L","canonical_status":""# + status + #"","canonical_version":1}"#
            let out = try JSONDecoder().decode(MeasurementOut.self, from: Data(json.utf8))
            XCTAssertEqual(out.value, 90.091)
            XCTAssertEqual(out.unit, "mg/dL")
            XCTAssertEqual(out.canonical_value, 5)
            XCTAssertNil(out.canonical_value2)
            XCTAssertEqual(out.canonical_unit, "mmol/L")
            XCTAssertEqual(out.canonical_status, status)
            XCTAssertEqual(out.canonical_version, 1)
        }
    }

    func testCreateAndUpdateEncodingNeverCopiesCanonicalOutput() throws {
        let cached = Data((String(old.dropLast()) + #", "canonical_value":999,"canonical_status":"ready"}"#).utf8)
        let create = try JSONDecoder().decode(MeasurementCreate.self, from: cached)
        let update = try JSONDecoder().decode(MeasurementUpdate.self, from: cached)
        XCTAssertEqual(create.value, 90.091)
        XCTAssertEqual(create.unit, "mg/dL")
        XCTAssertEqual(update.value, 90.091)
        XCTAssertEqual(update.unit, "mg/dL")
        for data in [try JSONEncoder().encode(create), try JSONEncoder().encode(update)] {
            let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            XCTAssertFalse(object.keys.contains { $0.hasPrefix("canonical_") })
        }
    }

    func testLegacySummarySubsetAndNullableFullSummaryDecode() throws {
        let old = try JSONDecoder().decode(SeriesSummaryOut.self, from: Data(#"{"metric_type":"blood_glucose","n":5}"#.utf8))
        XCTAssertEqual(old.n, 5)
        let excluded = try JSONDecoder().decode(SeriesSummaryOut.self, from: Data(#"{"metric_type":"blood_glucose","n":0,"n_total":1,"excluded_unconvertible":1,"mean":null,"min":null,"max":null,"unavailable_reason":"no_convertible_values"}"#.utf8))
        XCTAssertNil(excluded.mean)
        XCTAssertEqual(excluded.excluded_unconvertible, 1)
        XCTAssertEqual(excluded.unavailable_reason, "no_convertible_values")
    }

    func testLegacySummaryMemberwiseInitializerOrder() {
        let summary = SeriesSummaryOut(metric_type: "other", custom_metric: "mood", n: 12)
        XCTAssertEqual(summary.metric_type, "other")
        XCTAssertEqual(summary.custom_metric, "mood")
        XCTAssertEqual(summary.n, 12)
    }

    func testPolicySummaryPreservesSharedContractFields() throws {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_contract_v1", withExtension: "json"))
        let fixture = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
        let cases = try XCTUnwrap(fixture["cases"] as? [String: [String: Any]])
        func assertFields(_ expected: Any, _ actual: Any?) {
            if expected is NSNull {
                XCTAssertTrue(actual == nil || actual is NSNull)
            } else if let object = expected as? [String: Any] {
                guard let out = actual as? [String: Any] else { return XCTFail("Missing summary object") }
                for (key, value) in object { assertFields(value, out[key]) }
            } else if let array = expected as? [Any] {
                guard let out = actual as? [Any], array.count == out.count else { return XCTFail("Missing summary array") }
                for (value, result) in zip(array, out) { assertFields(value, result) }
            } else {
                XCTAssertEqual(expected as? NSObject, actual as? NSObject)
            }
        }
        for json in cases.values {
            let out = try JSONDecoder().decode(SeriesSummaryOut.self, from: JSONSerialization.data(withJSONObject: json))
            assertFields(json, try JSONSerialization.jsonObject(with: JSONEncoder().encode(out)))
        }
        var complete = try XCTUnwrap(cases["complete"])
        let out = try JSONDecoder().decode(SeriesSummaryOut.self, from: JSONSerialization.data(withJSONObject: complete))
        XCTAssertTrue(out.complete)
        XCTAssertEqual(out.policy_version, 1)
        XCTAssertEqual(out.tz, "Europe/London")
        XCTAssertEqual(out.percentages?.within, 75)
        XCTAssertEqual(out.resolved_range?.hi_inclusive, true)
        XCTAssertEqual(out.resolved_range?.label, "Personal target")
        XCTAssertNil(out.suggested_range)
        XCTAssertEqual(out.consensus_distributions["mmol/L"]?.bands[2].hi_inclusive, true)
        complete["policy_version"] = 99
        complete["range_method"] = "future_method"
        let future = try JSONDecoder().decode(SeriesSummaryOut.self, from: JSONSerialization.data(withJSONObject: complete))
        XCTAssertEqual(future.policy_version, 99)
        XCTAssertEqual(future.range_method, "future_method")
    }

    func testOlderSummaryAndBandPayloadsUseServerDefaults() throws {
        let old = try JSONDecoder().decode(SeriesSummaryOut.self, from: Data(#"{"metric_type":"blood_glucose","n":5}"#.utf8))
        XCTAssertFalse(old.complete)
        XCTAssertNil(old.policy_version)
        XCTAssertEqual(old.tz, "UTC")
        XCTAssertEqual(old.analytics_tier, "hidden")
        XCTAssertEqual(old.range_method, "unavailable")
        XCTAssertTrue(old.consensus_distributions.isEmpty)
        XCTAssertTrue(old.prompts.isEmpty)
        XCTAssertNil(old.suggested_range)
        let band = try JSONDecoder().decode(BandStat.self, from: Data(#"{"count":1,"seconds":900,"lo":3.9,"hi":10}"#.utf8))
        XCTAssertFalse(band.lo_inclusive)
        XCTAssertFalse(band.hi_inclusive)
        let range = try JSONDecoder().decode(ResolvedRangeOut.self, from: Data(#"{"unit":"mmol/L","sources":{},"states":{},"label":"General reference"}"#.utf8))
        XCTAssertFalse(range.lo_inclusive)
        XCTAssertFalse(range.hi_inclusive)
        XCTAssertFalse(range.lo2_inclusive)
        XCTAssertFalse(range.hi2_inclusive)
        XCTAssertEqual(range.sources.low, "none")
        XCTAssertEqual(range.states.low, "unavailable")
        let missing = try JSONDecoder().decode(ResolvedRangeOut.self, from: Data(#"{"unit":"mmol/L","sources":{},"label":"General reference"}"#.utf8))
        XCTAssertEqual(missing.states, RangeStatesOut())
        XCTAssertEqual(missing.states.value2_high, "unavailable")
        let shared = try JSONDecoder().decode(ResolvedRangeOut.self, from: Data(#"{"unit":"mmol/L","sources":{"high":"shared"},"states":{"high":"available"},"label":"Shared target"}"#.utf8))
        XCTAssertEqual(shared.sources.high, "shared")
        XCTAssertEqual(shared.label, "Shared target")
        XCTAssertEqual(shared.states.high, "available")
        let paired = try JSONDecoder().decode(PairedSummary.self, from: Data(#"{"n":1,"first":80,"last":80,"min":80,"max":80,"mean":80}"#.utf8))
        XCTAssertEqual(paired.range_method, "unavailable")
        XCTAssertTrue(paired.histogram.isEmpty)
    }

    func testAllConditionContextVectorsDecodeResolvedServerOutputs() throws {
        struct Vector: Decodable {
            let id: String; let range_source: String; let glucose_range: [Double]
            let within_count: Int; let within_percent: Double; let range_verdict: String
        }
        struct Context: Decodable { let cases: [Vector] }
        struct PolicyFixture: Decodable { let condition_context: Context }
        struct WireFixture: Decodable {
            let condition_summaries: [String: SeriesSummaryOut]
            let accepted_condition_summaries: [String: SeriesSummaryOut]
        }
        let bundle = Bundle(for: type(of: self))
        let policyURL = try XCTUnwrap(bundle.url(forResource: "measurement_summary_policy_v1", withExtension: "json"))
        let wireURL = try XCTUnwrap(bundle.url(forResource: "measurement_summary_contract_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode(PolicyFixture.self, from: Data(contentsOf: policyURL)).condition_context.cases
        let wire = try JSONDecoder().decode(WireFixture.self, from: Data(contentsOf: wireURL))
        // No client condition matcher: Python proves every structured/title case against this output.
        XCTAssertEqual(vectors.count, 88)
        for v in vectors {
            // Nothing accepted: the vector's band is only a SUGGESTION and judges nothing.
            let suggested = try XCTUnwrap(wire.condition_summaries[v.range_source])
            XCTAssertEqual(suggested.resolved_range?.label, "No reference", v.id)
            XCTAssertNil(suggested.resolved_range?.low, v.id)
            XCTAssertNil(suggested.resolved_range?.high, v.id)
            XCTAssertEqual(try XCTUnwrap(suggested.suggested_range?.low), v.glucose_range[0], accuracy: 1e-8, v.id)
            XCTAssertEqual(try XCTUnwrap(suggested.suggested_range?.high), v.glucose_range[1], accuracy: 1e-8, v.id)
            XCTAssertEqual(suggested.suggested_range?.sources.high, v.range_source, v.id)
            XCTAssertNil(suggested.counts, v.id)
            XCTAssertNil(suggested.percentages, v.id)
            XCTAssertTrue(suggested.verdicts.filter { $0.basis == "latest_reading" || $0.basis == "window_mean" }.isEmpty, v.id)
            // Accepted (stored as the person's own range): the numbers the vector always pinned.
            let out = try XCTUnwrap(wire.accepted_condition_summaries[v.range_source])
            XCTAssertEqual(try XCTUnwrap(out.resolved_range?.low), v.glucose_range[0], accuracy: 1e-8, v.id)
            XCTAssertEqual(try XCTUnwrap(out.resolved_range?.high), v.glucose_range[1], accuracy: 1e-8, v.id)
            XCTAssertEqual(out.resolved_range?.sources.high, "personal", v.id)
            XCTAssertNil(out.suggested_range, v.id)
            XCTAssertEqual(out.counts?.within, v.within_count, v.id)
            XCTAssertEqual(out.counts?.denominator, 5)
            XCTAssertEqual(out.percentages?.within, v.within_percent, v.id)
            XCTAssertEqual(out.percentages?.denominator, 3600)
            XCTAssertEqual(out.percentages?.denominator_unit, "seconds")
            for basis in ["latest_reading", "window_mean"] {
                XCTAssertEqual(out.verdicts.filter { $0.basis == basis }.map { $0.code }, [v.range_verdict], v.id)
            }
            XCTAssertTrue(out.complete)
            XCTAssertEqual(out.policy_version, 1)
        }
    }

    func testPairedDailyAndUnavailableSummaryLiteralsSurviveDecoding() throws {
        struct Fixture: Decodable { let cases: [String: SeriesSummaryOut] }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_contract_v1", withExtension: "json"))
        let cases = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url)).cases
        XCTAssertEqual(cases.count, 14) // +3 label/cumulative cases, +4 user-owned-range cases
        let bp = try XCTUnwrap(cases["bp_components"])
        XCTAssertEqual(bp.percentages?.within, 40)
        XCTAssertEqual(bp.value2?.percentages?.within, 60)
        XCTAssertEqual(bp.value2?.trend?.delta, 5)
        XCTAssertEqual(bp.counts?.denominator, 5)
        XCTAssertEqual(bp.counts?.basis, "paired_reading")
        XCTAssertNil(cases["bp_missing_pair"]?.latest?.value2)
        XCTAssertNil(cases["bp_missing_pair"]?.percentages)
        // ↔ web measurementSummaryContract / Python reducer / Android contract suite.
        XCTAssertEqual(cases["bp_missing_pair"]?.verdicts.map { $0.basis }, ["latest_reading"])
        let daily = try XCTUnwrap(cases["cumulative_uneven"])
        XCTAssertEqual(daily.mean, 8)
        XCTAssertEqual(daily.daily_totals?.mean, 16)
        XCTAssertEqual(daily.daily_totals?.by_weekday.first { $0.weekday == 0 }?.mean, 10)
        XCTAssertEqual(daily.daily_totals?.basis, "daily_total")
        XCTAssertEqual(daily.percentages?.denominator_unit, "account_days")
        XCTAssertEqual(cases["sparse_urgent"]?.urgency?.trigger, "glucose_very_low")
        XCTAssertNil(cases["sparse_urgent"]?.percentages)
        XCTAssertNil(cases["excluded_only"]?.latest)
        let unavailable = try XCTUnwrap(cases["unavailable_personal_edge"])
        XCTAssertNil(unavailable.resolved_range?.low)
        XCTAssertEqual(unavailable.resolved_range?.states.low, "unavailable")
        XCTAssertEqual(unavailable.resolved_range?.sources.low, "personal")
        // The general high edge is no longer applied: it is only the suggestion for the side not set.
        XCTAssertNil(unavailable.resolved_range?.high)
        XCTAssertEqual(unavailable.resolved_range?.states.high, "absent")
        XCTAssertEqual(unavailable.suggested_range?.high, 7.8)
        XCTAssertNil(unavailable.suggested_range?.low)
        XCTAssertNil(unavailable.counts)
        XCTAssertTrue(unavailable.verdicts.isEmpty)
    }

    func testFuturePolicyStringsDecodeWithoutBecomingVersionOne() throws {
        let json = #"{"metric_type":"blood_glucose","n":1,"complete":true,"policy_version":99,"resolved_range":{"sources":{},"states":{"low":"future_state"},"label":"future_label"},"verdicts":[{"code":"future_verdict","severity":"future_severity","basis":"future_basis","method":"future_method"}],"suppressed":[{"feature":"future_feature","reason":"future_reason"}],"urgency":{"guidance_key":"future_guidance","trigger":"future_trigger","basis":"future_basis","observation_id":"m","observed_at":"2026-10-16T08:00:00Z"}}"#
        let out = try JSONDecoder().decode(SeriesSummaryOut.self, from: Data(json.utf8))
        XCTAssertEqual(out.policy_version, 99)
        XCTAssertNotEqual(out.policy_version, 1)
        XCTAssertEqual(out.resolved_range?.states.low, "future_state")
        XCTAssertEqual(out.verdicts.first?.code, "future_verdict")
        XCTAssertEqual(out.suppressed.first?.reason, "future_reason")
        XCTAssertEqual(out.urgency?.guidance_key, "future_guidance")
        let old = try JSONDecoder().decode(SeriesSummaryOut.self, from: Data(#"{"metric_type":"blood_glucose","n":5}"#.utf8))
        XCTAssertFalse(old.complete)
        XCTAssertNil(old.policy_version)
        XCTAssertNil(old.canonical_version)
    }
}
