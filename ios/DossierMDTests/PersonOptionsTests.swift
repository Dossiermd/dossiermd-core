import SwiftUI
import XCTest
@testable import DossierMD

/// Who an entry is for. TWIN: web entrySubjects.test.tsx ↔ Android PersonOptionsTest.kt.
@MainActor final class PersonOptionsTests: XCTestCase {
    private let tokens = TokenStore()
    private let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya"),
                                  activeFamilyId: "family-1", selfMemberId: "mem-1",
                                  featureFlags: ["sleep": true], role: "owner", flagResolution: .resolved)
    private let arthur = MemberDto(id: "mem-3", display_name: "Arthur Rivera", is_deceased: true)
    private let maya = MemberDto(id: "mem-1", display_name: "Maya")

    override func setUp() async throws {
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { request in
            let people = #"[{"id":"mem-3","display_name":"Arthur Rivera","is_deceased":true,"journal_visibility":"private"},{"id":"mem-1","display_name":"Maya","is_self":true,"journal_visibility":"private"}]"#
            return .init(status: 200, contentType: "application/json",
                         body: request.url?.path.hasSuffix("/members") == true ? people : "[]")
        }
    }
    override func tearDown() async throws {
        ActivePerson.shared.memberId = nil
        CreateSubmitStore.shared.clearAll()
        tokens.clear()
        RepoStubURLProtocol.reset()
    }

    private func repo() -> DossierMDRepository {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }
    private func says<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    func testLivingPeopleComeFirstAndTheOthersAreMarked() {
        XCTAssertEqual(personOptions([arthur, maya]).map(\.1), ["Maya", "Arthur Rivera (deceased)"])
        XCTAssertEqual(personOptions([arthur, maya]).map(\.0), ["mem-1", "mem-3"])
    }

    func testTheReminderChooserSaysNoRemindersAreSentForSomeoneDeceased() async throws {
        let host = DecimalFormHost(AddReminderDialog(repo: repo(), session: session, members: [arthur, maya],
            defaultMemberId: "mem-1", onEvent: { _, _ in }, onMedicationSaved: {}, onDismiss: {}))
        defer { host.close() }
        XCTAssertFalse(says(host, "is marked deceased"))
        try await host.activate("Arthur Rivera (deceased)")
        try await host.waitFor { self.says(host, "Arthur Rivera is marked deceased, so no reminders will be sent.") }
    }

    func testTheMedicineFormNamesThePerson() async throws {
        let host = DecimalFormHost(AddSupplementDialog(repo: repo(), familyId: "family-1", memberId: "mem-3",
            kind: "medication", onDismiss: {}, onSaved: {}, personName: arthur.display_name, person: arthur))
        defer { host.close() }
        try await host.waitFor { self.says(host, "For Arthur Rivera.") }
        XCTAssertTrue(says(host, "Arthur Rivera is marked deceased. Only continue if you are recording past history."))
    }

    func testTheSleepFormAsksWhoseNightItIs() async throws {
        let host = DecimalFormHost(SleepScreen(repo: repo(), session: session, preselectMemberId: "mem-1", openLogger: true),
                                   inScene: true)
        defer { host.close() }
        try await host.waitFor { self.says(host, "For Maya.") }
        try await host.activate("Arthur Rivera (deceased)")
        try await host.waitFor { self.says(host, "For Arthur Rivera.") }
        XCTAssertTrue(says(host, "Arthur Rivera is marked deceased. Only continue if you are recording past history."))
        try await host.activate("Save")
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries").filter { $0.request.httpMethod == "POST" }.isEmpty }
    }
}
