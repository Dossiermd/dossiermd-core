import XCTest
@testable import DossierMD

/// The add/edit dialog's Track supply request rules (UI/SupplyFields.swift), on web's own vectors
/// (`web/src/components/SupplyFields.test.tsx` "the supply draft's request") — TWIN: Android
/// `SupplyFieldsTest.kt`. An untouched section sends nothing; a switch-off sends null; any changed
/// VALUE sends all five settings; a count only when needed or changed. The PATCH bytes themselves are
/// pinned in QuickDoseRowsTests (twin: Android QuickDoseRowsTest).
final class SupplyFieldsTests: XCTestCase {
    private let stored = SupplyOut(
        unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok",
        as_needed: false, runs_out_on: "2026-11-27", enough_until: "2026-11-26", days_left: 12,
        beyond_horizon: false, counted_at: "2026-11-01T09:00:00Z", last_refill_at: nil, as_of: "2026-11-15"
    )
    private let settings = SupplyIn(unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5)

    private func typed(_ d: SupplyDraft, _ edit: (inout SupplyFormFields) -> Void) -> SupplyDraft {
        var out = d
        edit(&out.fields)
        return out
    }

    private func settingsWith(_ edit: (inout SupplyIn) -> Void) -> SupplyIn {
        var out = settings
        edit(&out)
        return out
    }

    func testANewItemSendsNothingUntilTrackingIsOnThenEverySettingAndTheCount() {
        let draft = supplyDraft(nil)
        XCTAssertEqual(supplyBody(draft, form: "Tablet", asNeeded: false), .Omit)
        var on = typed(draft) { $0.on_hand = "30" }
        on.track = true
        // The unit follows the form until one is picked; blank pack size / warn-left go as null.
        XCTAssertEqual(supplyBody(on, form: "Tablet", asNeeded: false),
                       .Track(SupplyIn(unit: "tablet", per_dose: 1, pack_size: nil, warn_days: 7, warn_left: nil, on_hand: 30)))
        XCTAssertEqual(supplyBody(on, form: nil, asNeeded: false).tracked?.unit, "dose")
    }

    func testAnUntouchedTrackedItemSendsNoSupplyAtAll() {
        XCTAssertEqual(supplyBody(supplyDraft(stored), form: "tablet", asNeeded: false), .Omit)
    }

    func testSwitchingTrackingOffSendsNullAndAnUntrackedItemSwitchedOffSendsNothing() {
        var off = supplyDraft(stored)
        off.track = false
        XCTAssertEqual(supplyBody(off, form: "tablet", asNeeded: false), .Stop)
        XCTAssertEqual(supplyBody(supplyDraft(nil), form: "tablet", asNeeded: false), .Omit)
    }

    func testASettingsChangeSendsAllFiveSettingsAndNoCountUnlessTheCountsValueChanged() {
        let changed = typed(supplyDraft(stored)) { $0.per_dose = "2" }
        XCTAssertEqual(supplyBody(changed, form: "tablet", asNeeded: false), .Track(settingsWith { $0.per_dose = 2 }))
        let counted = typed(changed) { $0.on_hand = "24" }
        XCTAssertEqual(supplyBody(counted, form: "tablet", asNeeded: false), .Track(settingsWith { $0.per_dose = 2; $0.on_hand = 24 }))
    }

    func testComparesByValueSoACountPutBackOrOneWrittenAsOnePointZeroSendsNothing() {
        let same = typed(supplyDraft(stored)) { $0.on_hand = "23.0"; $0.per_dose = "1,0"; $0.pack_size = " 30 "; $0.warn_left = "5.00" }
        XCTAssertEqual(supplyBody(same, form: "tablet", asNeeded: false), .Omit)
        XCTAssertEqual(supplyBody(same, form: "tablet", asNeeded: true), .Omit)
        // A real settings change still sends the settings, but an unchanged count stays out.
        XCTAssertEqual(supplyBody(typed(same) { $0.warn_days = "10" }, form: "tablet", asNeeded: false),
                       .Track(settingsWith { $0.warn_days = 10 }))
    }

    func testNeverChecksAnUnchangedCountThatIsNotNeeded() {
        var bigStored = stored
        bigStored.on_hand = 100030
        let big = supplyDraft(bigStored)
        XCTAssertEqual(big.fields.on_hand, "100030")
        XCTAssertEqual(supplyFieldErrors(big, form: "tablet", asNeeded: false), [:])
        XCTAssertEqual(supplyBody(typed(big) { $0.per_dose = "2" }, form: "tablet", asNeeded: false), .Track(settingsWith { $0.per_dose = 2 }))
        // Once the person changes it, it is theirs to fix.
        XCTAssertEqual(supplyFieldErrors(typed(big) { $0.on_hand = "100031" }, form: "tablet", asNeeded: false),
                       ["on_hand": SUPPLY_COPY.err_quantity])
    }

    func testTheThresholdThePatternHidesKeepsTheValueTheEditorOpenedOn() {
        let edited = typed(supplyDraft(stored)) { $0.per_dose = "2"; $0.warn_left = "abc" }
        // Scheduled: warn-left is hidden, so a stray edit there is neither sent nor an error.
        XCTAssertEqual(supplyBody(edited, form: "tablet", asNeeded: false), .Track(settingsWith { $0.per_dose = 2 }))
        XCTAssertEqual(supplyFieldErrors(edited, form: "tablet", asNeeded: false), [:])
        XCTAssertEqual(supplyFieldErrors(edited, form: "tablet", asNeeded: true), ["warn_left": SUPPLY_COPY.err_warn_left])
    }

    func testStartingTrackingOrChangingTheUnitNeedsACount() {
        var start = supplyDraft(nil)
        start.track = true
        XCTAssertEqual(supplyFieldErrors(start, form: "tablet", asNeeded: false), ["on_hand": SUPPLY_COPY.err_on_hand_required])
        let draft = supplyDraft(stored)
        // A tracked item keeps its count unless the unit changes.
        XCTAssertEqual(supplyFieldErrors(typed(draft) { $0.on_hand = "" }, form: "tablet", asNeeded: false), [:])
        var unit = typed(draft) { $0.on_hand = "" }
        unit.unit = "ml"
        XCTAssertEqual(supplyFieldErrors(unit, form: "tablet", asNeeded: false), ["on_hand": SUPPLY_COPY.err_on_hand_required])
    }

    func testReportsEachFieldsOwnProblem() {
        let bad = typed(supplyDraft(stored)) { $0.per_dose = "0"; $0.warn_days = "91" }
        XCTAssertEqual(supplyFieldErrors(bad, form: "tablet", asNeeded: false),
                       ["per_dose": SUPPLY_COPY.err_per_dose, "warn_days": SUPPLY_COPY.err_warn_days])
        XCTAssertTrue(supplyBlocksSave(bad, form: "tablet", asNeeded: false))
    }

    func testAUnitPickClearsAnUnchangedCountButKeepsAChangedOne() {
        let draft = supplyDraft(stored)
        let picked = withSupplyUnit(draft, "ml")
        XCTAssertEqual(picked.unit, "ml")
        XCTAssertEqual(picked.fields.on_hand, "")
        // The new unit needs a new count, so the section blocks Save until one is typed.
        XCTAssertEqual(supplyFieldErrors(picked, form: "tablet", asNeeded: false), ["on_hand": SUPPLY_COPY.err_on_hand_required])
        let withCount = withSupplyUnit(typed(draft) { $0.on_hand = "40" }, "ml")
        XCTAssertEqual(withCount.fields.on_hand, "40")
        XCTAssertEqual(supplyBody(withCount, form: "tablet", asNeeded: false), .Track(settingsWith { $0.unit = "ml"; $0.on_hand = 40 }))
        // Picking the stored unit again keeps the count as typed.
        XCTAssertEqual(withSupplyUnit(draft, "tablet").fields.on_hand, "23")
    }

    // A huge warn-days never traps the request builder (Swift's Int(_:) would): it saturates as
    // Kotlin's toInt() does, and the section's own check still refuses it, so it is never sent.
    func testAHugeWarnDaysSaturatesInsteadOfTrapping() {
        var start = supplyDraft(nil)
        start.track = true
        let huge = typed(start) { $0.on_hand = "30"; $0.warn_days = "99999999999999999999" }
        XCTAssertEqual(supplyBody(huge, form: "tablet", asNeeded: false).tracked?.warn_days, Int.max)
        XCTAssertEqual(supplyFieldErrors(huge, form: "tablet", asNeeded: false), ["warn_days": SUPPLY_COPY.err_warn_days])
        let negative = typed(start) { $0.on_hand = "30"; $0.warn_days = "-99999999999999999999" }
        XCTAssertEqual(supplyBody(negative, form: "tablet", asNeeded: false).tracked?.warn_days, Int.min)
    }

    // The wire shape of the object itself: all five settings, a blank one as null, the count
    // only when set — web's body exactly. The PATCH's own `supply` key is pinned in QuickDoseRowsTests.
    func testTheSupplyObjectCarriesAllFiveSettingsAndACountOnlyWhenSet() throws {
        let json = try XCTUnwrap(JSONSerialization.jsonObject(
            with: JSONEncoder().encode(SupplyIn(unit: "tablet", per_dose: 0.5, warn_days: 10))) as? [String: Any])
        XCTAssertEqual(Set(json.keys), ["unit", "per_dose", "pack_size", "warn_days", "warn_left"])
        XCTAssertTrue(json["pack_size"] is NSNull)
        XCTAssertTrue(json["warn_left"] is NSNull)
        let counted = try XCTUnwrap(JSONSerialization.jsonObject(
            with: JSONEncoder().encode(SupplyIn(unit: "tablet", per_dose: 1, on_hand: 30))) as? [String: Any])
        XCTAssertEqual((counted["on_hand"] as? NSNumber)?.doubleValue, 30)
        // warn_days is a plain integer in the contract (default 7), so an unset one
        // is omitted, never sent as null (that would be a 422).
        XCTAssertFalse(counted.keys.contains("warn_days"))
        XCTAssertTrue(counted["pack_size"] is NSNull)
    }
}
