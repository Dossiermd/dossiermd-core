import XCTest
@testable import DossierMD

/// Clinical text vectors. TWIN: web `clinicalText.test.ts` ↔ Android `ClinicalTextTest.kt` ↔ server
/// `app/services/clinical_text.py`.
final class ClinicalTextTests: XCTestCase {
    func testCountsUtf8BytesNotCharacters() {
        XCTAssertFalse(clinicalTextTooLarge(String(repeating: "a", count: 16_384)))
        XCTAssertTrue(clinicalTextTooLarge(String(repeating: "a", count: 16_385)))
        let pills = String(repeating: "💊", count: 4_096) // 4 bytes each: exactly 16 KiB
        XCTAssertFalse(clinicalTextTooLarge(pills))
        XCTAssertTrue(clinicalTextTooLarge(pills + "a"))
        XCTAssertFalse(clinicalTextTooLarge(nil))
        XCTAssertFalse(clinicalTextTooLarge(""))
    }

    func testTheMessageIsTheServers() {
        XCTAssertEqual(CLINICAL_TEXT_MAX_BYTES, 16_384)
        XCTAssertEqual(CLINICAL_TEXT_MESSAGE, "This field is too long. Use 16 KiB or less.")
        XCTAssertEqual(clinicalTextError(String(repeating: "a", count: 16_385)), CLINICAL_TEXT_MESSAGE)
        XCTAssertNil(clinicalTextError("fine"))
    }

    func testTheImmunisationBoundaryChecksAllFourTextFields() {
        let big = String(repeating: "a", count: 16_385)
        let base = ImmunizationCreate(member_id: "m", vaccine_code: "mmr")
        XCTAssertFalse(immunizationTextTooLarge(base))
        var lot = base; lot.lot = big
        var provider = base; provider.provider = big
        var site = base; site.site = big
        var notes = base; notes.notes = big
        for body in [lot, provider, site, notes] { XCTAssertTrue(immunizationTextTooLarge(body)) }
    }

    func testAnOversizedJournalEntryCannotBeSaved() {
        let read: LoadState<[JournalEntryOut]> = .loaded([])
        XCTAssertTrue(journalSaveEnabled(read, text: String(repeating: "a", count: 16_384), hasOtherContent: false))
        XCTAssertFalse(journalSaveEnabled(read, text: String(repeating: "a", count: 16_385), hasOtherContent: false))
    }
}
