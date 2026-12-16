import XCTest
@testable import DossierMD

// TWIN: web/src/components/onboarding/{Medication,Lab,Relatives,Invite}Step.test.tsx ↔ Android
// OnboardingStepsATest.kt.
//
// The pure decisions of the four follow-up steps that write (Screens/Onboarding/OnboardingStepsLogic.swift):
// request bodies, who may save, the person-limit sentence and the recap items, on the web vectors.
final class OnboardingStepsATests: XCTestCase {
    private func json<T: Encodable>(_ value: T) throws -> [String: Any] {
        let data = try JSONEncoder().encode(value)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    // MARK: Medication

    private func metformin() -> SupplementCatalogItemOut {
        SupplementCatalogItemOut(id: "c1", name: "Metformin", default_dose: 500, default_unit: "mg",
                                 form: "tablet", category: "other", unii: "9100L32L2N")
    }

    func testAMedicationIsSavedAsTypedWithTheChosenPreset() throws {
        let body = medicationCreateBody(memberId: "self-1", typed: "  Metformin ", picked: nil, presetKey: "twice",
                                        tz: "Europe/Zurich", startedOn: "2026-11-04", keepPrivate: false)
        XCTAssertEqual("self-1", body.member_id)
        XCTAssertEqual("medication", body.kind)
        XCTAssertEqual("Metformin", body.name)
        XCTAssertNil(body.dose)
        XCTAssertNil(body.dose_unit)
        XCTAssertNil(body.form)
        XCTAssertEqual("other", body.supplement_class)
        XCTAssertNil(body.unii_code)
        XCTAssertNil(body.unii_display)
        XCTAssertEqual("2026-11-04", body.started_on)
        XCTAssertEqual("twice_daily", body.frequency)
        XCTAssertEqual(false, body.exclude_from_processing)
        let schedule = try XCTUnwrap(body.schedule)
        XCTAssertEqual("daily", schedule.pattern)
        XCTAssertEqual(1, schedule.every)
        XCTAssertEqual([], schedule.weekdays)
        XCTAssertEqual(["08:00", "20:00"], schedule.slots.map { $0.time })
        XCTAssertEqual([nil, nil], schedule.slots.map { $0.label })
        XCTAssertFalse(schedule.remind)
        XCTAssertEqual("Europe/Zurich", schedule.tz)
    }

    func testEveryPresetStartsOnItsOwnTimes() {
        for preset in SCHEDULE_PRESETS {
            let body = medicationCreateBody(memberId: "m", typed: "X", picked: nil, presetKey: preset.key,
                                            tz: "UTC", startedOn: "2026-11-04", keepPrivate: nil)
            XCTAssertEqual(preset.slots.map { $0.time }, body.schedule?.slots.map { $0.time }, preset.key)
        }
    }

    func testAPickedCatalogueItemCarriesItsDoseFormClassAndCode() {
        let item = metformin()
        XCTAssertEqual(item, pickedCatalogueItem([item], typed: " metformin "))
        XCTAssertNil(pickedCatalogueItem([item], typed: "Metfor"))
        let body = medicationCreateBody(memberId: "self-1", typed: "Metformin", picked: item, presetKey: "once",
                                        tz: "UTC", startedOn: "2026-11-04", keepPrivate: false)
        XCTAssertEqual(500, body.dose)
        XCTAssertEqual("mg", body.dose_unit)
        XCTAssertEqual("tablet", body.form)
        XCTAssertEqual("other", body.supplement_class)
        XCTAssertEqual("9100L32L2N", body.unii_code)
        XCTAssertEqual("Metformin", body.unii_display)
        XCTAssertEqual("daily", body.frequency)
    }

    func testAListedDoseWithoutAUnitIsLeftOutBecauseTheServerTakesBothOrNeither() {
        let item = SupplementCatalogItemOut(id: "c2", name: "Ramipril", default_dose: 5, default_unit: nil)
        let body = medicationCreateBody(memberId: "m", typed: "Ramipril", picked: item, presetKey: "once",
                                        tz: "UTC", startedOn: "2026-11-04", keepPrivate: nil)
        XCTAssertNil(body.dose)
        XCTAssertNil(body.dose_unit)
    }

    func testANewMedicationFollowsTheSpacesPrivateDefault() throws {
        func sent(_ keepPrivate: Bool?) throws -> Any? {
            let body = medicationCreateBody(memberId: "m", typed: "Ramipril", picked: nil, presetKey: "once",
                                            tz: "UTC", startedOn: "2026-11-04", keepPrivate: keepPrivate)
            return try json(body)["exclude_from_processing"]
        }
        XCTAssertEqual(true, try sent(true) as? Bool)
        XCTAssertEqual(false, try sent(false) as? Bool)
        // The session's usage had not loaded: fail closed to private (the server's own default is not).
        XCTAssertEqual(true, try sent(nil) as? Bool)
    }

    // MARK: Lab result

    private let hba1c = AnalyteCatalogEntry(key: "hba1c", label: "HbA1c", unit: "%", ref_low: 4, ref_high: 5.6, category: "diabetes")
    private let potassium = AnalyteCatalogEntry(key: "potassium", label: "Potassium", unit: "mmol/L", ref_low: 3.5,
                                                ref_high: 5.1, category: "renal")

    func testSaveNeedsANameThatMakesAnAnalyteKeyAndANumber() {
        XCTAssertFalse(labQuickValid(typed: "", value: 6.2))
        XCTAssertFalse(labQuickValid(typed: "  ", value: 6.2))
        XCTAssertFalse(labQuickValid(typed: "%%", value: 6.2))
        XCTAssertFalse(labQuickValid(typed: "HbA1c", value: nil))
        XCTAssertTrue(labQuickValid(typed: "HbA1c", value: 6.2))
        XCTAssertNil(labNumber("abc"))
        XCTAssertEqual(6.2, labNumber("6,2"))
        XCTAssertEqual(6.2, labNumber("6.2"))
    }

    func testAListedAnalyteIsSavedAsAOneResultPanelWithItsRange() throws {
        let entry = labAnalyteMatch([hba1c, potassium], typed: " hba1c ")
        XCTAssertEqual(hba1c, entry)
        let body = labQuickBody(memberId: "self-1", typed: "hba1c", entry: entry, value: 6.2, unit: "%",
                                collectedOn: "2026-11-04", keepPrivate: false)
        XCTAssertEqual("self-1", body.member_id)
        XCTAssertEqual("custom", body.panel_type)
        XCTAssertEqual("HbA1c", body.panel_name)
        XCTAssertEqual("2026-11-04", body.collected_on)
        XCTAssertFalse(body.fasting)
        XCTAssertEqual(false, body.exclude_from_processing)
        XCTAssertEqual(1, body.results.count)
        let result = body.results[0]
        XCTAssertEqual("hba1c", result.analyte)
        XCTAssertEqual(6.2, result.value)
        XCTAssertEqual("%", result.unit)
        XCTAssertEqual(4, result.ref_low)
        XCTAssertEqual(5.6, result.ref_high)
        // The catalogue range saved unchanged is an accepted SUGGESTED range.
        XCTAssertEqual("suggested", result.ref_source)
    }

    // TWIN: Android LabStepTest.theSuggestedRangeItWillSaveIsShownFirst ↔ web LabStep.test.tsx.
    func testTheSuggestedRangeItWillSaveIsShownFirst() {
        XCTAssertEqual("Suggested range 3.5–5.1 mmol/L. Saving accepts it; you can change it later in Labs.",
                       labQuickRangeNote(potassium, unit: "mmol/L", locale: "en-GB"))
        XCTAssertEqual("Suggested range 4.0–5.6 %. Saving accepts it; you can change it later in Labs.",
                       labQuickRangeNote(hba1c, unit: "%", locale: "en-GB"))
        // It names the unit the person typed and will save, trimmed — not the catalogue's spelling.
        XCTAssertEqual("Suggested range 3.5–5.1 MMOL/l. Saving accepts it; you can change it later in Labs.",
                       labQuickRangeNote(potassium, unit: " MMOL/l ", locale: "en-GB"))
        // A unitless entry and a blank unit name no unit (the fixture's second vector).
        let tsh = AnalyteCatalogEntry(key: "tsh", label: "TSH", ref_low: 0.4, ref_high: 4)
        XCTAssertEqual("Suggested range 0.4–4. Saving accepts it; you can change it later in Labs.",
                       labQuickRangeNote(tsh, unit: "", locale: "en-GB"))
        let ldl = AnalyteCatalogEntry(key: "ldl", label: "LDL", unit: "mmol/L", ref_high: 3)
        XCTAssertEqual("Suggested range ≤ 3 mmol/L. Saving accepts it; you can change it later in Labs.",
                       labQuickRangeNote(ldl, unit: "mmol/L", locale: "en-GB"))
    }

    func testNoRangeAppliesSoNothingIsShownOrSent() {
        XCTAssertNil(labQuickRangeNote(hba1c, unit: "mmol/mol", locale: "en-GB"))
        XCTAssertNil(labQuickRangeNote(nil, unit: "IU/mL", locale: "en-GB"))
        let bare = AnalyteCatalogEntry(key: "ferritin", label: "Ferritin", unit: "µg/L")
        XCTAssertNil(labQuickRangeNote(bare, unit: "µg/L", locale: "en-GB"))
        XCTAssertNil(labQuickBody(memberId: "m", typed: "Ferritin", entry: bare, value: 40, unit: "µg/L",
                                  collectedOn: "2026-11-04", keepPrivate: nil).results[0].ref_source)
    }

    func testAnUnlistedAnalyteIsSavedUnderASlugWithNoRange() {
        XCTAssertNil(labAnalyteMatch([hba1c, potassium], typed: "Anti-Xa level"))
        let body = labQuickBody(memberId: "self-1", typed: "Anti-Xa level", entry: nil, value: 0.7, unit: "IU/mL",
                                collectedOn: "2026-11-04", keepPrivate: nil)
        XCTAssertEqual("Anti-Xa level", body.panel_name)
        XCTAssertEqual("anti_xa_level", body.results[0].analyte)
        XCTAssertEqual("IU/mL", body.results[0].unit)
        XCTAssertNil(body.results[0].ref_low)
        XCTAssertNil(body.results[0].ref_high)
        XCTAssertNil(body.results[0].ref_source)
    }

    func testTheCatalogueRangeIsNotSentForAUnitItWasNotWrittenIn() {
        XCTAssertTrue(labSameUnit(" % ", "%"))
        XCTAssertTrue(labSameUnit("MMOL/L", "mmol/l"))
        XCTAssertFalse(labSameUnit("mmol/mol", "%"))
        XCTAssertNil(labQuickRange(hba1c, unit: "mmol/mol"))
        let body = labQuickBody(memberId: "m", typed: "HbA1c", entry: hba1c, value: 42, unit: "mmol/mol",
                                collectedOn: "2026-11-04", keepPrivate: nil)
        XCTAssertEqual("hba1c", body.results[0].analyte)
        XCTAssertEqual(42, body.results[0].value)
        XCTAssertEqual("mmol/mol", body.results[0].unit)
        XCTAssertNil(body.results[0].ref_low)
        XCTAssertNil(body.results[0].ref_high)
    }

    func testALabResultFailsClosedToPrivateWhenTheSpaceDefaultIsUnknown() {
        func sent(_ keepPrivate: Bool?) -> Bool? {
            labQuickBody(memberId: "m", typed: "HbA1c", entry: hba1c, value: 6.2, unit: "%",
                         collectedOn: "2026-11-04", keepPrivate: keepPrivate).exclude_from_processing
        }
        XCTAssertEqual(true, sent(nil))
        XCTAssertEqual(true, sent(true))
        XCTAssertEqual(false, sent(false))
    }

    func testABlankUnitIsLeftOutOfTheResult() {
        let body = labQuickBody(memberId: "m", typed: "Anti-Xa level", entry: nil, value: 0.7, unit: "  ",
                                collectedOn: "2026-11-04", keepPrivate: nil)
        XCTAssertNil(body.results[0].unit)
    }

    func testTheFlagPreviewComparesWithTheRangeOnly() {
        let range = labQuickRange(hba1c, unit: "%")
        XCTAssertEqual("High", previewFlag(6, range?.low, range?.high))
        XCTAssertEqual("Normal", previewFlag(5, range?.low, range?.high))
        // Our catalogue never says critical; only a report's own flag can.
        let potassiumRange = labQuickRange(potassium, unit: "mmol/L")
        XCTAssertEqual("High", previewFlag(7, potassiumRange?.low, potassiumRange?.high))
    }

    func testTypingFiltersTheListedAnalytesAndNeverOffersTheExactMatchAgain() {
        XCTAssertEqual([], labSuggestions([hba1c, potassium], typed: ""))
        XCTAssertEqual([potassium], labSuggestions([hba1c, potassium], typed: "pot"))
        XCTAssertEqual([], labSuggestions([hba1c, potassium], typed: "Potassium"))
        XCTAssertEqual(2, labSuggestions([hba1c, potassium], typed: "a").count)
    }

    func testTheLabRecapLineIsWhatWasTyped() {
        XCTAssertEqual("HbA1c 6,2 %", labRecapLabel(panelName: "HbA1c", rawValue: " 6,2 ", unit: "%"))
        XCTAssertEqual("Anti-Xa level 0.7", labRecapLabel(panelName: "Anti-Xa level", rawValue: "0.7", unit: " "))
    }

    // MARK: Relatives

    func testTheStepOffersMotherFatherSisterBrotherFirstAndNoPartner() {
        XCTAssertEqual(["Mother", "Father", "Sister", "Brother"], RELATIVE_CHOICES.prefix(4).map { $0.label })
        XCTAssertEqual(["Parent", "Son", "Daughter", "Child", "Sibling"], RELATIVE_CHOICES.dropFirst(4).map { $0.label })
        XCTAssertFalse(RELATIVE_CHOICES.contains { $0.relation == "partner" })
        // No preselection and no silent fallback; "No relationship recorded" is deliberate.
        XCTAssertNil(relativeChoice("nonsense"))
        XCTAssertEqual("", DEFAULT_RELATIVE)
        XCTAssertFalse(relativeTermReady(DEFAULT_RELATIVE))
        XCTAssertTrue(relativeTermReady("none"))
        XCTAssertTrue(relativeTermReady("Mother"))
        XCTAssertEqual("No relationship recorded", RELATIVE_NO_EDGE.1)
    }

    func testNoRelationshipRecordedSendsNoEdge() throws {
        let body = relativeCreateBody(name: "Ann", choice: relativeChoice("none"), birthYear: nil, selfId: "self-1")
        XCTAssertNil(body.relationship)
        XCTAssertNil(try json(body)["relationship"])
        XCTAssertNil(body.sex)
    }

    func testARelativeIsOnePersonWithTheLinkInTheSameRequest() throws {
        let body = relativeCreateBody(name: " Ann ", choice: relativeChoice("Sister"), birthYear: 1985, selfId: "self-1")
        let sent = try json(body)
        XCTAssertEqual("Ann", sent["display_name"] as? String)
        XCTAssertEqual("female", sent["sex"] as? String)
        XCTAssertEqual(1985, sent["birth_year"] as? Int)
        let relationship = try XCTUnwrap(sent["relationship"] as? [String: Any])
        XCTAssertEqual("self-1", relationship["other_member_id"] as? String)
        XCTAssertEqual("sibling", relationship["relation_type"] as? String)
        XCTAssertEqual(true, relationship["new_is_parent"] as? Bool)
        XCTAssertEqual(true, relationship["link_shared_parents"] as? Bool)
        XCTAssertEqual(false, relationship["half"] as? Bool)
        XCTAssertEqual(true, relationship["biological"] as? Bool)
    }

    func testAMotherIsTheParentAndASonOrDaughterTheChild() throws {
        let mother = relativeCreateBody(name: "Rose", choice: relativeChoice("Mother"), birthYear: nil, selfId: "s")
        XCTAssertEqual("female", mother.sex)
        XCTAssertNil(try json(mother)["birth_year"])
        XCTAssertEqual("parent", mother.relationship?.relation_type)
        XCTAssertEqual(true, mother.relationship?.new_is_parent)
        let son = relativeCreateBody(name: "Tom", choice: relativeChoice("Son"), birthYear: nil, selfId: "s")
        XCTAssertEqual("male", son.sex)
        XCTAssertEqual("parent", son.relationship?.relation_type)
        XCTAssertEqual(false, son.relationship?.new_is_parent)
        let child = relativeCreateBody(name: "Kit", choice: relativeChoice("Child"), birthYear: nil, selfId: "s")
        XCTAssertNil(child.sex)
        XCTAssertEqual(false, child.relationship?.new_is_parent)
    }

    func testTheBirthYearIsBlankOrAWholeYearFrom1850ToNow() {
        XCTAssertTrue(relativeBirthYear("", currentYear: 2026).ok)
        XCTAssertNil(relativeBirthYear("", currentYear: 2026).year)
        XCTAssertEqual(1985, relativeBirthYear("1985", currentYear: 2026).year)
        XCTAssertTrue(relativeBirthYear("2026", currentYear: 2026).ok)
        XCTAssertFalse(relativeBirthYear("2027", currentYear: 2026).ok)
        XCTAssertFalse(relativeBirthYear("1849", currentYear: 2026).ok)
        XCTAssertFalse(relativeBirthYear("19x5", currentYear: 2026).ok)
        XCTAssertFalse(relativeBirthYear("1985.5", currentYear: 2026).ok)
    }

    func testThePersonLimitIsOnePlainSentenceWithNoErrorCode() throws {
        let limit = ApiError.http(status: 403, body: """
            {"detail":"member limit reached (3 seats). Remove a person you no longer track, or ask your operator to raise this unit's member seat limit."}
            """, contentType: "application/json")
        let refusal = try XCTUnwrap(peopleLimitRefusal(limit, billing: true))
        XCTAssertEqual("Your plan has reached its limit for people. You can remove someone or upgrade from Settings.", refusal.message)
        XCTAssertEqual(PEOPLE_LIMIT_COPY, refusal.message)
        for banned in ["403", "member limit reached", "operator"] { XCTAssertFalse(refusal.message.contains(banned)) }
        // No upgrade line on a server that sells no plans.
        XCTAssertEqual(
            "This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit.",
            peopleLimitRefusal(limit, billing: false)?.message)
        // Another 403, a 409, and a gateway's non-JSON 403 are not the plan's limit.
        let other = ApiError.http(status: 403, body: "{\"detail\":\"read-only access\"}", contentType: "application/json")
        XCTAssertNil(peopleLimitRefusal(other, billing: true))
        let conflict = ApiError.http(status: 409, body: "{\"detail\":\"That person already exists.\"}", contentType: "application/json")
        XCTAssertNil(peopleLimitRefusal(conflict, billing: true))
        let gateway = ApiError.http(status: 403, body: "member limit reached", contentType: "text/html")
        XCTAssertNil(peopleLimitRefusal(gateway, billing: true))
        XCTAssertNil(peopleLimitRefusal(URLError(.notConnectedToInternet), billing: true))
    }

    func testTheRelativeRecapOpensThePersonAndTheLoopCountsThem() {
        XCTAssertEqual(RecapItem(kind: "relative", id: "m-9", label: "Ann", route: "person/m-9"), relativeRecapItem(id: "m-9", name: "Ann"))
        XCTAssertEqual("people", relativeRecapItem(id: "", name: "Ann").route)
        XCTAssertEqual("Added Rose.", relativeSavedLine(name: "Rose", count: 1))
        XCTAssertEqual("Added Tom. 2 relatives so far.", relativeSavedLine(name: "Tom", count: 2))
    }

    // MARK: Invite

    func testOnlyAnOwnerMayInviteAnOwner() {
        XCTAssertEqual(["viewer", "member", "admin"], inviteRoleOptions(isOwner: false))
        XCTAssertEqual(["viewer", "member", "admin", "owner"], inviteRoleOptions(isOwner: true))
    }

    func testTheIntroSaysWhetherAnEmailWillGo() {
        XCTAssertEqual("We'll email them an invite to set up their own login and join your family.", inviteStepIntro(emailConfigured: true))
        XCTAssertTrue(inviteStepIntro(emailConfigured: false).hasPrefix("Email isn't set up here, so you'll get an invite link to share"))
    }

    func testTheInviteBodyIsJustTheTrimmedEmailAndTheRole() throws {
        let sent = try json(inviteCreateBody(email: " sam@example.com ", role: "admin"))
        XCTAssertEqual(["email", "role"], sent.keys.sorted())
        XCTAssertEqual("sam@example.com", sent["email"] as? String)
        XCTAssertEqual("admin", sent["role"] as? String)
    }

    func testTheInviteAndTheOtherStepsListThemselvesInTheRecap() {
        XCTAssertEqual(RecapItem(kind: "invite", id: "i1", label: "sam@example.com", route: "users"),
                       inviteRecapItem(id: "i1", email: "sam@example.com"))
        XCTAssertEqual(RecapItem(kind: "medication", id: "med-1", label: "Metformin", route: "medications"),
                       medicationRecapItem(id: "med-1", name: "Metformin"))
        XCTAssertEqual(RecapItem(kind: "lab", id: "panel-1", label: "HbA1c 6,2 %", route: "labs"),
                       labRecapItem(id: "panel-1", label: "HbA1c 6,2 %"))
    }
}
