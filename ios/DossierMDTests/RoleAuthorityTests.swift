import XCTest
@testable import DossierMD

// Twins: Android ui/RolesTest.kt and web UsersPage.test.tsx / PersonPage.test.tsx.
final class RoleAuthorityTests: XCTestCase {
    func testMembershipManagementRespectsTargetRank() {
        for target: String? in ["owner", "admin", "member", "viewer", nil] {
            XCTAssertTrue(canManageMembership("owner", target))
            XCTAssertEqual(canManageMembership("admin", target), target == "member" || target == "viewer")
            for actor: String? in ["member", "viewer", nil] { XCTAssertFalse(canManageMembership(actor, target)) }
        }
    }

    @MainActor func testPersonTargetRoleReadsFollowMembershipEventsWithoutReloadingPeople() throws {
        let source = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/Screens/PersonScreen.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("@ObservedObject private var membershipsRefresh = MembershipsRefresh.shared"))
        let key = try XCTUnwrap(source.components(separatedBy: "\n").first { $0.contains("into: $memberships") })
        XCTAssertTrue(key.contains("membershipsRefresh.version"), "the target rank must refetch on remote changes")
        XCTAssertTrue(source.contains("if roster != nil, !canMoveOut { moveOutOpen = false }"))
        XCTAssertTrue(source.contains("if let m = member.value, canMoveOut {"), "a retired move-out sheet cannot keep actions mounted")
        let people = MembersRefresh.shared.version
        let access = MembershipsRefresh.shared.version
        for target in ["admin", "member", "owner", "viewer"] {
            applyMainShellRealtimeResource("memberships", notifications: {}, reloadSession: {}, measurements: {})
            XCTAssertEqual(canManageMembership("admin", target), target == "member" || target == "viewer")
        }
        XCTAssertEqual(MembershipsRefresh.shared.version, access + 4)
        XCTAssertEqual(MembersRefresh.shared.version, people)
    }

    func testOpenMembershipEditorRechecksTheLandedTargetBeforeActions() throws {
        let source = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/UI/FamilyAccessInventory.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("(memberships.value ?? landedMemberships)?.first(where: { $0.user_id == editing.user_id })"))
        XCTAssertTrue(source.contains("canManageMembership(session.role, current.role)"))
        XCTAssertTrue(source.contains(".onChange(of: memberships.value)"))
        XCTAssertTrue(source.contains("landedMemberships = roster"), "a failed later refresh must not revive the dialog snapshot")
        let route = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        let users = try XCTUnwrap(route.range(of: "case \"users\":"))
        let next = try XCTUnwrap(route.range(of: "case \"extract\":", range: users.upperBound..<route.endIndex))
        XCTAssertTrue(route[users.lowerBound..<next.lowerBound].contains(".id(\"\\(session.me.id)|\\(session.activeFamilyId)\")"))

        for action in ["onSetRole:", "onRemove:"] {
            let callback = try XCTUnwrap(source.range(of: action))
            XCTAssertTrue(source[callback.lowerBound...].prefix(250).contains("guard let current = manageableEditing"))
        }
    }

    func testOwnerInvitationsRequireAnOwner() {
        for target in ["owner", "admin", "member", "viewer"] {
            XCTAssertTrue(canManageInvitation("owner", target))
            XCTAssertEqual(canManageInvitation("admin", target), target != "owner")
            for actor: String? in ["member", "viewer", nil] { XCTAssertFalse(canManageInvitation(actor, target)) }
        }
    }
}
