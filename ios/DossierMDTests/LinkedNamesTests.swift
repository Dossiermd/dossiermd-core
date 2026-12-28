import XCTest
@testable import DossierMD

/// Twin: web linkedNames.test.ts ↔ Android LinkedNamesTest.kt.
final class LinkedNamesTests: XCTestCase {
    func testAnotherFamilysPersonIsNeverBlank() {
        XCTAssertEqual(relativeName("Rose Smith", "Smith family"), "Rose Smith")
        XCTAssertEqual(relativeName(nil, "Smith family"), "Relative from Smith family")
        XCTAssertEqual(relativeName("", "Smith family"), "Relative from Smith family")
        XCTAssertEqual(relativeName(nil, nil), "Relative from another family")
        XCTAssertEqual(ownRelativeName("Grandma"), "Grandma")
        XCTAssertEqual(ownRelativeName(nil), "Your relative")
    }

    func testTheNotesSayWhatAnOfferShowsAndWhyOneCantBeConfirmed() {
        XCTAssertEqual(offerNote("Smith family"),
                       "Smith family will see this person's name and birth year, and choose who it is in their family.")
        XCTAssertEqual(unreadableOfferNote("Smith family"),
                       "We can't show who this is, so you can't confirm it. Dismiss it and ask Smith family to send it again.")
    }

    func testEachFamilySeesItsOwnPersonFirst() {
        var link = MemberLinkOut(id: "l1", connection_id: "c1", status: "confirmed", a_family_id: "f2", a_member_id: "x1",
                                 b_family_id: "f1", b_member_id: "m1", b_member_name: "Maya")
        XCTAssertEqual(link.names("f1", "Smith family").mine, "Maya")
        XCTAssertEqual(link.names("f1", "Smith family").theirs, "Relative from Smith family")
        XCTAssertEqual(link.names("f2", "Jones family").mine, "Your relative")
        XCTAssertEqual(link.names("f2", "Jones family").theirs, "Maya")
        link.a_member_name = "Sam"
        link.a_member_birth_year = 1980
        XCTAssertEqual(link.offeredPerson("Smith family"), "Sam (born 1980)")
    }
}
