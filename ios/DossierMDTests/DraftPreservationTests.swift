import XCTest
@testable import DossierMD

/// Twins of Android DraftPreservationTest. SwiftUI keeps its @State through rotation;
/// the source checks protect that identity, while the timestamp vectors exercise the real helper.
final class DraftPreservationTests: XCTestCase {
    private func screen(_ name: String) throws -> String {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        return try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    func testPersonDraftKeepsSheetIdentityAndOnlyBlocksSubmissionOffline() throws {
        let people = try screen("PeopleDialogs.swift")
        let add = String(people.components(separatedBy: "struct AddMemberDialog: View {")[1]
            .components(separatedBy: "struct EditMemberDialog: View {")[0])
        XCTAssertTrue(add.contains("@ObservedObject private var offline = OfflineState.shared"))
        XCTAssertTrue(add.contains("@State private var name"))
        XCTAssertTrue(add.contains("valid: valid && !offline.offline"))
        XCTAssertTrue(add.contains("guard !offline.offline, valid,"))
        XCTAssertTrue(add.contains("Connect to add this person. Your draft is kept."))
        let tree = try screen("TreeScreen.swift")
        XCTAssertTrue(tree.contains("if addMembers == nil { addMembers = members.value }"))
        XCTAssertTrue(tree.contains("if let roster = addMembers {"))
        XCTAssertFalse(tree.contains(".id(offline"))
        let routeBuilder = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/App/RouteBuilder.swift")
        let routes = try String(contentsOf: routeBuilder, encoding: .utf8)
        XCTAssertTrue(routes.contains(".id(\"\\(session.me.id)|\\(session.activeFamilyId)\") // Twin: Android TreeScreen account/unit key."))
    }

    func testReadingTimestampUsesTheCapturedClockAndAccountZone() {
        XCTAssertEqual(readingTimestamp("2026-10-08", "08:12", zone: TimeZone(secondsFromGMT: 0)!),
                       "2026-10-08T08:12:00Z")
        XCTAssertEqual(readingTimestamp("2026-10-08", "09:12", zone: TimeZone(identifier: "Europe/London")!),
                       "2026-10-08T08:12:00Z")
        XCTAssertNil(readingTimestamp("not-a-date", "08:12", zone: TimeZone(secondsFromGMT: 0)!))
    }

    func testReadingFieldsAndClockStayInStateAndSaveNeverRecapturesNow() throws {
        let person = try screen("PersonScreen.swift")
        let add = String(person.components(separatedBy: "struct AddMeasurementDialog: View {")[1])
        for field in ["metric", "customName", "unit", "value", "value2", "date", "time"] {
            XCTAssertTrue(add.contains("@State private var \(field)"))
        }
        XCTAssertTrue(add.contains("@State private var capturedAt"))
        XCTAssertTrue(add.contains("measured_at: timestamp"))
        XCTAssertFalse(add.contains("measured_at: measuredAtIso(date)"))
    }

    func testReadingCallerKeepsDisplayedAndSubmittedPatientInOneOwnerScope() throws {
        let sections = try screen("PersonSections.swift")
        let reading = String(sections.components(separatedBy: ".sheet(isPresented: $addReadingOpen")[1]
            .components(separatedBy: "// One dialog serves create AND edit")[0])
        // This iOS caller has a fixed patient (no retarget picker). Rotation retains @State;
        // changing account/unit/route resets the whole sheet rather than transferring values.
        XCTAssertTrue(reading.contains("memberId: memberId"))
        XCTAssertTrue(reading.contains(#"Reading for \(memberName)"#))
        XCTAssertTrue(reading.contains(#".id("\(explanationSession?.me.id ?? "")|\(fid)|\(memberId)")"#))
        let person = try screen("PersonScreen.swift")
        XCTAssertTrue(person.contains("member_id: memberId"))
    }

}
