import XCTest
@testable import DossierMD

/// The emergency card is the one surface designed to be read by someone who cannot ask the patient.
/// tests/fixtures/emergency_card_vectors.json is shared with web `emergencyCard.test.ts` and Android
/// `EmergencyCardTest.kt`.
final class EmergencyCardVectorsTests: XCTestCase {
    private struct Vectors: Decodable {
        struct SavedCopy: Decodable { let at: String? }
        struct Case: Decodable {
            let name, member, records, medications, contacts: String
            let saved_copy: SavedCopy?
            let shareable, includes_private: Bool
            let private_left_out: Bool?
            let text: [String]
        }
        struct Line: Decodable { let `in`: String; let out: String? }
        struct Birth: Decodable { let birth_date: String?; let birth_year: Int?; let out: String }
        struct Change: Decodable {
            struct Out: Decodable { let roles: [String]?; let contact_relationship: String? }
            let name: String
            let roles: [String]?
            let marked: Bool
            let relationship: String
            let out: Out
        }
        let today: String
        let members: [MemberDto]
        let records: [RecordOut]
        let medications: [SupplementOut]
        let contacts: [CareProviderOut]
        let cases: [Case]
        let one_line, dial_links: [Line]
        let birth_lines: [Birth]
        let contact_changes: [Change]
    }

    private func vectors() throws -> Vectors {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "emergency_card_vectors", withExtension: "json"),
                                "emergency_card_vectors.json is missing from the test bundle")
        return try JSONDecoder().decode(Vectors.self, from: Data(contentsOf: url))
    }

    private func state<T>(_ name: String, _ value: T) -> LoadState<T> {
        switch name {
        case "pending": return .loading
        case "unavailable", "incomplete": return .failed("offline")
        default: return .loaded(value)
        }
    }

    func testEverySharedCaseReadsTheSameOnEveryClient() throws {
        let v = try vectors()
        XCTAssertFalse(v.cases.isEmpty)
        for c in v.cases {
            let m = try XCTUnwrap(v.members.first { $0.id == c.member })
            let card = buildEmergencyCard(
                person: EmergencyPerson(id: m.id, name: m.display_name, birthDate: m.birth_date, birthYear: m.birth_year,
                                        sex: m.sex, bloodType: m.blood_type),
                records: state(c.records, v.records),
                medications: state(c.medications, v.medications),
                contacts: c.contacts == "off" ? nil
                    : state(c.contacts, CollectedHistory(items: v.contacts, complete: c.contacts != "partial", nextCursor: nil)),
                format: EmergencyFormat(date: { "[\($0)]" }, time: { "[\($0)]" }, today: v.today),
                savedCopy: c.saved_copy.map { EmergencySavedCopy(at: $0.at) },
                recordsIncomplete: c.records == "incomplete",
                privateLeftOut: c.private_left_out == true
            )
            XCTAssertEqual(emergencyText(card).components(separatedBy: "\n"), c.text, c.name)
            XCTAssertEqual(card.shareable, c.shareable, c.name)
            XCTAssertEqual(card.includesPrivate, c.includes_private, c.name)
        }
    }

    func testFreeTextStaysOnOneLineAndOnlyPlainNumbersAreLinked() throws {
        let v = try vectors()
        for c in v.one_line { XCTAssertEqual(oneLine(c.in), c.out) }
        for c in v.dial_links { XCTAssertEqual(dialLink(c.in)?.absoluteString, c.out, c.in) }
        for c in v.birth_lines { XCTAssertEqual(birthIdentityLine(c.birth_date, c.birth_year) { "[\($0)]" }, c.out) }
    }

    func testTheDialogSendsOnlyWhatTheEmergencyContactSwitchChanged() throws {
        for c in try vectors().contact_changes {
            XCTAssertEqual(
                emergencyContactChange(existingRoles: c.roles, marked: c.marked, relationship: c.relationship),
                EmergencyContactChange(roles: c.out.roles, relationship: c.out.contact_relationship), c.name)
        }
    }

    func testADeletionWhileThePagesAreReadStartsTheReadAgain() async throws {
        var all = try (0..<5).map(record)
        let read = try await collectAllRecords(pageSize: 3) { limit, offset in
            let page = Array(all.dropFirst(offset).prefix(limit))
            if offset == 0, all.count == 5 { all.removeFirst() }
            return page
        }
        XCTAssertEqual(read.map(\.id), ["r1", "r2", "r3", "r4"])
        var next = 0
        do {
            _ = try await collectAllRecords(pageSize: 3) { limit, _ in
                try (0..<limit).map { _ in next += 1; return try self.record(next) }
            }
            XCTFail("a list that kept changing was handed out as whole")
        } catch { XCTAssertTrue(error is RecordsChangedError) }
    }

    func testAPageThatLeftPrivateEntriesOutIsNotTheLast() async throws {
        // Every other row is private, the shared row of two pages included, and the last page is short.
        var all = try (0..<8).map(record)
        var leftOut = 0
        func page(_ limit: Int, _ offset: Int) -> [RecordOut] {
            let rows = all.dropFirst(offset).prefix(limit)
            let shown = rows.filter { Int($0.id.dropFirst())! % 2 == 1 }
            if shown.count < rows.count { leftOut += 1 }
            return shown
        }
        let read = try await collectAllRecords(pageSize: 3, leftOutAnswers: { leftOut }) { page($0, $1) }
        XCTAssertEqual(read.map(\.id), ["r1", "r3", "r5", "r7"])

        // Two rows are deleted before the second page: nothing between the pages is lost.
        var calls = 0
        let moved = try await collectAllRecords(pageSize: 3, leftOutAnswers: { leftOut }) { limit, offset in
            calls += 1
            if calls == 2 { all.removeFirst(2) }
            return page(limit, offset)
        }
        XCTAssertEqual(moved.map(\.id), ["r3", "r5", "r7"])
    }

    private func record(_ id: Int) throws -> RecordOut {
        try JSONDecoder().decode(RecordOut.self, from: Data(
            #"{"id":"r\#(id)","member_id":"m1","record_type":"allergy","title":"Peanuts"}"#.utf8))
    }

    func testEveryPageOfRecordsIsReadAndAPageThatFailsFailsThemAll() async throws {
        for (count, reads) in [(0, 1), (5, 1), (ALL_RECORDS_PAGE, 2), (ALL_RECORDS_PAGE + 1, 2), (2 * ALL_RECORDS_PAGE, 3)] {
            let all = try (0..<count).map(record)
            var calls = 0
            let read = try await collectAllRecords { limit, offset in
                calls += 1
                return Array(all.dropFirst(offset).prefix(limit))
            }
            XCTAssertEqual(read.count, count)
            XCTAssertEqual(calls, reads)
        }
        let first = try (0..<ALL_RECORDS_PAGE).map(record)
        do {
            _ = try await collectAllRecords { _, offset in
                if offset > 0 { throw URLError(.timedOut) }
                return first
            }
            XCTFail("half a list was handed out as all of it")
        } catch { XCTAssertEqual((error as? URLError)?.code, .timedOut) }
    }
}
