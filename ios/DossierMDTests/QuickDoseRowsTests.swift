import XCTest
@testable import DossierMD

/// Pins the tracked-dose quick-add sheet's list (Screens/QuickDoseSheet.swift `quickDoseRows`):
/// only active items, medications before supplements, each by name ignoring case, and the three
/// status lines. Also the Supplements heatmap day level (`intakeDayLevel`, Screens/
/// SupplementDialogs.swift: a day the schedule doesn't expect a dose on is never a miss) and the
/// quick-add reading's custom-name suggestions (`customMetricNames`, Screens/
/// MeasurementsScreen.swift), the edit dialog's starting schedule (`editSchedule`: a reminded dose
/// without a time gets one on open) and its PATCH body (`supplementEditUpdate`: every
/// optional field left empty goes as an explicit null; the Dose field reads a decimal
/// comma on every locale — "1,000" means 1.0 — and is never nulled
/// unless emptied). Later sections add the dose sheet's no-future-time
/// guard and wire clock, the summary's legacy time-of-day rule and the adherence badge.
/// TWIN: android QuickDoseRowsTest.kt — the rows, heatmap, custom-name, open-valid, edit-body,
/// dose, future-time, legacy-label and badge cases and strings, case for case; web
/// QuickDoseDialog.test.tsx pins the same status strings.
final class QuickDoseRowsTests: XCTestCase {
    private let today = "2026-09-10" // a Thursday

    private func item(
        _ name: String,
        kind: String = "medication",
        active: Bool = true,
        courseComplete: Bool = false,
        schedule: DoseScheduleDto? = nil,
        dosesToday: Int = 0,
        dueToday: Bool? = nil
    ) -> SupplementOut {
        let sched = schedule ?? daily(1)
        var s = SupplementOut(id: name.lowercased(), member_id: "m1", name: name)
        s.kind = kind
        s.active = active
        s.course_complete = courseComplete
        s.is_course = courseComplete
        s.started_on = "2026-09-07"
        s.schedule = sched
        s.doses_today = dosesToday
        s.target_per_day = sched.pattern == "as_needed" ? nil : sched.slots.count
        s.due_today = dueToday
        return s
    }

    private func daily(_ n: Int) -> DoseScheduleDto {
        DoseScheduleDto(
            pattern: "daily",
            anchor_date: "2026-09-07",
            slots: Array(["08:00", "20:00", "14:00"].prefix(n)).map { DoseSlotDto(time: $0) }
        )
    }

    private let mondaysOnly = DoseScheduleDto(
        pattern: "weekdays",
        weekdays: [0],
        anchor_date: "2026-09-07",
        slots: [DoseSlotDto(time: "09:00")]
    )

    private let asNeeded = DoseScheduleDto(pattern: "as_needed", anchor_date: "2026-09-07")

    private var stack: [SupplementOut] {
        [
            item("vitamin D", kind: "supplement"),
            item("Metformin", schedule: daily(2), dosesToday: 1),
            item("Magnesium", kind: "supplement", schedule: asNeeded),
            item("amlodipine", schedule: mondaysOnly),
            item("Old med", active: false),
            item("Amoxicillin", courseComplete: true),
        ]
    }

    // The count each row states is the caller's (the sheet's landed intakes + queued doses); these
    // fixtures state it as `doses_today` so the twin-pinned cases read the same on every platform.
    private func rows(_ items: [SupplementOut]? = nil) -> [QuickDoseRow] {
        let list = items ?? stack
        return quickDoseRows(list, today, Dictionary(list.map { ($0.id, $0.doses_today) }, uniquingKeysWith: { a, _ in a }))
    }

    func testMedicationsComeFirstThenSupplementsEachByNameIgnoringCase() {
        // A case-sensitive sort would put "Metformin" before "amlodipine".
        XCTAssertEqual(["amlodipine", "Metformin", "Magnesium", "vitamin D"], rows().map { $0.supplement.name })
    }

    func testStoppedItemsAndFinishedCoursesAreNotOffered() {
        let names = rows().map { $0.supplement.name }
        XCTAssertFalse(names.contains("Old med"))
        XCTAssertFalse(names.contains("Amoxicillin"))
    }

    func testEachRowSaysHowTodayIsGoing() {
        XCTAssertEqual(["Not due today", "1 of 2 today", "As needed", "0 of 1 today"], rows().map { $0.status })
    }

    func testASkippedDoseIsNamedBesideTodaysCount() {
        XCTAssertEqual(["0 of 1 today · 1 skipped"],
            quickDoseRows([item("Example")], today, [:], ["example": 1]).map { $0.status })
    }

    func testTheScheduleDecidesTheStatusNeverAStaleServerDueToday() {
        // The server's `due_today` was its own (UTC) date, and an offline snapshot's
        // is the day it was cached.
        XCTAssertEqual(["0 of 2 today"], rows([item("Metformin", schedule: daily(2), dueToday: false)]).map { $0.status })
        XCTAssertEqual(["Not due today"], rows([item("amlodipine", schedule: mondaysOnly, dueToday: true)]).map { $0.status })
    }

    func testNothingTrackedGivesNoRows() {
        XCTAssertEqual([], rows([]))
    }

    // TWIN: QuickDoseRowsTest.kt. The quick-dose row and its prefill both call doseLine.
    func testQuickDoseDisplayNeverTrapsOrClampsLargeOrNonfiniteStoredAmounts() {
        let integers: [(Double, String)] = [
            (5, "5"), (2.5, "2.5"), (0, "0"), (-0.0, "0"),
            (Double(Int64.min), "-9223372036854775808"),
            (Double(Int64.max).nextDown, "9223372036854774784"),
        ]
        let fallback = [1e20, -1e20, Double(Int64.max), Double(Int64.min).nextDown,
            Double.greatestFiniteMagnitude, Double.infinity, -Double.infinity, Double.nan]
        for (value, expected) in integers + fallback.map({ ($0, String($0)) }) {
            var supplement = item("Synthetic medicine")
            supplement.dose = value
            supplement.dose_unit = "mg"
            let row = rows([supplement])[0]
            XCTAssertEqual(doseLine(row.supplement), "\(expected) mg")
        }
    }

    // --- intake heatmap day level (Supplements screen) -------------------------------------------

    private func level(_ day: String, count: Int, target: Int?) -> Int {
        intakeDayLevel(day, count, target, effStart: "2026-09-01", endedOn: nil, today: today)
    }

    func testADayWithNoDoseExpectedIsNeverAMiss() {
        XCTAssertEqual(0, level("2026-09-08", count: 0, target: 0))
        XCTAssertEqual(2, level("2026-09-08", count: 1, target: 0))
    }

    func testAPastDoseDayBelowTargetIsIncompleteAtTargetFull() {
        XCTAssertEqual(1, level("2026-09-07", count: 0, target: 1))
        XCTAssertEqual(1, level("2026-09-07", count: 1, target: 2))
        XCTAssertEqual(2, level("2026-09-07", count: 2, target: 2))
    }

    func testTodaysShortfallIsNotAMissYet() {
        XCTAssertEqual(0, level(today, count: 0, target: 1))
        XCTAssertEqual(2, level(today, count: 1, target: 1))
    }

    func testAsNeededOnlyLightsUpDaysWithADose() {
        XCTAssertEqual(0, level("2026-09-07", count: 0, target: nil))
        XCTAssertEqual(2, level("2026-09-07", count: 1, target: nil))
    }

    func testDaysOutsideTheRegimenAreOff() {
        XCTAssertEqual(0, level("2026-08-31", count: 0, target: 1))
        XCTAssertEqual(0, level("2026-09-11", count: 0, target: 1))
        XCTAssertEqual(
            0,
            intakeDayLevel("2026-09-09", 0, 1, effStart: "2026-09-01", endedOn: "2026-09-08", today: today)
        )
    }

    // --- quick-add reading: the person's custom series names ----------------------------------

    private func reading(_ metric: String, _ custom: String?) -> MeasurementOut {
        MeasurementOut(
            id: "r-\(custom ?? "nil")",
            member_id: "m1",
            metric_type: metric,
            measured_at: "2026-09-10T08:00:00Z",
            value: 1.0,
            custom_metric: custom
        )
    }

    func testCustomNamesAreOfferedOncePerSeriesSortedWithoutPromotedOrStandardMetrics() {
        let names = customMetricNames([
            reading("other", "keytones"),
            reading("other", "Peak flow"),
            reading("other", " Keytones "), // the same series as "keytones"
            reading("other", "hrv"), // now the first-class HRV metric
            reading("weight", nil),
            reading("other", "  "),
        ])
        XCTAssertEqual(["keytones", "Peak flow"], names)
    }

    // --- edit dialog: a legacy row with reminders on opens valid -----------------

    func testARemindedDoseWithoutATimeGetsOneWhenTheEditDialogOpens() {
        // A legacy twice-daily with ONE reminder time: reminders on, the second dose untimed.
        // Opened as it is, Save would stay blocked ("Add a time to every dose to get reminders.").
        var legacy = item("Metformin")
        legacy.schedule = nil
        legacy.frequency = "twice_daily"
        legacy.reminder_times = ["09:00"]
        let opened = editSchedule(legacy, today)
        XCTAssertEqual(["09:00", "08:00"], opened.slots.map { $0.time })
        XCTAssertTrue(opened.remind)
        XCTAssertNil(scheduleProblem(opened))
        // The setRemind fill rule, collision included: bedtime keeps its own 22:00 beside the dose
        // already there, and the editor says so. A substitute 23:00 would contradict the label.
        var bedtime = DoseScheduleDto(
            pattern: "daily",
            anchor_date: "2026-09-07",
            slots: [DoseSlotDto(time: "22:00"), DoseSlotDto(label: "bedtime")],
            remind: true
        )
        let collided = editSchedule(item("Metformin", schedule: bedtime), today)
        XCTAssertEqual(["22:00", "22:00"], collided.slots.map { $0.time })
        XCTAssertEqual("Each time can only be used once.", scheduleProblem(collided))
        // Without reminders an untimed dose is fine ("any time") and stays untimed.
        bedtime.remind = false
        XCTAssertEqual(["22:00", nil], editSchedule(item("Metformin", schedule: bedtime), today).slots.map { $0.time })
    }

    // --- edit dialog body: the legacy time of day (iOS twin of android's wire tests) ----------

    private func oneDose(_ slot: DoseSlotDto) -> DoseScheduleDto {
        DoseScheduleDto(pattern: "daily", anchor_date: "2026-09-07", slots: [slot])
    }

    private func legacyItem(_ timing: String?, _ slot: DoseSlotDto) -> SupplementOut {
        var s = item("Metformin", schedule: oneDose(slot))
        s.timing = timing
        return s
    }

    /// The edit's body as it goes over the wire (the app's `JSONEncoder`), parsed back.
    private func sent(_ update: SupplementUpdate) throws -> [String: Any] {
        let data = try JSONEncoder().encode(update)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    /// Save with the doses now saying `slot`, for an item that stored `timing` over `stored`.
    private func editBody(
        _ timing: String?,
        _ stored: DoseSlotDto,
        saving slot: DoseSlotDto
    ) throws -> [String: Any] {
        let s = legacyItem(timing, stored)
        let update = SupplementUpdate(name: "Metformin", schedule: oneDose(slot))
        return try sent(supplementEditUpdate(update, s, today, dose: RegimenDose(dose: nil, dose_unit: nil)))
    }

    func testOnceADoseSaysWhenTheStoredTimeOfDayIsClearedWithAnExplicitNull() throws {
        // A label, a time, or both. Omitting the key would leave the stale value on the server:
        // the PATCH reads omitted as unchanged.
        for slot in [DoseSlotDto(label: "bedtime"), DoseSlotDto(time: "22:00"), DoseSlotDto(time: "22:00", label: "bedtime")] {
            let body = try editBody("morning", DoseSlotDto(time: "08:00"), saving: slot)
            XCTAssertTrue(body.keys.contains("timing"))
            XCTAssertTrue(body["timing"] is NSNull)
        }
    }

    func testATimeOfDayMovedOntoADoseIsClearedWhenThatDoseLosesItsLabel() throws {
        // Opened: "morning" became the dose's label. Saved with "No label": web and android send
        // a null too, so the old value can't come back on its own.
        let body = try editBody("morning", DoseSlotDto(), saving: DoseSlotDto())
        XCTAssertTrue(body["timing"] is NSNull)
    }

    func testWhileNoDoseSaysWhenAnUnmovableTimeOfDayGoesBackAsItWas() throws {
        // Not a slot label, so the editor couldn't move it onto the dose; it is kept.
        XCTAssertEqual("Lunchtime", try editBody("Lunchtime", DoseSlotDto(), saving: DoseSlotDto())["timing"] as? String)
    }

    // The dialog's optional fields — android's EDIT_OPTIONAL_FIELDS. Web's edit body
    // (AddSupplementDialog.tsx) sends each one as `x.trim() || null`, so an emptied field reaches
    // the server as an explicit null.
    private let optionalFields = [
        "brand", "dose", "dose_unit", "form", "timing", "intake_timing",
        "route", "prescriber", "source_url", "notes", "storage",
    ]

    func testAnEmptiedOptionalFieldIsSentAsAnExplicitNullLikeWebsEditBody() throws {
        // Twin of android `an emptied optional field is sent as an explicit null, like web's edit
        // body`. Omitting the key would keep the old value: the PATCH reads omitted as unchanged.
        let body = try editBody("morning", DoseSlotDto(time: "08:00"), saving: DoseSlotDto(label: "bedtime"))
        for key in optionalFields {
            XCTAssertTrue(body.keys.contains(key), "\(key) is sent")
            XCTAssertTrue(body[key] is NSNull, "\(key) is null")
        }
        // Nothing stored, or a blank stored value: `timing` goes as a null too, as on android.
        XCTAssertTrue(try editBody(nil, DoseSlotDto(), saving: DoseSlotDto(time: "08:00"))["timing"] is NSNull)
        XCTAssertTrue(try editBody(" ", DoseSlotDto(), saving: DoseSlotDto())["timing"] is NSNull)
    }

    func testAFilledFieldGoesAsItsValueAndFieldsTheDialogDoesntEditStayOmitted() throws {
        let s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        let update = SupplementUpdate(
            name: "Metformin",
            brand: "Acme",
            notes: "with food",
            schedule: oneDose(DoseSlotDto(time: "08:00"))
        )
        let body = try sent(supplementEditUpdate(update, s, today, dose: RegimenDose(dose: 500, dose_unit: "mg")))
        XCTAssertEqual("Metformin", body["name"] as? String)
        XCTAssertEqual("Acme", body["brand"] as? String)
        XCTAssertEqual(500.0, body["dose"] as? Double)
        XCTAssertEqual("with food", body["notes"] as? String)
        // Omitted means unchanged, so a field the dialog never edits must not be wiped.
        for key in ["unii_code", "unii_display", "nutrients", "reminder_times", "frequency", "ended_on", "active"] {
            XCTAssertFalse(body.keys.contains(key), "\(key) is omitted")
        }
    }

    func testAPlainUpdateNeverSendsANull() throws {
        // Stop / Reactivate build a SupplementUpdate without the edit rule: nothing is cleared.
        let plain = try sent(SupplementUpdate(active: false))
        for key in optionalFields {
            XCTAssertFalse(plain.keys.contains(key), key)
        }
        // A value always beats the clear list.
        XCTAssertEqual("noon", try sent(SupplementUpdate(timing: "noon", clear: ["timing"]))["timing"] as? String)
    }

    // --- edit dialog body: supply -------------
    // Twins of android QuickDoseRowsTest's supply cases: the PATCH bytes through the app's encoder.

    func testSwitchingTrackSupplyOffSendsAnExplicitSupplyNull() throws {
        let s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        let body = try sent(supplementEditUpdate(SupplementUpdate(name: "Metformin"), s, today, dose: RegimenDose(dose: nil, dose_unit: nil), stopSupply: true))
        XCTAssertTrue(body.keys.contains("supply"), "supply is sent")
        XCTAssertTrue(body["supply"] is NSNull, "supply is null")
    }

    func testAnUntouchedTrackSupplySectionSendsNoSupplyAtAll() throws {
        // Omitted means unchanged: a null here would stop tracking on every unrelated edit.
        let s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        let body = try sent(supplementEditUpdate(SupplementUpdate(name: "Metformin"), s, today, dose: RegimenDose(dose: nil, dose_unit: nil)))
        XCTAssertFalse(body.keys.contains("supply"))
    }

    func testAChangedSupplySendsAllFiveSettingsABlankOneAsNullAndNoCountUnlessSet() throws {
        let s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        var update = SupplementUpdate(name: "Metformin")
        update.supply = SupplyIn(unit: "tablet", per_dose: 0.5, warn_days: 10)
        let supply = try XCTUnwrap(try sent(supplementEditUpdate(update, s, today, dose: RegimenDose(dose: nil, dose_unit: nil)))["supply"] as? [String: Any])
        XCTAssertEqual(Set(supply.keys), ["unit", "per_dose", "pack_size", "warn_days", "warn_left"])
        XCTAssertEqual(supply["unit"] as? String, "tablet")
        XCTAssertEqual((supply["per_dose"] as? NSNumber)?.doubleValue, 0.5)
        XCTAssertTrue(supply["pack_size"] is NSNull)
        XCTAssertEqual((supply["warn_days"] as? NSNumber)?.intValue, 10)
        XCTAssertTrue(supply["warn_left"] is NSNull)
        // A count goes with them only when the editor sets one (tracking starts, the unit changes, or
        // the person changed the number). A value always beats a switch-off's clear.
        update.supply?.on_hand = 30
        update.supply?.pack_size = 30
        let counted = try XCTUnwrap(try sent(supplementEditUpdate(update, s, today, dose: RegimenDose(dose: nil, dose_unit: nil), stopSupply: true))["supply"] as? [String: Any])
        XCTAssertEqual((counted["on_hand"] as? NSNumber)?.doubleValue, 30)
        XCTAssertEqual((counted["pack_size"] as? NSNumber)?.doubleValue, 30)
    }

    func testTheEditFieldsBuilderSendsTheSupplyItIsGivenAndNothingElse() throws {
        var s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        s.supply = SupplyOut(unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok")
        let fields = EditSupplementFields(s, today)
        XCTAssertFalse(try sent(fields.update(s, today)).keys.contains("supply"), "untouched (and every draft) omits supply")
        XCTAssertTrue(try sent(fields.update(s, today, supply: .Stop))["supply"] is NSNull, "switch-off is null")
        let changed = SupplyIn(unit: "tablet", per_dose: 2, pack_size: 30, warn_days: 7, warn_left: 5)
        XCTAssertEqual((try sent(fields.update(s, today, supply: .Track(changed)))["supply"] as? [String: Any])?["per_dose"] as? Double, 2)
    }

    // --- edit dialog body: the dose -----------------

    func testAmountGrammarIsIndependentOfTheDeviceSeparator() throws {
        // No locale parameter remains: the real hosted forms also run in both environments.
        for locale in [Locale(identifier: "en_US"), Locale(identifier: "de_DE")] {
            XCTAssertEqual(parseAmount("2,5"), 2.5, locale.identifier)
            XCTAssertEqual(parseAmount("1,234"), 1.234, locale.identifier)
            XCTAssertNil(parseAmount("1,234,567"), locale.identifier)
            XCTAssertNil(parseAmount("1e3"), locale.identifier)
            XCTAssertEqual(regimenDose("1,234", "mg", unknown: false), RegimenDose(dose: 1.234, dose_unit: "mg"))
        }
    }

    func testAnUntouchedDoseIsLeftOutSoAnOldHalfFilledOneStaysAsStored() throws {
        // An explicit null CLEARS the stored dose; an omitted key reads as unchanged.
        let s = legacyItem(nil, DoseSlotDto(time: "08:00"))
        let body = try sent(supplementEditUpdate(SupplementUpdate(name: "Metformin"), s, today, dose: nil))
        XCTAssertFalse(body.keys.contains("dose"))
        XCTAssertFalse(body.keys.contains("dose_unit"))
        // Every other emptied field still clears.
        XCTAssertTrue(body["notes"] is NSNull)
    }

    // --- below: cases twinned with android QuickDoseRowsTest.kt (parity) --------------

    // Dose sheet: the Date field stops at today but the Time field doesn't (web QuickDoseDialog
    // refuses the same way, with the same words).
    func testADoseLaterThanNowIsRefused() {
        let now = ISO8601DateFormatter().date(from: "2026-09-10T08:00:00Z")!
        XCTAssertEqual(
            "A dose can't be logged in the future.",
            quickDoseTimeProblem("2026-09-10T08:01:00Z", now: now)
        )
        XCTAssertNil(quickDoseTimeProblem("2026-09-10T08:00:00Z", now: now))
        XCTAssertNil(quickDoseTimeProblem("2026-09-09T23:00:00Z", now: now))
    }

    // Supplements summary (`legacyTimingLabel`, Screens/SupplementsScreen.swift; android and web
    // apply the same rule): the legacy time of day shows only while no dose says when.
    private func legacy(_ timing: String?, _ slot: DoseSlotDto) -> SupplementOut {
        var s = item(
            "Magnesium",
            kind: "supplement",
            schedule: DoseScheduleDto(pattern: "daily", anchor_date: "2026-09-07", slots: [slot])
        )
        s.timing = timing
        return s
    }

    func testTheLegacyTimeOfDayShowsOnlyWhileNoDoseSaysWhen() {
        XCTAssertEqual("Bedtime", legacyTimingLabel(legacy("bedtime", DoseSlotDto()), today))
        // A row from before schedules (no schedule, no reminder times) still says when this way.
        var old = legacy("bedtime", DoseSlotDto())
        old.schedule = nil
        XCTAssertEqual("Bedtime", legacyTimingLabel(old, today))
        // An edit moved it onto the dose, and a save can't clear it on the server: without the
        // rule the row read "… · at bedtime · Bedtime".
        XCTAssertNil(legacyTimingLabel(legacy("bedtime", DoseSlotDto(label: "bedtime")), today))
        XCTAssertNil(legacyTimingLabel(legacy("morning", DoseSlotDto(time: "08:00")), today))
        XCTAssertNil(legacyTimingLabel(legacy("", DoseSlotDto()), today))
        XCTAssertNil(legacyTimingLabel(legacy(nil, DoseSlotDto()), today))
    }

    // --- the dose sheet's wire values (twin of android's locale case) -----------------------

    func testTheDoseSheetsDefaultTimeIsAsciiAndLogsAtThatLocalDateAndTime() throws {
        // Android formatted its default time in the device locale ("۰۹:۳۰" in Persian) and "Log
        // dose" crashed. iOS's `String(format:)` has no locale, and `isoAtLocal` reads the civil
        // date in the Gregorian calendar — never the user's (a Buddhist-calendar phone would
        // otherwise log "2026" as 1483 CE).
        let time = nowLocalClock()
        XCTAssertNotNil(time.range(of: "^[0-9]{2}:[0-9]{2}$", options: .regularExpression), time)
        let millis = try XCTUnwrap(isoMillis(isoAtLocal("2026-09-26", "09:30")))
        // In the ACCOUNT's zone (`displayZone`, device-local when unset), as the app reads it.
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = displayZone()
        let c = cal.dateComponents(
            [.year, .month, .day, .hour, .minute],
            from: Date(timeIntervalSince1970: Double(millis) / 1000)
        )
        XCTAssertEqual([2026, 9, 26, 9, 30], [c.year, c.month, c.day, c.hour, c.minute])
    }

    // --- adherence badge -----------------------------------------------------------

    func testOnlyAnAsNeededScheduleReadsAsNeededAndAScheduledItemWithNoFigureSaysNotEnoughHistory() {
        // The server's 30-day adherence is nil for a scheduled item nothing was due for yet
        // (created on a non-dose day, most of an every-12-weeks cycle) — it is not PRN, and it
        // reads as the one no-figure vocabulary, ADHERENCE_NO_HISTORY.
        // It now says WHY, from the server's fixed availability metadata.
        var monOnly = item("amlodipine", schedule: mondaysOnly)
        monOnly.adherence_availability = AdherenceAvailabilityOut(status: "waiting", minimum_days: 15, available_on: "2026-09-21")
        XCTAssertFalse(takenAsNeeded(monOnly))
        XCTAssertEqual("Not enough history yet — adherence appears after 15 days", supplementAdherenceLabel(monOnly))
        XCTAssertEqual(ADHERENCE_BUILDING, supplementAdherencePill(monOnly))
        // No start date: never an arbitrary day count.
        var noStart = monOnly
        noStart.started_on = nil
        noStart.adherence_availability = nil
        XCTAssertEqual("Add a start date to show adherence.", supplementAdherenceLabel(noStart))
        var prn = item("Magnesium", kind: "supplement", schedule: asNeeded)
        XCTAssertTrue(takenAsNeeded(prn))
        XCTAssertEqual("As needed", supplementAdherenceLabel(prn))
        // A row from before schedules reads its legacy frequency.
        prn.schedule = nil
        prn.frequency = "as_needed"
        XCTAssertEqual("As needed", supplementAdherenceLabel(prn))
        monOnly.adherence_30d = 0.75
        XCTAssertEqual("75% (30d)", supplementAdherenceLabel(monOnly))
    }

    // --- the sheet's count is the checklist's, never the list's doses_today (merge review) -------
    // TWIN: android QuickDoseRowsTest "a dose saved offline counts…" / "an unknown count…" /
    // "a quick dose is filed on its schedule's own day".

    func testADoseSavedOfflineCountsInTheSheetThoughTheListSaysNoneWereTaken() {
        let metformin = item("Metformin", schedule: daily(2), dosesToday: 0)
        let write = OfflineQueue.PendingWrite(
            idempotencyKey: "k-aaaaaaaa", kind: "supplement_intake", familyId: "fam",
            pathSuffix: "supplements/metformin/log",
            bodyJson: #"{"taken_at":"2026-09-10T09:00:00Z"}"#,
            capturedAtEpochMs: 0
        )
        let queued = quickDoseQueuedCounts([write], familyId: "fam", today, [metformin])
        let taken = ["metformin": queued["metformin"] ?? 0]
        XCTAssertEqual(["1 of 2 today"], quickDoseRows([metformin], today, taken).map { $0.status })
    }

    func testAnUnknownCountNeverReadsAsNoneTaken() {
        XCTAssertEqual(
            [QUICK_DOSE_COUNT_UNKNOWN, QUICK_DOSE_COUNT_UNKNOWN, "As needed", "Not due today"].sorted(),
            quickDoseRows(stack, today, nil).map { $0.status }.sorted()
        )
        XCTAssertEqual("Might already be taken", QUICK_DOSE_COUNT_UNKNOWN)
    }

    func testAQuickDoseIsFiledOnItsSchedulesOwnDay() {
        // 23:30Z on 09-09 is already 09-10 in Sydney; a zoneless schedule keeps the picked day.
        var sydneySchedule = daily(1)
        sydneySchedule.tz = "Australia/Sydney"
        let sydney = item("amlodipine", schedule: sydneySchedule)
        XCTAssertEqual("2026-09-10", quickDoseDay(sydney, "2026-09-09T23:30:00Z", "2026-09-09"))
        do {
            var schedule = daily(1)
            schedule.tz = "Pacific/Auckland"
            XCTAssertEqual("2026-09-10", quickDoseDay(item("amlodipine", schedule: schedule), "2026-09-09T22:30:00Z", "2026-09-09"))
        }
        XCTAssertEqual("2026-09-09", quickDoseDay(item("amlodipine"), "2026-09-09T23:30:00Z", "2026-09-09"))
        XCTAssertEqual("2026-09-09", quickDoseDay(sydney, "not-an-instant", "2026-09-09"))
    }

    func testAnEarlierDoseIsFiledOnItsSchedulesOwnDayAndReopensAsTyped() {
        let previous = DateFormatPrefs.timeZone
        defer { DateFormatPrefs.timeZone = previous }
        DateFormatPrefs.timeZone = "Europe/London"
        var aucklandSchedule = daily(1)
        aucklandSchedule.tz = "Pacific/Auckland"
        let auckland = item("amlodipine", schedule: aucklandSchedule)
        // 22:30 in London on the 9th is already the 10th in Auckland.
        let typed = LogEarlierDraft(date: "2026-09-09", time: "22:30")
        let body = earlierDose(auckland, typed)
        XCTAssertEqual("2026-09-10", body.taken_on)
        XCTAssertEqual("2026-09-09T21:30:00Z", body.taken_at)
        XCTAssertEqual(typed, logEarlierDraft(body))
        XCTAssertEqual("2026-09-09", earlierDose(item("amlodipine"), typed).taken_on)
    }
}
