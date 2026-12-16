import XCTest
@testable import DossierMD

// Twin: android ui/SharingScheduleTest.kt; web SharingAccessCard.test.tsx.
final class SharingScheduleTests: XCTestCase {
    func testScheduledReportMetadataSurvivesOverviewDecoding() throws {
        let raw = #"{"items":[],"report_schedules":[{"id":"schedule","title":"Alex","created_by_name":"Jamie","member_id":"person","cadence":"weekly","recipient_email":"gp@example.com","password_protected":true,"created_at":"2026-09-01"}]}"#
        let overview = try JSONDecoder().decode(SharesOverview.self, from: Data(raw.utf8))
        XCTAssertTrue(overview.items.isEmpty)
        let schedule = try XCTUnwrap(overview.report_schedules.first)
        XCTAssertEqual(schedule.title, "Alex")
        XCTAssertEqual(schedule.created_by_name, "Jamie")
        XCTAssertEqual(schedule.member_id, "person")
        XCTAssertEqual(schedule.cadence, "weekly")
        XCTAssertEqual(schedule.recipient_email, "gp@example.com")
        let item = try XCTUnwrap(sharingAccessItems(overview).first)
        XCTAssertEqual(item.kind, "report_schedule")
        XCTAssertTrue(item.password_protected)
        // An older server's row (no `active`) says so, never "active".
        XCTAssertEqual(shareSubtitle(item), "Scheduled report · Weekly · To gp@example.com · Set up by Jamie · Status unknown")
        XCTAssertEqual(item.schedule_state, "unknown")
        XCTAssertTrue(offersAccessAction(item))
    }

    func testPolicyPausedScheduleShowsThePolicyDeniedCopy() throws {
        let raw = #"{"items":[],"report_schedules":[{"id":"schedule","title":"Alex","created_by_name":"Jamie","member_id":"person","cadence":"weekly","recipient_email":"gp@example.com","password_protected":true,"active":false,"last_status":"policy_denied","created_at":"2026-09-01"}]}"#
        let overview = try JSONDecoder().decode(SharesOverview.self, from: Data(raw.utf8))
        let item = try XCTUnwrap(sharingAccessItems(overview).first)
        XCTAssertEqual(shareSubtitle(item), "Scheduled report · Weekly · To gp@example.com · Set up by Jamie · Paused · This action is no longer available for this family.")
        // A paused schedule has nothing left to pause (web SharingAccessCard parity).
        XCTAssertFalse(offersAccessAction(item))
    }

    func testLegacyOverviewWithoutSchedulesStillShowsPublicLinks() throws {
        let raw = #"{"items":[{"kind":"document_link","id":"link","title":"Scan","subtitle":"Public document link","status":"active","created_at":"2026-09-01"}]}"#
        let overview = try JSONDecoder().decode(SharesOverview.self, from: Data(raw.utf8))
        XCTAssertTrue(overview.report_schedules.isEmpty)
        let item = try XCTUnwrap(sharingAccessItems(overview).first)
        XCTAssertEqual(item.kind, "document_link")
        XCTAssertEqual(item.title, "Scan")
    }

    // A link's Revoke follows the server's per-caller `can_revoke`; an older server
    // omits it (and let any member revoke), so it decodes as nil, read as allowed.
    func testLinkRevokePermissionDecodesAndAnOlderServerStaysAllowed() throws {
        let doc = #"{"id":"d","expires_at":"2099-01-01","created_at":"2026-09-01","can_revoke":false}"#
        XCTAssertEqual(try JSONDecoder().decode(ShareLinkOut.self, from: Data(doc.utf8)).can_revoke, false)
        let report = #"{"id":"r","expires_at":"2099-01-01","created_at":"2026-09-01","can_revoke":true}"#
        XCTAssertEqual(try JSONDecoder().decode(ReportLinkOut.self, from: Data(report.utf8)).can_revoke, true)
        let legacy = #"{"id":"r","expires_at":"2099-01-01","created_at":"2026-09-01"}"#
        XCTAssertNil(try JSONDecoder().decode(ReportLinkOut.self, from: Data(legacy.utf8)).can_revoke)
        let raw = #"{"items":[{"kind":"report_link","id":"l","title":"Alex","status":"active","created_at":"2026-09-01","can_revoke":false}]}"#
        let item = try XCTUnwrap(try JSONDecoder().decode(SharesOverview.self, from: Data(raw.utf8)).items.first)
        XCTAssertEqual(item.can_revoke, false)
    }

    // The Sharing screen's Revoke follows a link's `can_revoke`, never the role alone.
    // TWIN: Android SharingScheduleTest.revokeFollowsTheLinksCanRevoke; web SharingAccessCard.test.tsx.
    func testRevokeFollowsTheLinksCanRevoke() throws {
        func item(_ kind: String, _ canRevoke: Bool? = nil, state: String? = nil) throws -> ShareOverviewItem {
            let flag = canRevoke.map { #","can_revoke":\#($0)"# } ?? ""
            var decoded = try JSONDecoder().decode(
                ShareOverviewItem.self,
                from: Data(#"{"kind":"\#(kind)","id":"\#(kind)","title":"\#(kind)","status":"active","created_at":"2026-09-01"\#(flag)}"#.utf8)
            )
            decoded.schedule_state = state
            return decoded
        }
        // A member: their own link yes, another's no, an older server's (nil) yes.
        XCTAssertTrue(canRevokeAccess(try item("document_link", true), canEdit: true, canManage: false))
        XCTAssertTrue(canRevokeAccess(try item("report_link", true), canEdit: true, canManage: false))
        XCTAssertFalse(canRevokeAccess(try item("document_link", false), canEdit: true, canManage: false))
        XCTAssertFalse(canRevokeAccess(try item("report_link", false), canEdit: true, canManage: false))
        XCTAssertTrue(canRevokeAccess(try item("report_link"), canEdit: true, canManage: false))
        // The server's answer binds an owner too, and a viewer never revokes.
        XCTAssertFalse(canRevokeAccess(try item("document_link", false), canEdit: true, canManage: true))
        XCTAssertFalse(canRevokeAccess(try item("document_link", true), canEdit: false, canManage: false))
        // Connections and record shares stay owner/admin; schedules any editor, unless paused.
        XCTAssertFalse(canRevokeAccess(try item("connection", true), canEdit: true, canManage: false))
        XCTAssertTrue(canRevokeAccess(try item("connection"), canEdit: true, canManage: true))
        XCTAssertFalse(canRevokeAccess(try item("record_share"), canEdit: true, canManage: false))
        XCTAssertTrue(canRevokeAccess(try item("report_schedule", state: "active"), canEdit: true, canManage: false))
        XCTAssertFalse(canRevokeAccess(try item("report_schedule", state: "paused"), canEdit: true, canManage: true))
    }

    // A refused revoke (`link_revoke_forbidden`) carries the server's own sentence,
    // read only from DossierMD's JSON 403. TWIN: Android
    // ShareRedesignTest.linkRevokeRefusalReadsOnlyDossierMDsOwnCode.
    func testLinkRevokeRefusalReadsOnlyDossierMDsOwnCode() async throws {
        func http(_ status: Int, _ type: String, _ body: String) -> ApiError {
            .http(status: status, body: body, contentType: type, requestId: nil, retryAfterSeconds: nil)
        }
        let json = "application/json"
        XCTAssertEqual(linkRevokeRefusal(http(403, json, #"{"detail":{"code":"link_revoke_forbidden","message":"Not yours."}}"#))?.message, "Not yours.")
        XCTAssertEqual(linkRevokeRefusal(http(403, json, #"{"detail":{"code":"link_revoke_forbidden"}}"#))?.message, LINK_REVOKE_FORBIDDEN_MESSAGE)
        XCTAssertNil(linkRevokeRefusal(http(403, json, #"{"detail":{"code":"security_hold","message":"Later."}}"#)))
        XCTAssertNil(linkRevokeRefusal(http(403, "text/html", #"{"detail":{"code":"link_revoke_forbidden"}}"#)))
        XCTAssertNil(linkRevokeRefusal(http(401, json, #"{"detail":{"code":"link_revoke_forbidden"}}"#)))
        XCTAssertNil(linkRevokeRefusal(http(404, json, #"{"detail":"link not found"}"#)))
        // The wrapper turns the refusal into one action's error, never a session rejection.
        do {
            _ = try await revokeLinkRequest { () async throws -> Void in
                throw http(403, json, #"{"detail":{"code":"link_revoke_forbidden","message":"Not yours."}}"#)
            }
            XCTFail("expected a refusal")
        } catch {
            XCTAssertEqual(error as? LinkRevokeRefused, LinkRevokeRefused(message: "Not yours."))
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
    }

    // The Active links header says "tap to revoke" only while a listed link is revocable.
    // TWIN: Android ReportReviewTest.activeLinksHeaderOffersTapToRevokeOnlyWhenARowIs.
    func testActiveLinksHeaderOffersTapToRevokeOnlyWhenARowIs() {
        XCTAssertEqual(activeLinksHeader(anyRevocable: true), "Active links — tap to revoke. Links are shown in full only when created.")
        XCTAssertEqual(activeLinksHeader(anyRevocable: false), "Active links. Links are shown in full only when created.")
    }

    func testPauseUsesTheScheduleEndpointAndDisablesFutureSends() async throws {
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        AuthStubURLProtocol.reset()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration), baseURL: { URL(string: "http://localhost/")! })
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body:
            #"{"id":"schedule","template_id":"template","member_id":"person","template_name":"Summary","recipient_email":"gp@example.com","cadence":"weekly","active":false,"next_run_at":"2026-10-01","created_at":"2026-09-01"}"#) }
        let schedule = try await api.updateReportSchedule("family", "schedule", ReportScheduleUpdate(active: false))
        XCTAssertFalse(schedule.active)
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "PATCH")
        XCTAssertEqual(request.url?.path, "/families/family/report-schedules/schedule")
        XCTAssertEqual(try JSONDecoder().decode(ReportScheduleUpdate.self, from: bodyData(request)).active, false)
    }

    private func bodyData(_ request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }
}
