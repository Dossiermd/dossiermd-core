import Speech
import XCTest
@testable import DossierMD

/// Pins the voice confirm card's pure logic (UI/VoiceCard.swift) and the capture helpers
/// (UI/VoiceCapture.swift). TWIN: android VoiceCardTest.kt + VoiceCaptureTest.kt — the kind
/// labels, headline vectors and copy are VERBATIM (and verbatim with web `lib/voice.ts`); the row
/// model cases (time bounds, the apply body, the Type picker, validation, soft confirm, Undo) match
/// case for case.
final class VoiceCardTests: XCTestCase {
    // ↔ web voiceDraft.test.ts ↔ Android VoiceCardTest.kt: identical measurement vectors.
    func testMeasurementEntryUsesTheDecimalParserAndRegistryRefusals() {
        let vectors: [(String, String, String, String, String?, Double?)] = [
            ("blood_glucose", "6,2", "", "mmol/L", nil, 6.2),
            ("blood_glucose", "1.234,5", "", "mmol/L", DECIMAL_HINT, nil),
            ("blood_glucose", "6e0", "", "mmol/L", DECIMAL_HINT, nil),
            ("blood_glucose", "6,2", "", "cups", "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.", 6.2),
            ("blood_glucose", "1081.0920001", "", "mg/dL", "Enter Blood glucose between 5.40546 and 1081.092 mg/dL.", 1081.0920001),
            ("blood_pressure", "120,5", "80,5", "mmHg", nil, 120.5),
            ("blood_pressure", "120", "1.234,5", "mmHg", DECIMAL_HINT, 120.0),
            ("blood_glucose", "6,2", "", "", nil, 6.2),
            ("blood_glucose", "90,091", "", "MG/DL", nil, 90.091),
            ("inr", "1,2", "", "", nil, 1.2),
            ("temperature", "41,5", "", "°C", nil, 41.5),
        ]
        for (metric, value, value2, unit, problem, numeric) in vectors {
            var d = voiceDraft(action("measurement"), key: 0, zone: zone, today: today, imperial: false)
            d.metricType = metric; d.value = value; d.value2 = value2; d.unit = unit
            XCTAssertEqual(d.measurementProblem(), problem)
            XCTAssertEqual(d.valid(), problem == nil)
            XCTAssertEqual(d.toApplyRequest(zone, "Europe/London", now, false).value, numeric)
            if metric == "blood_pressure" && problem == nil {
                XCTAssertEqual(d.toApplyRequest(zone, "Europe/London", now, false).value2, 80.5)
            }
        }
        var fever = voiceDraft(action("measurement"), key: 0, zone: zone, today: today, imperial: false)
        fever.metricType = "temperature"; fever.value = "41,5"; fever.unit = "°C"
        XCTAssertEqual(fever.softPrompt(nil, zone, now),
            "41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.")
    }

    // ↔ Android VoiceCardTest.kt
    func testClampDoseAtTheFieldLimit() {
        let atLimit = String(repeating: "x", count: 120)
        XCTAssertEqual(clampDose(atLimit + "extra"), atLimit)
        XCTAssertEqual(clampDose(atLimit), atLimit)
        XCTAssertEqual(clampDose(" 500 mg "), " 500 mg ")
        XCTAssertEqual(clampDose(""), "")
    }

    private func action(_ kind: String, _ who: String = "Alex") -> VoiceAction {
        VoiceAction(kind: kind, confidence: 0.9, summary: "", member_id: "m1", member_name: who)
    }

    private let zone = TimeZone(identifier: "Europe/London")!
    private let today = "2026-09-28"
    private let now: Int64 = 1_790_596_800_000 // 2026-09-28T12:00:00Z

    // ↔ web voiceDraft.test.ts ↔ Android VoiceCardTest.kt
    private func partialAction() -> VoiceAction {
        var a = action("supplement")
        a.supplement_id = "a"; a.intake_dose = "1000 IU (half dose)"
        a.candidates = [
            VoiceIntentCandidate(supplement_id: "a", name: "Vitamin D3", intake_dose: "1000 IU (half dose)"),
            VoiceIntentCandidate(supplement_id: "b", name: "Vitamin D2", intake_dose: "500 IU (half dose)"),
            VoiceIntentCandidate(supplement_id: "c", name: "Fish Oil"),
        ]
        return a
    }
    private func partialRow() -> VoiceDraft {
        voiceDraft(partialAction(), key: 0, zone: zone, today: today, imperial: false)
    }

    // ↔ web voiceDraft.test.ts ↔ Android VoiceCardTest.kt.
    func testFoodQuantityCorrectionRetainsTheLastValidNutrientBasis() {
        let item = VoiceFoodDraft(name: "Rice", quantity: "1", unit: "cup", kcal: "100",
            nutrients: ["calories": 100, "protein_g": 10, "fat_g": nil], confidence: nil)
        for raw in ["1e3", "", "0"] {
            let invalid = rescaleFoodItem(item, raw)
            XCTAssertEqual(invalid.quantity, raw)
            XCTAssertEqual(invalid.nutrients, item.nutrients)
            let corrected = rescaleFoodItem(invalid, "2,5")
            XCTAssertEqual(corrected.nutrients, ["calories": 250, "protein_g": 25, "fat_g": nil])
            XCTAssertEqual(corrected.kcal, "250")
            XCTAssertEqual(rescaleFoodItem(corrected, "3").nutrients, ["calories": 300, "protein_g": 30, "fat_g": nil])
        }
    }

    func testPartialDosePrefillsFromAction() {
        XCTAssertEqual(partialRow().dose, "1000 IU (half dose)")
    }
    func testCandidateSwitchReplacesEvenAManualDoseEdit() {
        var d = partialRow(); d.dose = "750 IU"
        d = d.selectSupplement("b")
        XCTAssertEqual(d.supplementId, "b")
        XCTAssertEqual(d.dose, "500 IU (half dose)")
        XCTAssertEqual(d.selectSupplement("c").dose, "")
    }
    func testManualDoseEditIsTrimmedAndBlankOmitted() {
        var d = partialRow(); d.dose = " 750 IU "
        XCTAssertEqual(d.toApplyRequest(zone, "Europe/London", now, false).intake_dose, "750 IU")
        XCTAssertEqual(VoiceLabels.headline(d.toAction(false)), "Log Vitamin D3 · 750 IU for Alex")
        d.dose = "  "
        XCTAssertNil(d.toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    func testUsualDoseIsBlankAndOmitted() {
        var a = action("supplement"); a.supplement_id = "a"
        let d = voiceDraft(a, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(d.dose, "")
        XCTAssertNil(d.toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    func testSpokenCountNoteIsVerbatim() {
        XCTAssertEqual(spokenCountNote(2), "You said two — this logs one dose. Log it again if you took both.")
        XCTAssertEqual(spokenCountNote(3), "You said three — this logs one dose. Log it again for each one you took.")
        XCTAssertEqual(spokenCountNote(4), "You said 4 — this logs one dose. Log it again for each one you took.")
        XCTAssertNil(spokenCountNote(1))
        XCTAssertNil(spokenCountNote(nil))
    }
    func testTypeSwitchClearsDoseAndOnlySupplementsSendIt() {
        var d = partialRow().withKind("water", today: today)
        XCTAssertEqual(d.dose, "")
        d.dose = "half dose"
        XCTAssertNil(d.toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    func testTopLevelActionKeepsDoseCountAndCandidateDoses() {
        var out = VoiceIntentOut(kind: "supplement", confidence: 0.9, transcript: "t", member_id: "m1", member_name: "Alex", summary: "")
        out.supplement_id = "a"; out.intake_dose = "1000 IU (half dose)"; out.spoken_count = 2
        out.candidates = partialAction().candidates
        let d = voiceDrafts(out, zone: zone, today: today, imperial: false)[0]
        XCTAssertEqual(d.dose, "1000 IU (half dose)")
        XCTAssertEqual(d.spokenCount, 2)
        XCTAssertEqual(d.selectSupplement("b").dose, "500 IU (half dose)")
    }

    func testKindLabelsAreTheTwinVocabulary() {
        XCTAssertEqual(
            ["supplement", "measurement", "water", "sleep", "dose", "journal", "symptom", "food", "exercise", "unknown"]
                .map(VoiceLabels.kindLabel),
            [
                "Supplement / medication", "Measurement", "Water", "Sleep", "Dose", "Mood & journal",
                "Symptom", "Food", "Exercise", "Not recognised",
            ]
        )
        XCTAssertFalse(VoiceLabels.LOGGABLE_KINDS.contains("unknown"))
        XCTAssertEqual(VoiceLabels.LOGGABLE_KINDS.count, 9)
    }

    func testRecordedDoseIsIncludedInSupplementHeadline() {
        var a = action("supplement")
        a.supplement_name = "Vitamin D3"; a.intake_dose = "1000 IU (half dose)"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Vitamin D3 · 1000 IU (half dose) for Alex")
    }

    func testHeadlinesMatchTheTwinVectors() {
        var a = action("supplement"); a.supplement_name = "Vitamin D3"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Vitamin D3 for Alex")
        a = action("measurement"); a.metric_type = "blood_pressure"; a.value = 120; a.value2 = 80; a.unit = "mmHg"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Blood pressure 120/80 mmHg for Alex")
        a = action("measurement"); a.metric_type = "weight"; a.value = 82.5; a.unit = "kg"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Weight 82.5 kg for Alex")
        a = action("measurement"); a.metric_type = "other"; a.custom_metric = "Ketones"; a.value = 1.2; a.unit = "mmol/L"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Ketones 1.2 mmol/L for Alex")
        a = action("water"); a.value = 250
        XCTAssertEqual(VoiceLabels.headline(a), "Log 250 ml of water for Alex")
        a = action("sleep"); a.duration_min = 450
        XCTAssertEqual(VoiceLabels.headline(a), "Log 7h 30m of sleep for Alex")
        a.duration_min = 480
        XCTAssertEqual(VoiceLabels.headline(a), "Log 8h of sleep for Alex")
        a.duration_min = 45
        XCTAssertEqual(VoiceLabels.headline(a), "Log 45m of sleep for Alex")
        a = action("dose"); a.dose_name = "Novorapid"; a.dose_amount = 8; a.dose_unit = "units"
        XCTAssertEqual(VoiceLabels.headline(a), "Log 8 units Novorapid for Alex")
        a = action("dose"); a.dose_name = "Paracetamol"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Paracetamol for Alex")
        a = action("journal"); a.mood = 4
        XCTAssertEqual(VoiceLabels.headline(a), "Log mood 4/5 for Alex")
        a = action("journal"); a.journal_text = "tired"
        XCTAssertEqual(VoiceLabels.headline(a), "Add a journal note for Alex")
        a = action("symptom"); a.symptom_kind = "migraine"; a.severity = 6
        XCTAssertEqual(VoiceLabels.headline(a), "Log Migraine · 6/10 for Alex")
        a = action("symptom"); a.symptom_kind = "headache"
        XCTAssertEqual(VoiceLabels.headline(a), "Log Headache for Alex")
        let two = [VoiceFoodItem(name: "banana"), VoiceFoodItem(name: "toast")]
        a = action("food"); a.meal = "lunch"; a.food_items = two
        XCTAssertEqual(VoiceLabels.headline(a), "Log Lunch: 2 items for Alex")
        a = action("food"); a.meal = "breakfast"; a.food_items = Array(two.prefix(1))
        XCTAssertEqual(VoiceLabels.headline(a), "Log Breakfast: 1 item for Alex")
        a = action("exercise"); a.activity_type = "running"; a.distance_m = 5000; a.duration_min = 28
        XCTAssertEqual(VoiceLabels.headline(a), "Log Running · 5 km · 28 min for Alex")
        XCTAssertEqual(VoiceLabels.headline(a, true), "Log Running · 3.1 mi · 28 min for Alex")
        a = action("exercise"); a.activity_type = "yoga"; a.duration_min = 30
        XCTAssertEqual(VoiceLabels.headline(a), "Log Yoga · 30 min for Alex")
        XCTAssertEqual(VoiceLabels.headline(action("unknown")), VoiceLabels.UNKNOWN_FALLBACK)
        a = action("unknown"); a.summary = "Sounds like you didn't take it — nothing logged."
        XCTAssertEqual(VoiceLabels.headline(a), "Sounds like you didn't take it — nothing logged.")
    }

    func testTheUnknownFallbackIsVerbatim() {
        XCTAssertEqual(
            VoiceLabels.UNKNOWN_FALLBACK,
            "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, " +
                "“weight is 82 kilos”, or “slept 7 hours”."
        )
        XCTAssertEqual(VoiceLabels.unknownText("  "), VoiceLabels.UNKNOWN_FALLBACK)
    }

    func testLowConfidenceNoteBelowPointSixOnlyOnLoggableRows() {
        XCTAssertTrue(VoiceLabels.lowConfidence("measurement", 0.59))
        XCTAssertFalse(VoiceLabels.lowConfidence("measurement", 0.6))
        XCTAssertFalse(VoiceLabels.lowConfidence("unknown", 0.1))
    }

    func testTheConfirmButtonSaysSaveAnywayOnlyAfterThePromptWasAcknowledged() {
        XCTAssertEqual(VoiceLabels.confirmLabel(false, true), "Confirm & log")
        XCTAssertEqual(VoiceLabels.confirmLabel(true, false), "Confirm & log")
        XCTAssertEqual(VoiceLabels.confirmLabel(true, true), "Save anyway")
    }

    func testRowsComeFromActionsInSpokenOrderWithTimesInTheAccountZone() {
        var s = action("supplement"); s.supplement_id = "s1"; s.supplement_name = "Vitamin D3"
        s.occurred_at = "2026-09-27T07:30:00+00:00"
        var m = action("measurement"); m.metric_type = "weight"; m.value = 82; m.unit = "kg"
        var out = VoiceIntentOut(kind: "supplement", confidence: 0.9, transcript: "t", member_id: "m1", member_name: "Alex", summary: "")
        out.actions = [s, m]
        let rows = voiceDrafts(out, zone: zone, today: today, imperial: false)
        XCTAssertEqual(rows.map(\.kind), ["supplement", "measurement"])
        XCTAssertEqual(rows[0].date, "2026-09-27")
        XCTAssertEqual(rows[0].time, "08:30") // BST
        XCTAssertEqual(rows[1].date, "") // blank = now
        XCTAssertTrue(rows[0].personLocked)
        XCTAssertFalse(rows[1].personLocked)
    }

    func testASleepRowDefaultsToLastNightAndIgnoresTheTime() {
        var a = action("sleep"); a.duration_min = 450
        let r = voiceDraft(a, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(r.nightOf, "2026-09-27")
        XCTAssertEqual(r.hours, "7")
        XCTAssertEqual(r.minutes, "30")
        XCTAssertNil(r.occurredAtIso(zone, now))
    }

    func testWhenBlankIsNowADateAloneIsMiddayAndBoundsAreCheckedBeforeTheServer() {
        var a = action("measurement"); a.metric_type = "weight"; a.value = 82; a.unit = "kg"
        let base = voiceDraft(a, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertNil(base.occurredAtIso(zone, now))
        var r = base; r.date = "2026-09-26"
        XCTAssertEqual(r.occurredAtIso(zone, now), "2026-09-26T11:00:00Z")
        r = base; r.time = "07:15"
        XCTAssertEqual(r.occurredAtIso(zone, now), "2026-09-28T06:15:00Z")
        r = base; r.date = "2026-09-28"
        XCTAssertNil(r.occurredAtIso(zone, now)) // today, no time = now
        r = base; r.time = "18:00"
        XCTAssertEqual(r.whenError(zone, now), VoiceLabels.FUTURE_TIME)
        r = base; r.date = "2026-08-20"
        XCTAssertEqual(r.whenError(zone, now), VoiceLabels.TOO_FAR_BACK)
        r = base; r.date = "2026-08-30"; r.time = "09:00"
        XCTAssertNil(r.whenError(zone, now))
        var sa = action("sleep"); sa.duration_min = 400
        var sleep = voiceDraft(sa, key: 1, zone: zone, today: today, imperial: false)
        sleep.nightOf = "2026-09-29"
        XCTAssertEqual(sleep.whenError(zone, now), VoiceLabels.FUTURE_TIME)
        sleep.nightOf = "2026-08-01"
        XCTAssertEqual(sleep.whenError(zone, now), VoiceLabels.TOO_FAR_BACK)
    }

    func testTheTypePickerKeepsPersonAndTimeAndBlanksTheRest() {
        var a = action("supplement"); a.supplement_name = "Headache"; a.occurred_at = "2026-09-28T09:00:00Z"
        var r = voiceDraft(a, key: 3, zone: zone, today: today, imperial: false)
        r.memberId = "m2"; r.memberName = "Emma"
        let s = r.withKind("symptom", today: today)
        XCTAssertEqual(s.key, 3)
        XCTAssertEqual(s.memberId, "m2")
        XCTAssertEqual(s.time, "10:00")
        XCTAssertEqual(s.supplementName, "")
        XCTAssertEqual(s.symptomKind, "")
        XCTAssertTrue(s.checked)
        XCTAssertFalse(VoiceLabels.lowConfidence(s.kind, s.confidence))
        let w = r.withKind("water", today: today)
        XCTAssertEqual(w.metricType, "other")
        XCTAssertEqual(w.customMetric, "hydration")
        XCTAssertEqual(w.unit, "ml")
    }

    func testValidationPerKind() {
        func row(_ kind: String) -> VoiceDraft { voiceDraft(action(kind), key: 0, zone: zone, today: today, imperial: false) }
        XCTAssertFalse(row("unknown").valid())
        var r = row("supplement"); r.supplementName = "Quercetin"
        XCTAssertTrue(r.valid())
        // The unit must be one of the metric's own units where it has a list.
        var weight = row("measurement"); weight.metricType = "weight"; weight.value = "82"
        weight.unit = "kilos"
        XCTAssertTrue(weight.valid())
        weight.unit = "cups"
        XCTAssertFalse(weight.valid())
        weight.unit = "kg"
        XCTAssertTrue(weight.valid())
        var bp = row("measurement"); bp.metricType = "blood_pressure"; bp.value = "120"; bp.unit = "mmHg"
        XCTAssertFalse(bp.valid())
        bp.value2 = "80"
        XCTAssertTrue(bp.valid())
        var custom = row("measurement"); custom.metricType = "other"; custom.value = "3"
        XCTAssertFalse(custom.valid())
        custom.customMetric = "Ketones"
        XCTAssertTrue(custom.valid())
        var dose = row("dose"); dose.doseName = "Ibuprofen"
        for (amount, ok) in [("0", false), ("-1", false), ("0,5", true), (" ", true)] {
            dose.doseAmount = amount
            XCTAssertEqual(dose.valid(), ok, amount)
        }
        dose.doseAmount = "0"
        XCTAssertEqual(dose.doseAmountProblem(), "Enter a positive amount.")
        var j = row("journal")
        XCTAssertFalse(j.valid())
        j.mood = 3
        XCTAssertTrue(j.valid())
        let found = VoiceFoodDraft(name: "banana", quantity: "1", unit: "", kcal: "105", nutrients: ["calories": 105], confidence: 0.95)
        let missing = VoiceFoodDraft(name: "zzz", quantity: "1", unit: "", kcal: "", nutrients: nil, confidence: nil)
        var f = row("food"); f.foodItems = [found]
        XCTAssertTrue(f.valid())
        f.foodItems = [found, missing]
        XCTAssertFalse(f.valid()) // blocks Confirm
        var e = row("exercise"); e.distance = "5"
        XCTAssertTrue(e.valid())
    }

    func testTheApplyBodyCarriesTheZoneTheTimeAndOnlyKnownNutrients() {
        var fa = action("food"); fa.meal = "lunch"
        var food = voiceDraft(fa, key: 0, zone: zone, today: today, imperial: false)
        food.foodItems = [
            VoiceFoodDraft(name: "banana", quantity: "2", unit: "", kcal: "210", nutrients: ["calories": 105, "protein_g": nil], confidence: 0.9),
        ]
        food.time = "12:30"
        let body = food.toApplyRequest(zone, "Europe/London", now, false)
        XCTAssertEqual(body.kind, "food")
        XCTAssertEqual(body.tz, "Europe/London")
        XCTAssertEqual(body.occurred_at, "2026-09-28T11:30:00Z")
        XCTAssertEqual(body.meal, "lunch")
        XCTAssertEqual(body.food_items?.first?.nutrients, ["calories": 210]) // the nil dropped, kcal edited
        XCTAssertEqual(body.food_items?.first?.quantity, 2)

        var ra = action("exercise"); ra.activity_type = "running"
        var run = voiceDraft(ra, key: 0, zone: zone, today: today, imperial: true)
        run.distance = "3"; run.exerciseMinutes = "30"
        let rb = run.toApplyRequest(zone, "Europe/London", now, true)
        XCTAssertEqual(rb.distance_m ?? 0, 4828.032, accuracy: 1e-6)
        XCTAssertEqual(rb.duration_min, 30)

        var sa = action("supplement"); sa.supplement_name = "Quercetin"
        var supp = voiceDraft(sa, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(supp.toApplyRequest(zone, "UTC", now, false).supplement_name, "Quercetin")
        supp.supplementId = "s1"
        XCTAssertNil(supp.toApplyRequest(zone, "UTC", now, false).supplement_name)

        var wa = action("water"); wa.value = 250
        let wb = voiceDraft(wa, key: 0, zone: zone, today: today, imperial: false).toApplyRequest(zone, "UTC", now, false)
        XCTAssertEqual(wb.metric_type, "other")
        XCTAssertEqual(wb.custom_metric, "hydration")
        XCTAssertEqual(wb.unit, "ml")
    }

    func testACandidatePickNamesTheSupplementInTheHeadline() {
        var a = action("supplement")
        a.candidates = [
            VoiceIntentCandidate(supplement_id: "a", name: "Vitamin D3"),
            VoiceIntentCandidate(supplement_id: "b", name: "Vitamin B12"),
        ]
        var r = voiceDraft(a, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(r.supplementId, "a")
        r.supplementId = "b"
        XCTAssertEqual(VoiceLabels.headline(r.toAction(false)), "Log Vitamin B12 for Alex")
    }

    func testMeasurementRowsRunTheLogDialogSoftConfirms() {
        var ba = action("measurement"); ba.metric_type = "blood_pressure"; ba.value = 80; ba.value2 = 120; ba.unit = "mmHg"
        let bp = voiceDraft(ba, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(bp.softPrompt(nil, zone, now), "Diastolic is higher than systolic — did you swap them?")
        let prev = MeasurementOut(
            id: "p", member_id: "m1", metric_type: "weight", unit: "kg",
            measured_at: "2026-09-27T08:00:00Z", value: 82, source: "manual",canonical_value:82,canonical_unit:"kg",canonical_status:"ready",canonical_version:1
        )
        var wa = action("measurement"); wa.metric_type = "weight"; wa.value = 181; wa.unit = "kg"
        var w = voiceDraft(wa, key: 0, zone: zone, today: today, imperial: false)
        XCTAssertEqual(w.softPrompt(prev, zone, now), "That's a big change from your last reading. Did you mean 181 lb?")
        w.value = "82.4"
        XCTAssertNil(w.softPrompt(prev, zone, now))
        var water = action("water"); water.value = 250
        XCTAssertNil(voiceDraft(water, key: 0, zone: zone, today: today, imperial: false).softPrompt(prev, zone, now))
    }

    func testUndoTargetsEveryCreatedRowButNeverAJournalMerge() {
        let results = [
            VoiceApplyOut(kind: "food", summary: "Logged", resource: "nutrition", created_ids: ["f1", "f2"]),
            VoiceApplyOut(kind: "journal", summary: "Added to your journal", resource: "journal"),
            VoiceApplyOut(kind: "supplement", summary: "Logged", resource: "supplements", created_ids: ["i1"]),
        ]
        let targets = voiceUndoTargets(results)
        XCTAssertEqual(targets.map(\.0), ["nutrition", "nutrition", "supplements"])
        XCTAssertEqual(targets.map(\.1), ["f1", "f2", "i1"])
        XCTAssertEqual(VoiceLabels.savedMessage(results, false), "Logged 3 items")
        XCTAssertEqual(VoiceLabels.savedMessage([results[1]], false), "Added to your journal")
        XCTAssertEqual(VoiceLabels.savedMessage([results[0]], false), "Logged")
        XCTAssertEqual(VoiceLabels.savedMessage([], true), "Already logged")
    }

    func testATransportFailureReadsAsOffline() {
        XCTAssertTrue(isVoiceOffline(URLError(.notConnectedToInternet)))
        XCTAssertFalse(isVoiceOffline(ApiError.http(status: 500, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertEqual(
            VoiceLabels.OFFLINE,
            "Voice logging needs a connection. You can still log from the quick-log buttons."
        )
    }

    // MARK: capture helpers (twin: android VoiceCaptureTest.kt)

    func testHypothesesSplitIntoTextAndAtMostFiveAlternatives() {
        XCTAssertNil(splitHypotheses([" ", ""]))
        let s = splitHypotheses([" took my vitamin d ", "took my vitamin b", "Took my vitamin D", "", "took my vitamin e"])
        XCTAssertEqual(s?.0, "took my vitamin d")
        XCTAssertEqual(s?.1, ["took my vitamin b", "took my vitamin e"])
        let many = splitHypotheses((1 ... 8).map { "h\($0)" })
        XCTAssertEqual(many?.0, "h1")
        XCTAssertEqual(many?.1, ["h2", "h3", "h4", "h5", "h6"])
    }

    func testBiasingPutsRegimenNamesFirstDeduplicatedAndCapped() {
        let b = biasingStrings([" Metformin ", "Vitamin D3", "metformin", "", "Weight"])
        XCTAssertEqual(Array(b.prefix(3)), ["Metformin", "Vitamin D3", "Weight"])
        XCTAssertEqual(b.filter { $0.lowercased() == "weight" }.count, 1)
        XCTAssertEqual(b.count, VOICE_BIAS_WORDS.count + 2)
        XCTAssertEqual(biasingStrings((1 ... 150).map { "item \($0)" }).count, 100)
    }

    func testTheSilenceTimerMatchesAndroid() {
        XCTAssertEqual(SILENCE_STOP_SECONDS, 1.6)
    }

    /// Releasing a recogniser can freeze the screen until the system's speech service answers, so
    /// every app shell shares one that is never released.
    @MainActor func testEveryShellSharesOneSpeechRecogniser() throws {
        func recogniser() throws -> SFSpeechRecognizer {
            try XCTUnwrap(Mirror(reflecting: SpeechCapture()).children.lazy.compactMap { $0.value as? SFSpeechRecognizer }.first)
        }
        let first = try recogniser(), second = try recogniser()
        XCTAssertIdentical(first, second)
    }
}
