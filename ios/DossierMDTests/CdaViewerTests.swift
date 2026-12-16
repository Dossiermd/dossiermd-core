import XCTest
@testable import DossierMD

final class CdaViewerTests: XCTestCase {
    func testExternalEntityIsNotIncludedInTheNarrative() {
        let xml = """
        <!DOCTYPE ClinicalDocument [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
        <ClinicalDocument><title>&secret;</title></ClinicalDocument>
        """
        let text = cdaToText(Data(xml.utf8))
        XCTAssertFalse(text?.contains("root:") ?? false)
    }

    // Same vectors as web documents.test.ts and Android CdaViewerTest.kt.
    func testRefusesAnyDoctypeOrEntityDeclaration() {
        for xml in [
            "<!DOCTYPE ClinicalDocument [<!ENTITY s \"x\">]>\n<ClinicalDocument><title>&s;</title></ClinicalDocument>",
            "<?xml version=\"1.0\"?>\n<!doctype ClinicalDocument>\n<ClinicalDocument><title>Lower case</title></ClinicalDocument>",
            "<ClinicalDocument><title>Stray</title><!ENTITY s \"y\"></ClinicalDocument>",
        ] {
            XCTAssertTrue(hasXmlDeclarations(xml), xml)
            XCTAssertNil(cdaToText(Data(xml.utf8)), xml)
        }
    }

    func testStillReadsAPlainCda() {
        let xml = """
        <?xml version="1.0" encoding="UTF-8"?>
        <ClinicalDocument xmlns="urn:hl7-org:v3"><title>Discharge summary</title>
        <component><structuredBody><component><section><title>Medications</title>
        <text>Aspirin 75 mg</text></section></component></structuredBody></component></ClinicalDocument>
        """
        XCTAssertFalse(hasXmlDeclarations(xml))
        XCTAssertEqual(cdaToText(Data(xml.utf8)), "Discharge summary\n\nMedications\nAspirin 75 mg")
    }

    // Same vectors as web documents.test.ts and Android CdaViewerTest.kt. A BOM-less UTF-16/UTF-32
    // file reads as UTF-8 with a NUL beside every ASCII byte, so its DOCTYPE never matches the scan,
    // while libxml2 sniffs `3C 00 3F 00` / `00 00 00 3C` and would read it in full.
    private func entityDoc(_ encoding: String) -> String {
        "<?xml version=\"1.0\" encoding=\"\(encoding)\"?><!DOCTYPE ClinicalDocument [<!ENTITY s \"XXE-SENTINEL\">]>"
            + "<ClinicalDocument><title>&s;</title></ClinicalDocument>"
    }

    private func dose(_ encoding: String) -> String {
        "<?xml version=\"1.0\" encoding=\"\(encoding)\"?><ClinicalDocument><title>Dose</title>"
            + "<component><structuredBody><component><section><title>Medications</title><text>5 \u{00B5}g</text></section>"
            + "</component></structuredBody></component></ClinicalDocument>"
    }

    func testRefusesABomLessUtf16OrUtf32File() throws {
        let utf16 = try XCTUnwrap(entityDoc("UTF-16").data(using: .utf16LittleEndian))
        let utf32 = try XCTUnwrap(entityDoc("UTF-32").data(using: .utf32BigEndian))
        for bytes in [utf16, utf32] {
            XCTAssertFalse(hasXmlDeclarations(String(decoding: bytes, as: UTF8.self)))
            XCTAssertNil(decodeCdaText(bytes))
            XCTAssertNil(cdaToText(bytes))
        }
    }

    func testRefusesANonUtf8CdaInsteadOfRenderingReplacementCharacters() throws {
        XCTAssertNil(cdaToText(try XCTUnwrap(dose("ISO-8859-1").data(using: .isoLatin1))))
        XCTAssertEqual(cdaToText(Data(dose("UTF-8").utf8)), "Dose\n\nMedications\n5 \u{00B5}g")
    }

    func testDropsOneLeadingBomAndADeclaredEncodingCannotRereadTheScannedText() {
        XCTAssertEqual(decodeCdaText(Data([0xEF, 0xBB, 0xBF, 0x3C, 0x61, 0x2F, 0x3E])), "<a/>")
        // Only one: a second BOM stays in the text, whatever Foundation version decodes.
        XCTAssertEqual(decodeCdaText(Data([0xEF, 0xBB, 0xBF, 0xEF, 0xBB, 0xBF, 0x3C, 0x61, 0x2F, 0x3E])), "\u{FEFF}<a/>")
        let declared = "<?xml version=\"1.0\" encoding=\"UTF-16\"?><ClinicalDocument><title>Declared UTF-16</title></ClinicalDocument>"
        XCTAssertEqual(cdaToText(Data(declared.utf8)), "Declared UTF-16")
    }
}
