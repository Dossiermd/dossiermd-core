import XCTest
@testable import DossierMD

final class PendingMembershipTests: XCTestCase {
    func testPendingPrivilegesRequireAnOwner() {
        for (role, label) in [("owner", "Owner"), ("admin", "Admin")] {
            XCTAssertEqual(pendingRoleNote(role), "Invited as \(label) — waiting for an owner to confirm")
            XCTAssertTrue(canResolvePendingRole("owner", role))
            for actor in ["admin", "member", "viewer"] { XCTAssertFalse(canResolvePendingRole(actor, role)) }
        }
        for role: String? in [nil, "member", "viewer"] {
            XCTAssertNil(pendingRoleNote(role))
            XCTAssertFalse(canResolvePendingRole("owner", role))
        }
    }
    func testEmailVerificationCopyAndConfirmationGate() {
        for role in ["owner", "admin"] {
            XCTAssertEqual(pendingRoleEmailNote(role, "unverified", isSelf: true, actorRole: "owner"), "Verify your email address so an owner can confirm it.")
            XCTAssertEqual(pendingRoleEmailNote(role, "unverified", isSelf: false, actorRole: "owner"), "Email not verified yet. They need to verify it before you can confirm.")
            for actor: String? in ["admin", "member", "viewer", nil] {
                XCTAssertEqual(pendingRoleEmailNote(role, "unverified", isSelf: false, actorRole: actor), "Email not verified yet.")
                XCTAssertEqual(pendingRoleEmailNote(role, "unverified", isSelf: true, actorRole: actor), "Verify your email address so an owner can confirm it.")
            }
            XCTAssertFalse(canConfirmPendingRole("owner", role, "unverified"))
            XCTAssertTrue(canResolvePendingRole("owner", role), "decline remains enabled")
            for status: String? in ["verified", "unchecked", nil] {
                XCTAssertNil(pendingRoleEmailNote(role, status, isSelf: true, actorRole: "owner"))
                XCTAssertTrue(canConfirmPendingRole("owner", role, status))
            }
            for actor: String? in ["admin", "member", "viewer", nil] {
                XCTAssertFalse(canConfirmPendingRole(actor, role, "verified"))
            }
        }
        for role: String? in [nil, "member", "viewer"] {
            XCTAssertNil(pendingRoleEmailNote(role, "unverified", isSelf: true, actorRole: "owner"))
            XCTAssertNil(pendingRoleEmailNote(role, "unverified", isSelf: false, actorRole: "owner"))
            XCTAssertFalse(canConfirmPendingRole("owner", role, "verified"))
        }
    }

    func testEmailUnverifiedRefusalUsesTheRowCopy() {
        let body = #"{"detail":{"code":"email_unverified","message":"They need to verify their email address before you can confirm this role."}}"#
        XCTAssertEqual(pendingRoleError(409, body), "Email not verified yet. They need to verify it before you can confirm.")
        XCTAssertNil(pendingRoleError(422, body))
        XCTAssertNil(pendingRoleError(409, #"{"detail":{"code":"other"}}"#))
        XCTAssertNil(pendingRoleError(409, "<html>Unavailable</html>"))
    }

    func testSelfPendingEmailVerificationOpensTheCanonicalSecurityRoute() throws {
        XCTAssertTrue(canVerifyPendingRoleEmail("admin", "unverified", isSelf: true))
        XCTAssertTrue(canVerifyPendingRoleEmail("owner", "unverified", isSelf: true))
        XCTAssertFalse(canVerifyPendingRoleEmail("admin", "unverified", isSelf: false))
        XCTAssertFalse(canVerifyPendingRoleEmail("admin", "verified", isSelf: true))
        XCTAssertFalse(canVerifyPendingRoleEmail(nil, "unverified", isSelf: true))
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        // The rows moved to the canonical inventory shared by Users and Sharing.
        let screen = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/FamilyAccessInventory.swift"), encoding: .utf8)
        let routes = try String(contentsOf: root.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        XCTAssertTrue(screen.contains("Button(emailNote, action: onOpenSecurity)"))
        XCTAssertTrue(routes.contains("onOpenSecurity: { navigate(Dest.Security.route) }"))
    }

    func testRoleResolutionRefreshesUnknownWritesAndExplainsConflicts() {
        // A transport failure after dispatch is unconfirmed; only the known-offline short circuit
        // (nothing sent) is "you're offline". TWIN: Android pendingRoleWriteError.
        for failure in [URLError(.networkConnectionLost) as Error, URLError(.timedOut), URLError(.notConnectedToInternet),
                        ApiError.http(status: 503, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)] {
            XCTAssertEqual(pendingRoleWriteError(failure), UNCONFIRMED_WRITE_MESSAGE)
        }
        XCTAssertEqual(pendingRoleWriteError(ApiError.http(status: 409, body: "{}", contentType: nil, requestId: nil, retryAfterSeconds: nil)), PENDING_ROLE_ALREADY_RESOLVED)
        XCTAssertEqual(pendingRoleWriteError(KnownOfflineError()), OFFLINE_WRITE_MESSAGE)
        let body = #"{"detail":{"code":"email_unverified"}}"#
        XCTAssertEqual(pendingRoleWriteError(ApiError.http(status: 409, body: body, contentType: nil, requestId: nil, retryAfterSeconds: nil)), PENDING_EMAIL_UNVERIFIED)
    }

    func testMembershipMetadataIsOptionalForOlderServers() throws {
        let decoder = JSONDecoder()
        let old = Data(#"{"user_id":"user","email":"person@example.com","display_name":"Person","role":"viewer"}"#.utf8)
        XCTAssertNil(try decoder.decode(MembershipOut.self, from: old).email_status)
        let new = Data(#"{"user_id":"user","email":"person@example.com","display_name":"Person","role":"viewer","pending_role":"admin","email_status":"unverified"}"#.utf8)
        XCTAssertEqual(try decoder.decode(MembershipOut.self, from: new).email_status, "unverified")
    }

    func testNewInvitationTokenProvidesTheCanonicalCopyAction() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        // The Users screen shows its new invitation through the one InviteLinkResult panel.
        let users = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/UsersScreen.swift"), encoding: .utf8)
        XCTAssertTrue(users.contains("if let invite = lastInvitation {\n                        InviteLinkResult(invite: invite)"))
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/Invites.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("if let token = invite.token {"))
        XCTAssertTrue(source.contains("Button(\"Copy link\") { copyShareText(link, sensitive: true) }"))
        XCTAssertTrue(source.contains("MutedText(inviteReplayMessage(email: invite.email))"), "token-less retries retain the existing Resend guidance")
    }

}
