import XCTest
@testable import DossierMD

/// Invites, give-login-access, add-relationship and enable-hub.
/// Each create is keyed, bounded through `runFormWrite`, and keeps its form open with the
/// error on a failure. They used to close first and `try?` an unkeyed create, so an offline or 5xx
/// save vanished with no message and a retry after a lost response filed a second invite or edge.
/// The view code is pinned by reading the screen sources, as WriteSiteOutcomeTests does.
///
/// Xcode-only like the rest of DossierMDTests.
final class PeopleWriteSitesTests: XCTestCase {
    private static let files = ["UsersScreen.swift", "PersonScreen.swift", "HubsScreen.swift"]

    private func screen(_ name: String) throws -> String {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        return try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    /// The argument text of every `<call>` in [source], up to its balanced closing parenthesis.
    private func callArguments(_ call: String, in source: String) -> [String] {
        var out: [String] = []
        var rest = source[...]
        while let hit = rest.range(of: call) {
            var depth = 1
            var index = hit.upperBound
            while index < rest.endIndex, depth > 0 {
                if rest[index] == "(" { depth += 1 }
                if rest[index] == ")" { depth -= 1 }
                index = rest.index(after: index)
            }
            out.append(String(rest[hit.upperBound..<index]))
            rest = rest[index...]
        }
        return out
    }

    /// A replayed invite carries no token (the server keeps only its hash), so the Users screen says
    /// where a link comes from instead of showing nothing. Twin: Android UsersScreen.kt `onInvite`.
    func testATokenlessInviteSaysUseResend() {
        XCTAssertEqual(
            inviteReplayMessage(email: "gran@example.com"),
            "The invite for gran@example.com was already created. Use Resend under Users for a fresh link."
        )
    }

    /// No people-side create swallows its answer, every one sends its form's Idempotency-Key, and
    /// Resend keeps the fresh link it is the one way to.
    func testPeopleCreatesAreKeyedAndKeepTheirErrors() throws {
        for name in Self.files {
            let source = try screen(name)
            for swallowed in [
                "try? await repo.api.inviteMember",
                "try? await repo.api.createRelationship",
                "(try? await repo.api.createRecord",
            ] {
                XCTAssertFalse(source.contains(swallowed), "\(name) swallows its create: \(swallowed)")
            }
            for call in ["api.inviteMember(", "api.createRelationship(", "api.createRecord("] {
                for args in callArguments(call, in: source) {
                    XCTAssertTrue(args.contains("idempotencyKey:"), "\(name): \(call)\(args) sends no Idempotency-Key")
                }
            }
        }
        let users = try screen("UsersScreen.swift")
        XCTAssertTrue(users.contains("runFormWrite("), "the invite is not bounded through runFormWrite")
        // Resend moved to the shared "Logins and invitations" inventory (UI/FamilyAccessInventory.swift).
        let inventory = try String(contentsOf: URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/UI/FamilyAccessInventory.swift"), encoding: .utf8)
        XCTAssertTrue(inventory.contains("try await repo.api.resendInvitation("), "Resend no longer calls the API")
        XCTAssertTrue(inventory.contains("resent = fresh"), "Resend throws away the fresh link it returns")
        let person = try screen("PersonScreen.swift")
        XCTAssertTrue(
            person.contains("InviteLinkResult(invite: invite, name: memberName)"),
            "give-login-access says nothing when a replayed invite has no link"
        )
    }
    func testPeopleEditorsUseTheFrozenSubmitAndOneRecoveryPresenter() throws {
        for name in ["PeopleDialogs.swift", "WriteDialogs.swift"] {
            let source = try screen(name)
            XCTAssertTrue(source.contains("begin(snapshot:"), name)
            XCTAssertTrue(source.contains("runFormWrite(snapshot:"), name)
            XCTAssertTrue(source.contains("failureRevision:"), name)
            XCTAssertTrue(source.contains("editsLocked"), name)
            XCTAssertTrue(source.contains("onRetry:"), name)
        }
    }

    func testInvitationAndTreeChildrenSendFrozenBodies() throws {
        for name in ["TreeScreen.swift", "UsersScreen.swift", "PersonScreen.swift"] {
            let source = try screen(name)
            for call in ["api.createMember(", "api.createRelationship(", "api.inviteMember("] {
                for args in callArguments(call, in: source) {
                    XCTAssertTrue(args.contains("bodyJson:"), "\(name): \(call) rebuilds its body")
                }
            }
        }
        // The tree adds a person (with their relationship) through the canonical AddMemberDialog,
        // whose frozen submit testPeopleEditorsUseTheFrozenSubmitAndOneRecoveryPresenter pins.
        let tree = try screen("TreeScreen.swift")
        XCTAssertTrue(tree.contains("AddMemberDialog("))
        XCTAssertFalse(tree.contains("createRelationship("))
    }

}
