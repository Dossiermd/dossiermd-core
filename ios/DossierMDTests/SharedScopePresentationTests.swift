import XCTest
@testable import DossierMD

final class SharedScopePresentationTests: XCTestCase {
    func testKnownSectionsUseCanonicalNamesAndUnknownScopeIsExplicit() {
        let raw = "Report link · profile,records,measurements,labs,hereditary,future_scope"
        XCTAssertEqual("6 sections · 1 unrecognized", shareScopeSummary(raw))
        // One canonical label list on every client (twin of Android/web).
        XCTAssertEqual(["Profile & demographics", "Conditions & records", "Measurements", "Lab / test results", "Hereditary risk", "Unrecognized section: future_scope"], shareScopeLabels(raw))
        XCTAssertEqual("Food diary · Sleep", shareScopeSummary("nutrition,sleep"))
    }
    func testWireSubtitlePrefixAndDefaultScope() {
        XCTAssertEqual(["Profile & demographics", "Unrecognized section: future_scope"], shareScopeLabels("Report link · profile,future_scope"))
        XCTAssertEqual(["All sections"], shareScopeLabels("Report link · all sections"))
        XCTAssertEqual("All sections", shareScopeSummary("Report link · all sections"))
    }
}
