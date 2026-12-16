import XCTest
@testable import DossierMD

/// The medication supply copy twin: `UI/Supply.swift`
/// ↔ web `web/src/lib/supply.ts` ↔ Android `ui/SupplyTest.kt`. All three suites read the ONE fixture
/// `tests/fixtures/medication_supply_v1.json` (a test-bundle resource in `ios/project.yml`), and every
/// one of its tables is checked here: [checks] maps each table to its check, and
/// [testEveryFixtureTableHasACheck] fails when the fixture gains a table no check reads (web's
/// consumed-table guard, made order-independent).
///
/// What has run: this file and `SupplyFieldsTests` executed under swift-corelibs-xctest on Linux
/// (swift:5.10.1), as a throwaway SwiftPM package over the PURE sources — `UI/Supply.swift`, the model
/// half of `UI/SupplyFields.swift`, the supply DTOs, `UI/DateFormat.swift` — with only the fixture
/// lookup swapped for the mounted file; all passed. What has not: the `Bundle(for:)` lookup in the app's
/// test bundle, and the app-target / SwiftUI halves (`SupplyPanelTests`, the supply cases in
/// QuickDoseRows-, InboxNavigation-, RecordEditorDraftMode-, NotificationRoutes-, AppPrivacy- and
/// CreateFormWriteRetryTests). Those need a Mac `xcodebuild test`; CI's iOS job builds but does not test.
final class SupplyTests: XCTestCase {
    private var fixture: [String: JSONValue] = [:]

    override func setUpWithError() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "medication_supply_v1", withExtension: "json"))
        fixture = try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: url))
    }

    private func str(_ v: JSONValue?) -> String? { v?.stringValue }
    private func dbl(_ v: JSONValue?) -> Double? { if case .number(let n)? = v { return n }; return nil }
    private func int(_ v: JSONValue?) -> Int? { dbl(v).map { Int($0) } }
    private func rows(_ t: JSONValue) -> [[String: JSONValue]] { (t.arrayValue ?? []).compactMap(\.objectValue) }

    private func line(_ o: [String: JSONValue]) -> SupplyLineInput {
        SupplyLineInput(status: str(o["status"]) ?? "", on_hand: dbl(o["on_hand"]), unit: str(o["unit"]) ?? "",
                        as_needed: o["as_needed"]?.boolValue ?? false, days_left: int(o["days_left"]),
                        beyond_horizon: o["beyond_horizon"]?.boolValue ?? false)
    }

    private func fields(_ o: [String: JSONValue]) -> SupplyFormFields {
        SupplyFormFields(on_hand: str(o["on_hand"]) ?? "", per_dose: str(o["per_dose"]) ?? "",
                         pack_size: str(o["pack_size"]) ?? "", warn_days: str(o["warn_days"]) ?? "",
                         warn_left: str(o["warn_left"]) ?? "")
    }

    private func regimen(_ id: String, _ supply: SupplyOut?) -> SupplementOut {
        SupplementOut(id: id, member_id: "m1", name: id, supply: supply)
    }

    private lazy var checks: [String: (JSONValue) throws -> Void] = [
        "unit_order": { t in XCTAssertEqual(t.arrayValue?.compactMap(\.stringValue), SUPPLY_UNITS) },
        "units": { t in
            for (unit, labels) in t.objectValue ?? [:] {
                XCTAssertEqual(unitLabel(unit, 1), labels.arrayValue?[0].stringValue, unit)
                XCTAssertEqual(unitLabel(unit, 2), labels.arrayValue?[1].stringValue, unit)
            }
        },
        "default_unit_for_form": { [unowned self] t in
            for pair in t.arrayValue ?? [] {
                let p = pair.arrayValue ?? []
                XCTAssertEqual(defaultSupplyUnit(self.str(p[0])), p[1].stringValue, "form \(String(describing: self.str(p[0])))")
            }
        },
        "format_quantity": { [unowned self] t in
            for pair in t.arrayValue ?? [] {
                let p = pair.arrayValue ?? []
                let x = try XCTUnwrap(self.dbl(p[0]))
                XCTAssertEqual(formatQuantity(x), p[1].stringValue, "formatQuantity(\(x))")
            }
        },
        "unit_label": { [unowned self] t in
            for v in t.arrayValue ?? [] {
                let p = v.arrayValue ?? []
                let qty = try XCTUnwrap(self.dbl(p[1]))
                XCTAssertEqual(unitLabel(p[0].stringValue ?? "", qty), p[2].stringValue)
            }
        },
        "copy": { t in
            // Key for key: SUPPLY_COPY's property names ARE the fixture's keys.
            let encoded = try JSONDecoder().decode([String: String].self, from: JSONEncoder().encode(SUPPLY_COPY))
            XCTAssertEqual(encoded, (t.objectValue ?? [:]).compactMapValues(\.stringValue))
        },
        "supply_line": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(supplyLine(self.line(v["supply"]?.objectValue ?? [:]), self.str(v["enough_until"])), self.str(v["expected"]))
            }
        },
        "history_caption": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(supplyHistoryCaption(self.str(v["last_refill"]), self.str(v["counted"])), self.str(v["expected"]))
            }
        },
        "event_line": { [unowned self] t in
            for v in self.rows(t) {
                let quantity = try XCTUnwrap(self.dbl(v["quantity"]))
                XCTAssertEqual(stockEventLine(self.str(v["kind"]) ?? "", quantity, self.str(v["unit"]) ?? ""), self.str(v["expected"]))
            }
        },
        "stock_dialog_description": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(stockDialogDescription(self.str(v["name"]) ?? "", self.str(v["unit"]) ?? ""), self.str(v["expected"]))
            }
        },
        "running_low_row": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(runningLowRowLabel(self.str(v["name"]) ?? "", self.line(v["supply"]?.objectValue ?? [:])), self.str(v["expected"]))
            }
        },
        "remove_event_label": { [unowned self] t in
            for v in self.rows(t) {
                let quantity = try XCTUnwrap(self.dbl(v["quantity"]))
                XCTAssertEqual(removeStockEventLabel(self.str(v["kind"]) ?? "", quantity, self.str(v["unit"]) ?? "",
                                                     self.str(v["date"]) ?? ""), self.str(v["expected"]))
            }
        },
        "alert_title": { [unowned self] t in
            for v in self.rows(t) { XCTAssertEqual(supplyAlertTitle(self.str(v["kind"]) ?? "", self.str(v["name"])), self.str(v["expected"])) }
        },
        "warn_days_label": { [unowned self] t in
            for v in self.rows(t) {
                let n = try XCTUnwrap(self.int(v["n"]))
                XCTAssertEqual(warnDaysLabel(n), self.str(v["expected"]))
            }
        },
        "form_error": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(supplyFormError(self.fields(v["fields"]?.objectValue ?? [:]), v["require_on_hand"]?.boolValue ?? false),
                               self.str(v["expected"]), "\(v)")
            }
        },
        "stock_quantity_error": { [unowned self] t in
            for v in self.rows(t) {
                XCTAssertEqual(stockQuantityError(self.str(v["kind"]) ?? "", self.str(v["raw"]) ?? ""), self.str(v["expected"]), "\(v)")
            }
        },
        "running_low_order": { [unowned self] t in
            for v in self.rows(t) {
                let items = self.rows(v["items"] ?? .array([])).map { i -> SupplementOut in
                    let supply = self.str(i["status"]).map { SupplyOut(on_hand: self.dbl(i["on_hand"]), status: $0, days_left: self.int(i["days_left"])) }
                    return self.regimen(self.str(i["id"]) ?? "", supply)
                }
                XCTAssertEqual(runningLow(items).map(\.id), v["expected"]?.arrayValue?.compactMap(\.stringValue))
            }
        },
    ]

    private func check(_ table: String) throws {
        let value = try XCTUnwrap(fixture[table], "fixture has no \(table)")
        // An emptied table must not pass vacuously.
        let size: Int
        switch value {
        case let .array(rows): size = rows.count
        case let .object(fields): size = fields.count
        default: size = 0
        }
        XCTAssertGreaterThan(size, 0, "fixture table \(table) is empty")
        try XCTUnwrap(checks[table], "no check for \(table)")(value)
    }

    func testUnitOrder() throws { try check("unit_order") }
    func testUnits() throws { try check("units") }
    func testDefaultUnitForForm() throws { try check("default_unit_for_form") }
    func testFormatQuantityRoundsTheDoubleHalfUpAndNeverUsesExponentsOrALocale() throws { try check("format_quantity") }
    func testUnitLabelIsSingularOnlyForExactlyOne() throws { try check("unit_label") }
    func testCopyEqualsTheFixtureKeyForKey() throws { try check("copy") }
    func testSupplyLine() throws { try check("supply_line") }
    func testHistoryCaption() throws { try check("history_caption") }
    func testEventLine() throws { try check("event_line") }
    func testStockDialogDescription() throws { try check("stock_dialog_description") }
    func testRunningLowRow() throws { try check("running_low_row") }
    func testRemoveEventLabel() throws { try check("remove_event_label") }
    func testAlertTitle() throws { try check("alert_title") }
    func testWarnDaysLabel() throws { try check("warn_days_label") }
    func testFormError() throws { try check("form_error") }
    func testStockQuantityError() throws { try check("stock_quantity_error") }
    func testRunningLowOrder() throws { try check("running_low_order") }

    /// Web's consumed-table guard, order-independent: every table but version/about has a check
    /// above, and every check reads a table the fixture has.
    func testEveryFixtureTableHasACheck() {
        XCTAssertEqual(Set(fixture.keys).subtracting(["version", "about"]), Set(checks.keys))
    }

    func testAnInheritedPropertyNameIsAnUnknownUnit() {
        for unit in ["constructor", "toString", "__proto__", ""] { XCTAssertEqual(unitLabel(unit, 2), "doses", unit) }
    }

    func testAnOutSupplyNeverCarriesADateEvenWhenTheServerSentOne() {
        let out = SupplyLineInput(status: "out", on_hand: 0, unit: "tablet", as_needed: false, days_left: 3, beyond_horizon: false)
        XCTAssertEqual(supplyLine(out, "Mon 17 Nov"), "Out of supply · refill or update the count")
    }

    func testALowSupplyWithNoDaysLeftReadsTheAmountLeft() {
        let low = SupplyLineInput(status: "low", on_hand: 3, unit: "tablet", as_needed: false, days_left: nil, beyond_horizon: false)
        XCTAssertEqual(supplyLine(low, nil), "Running low · 3 tablets left")
    }

    func testTheOutOverloadReadsASupplyOutAsTheServerSentIt() {
        let s = SupplyOut(unit: "tablet", on_hand: 23, status: "ok", as_needed: false, days_left: 11)
        XCTAssertEqual(supplyLine(s, "Fri 21 Nov"), "23 tablets left · enough until Fri 21 Nov")
    }

    func testRunningLowBreaksAFullTieByIdOrdinallyAndKeepsItsInput() {
        let items = [
            regimen("b", SupplyOut(on_hand: 4, status: "low", days_left: 2)),
            regimen("a", SupplyOut(on_hand: 4, status: "low", days_left: 2)),
            regimen("B", SupplyOut(on_hand: 4, status: "low", days_left: 2)),
        ]
        // Ordinal (UTF-16 code units): "B" sorts before "a" — never a locale collation.
        XCTAssertEqual(runningLow(items).map(\.id), ["B", "a", "b"])
        XCTAssertEqual(items.map(\.id), ["b", "a", "B"])
        XCTAssertEqual(runningLowRows(items).map(\.1).first, "B · Running low · about 2 days left")
        // Swift `==` would call these equal (canonical equivalence); JS and Kotlin order them by code unit.
        let kelvin = [regimen("\u{212A}", SupplyOut(on_hand: 1, status: "low", days_left: 1)),
                      regimen("K", SupplyOut(on_hand: 1, status: "low", days_left: 1))]
        XCTAssertEqual(runningLow(kelvin).map(\.id), ["K", "\u{212A}"])
    }

    func testFormatQuantityStaysAPlainDecimal() {
        XCTAssertEqual(formatQuantity(100000), "100000")
        XCTAssertEqual(formatQuantity(0.005), "0.01")
        XCTAssertEqual(formatQuantity(1234567.5), "1234567.5")
        XCTAssertEqual(formatQuantity(-0.001), "0")
    }

    func testAnUnknownHistoryKindReadsItsAmount() {
        XCTAssertEqual(stockEventLine("future_kind", 2, "puff"), "2 puffs")
    }

    func testSupplyDtosDecodeAnOlderPayloadThroughTheirDefaults() throws {
        let s = try JSONDecoder().decode(SupplyOut.self, from: Data("{}".utf8))
        XCTAssertEqual(s.status, "needs_count")
        XCTAssertEqual(s.unit, "dose")
        XCTAssertEqual(s.per_dose, 1)
        XCTAssertEqual(s.warn_days, 7)
        XCTAssertFalse(s.beyond_horizon)
        let legacy = try JSONDecoder().decode(StockEventOut.self, from: Data(#"{"id":"e1","kind":"count","quantity":12}"#.utf8))
        XCTAssertEqual(legacy.unit, "dose")
        XCTAssertFalse(legacy.removable)
        let old = try JSONDecoder().decode(SupplementOut.self, from: Data(#"{"id":"s","member_id":"m","name":"x"}"#.utf8))
        XCTAssertNil(old.supply)
    }

    // The civil-date-safe short day `enough_until` goes through (twin: Android fmtShortDay(String)).
    func testAShortDayNeverShiftsACivilDateThroughTheAccountZone() throws {
        let la = resolveFormatContext(AccountFormatPreferences(country: "US", timezone: "America/Los_Angeles"),
                                      DisplayRuntime(locale: "en-US", timezone: "UTC"))
        let gb = resolveFormatContext(AccountFormatPreferences(country: "GB", timezone: "Europe/London"),
                                      DisplayRuntime(locale: "en-GB", timezone: "UTC"))
        let now = try XCTUnwrap(isoMillis("2026-11-16T12:00:00Z"))
        XCTAssertEqual(fmtShortDay("2026-11-26", nowMs: now, context: la), "Nov 26")
        XCTAssertEqual(fmtShortDay("2026-11-03T02:00:00Z", nowMs: now, context: la), "Nov 2")
        XCTAssertEqual(fmtShortDay("2026-11-03T02:00:00Z", nowMs: now, context: gb), "3 Nov")
        XCTAssertEqual(fmtShortDay("2025-12-31", nowMs: now, context: gb), "31 Dec 2025")
        XCTAssertEqual(fmtShortDay("not a date", nowMs: now, context: gb), "Date unavailable")
    }
}
