import XCTest
@testable import DossierMD

// TWIN: Android ui/onboarding/TargetsStepTest.kt + DeviceMoreDocsEmailStepsTest.kt ↔ web
// TargetsStep.test.tsx / MoreDocumentsStep / EmailInStep / DeviceStep tests. Same vectors.
final class OnboardingStepsBTests: XCTestCase {
    // MARK: More documents, Email-in, Device

    func testDocumentCountLineHasRealPlurals() {
        XCTAssertEqual("1 document uploaded.", documentsUploadedLine(1))
        XCTAssertEqual("2 documents uploaded.", documentsUploadedLine(2))
    }

    func testEmailInIsOfferedOnlyToPeopleWhoCanEdit() {
        XCTAssertTrue(emailInAvailable(true))
        XCTAssertFalse(emailInAvailable(false))
        XCTAssertEqual("Email-in is not available on this account.", EMAIL_IN_UNAVAILABLE)
    }

    func testARecapItemExistsOnlyOnceAccessWasAskedFor() {
        XCTAssertNil(deviceRecap(false))
        XCTAssertEqual(RecapItem(kind: "device", id: "apple_health", label: "Apple Health connected", route: "integrations"),
                       deviceRecap(true))
    }

    func testStatusLineIsHonestAboutAvailability() {
        XCTAssertEqual(DEVICE_NOT_AVAILABLE, deviceStatusLine(false, false))
        XCTAssertEqual(DEVICE_NOT_AVAILABLE, deviceStatusLine(false, true))
        XCTAssertEqual("Not connected yet.", deviceStatusLine(true, false))
        XCTAssertTrue(deviceStatusLine(true, true).hasPrefix("Connected."))
    }

    func testTheCloudNoteSendsPeopleToIntegrations() {
        XCTAssertTrue(DEVICE_CLOUD_NOTE.contains("Integrations"))
    }

    // MARK: Targets

    func testBlankFieldsSendNothingAndAreNotProblems() {
        for f in TargetField.allCases { XCTAssertEqual(TargetCheck(value: nil, problem: nil), checkTarget(f, "  "), f.key) }
    }

    func testWholeNumberFieldsAcceptOnlyDigitsInRange() {
        XCTAssertEqual(1900.0, checkTarget(.calories, "1900").value)
        XCTAssertEqual(21.0, checkTarget(.workouts, "21").value)
        XCTAssertNil(checkTarget(.workouts, "22").value)
        XCTAssertNil(checkTarget(.workouts, "0").value)
        XCTAssertNil(checkTarget(.calories, "20001").value)
        XCTAssertNil(checkTarget(.calories, "19.5").value)
        XCTAssertNil(checkTarget(.steps, "8,000").value)
        XCTAssertEqual("Enter a whole number of steps, up to 100000.", checkTarget(.steps, "100001").problem)
        XCTAssertEqual(8000.0, checkTarget(.steps, "8000").value)
    }

    func testSleepHoursAreValidFourToFourteenAndAcceptACommaDecimal() {
        XCTAssertEqual(7.5, checkTarget(.sleep, "7,5").value)
        XCTAssertEqual(4.0, checkTarget(.sleep, "4").value)
        XCTAssertEqual(14.0, checkTarget(.sleep, "14").value)
        for bad in ["3.9", "14.5", "abc"] {
            let c = checkTarget(.sleep, bad)
            XCTAssertNil(c.value, bad)
            XCTAssertEqual("Enter a number between 4 and 14 hours.", c.problem, bad)
        }
    }

    func testHoursBecomeMinutesAndTheMemberPatchCarriesOnlyThatField() {
        XCTAssertEqual(450, sleepTargetMinutes(7.5))
        XCTAssertEqual(480, sleepTargetMinutes(8.0))
        XCTAssertEqual(#"{"sleep_target_min":450}"#, sleepTargetJson(7.5))
    }

    func testWeightMustBeAboveZero() {
        XCTAssertEqual(165.5, checkTarget(.weight, "165,5").value)
        XCTAssertEqual("Enter a weight above zero.", checkTarget(.weight, "0").problem)
        XCTAssertNil(checkTarget(.weight, "-3").value)
    }

    func testWeightFollowsTheAccountUnits() {
        XCTAssertEqual("lb", targetWeightUnit("imperial"))
        XCTAssertEqual("kg", targetWeightUnit("metric"))
        XCTAssertEqual("kg", targetWeightUnit(nil))
    }

    func testTheUnderAdultSentenceIsPlain() {
        XCTAssertEqual("Weight goals aren't offered for children, so this one was skipped.", CHILD_WEIGHT_NOTE)
    }

    func testNutritionPutKeepsEverythingButTheCalories() {
        let g = NutritionGoalOut(member_id: "m", calorie_target: 2000, protein_g: 100, carbs_g: 250, fat_g: 67,
                                 water_target_ml: 1800, dri_preset: "us", nutrient_targets: ["fiber": 30.0], meals: ["a"])
        let body = nutritionGoalWithCalories(g, 1900)
        XCTAssertEqual(1900, body.calorie_target)
        XCTAssertEqual(100, body.protein_g); XCTAssertEqual(250, body.carbs_g); XCTAssertEqual(67, body.fat_g)
        XCTAssertEqual(1800, body.water_target_ml); XCTAssertEqual("us", body.dri_preset)
        XCTAssertEqual(["fiber": 30.0], body.nutrient_targets)
    }

    func testWorkoutPutKeepsEverythingButTheSessions() {
        let g = WorkoutGoalOut(member_id: "m", weekly_sessions_target: 3, weekly_active_minutes_target: 150,
                               weekly_sets_target: 40, weekly_distance_m_target: 5000, max_hr_override: 180, resting_hr: 55)
        let body = workoutGoalWithSessions(g, 4)
        XCTAssertEqual(4, body.weekly_sessions_target)
        XCTAssertEqual(150, body.weekly_active_minutes_target); XCTAssertEqual(40, body.weekly_sets_target)
        XCTAssertEqual(5000, body.weekly_distance_m_target); XCTAssertEqual(180, body.max_hr_override)
        XCTAssertEqual(55, body.resting_hr)
    }

    func testWeightGoalAndChartTargetBodies() {
        let goal = weightGoalBody(165.5, "lb", "2026-11-04")
        XCTAssertEqual(165.5, goal.target_value); XCTAssertEqual("lb", goal.unit)
        XCTAssertNil(goal.start_value); XCTAssertEqual("2026-11-04", goal.start_date); XCTAssertNil(goal.target_date)
        XCTAssertTrue(goal.active)
        let range = weightChartTarget("self", 165.5, "lb")
        XCTAssertEqual("weight", range.metric_type); XCTAssertEqual("lb", range.unit); XCTAssertEqual(165.5, range.target)
        XCTAssertNil(range.low); XCTAssertNil(range.high)
    }

    func testStepsAreARangeWithATargetOnly() {
        let r = stepsTarget("self", 8000.0)
        XCTAssertEqual("steps", r.metric_type); XCTAssertEqual("steps", r.unit); XCTAssertEqual(8000.0, r.target)
        XCTAssertNil(r.low); XCTAssertNil(r.high); XCTAssertNil(r.custom_metric)
    }

    func testReplayKeepsAnExistingWeightGoalsStartAndDate() {
        let existing = WeightGoalOut(member_id: "self", target_value: 80, unit: "kg", start_value: 92,
                                     start_date: "2026-01-02", target_date: "2026-12-31")
        let goal = weightGoalBody(75.0, "kg", "2026-11-04", existing)
        XCTAssertEqual(75.0, goal.target_value)
        XCTAssertEqual(92.0, goal.start_value); XCTAssertEqual("2026-01-02", goal.start_date)
        XCTAssertEqual("2026-12-31", goal.target_date)
    }

    func testReplayKeepsABandInTheSameUnitAndChangesOnlyTheTarget() {
        let steps = MetricRangeOut(id: "r1", member_id: "self", metric_type: "steps", unit: "steps", low: 6000, high: 20000, target: 7000)
        let r = stepsTarget("self", 8000.0, [steps])
        XCTAssertEqual(6000, r.low); XCTAssertEqual(20000, r.high); XCTAssertEqual(8000, r.target)
        // A band in another unit is not carried over: its numbers would mean something else.
        let lb = MetricRangeOut(id: "r2", member_id: "self", metric_type: "weight", unit: "lb", low: 150, high: 190)
        let w = weightChartTarget("self", 75.0, "kg", [lb, steps])
        XCTAssertNil(w.low); XCTAssertNil(w.high); XCTAssertEqual(75, w.target)
        // Another person's row never leaks in.
        XCTAssertNil(stepsTarget("other", 8000.0, [steps]).low)
    }

    func testEachSavedFieldIsARecapItem() {
        XCTAssertEqual(RecapItem(kind: "target", id: "calories", label: "Daily calories: 1900 kcal", route: "nutrition"),
                       targetRecap(.calories, 1900.0, "kg", "s"))
        XCTAssertEqual(RecapItem(kind: "target", id: "weight", label: "Weight goal: 165.5 lb", route: "measurements/s"),
                       targetRecap(.weight, 165.5, "lb", "s"))
        XCTAssertEqual("Weight goal: 70 kg", targetRecap(.weight, 70.0, "kg", "s").label)
        XCTAssertEqual(RecapItem(kind: "target", id: "workouts", label: "Workouts per week: 4", route: "exercise"),
                       targetRecap(.workouts, 4.0, "kg", "s"))
        XCTAssertEqual(RecapItem(kind: "target", id: "steps", label: "Daily steps: 8000", route: "measurements/s"),
                       targetRecap(.steps, 8000.0, "kg", "s"))
        XCTAssertEqual(RecapItem(kind: "target", id: "sleep", label: "Sleep target: 7.5 hours", route: "sleep"),
                       targetRecap(.sleep, 7.5, "kg", "s"))
    }

    // MARK: Source tripwires for the new write sites

    private static func read(_ relative: String) throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent(relative)
        return try String(contentsOf: file, encoding: .utf8)
    }

    /// A target whose page is switched off is not offered. TWIN: web/Android TargetsStep tests.
    func testTargetsFollowTheirPagesFlags() throws {
        XCTAssertEqual(TargetField.allCases.map(\.flag), ["nutrition", nil, "exercise", nil, "sleep"])
        let step = try Self.read("DossierMD/Screens/Onboarding/TargetsStep.swift")
        for field in ["calories", "workouts", "sleep"] {
            XCTAssertTrue(step.contains("if shows(.\(field)) {"), "\(field) ignores its flag")
        }
    }

    /// The sleep PATCH sends the hand-built single-field body, never the shared member DTO.
    func testTheSleepPatchSendsOnlyItsOwnField() throws {
        let step = try Self.read("DossierMD/Screens/Onboarding/TargetsStep.swift")
        XCTAssertTrue(step.contains("updateMemberSleepTarget(fid, me, bodyJson: sleepTargetJson(value))"))
        XCTAssertFalse(step.contains("FamilyMemberCreate"), "the sleep target must not ride the full member DTO")
        let api = try Self.read("DossierMD/Data/ApiService.swift")
        XCTAssertTrue(api.contains("func updateMemberSleepTarget("))
    }
}
