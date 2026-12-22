import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Users and Sharing & access render ONE inventory of logins and invitations
/// (UI/FamilyAccessInventory.swift). Invitations are a manager's read — requested and rendered
/// only for owner/admin — every group fails on its own with a named retry, and a role/family
/// switch retires the previous owner's reads and results. TWIN: Android FamilyAccessInventoryTest.kt.
///
@MainActor
final class FamilyAccessInventoryTests: XCTestCase {
    private var fixture: VMFixture!

    private let roster = #"""
    [{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"member-1"},
     {"user_id":"user-3","display_name":"Ada Ellison","email":"ada@example.com","role":"admin","is_self":false},
     {"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"member","is_self":false,"member_id":"member-2"},
     {"user_id":"user-4","display_name":"Sam Reader","email":"reader@example.com","role":"viewer","is_self":false}]
    """#
    private let invitations = #"""
    [{"id":"invite-1","family_id":"family-1","email":"sam@example.com","role":"member","status":"pending","created_at":"2026-09-01T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"},
     {"id":"invite-2","family_id":"family-1","email":"co-owner@example.com","role":"owner","status":"pending","created_at":"2026-09-02T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"}]
    """#

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/family-1/memberships", .init(body: roster))
        RecoveryURLProtocol.route("/family-1/invitations", .init(body: invitations))
        RecoveryURLProtocol.route("/family-1/shares/overview", .init(body: #"{"items":[],"report_schedules":[]}"#))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func session(role: String, family: String = "family-1") throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert Ellison").utf8))
        return Session(me: me, activeFamilyId: family, selfMemberId: "member-1", role: role, flagResolution: .resolved)
    }

    private func has<C: View>(_ host: DecimalFormHost<C>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    private func invitationReads(_ family: String = "family-1") -> Int {
        RecoveryURLProtocol.count("/units/\(family)/invitations")
    }

    // MARK: pure rules

    func testOnlyManagersReadInvitationsAndTheOwnerKeyMovesWithEveryScope() throws {
        for (role, reads) in [("owner", true), ("admin", true), ("member", false), ("viewer", false)] {
            XCTAssertEqual(familyAccessReadsInvitations(try session(role: role)), reads, role)
        }
        let repo = fixture.repository
        let base = familyAccessOwnerKey(repo: repo, generation: 1, session: try session(role: "admin"), boundary: 0)
        XCTAssertNotEqual(base, familyAccessOwnerKey(repo: repo, generation: 1, session: try session(role: "viewer"), boundary: 0))
        XCTAssertNotEqual(base, familyAccessOwnerKey(repo: repo, generation: 1, session: try session(role: "admin", family: "family-2"), boundary: 0))
        XCTAssertNotEqual(base, familyAccessOwnerKey(repo: repo, generation: 2, session: try session(role: "admin"), boundary: 0))
        XCTAssertNotEqual(base, familyAccessOwnerKey(repo: repo, generation: 1, session: try session(role: "admin"), boundary: 1))
    }

    // MARK: hosted inventory

    func testMemberAndViewerNeverRequestInvitationsOrSeeManagerActions() async throws {
        for role in ["member", "viewer"] {
            RecoveryURLProtocol.reset()
            RecoveryURLProtocol.route("/family-1/memberships", .init(body: roster))
            RecoveryURLProtocol.route("/family-1/invitations", .init(body: invitations))
            let host = DecimalFormHost(AnyView(UsersScreen(repo: fixture.repository, session: try session(role: role), onOpenSecurity: {})))
            try await host.waitFor { self.has(host, "Maya Ellison") }
            XCTAssertTrue(has(host, DoctorSharingCopy.INVENTORY_HEADING), role)
            XCTAssertEqual(invitationReads(), 0, "\(role) must not request invitations")
            XCTAssertFalse(has(host, "sam@example.com"), role)
            XCTAssertFalse(has(host, "Manage Maya Ellison"), role)
            XCTAssertFalse(has(host, "Resend invite to"), role)
            host.close()
        }
    }

    func testAdminSeesInvitationsButCannotActOnAnOwnerInvitation() async throws {
        let host = DecimalFormHost(AnyView(UsersScreen(repo: fixture.repository, session: try session(role: "admin"), onOpenSecurity: {})))
        defer { host.close() }
        try await host.waitFor { self.has(host, "sam@example.com") && self.has(host, "Maya Ellison") }
        XCTAssertEqual(invitationReads(), 1)
        XCTAssertTrue(has(host, "Resend invite to sam@example.com"))
        XCTAssertTrue(has(host, "co-owner@example.com"))
        XCTAssertFalse(has(host, "Resend invite to co-owner@example.com"))
        // Owner and admin peers are not editable by an admin; member and viewer are.
        XCTAssertFalse(has(host, "Manage Robert Ellison"))
        XCTAssertFalse(has(host, "Manage Ada Ellison"))
        XCTAssertTrue(has(host, "Manage Maya Ellison"))
        XCTAssertTrue(RecoveryURLProtocol.requests().allSatisfy { $0.httpMethod == "GET" })
    }

    func testAFailedInvitationsReadNamesItsGroupAndNeverSaysNone() async throws {
        RecoveryURLProtocol.route("/family-1/invitations", .init(status: 503, body: "{}"))
        let host = DecimalFormHost(AnyView(UsersScreen(repo: fixture.repository, session: try session(role: "owner"), onOpenSecurity: {})))
        defer { host.close() }
        // The two reads land in either order; both groups must end up on screen together.
        try await host.waitFor { self.has(host, INVITATIONS_READ_HEADING) && self.has(host, "Maya Ellison") }
        XCTAssertFalse(has(host, "No pending invitations."))
        RecoveryURLProtocol.route("/family-1/invitations", .init(body: invitations))
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "sam@example.com") }
    }

    func testAFailedLoginsReadNamesItsGroupAndNeverSaysNoUsers() async throws {
        RecoveryURLProtocol.route("/family-1/memberships", .init(status: 503, body: "{}"))
        let host = DecimalFormHost(AnyView(UsersScreen(repo: fixture.repository, session: try session(role: "owner"), onOpenSecurity: {})))
        defer { host.close() }
        try await host.waitFor { self.has(host, LOGINS_READ_HEADING) }
        XCTAssertFalse(has(host, "No users yet."))
        try await host.waitFor { self.has(host, "sam@example.com") }
    }

    func testADowngradeWhileInvitationsAreInFlightDiscardsThem() async throws {
        let gate = RecoveryResponseGate()
        RecoveryURLProtocol.route("/family-1/invitations", .init(body: invitations, gate: gate))
        let owner = InventoryOwner(session: try session(role: "admin"))
        let host = DecimalFormHost(AnyView(InventoryHost(owner: owner, repo: fixture.repository)))
        defer { host.close() }
        try await host.waitFor { gate.isPending && self.has(host, "Maya Ellison") }
        owner.session = try session(role: "viewer")
        try await host.waitFor { self.has(host, "Maya Ellison") }
        gate.release()
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertFalse(has(host, "sam@example.com"))
        XCTAssertEqual(invitationReads(), 1, "a viewer sends no further invitation read")
    }

    func testAResentTokenFromFamilyANeverShowsInBOrTheReturnToA() async throws {
        let gate = RecoveryResponseGate()
        RecoveryURLProtocol.route("/invite-1/resend", .init(body: #"{"id":"invite-1","family_id":"family-1","email":"sam@example.com","role":"member","status":"pending","created_at":"2026-09-01T10:00:00Z","expires_at":"2030-10-01T10:00:00Z","token":"family-a-secret"}"#, gate: gate))
        RecoveryURLProtocol.route("/family-2/memberships", .init(body: roster.replacingOccurrences(of: "Maya Ellison", with: "Bea Second")))
        RecoveryURLProtocol.route("/family-2/invitations", .init(body: "[]"))
        let owner = InventoryOwner(session: try session(role: "owner"))
        let host = DecimalFormHost(AnyView(InventoryHost(owner: owner, repo: fixture.repository)))
        defer { host.close() }
        try await host.waitFor { self.has(host, "Resend invite to sam@example.com") }
        try await host.activate("Resend invite to sam@example.com")
        try await host.waitFor { gate.isPending }
        owner.session = try session(role: "owner", family: "family-2")
        try await host.waitFor { self.has(host, "Bea Second") }
        gate.release()
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertFalse(has(host, "family-a-secret"))
        owner.session = try session(role: "owner", family: "family-1")
        try await host.waitFor { self.has(host, "Maya Ellison") }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertFalse(has(host, "family-a-secret"))
    }

    func testUsersAndSharingRenderTheSameCanonicalRows() async throws {
        let owner = InventoryOwner(session: try session(role: "owner"))
        let host = DecimalFormHost(AnyView(InventoryHost(owner: owner, repo: fixture.repository)))
        defer { host.close() }
        let rows = ["maya@example.com · \(roleLabel("member"))", "reader@example.com · \(roleLabel("viewer"))",
                    "Manage Maya Ellison", "Resend invite to sam@example.com"]
        for screen in [false, true] {
            owner.onSharing = screen
            for row in rows { try await host.waitFor { self.has(host, row) } }
            XCTAssertTrue(has(host, DoctorSharingCopy.INVENTORY_HEADING))
        }
        XCTAssertTrue(RecoveryURLProtocol.requests().allSatisfy { $0.httpMethod == "GET" })
    }

    // MARK: structure pins (the one inventory; removal asks first; Sharing order)

    private func source(_ path: String) throws -> String {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: root.appendingPathComponent(path), encoding: .utf8)
    }

    func testOneInventoryRemovalAsksFirstAndSharingKeepsItsOrder() throws {
        let inventory = try source("DossierMD/UI/FamilyAccessInventory.swift")
        let users = try source("DossierMD/Screens/UsersScreen.swift")
        let sharing = try source("DossierMD/Screens/SharingScreen.swift")
        // Moved, not copied: the rows and their mutations exist only in the inventory.
        for moved in ["repo.api.removeMembership", "repo.api.resendInvitation", "repo.api.cancelInvitation",
                      "repo.api.confirmMembershipRole", "repo.api.updateMembership", "repo.api.invitations("] {
            XCTAssertTrue(inventory.contains(moved), moved)
            XCTAssertFalse(users.contains(moved), "UsersScreen still has \(moved)")
            XCTAssertFalse(sharing.contains(moved), "SharingScreen has its own \(moved)")
        }
        XCTAssertTrue(users.contains("FamilyAccessInventory("))
        XCTAssertTrue(inventory.contains("Button(\"Keep access\", role: .cancel)"))
        XCTAssertTrue(inventory.contains("removing = current"), "Remove from family opens the confirmation")
        let code = inventory.components(separatedBy: "\n").filter { !$0.trimmingCharacters(in: .whitespaces).hasPrefix("//") }
        XCTAssertFalse(code.contains { $0.contains("remove_placeholder") })
        XCTAssertTrue(inventory.contains("guard familyAccessReadsInvitations(session) else { return [] }"))
        let entry = try XCTUnwrap(sharing.range(of: "accessibilityIdentifier(\"doctor.entry\")"))
        let grants = try XCTUnwrap(sharing.range(of: "SharingAccessCard(repo: repo, session: session)"))
        let logins = try XCTUnwrap(sharing.range(of: "FamilyAccessInventory(repo: repo"))
        let policy = try XCTUnwrap(sharing.range(of: "SharingPolicyCard(repo: repo, familyId: fid"))
        XCTAssertTrue(entry.lowerBound < grants.lowerBound && grants.lowerBound < logins.lowerBound && logins.lowerBound < policy.lowerBound)
        XCTAssertTrue(sharing.contains("DoctorSharingFlow(repo: repo, session: session, preset: nil"))
        for kind in ["reports", "schedules", "connections"] { XCTAssertTrue(sharing.contains("AccessKindNote(key: \"\(kind)\")"), kind) }
        XCTAssertTrue(inventory.contains("$0.key == \"logins\""))
    }

    func testTheDoctorEntryIsForEditorsOnly() async throws {
        // One view model, settled first: a restore still running would race the screen's own reads.
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = vm.auth { return true }; return false }
        for (role, shown) in [("owner", true), ("member", true), ("viewer", false)] {
            let host = DecimalFormHost(AnyView(SharingScreen(repo: fixture.repository, session: try session(role: role), vm: vm)))
            try await host.waitFor { self.has(host, "Maya Ellison") }
            XCTAssertEqual(host.accessibleObjects.contains { $0.accessibilityLabel == DoctorSharingCopy.ENTRY && $0.accessibilityTraits.contains(.button) }, shown, role)
            host.close()
        }
    }
}

@MainActor private final class InventoryOwner: ObservableObject {
    @Published var session: Session
    @Published var onSharing = false
    init(session: Session) { self.session = session }
}

private struct InventoryHost: View {
    @ObservedObject var owner: InventoryOwner
    let repo: DossierMDRepository

    var body: some View {
        if owner.onSharing {
            SharingScreen(repo: repo, session: owner.session, vm: MainViewModel(repo: repo, startBackgroundWork: false))
        } else {
            UsersScreen(repo: repo, session: owner.session, onOpenSecurity: {})
        }
    }
}
