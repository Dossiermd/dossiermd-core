import SwiftUI
import XCTest
@testable import DossierMD

/// Replacing a lost emergency link. TWIN: Android `BreakGlassNewLinkTest.kt`, web `BreakGlassPanel.test.tsx`.
@MainActor
final class BreakGlassNewLinkTests: XCTestCase {
    override func setUp() async throws { SharingReceipts.shared.clear(); AuthStubURLProtocol.reset(); OfflineState.shared.markOnline() }
    override func tearDown() async throws { SharingReceipts.shared.clear(); AuthStubURLProtocol.reset() }

    // MARK: - What a row offers

    private func req(_ status: String, url: String? = nil, emergency: String? = nil) throws -> BreakGlassRequestOut {
        let extra = (url.map { #","url":"\#($0)""# } ?? "") + (emergency.map { #","emergency":\#($0)"# } ?? "")
        return try JSONDecoder().decode(BreakGlassRequestOut.self, from: Data(#"""
            {"id":"r","grant_id":"g","member_id":"m","status":"\#(status)","veto_deadline":"2026-12-06T00:00:00Z","created_at":"2026-12-05T00:00:00Z"\#(extra)}
            """#.utf8))
    }

    func testARowOffersOnlyWhatIsTrueOfItsRequest() throws {
        let formatter = ISO8601DateFormatter()
        let before = try XCTUnwrap(formatter.date(from: "2026-12-05T23:59:59Z"))
        let after = try XCTUnwrap(formatter.date(from: "2026-12-06T00:00:00Z"))
        let shares = #""request_id":"r","owner_family_id":"fam","epoch":2,"wrapped_share_a":"AA","wrapped_share_b_release":"BB""#
        let snapshot = #""snapshot":{"token":"t","as_of":"2026-12-05T00:00:00Z","expires_at":"2026-12-12T00:00:00Z"}"#
        func row(_ r: BreakGlassRequestOut?, _ admin: Bool, _ now: Date, known: Bool = true) -> BreakGlassRow {
            breakGlassRow(r, requestsKnown: known, canManage: admin, now: now)
        }
        for admin in [true, false] {
            XCTAssertEqual(row(nil, admin, before, known: false), .unknown)
            XCTAssertEqual(row(try req("released", url: "https://x.test/report#token=t"), admin, before), .open)
            XCTAssertEqual(row(try req("released", emergency: "{\(shares),\(snapshot)}"), admin, before), .open)
            XCTAssertEqual(row(try req("released", emergency: "{\(shares)}"), admin, before), .noCopy)
            XCTAssertEqual(row(try req("released"), admin, before), .linkLost)
            // A link that is not https is no link.
            XCTAssertEqual(row(try req("released", url: "http://x.test/report"), admin, before), .linkLost)
            XCTAssertEqual(row(try req("pending"), admin, before), .pending)
        }
        XCTAssertEqual(row(try req("pending"), true, after), .pending)
        XCTAssertEqual(row(try req("pending"), false, after), .readyForAdmin)
        XCTAssertEqual(row(nil, true, before), .request)
        XCTAssertEqual(row(nil, false, before), .askAdmin)
    }

    func testAReplacedLinkIsNeverPutBackByTheListOnScreen() throws {
        let old = "https://x.test/report#token=old", fresh = "https://x.test/report#token=fresh"
        let kept = KeptReleases()
        let list = [try req("released", url: old)]
        XCTAssertEqual(keepReleases(kept, list).first?.url, old)
        kept.byId["r"] = try req("released", url: fresh)
        for _ in 0..<2 { XCTAssertEqual(keepReleases(kept, list).first?.url, fresh) }
        // The same for a sealed release, and a later read carries neither.
        func sealed(_ token: String) throws -> BreakGlassRequestOut {
            try req("released", emergency: #"{"request_id":"r","owner_family_id":"fam","epoch":2,"wrapped_share_a":"AA","wrapped_share_b_release":"BB","snapshot":{"token":"\#(token)","as_of":"2026-12-05T00:00:00Z","expires_at":"2026-12-12T00:00:00Z"}}"#)
        }
        kept.byId["r"] = try sealed("fresh")
        XCTAssertEqual(keepReleases(kept, [try sealed("old")]).first?.emergency?.snapshot?.token, "fresh")
        XCTAssertEqual(keepReleases(kept, [try req("released")]).first?.emergency?.snapshot?.token, "fresh")
    }

    func testOnlyALostAnswerIsUnconfirmed() {
        func http(_ status: Int, _ body: String, retryAfter: Double? = nil) -> ApiError {
            ApiError.http(status: status, body: body, contentType: "application/json", requestId: nil, retryAfterSeconds: retryAfter)
        }
        XCTAssertEqual(breakGlassNewLinkFailure(http(404, #"{"detail":"feature not available"}"#)), BREAK_GLASS_OFF_MESSAGE)
        XCTAssertEqual(breakGlassNewLinkFailure(http(404, #"{"detail":"This report is unavailable."}"#)), "This report is unavailable.")
        let noAccess = http(404, #"{"detail":"connection not found"}"#)
        XCTAssertEqual(breakGlassNewLinkFailure(noAccess), BREAK_GLASS_NO_ACCESS)
        XCTAssertEqual(breakGlassRequestFailure(noAccess), BREAK_GLASS_NO_ACCESS)
        XCTAssertEqual(breakGlassNewLinkFailure(http(403, #"{"detail":"requires owner/admin role on your unit"}"#)), "requires owner/admin role on your unit")
        XCTAssertEqual(breakGlassNewLinkFailure(http(429, #"{"detail":"rate limited"}"#, retryAfter: 120)), "Too many attempts. Try again in 2 minutes.")
        XCTAssertEqual(breakGlassNewLinkFailure(LocalWriteRefusal(message: RECENT_AUTH_SHARING_CANCELLED)), RECENT_AUTH_SHARING_CANCELLED)
        XCTAssertEqual(breakGlassNewLinkFailure(http(409, "{}")), BREAK_GLASS_NEW_LINK_FAILED)
        XCTAssertEqual(breakGlassNewLinkFailure(URLError(.networkConnectionLost)), BREAK_GLASS_NEW_LINK_UNCONFIRMED)
        XCTAssertEqual(breakGlassNewLinkFailure(http(500, "{}")), BREAK_GLASS_NEW_LINK_UNCONFIRMED)
        // A request the server refused says why; "try again" is only for one that may not have arrived.
        XCTAssertEqual(breakGlassRequestFailure(http(404, #"{"detail":"This report is unavailable."}"#)), "This report is unavailable.")
        XCTAssertEqual(breakGlassRequestFailure(URLError(.networkConnectionLost)), BREAK_GLASS_REQUEST_FAILED)
        XCTAssertEqual(breakGlassRequestFailure(http(500, "{}")), BREAK_GLASS_REQUEST_FAILED)
    }

    // MARK: - The panel

    private static let requestsPath = "/connections/conn-1/break-glass"
    private nonisolated static func json(_ body: String, status: Int = 200) -> AuthStubURLProtocol.Reply {
        .init(status: status, contentType: "application/json", body: body)
    }
    private nonisolated static func request(_ id: String, _ member: String, _ name: String, url: String? = nil, status: String = "released") -> String {
        #"{"id":"\#(id)","grant_id":"grant-\#(member)","member_id":"\#(member)","member_name":"\#(name)","status":"\#(status)","veto_deadline":"2026-09-24T09:00:00Z","released_at":"2026-09-24T09:00:00Z","created_at":"2026-09-23T09:00:00Z""#
            + (url.map { #","url":"\#($0)""# } ?? "") + "}"
    }
    private nonisolated static func grant(_ member: String, _ name: String) -> String {
        #"{"id":"grant-\#(member)","member_id":"\#(member)","member_name":"\#(name)","connection_id":"conn-1","sections":[],"delay_hours":24,"include_private":false,"link_expires_days":7,"active":true}"#
    }

    /// The panel over a server that answers `requests` and hands every "Get a new link" to `newLink`.
    /// With `afterLostRequest`, the answer to a Request is lost and later reads say that instead.
    private func withPanel(
        role: String = "owner", requests: String, afterLostRequest: String? = nil, grants: AuthStubURLProtocol.Reply? = nil,
        nextFamily: String? = nil,
        newLink: @escaping (URLRequest) -> AuthStubURLProtocol.Reply = { _ in json("{}", status: 500) },
        _ check: (DecimalFormHost<BreakGlassPanelHarness>) async throws -> Void
    ) async throws {
        let tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear() }
        let granted = grants ?? Self.json("[\(Self.grant("mem-9", "Maya Ellison")),\(Self.grant("mem-8", "Sam Ellison"))]")
        AuthStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/reissue") { return newLink(request) }
            if path.hasSuffix(Self.requestsPath + "-grants") { return granted }
            if path.hasSuffix(Self.requestsPath) {
                guard request.url!.query == "family_id=family" else { return Self.json("[]") }
                guard let afterLostRequest else { return Self.json(requests) }
                if request.httpMethod == "POST" { return Self.json("{}", status: 500) }
                let asked = AuthStubURLProtocol.requests.contains { $0.httpMethod == "POST" && $0.url!.path.hasSuffix(Self.requestsPath) }
                return Self.json(asked ? afterLostRequest : requests)
            }
            if path.hasSuffix("2fa/status") { return Self.json(#"{"enabled":false}"#) }
            if path.hasSuffix("auth/step-up") { return Self.json(#"{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}"#) }
            return Self.json("[]")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "https://example.test/")! })
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user","email":"synthetic@example.test","display_name":"Synthetic"}"#.utf8))
        func session(_ family: String) -> Session {
            Session(me: me, activeFamilyId: family, selfMemberId: nil, featureFlags: ["break_glass": true], role: role, flagResolution: .resolved)
        }
        let host = DecimalFormHost(BreakGlassPanelHarness(repo: DossierMDRepository(api: api.provingPasswords(), tokens: tokens), session: session("family"), next: nextFamily.map(session)), inScene: true)
        defer { host.close() }
        try await check(host)
    }
    private func count(_ label: String, _ host: DecimalFormHost<BreakGlassPanelHarness>) -> Int {
        host.accessibleObjects.filter { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }.count
    }
    private func says(_ text: String, _ host: DecimalFormHost<BreakGlassPanelHarness>) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel?.contains(text) == true }
    }

    func testALostLinkIsReplacedAfterAStepUpAndTheOtherPersonsLinkStays() async throws {
        let requests = "[\(Self.request("req-1", "mem-9", "Maya Ellison")),\(Self.request("req-2", "mem-8", "Sam Ellison", url: "https://example.test/report#token=old"))]"
        try await withPanel(requests: requests, newLink: { sent in
            sent.value(forHTTPHeaderField: "X-Step-Up-Token") == nil
                ? Self.json(#"{"detail":{"code":"recent_auth_required","purpose":"sharing"}}"#, status: 428)
                : Self.json(Self.request("req-1", "mem-9", "Maya Ellison", url: "https://example.test/report#token=fresh"))
        }) { host in
            try await host.waitFor { self.says("the one-time link was already issued.", host) }
            XCTAssertEqual(count("Open report", host), 1, "only Sam's link is held")
            // Maya's row is first; Sam's held link offers its own replacement below it.
            XCTAssertTrue(host.accessibleObjects.first { $0.accessibilityLabel == BREAK_GLASS_NEW_LINK && $0.accessibilityTraits.contains(.button) }?.accessibilityActivate() == true)
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Current password" } }
            try await host.paste("current password", into: host.field("Current password"))
            try await host.activate("Confirm")
            try await host.waitFor { self.count("Open report", host) == 2 }
            XCTAssertEqual(count(BREAK_GLASS_REQUEST_AGAIN, host), 0)
            let sent = AuthStubURLProtocol.requests.filter { $0.url!.path.hasSuffix(Self.requestsPath + "/req-1/reissue") }
            XCTAssertEqual(sent.map { $0.value(forHTTPHeaderField: "X-Step-Up-Token") }, [nil, "receipt"])
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: Self.requestsPath), 1, "a new link is not a new releasing read")
            let calls = AuthStubURLProtocol.requests.filter { $0.url!.path.contains("/connections/conn-1/") }
            XCTAssertEqual(Set(calls.map { $0.url!.query }), ["family_id=family"], "every call names the open family")
        }
    }

    func testARefusalIsSaidUnderTheRowAndBothWaysOnStay() async throws {
        try await withPanel(requests: "[\(Self.request("req-1", "mem-9", "Maya Ellison"))]", newLink: { _ in
            Self.json(#"{"detail":"This report is unavailable."}"#, status: 404)
        }) { host in
            try await host.waitFor { self.count(BREAK_GLASS_NEW_LINK, host) == 1 }
            try await host.activate(BREAK_GLASS_NEW_LINK)
            try await host.waitFor { self.says("This report is unavailable.", host) }
            XCTAssertEqual(count(BREAK_GLASS_NEW_LINK, host), 1)
            // The expired report would otherwise block this person for good: a new request is offered.
            try await host.activate(BREAK_GLASS_REQUEST_AGAIN)
            try await host.waitFor { AuthStubURLProtocol.requests.contains { $0.httpMethod == "POST" && $0.url!.path.hasSuffix(Self.requestsPath) } }
        }
    }

    /// Opens the confirmation from the row and answers it with `answer`.
    private func replaceHeldLink(_ answer: String, _ host: DecimalFormHost<BreakGlassPanelHarness>) async throws {
        try await host.waitFor { self.count(BREAK_GLASS_NEW_LINK, host) == 1 && AlertActions.presentedAlert() == nil }
        try await host.activate(BREAK_GLASS_NEW_LINK)
        try await host.waitFor { AlertActions.presentedAlert()?.title == BREAK_GLASS_REPLACE_TITLE }
        XCTAssertTrue(AlertActions.choose(answer))
        try await host.waitFor { AlertActions.presentedAlert() == nil }
    }
    private func sentNewLinks() -> Int { AuthStubURLProtocol.count(pathSuffix: Self.requestsPath + "/req-1/reissue") }
    private static let held = "[\(request("req-1", "mem-9", "Maya Ellison", url: "https://example.test/report#token=old"))]"

    func testAHeldLinkIsReplacedOnlyOnceConfirmed() async throws {
        try await withPanel(requests: Self.held, newLink: { _ in
            Self.json(Self.request("req-1", "mem-9", "Maya Ellison", url: "https://example.test/report#token=fresh"))
        }) { host in
            try await host.waitFor { self.count("Open report", host) == 1 }
            // A new request starts a new veto window: not offered while a new link may be had.
            XCTAssertEqual(count(BREAK_GLASS_REQUEST_AGAIN, host), 0)
            try await replaceHeldLink(BREAK_GLASS_REPLACE_CANCEL, host)
            XCTAssertEqual(sentNewLinks(), 0)
            try await replaceHeldLink(BREAK_GLASS_NEW_LINK, host)
            try await host.waitFor { self.sentNewLinks() == 1 }
            XCTAssertEqual(count("Open report", host), 1)
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: Self.requestsPath), 1, "a new link is not a new releasing read")
        }
    }

    func testAHeldLinkStaysWhenANewOneIsRefusedAndANewRequestIsOffered() async throws {
        try await withPanel(requests: Self.held, newLink: { _ in
            Self.json(#"{"detail":"This report is unavailable."}"#, status: 404)
        }) { host in
            try await replaceHeldLink(BREAK_GLASS_NEW_LINK, host)
            try await host.waitFor { self.says(BREAK_GLASS_NOT_REPLACED, host) }
            XCTAssertEqual(count("Open report", host), 1)
            try await host.activate(BREAK_GLASS_REQUEST_AGAIN)
            try await host.waitFor { AuthStubURLProtocol.requests.contains { $0.httpMethod == "POST" && $0.url!.path.hasSuffix(Self.requestsPath) } }
        }
    }

    func testAServerFailureIsNotARefusal() async throws {
        try await withPanel(requests: Self.held) { host in
            try await replaceHeldLink(BREAK_GLASS_NEW_LINK, host)
            try await host.waitFor { self.says(BREAK_GLASS_NEW_LINK_UNCONFIRMED, host) }
            XCTAssertEqual(count("Open report", host), 1)
            XCTAssertEqual(count(BREAK_GLASS_REQUEST_AGAIN, host), 0)
        }
    }

    func testALostRoleIsNotARefusalOfTheLink() async throws {
        try await withPanel(requests: Self.held, newLink: { _ in
            Self.json(#"{"detail":"connection not found"}"#, status: 404)
        }) { host in
            try await replaceHeldLink(BREAK_GLASS_NEW_LINK, host)
            try await host.waitFor { self.says(BREAK_GLASS_NO_ACCESS, host) }
            XCTAssertEqual(count("Open report", host), 1)
            XCTAssertEqual(count(BREAK_GLASS_REQUEST_AGAIN, host), 0)
        }
    }

    func testALostAnswerIsNotSaidUnderTheReportItReleased() async throws {
        let maya = Self.json("[\(Self.grant("mem-9", "Maya Ellison"))]")
        try await withPanel(requests: "[]", afterLostRequest: Self.held, grants: maya) { host in
            try await host.waitFor { self.count("Request", host) == 1 }
            try await host.activate("Request")
            try await host.waitFor { self.count("Open report", host) == 1 }
            XCTAssertFalse(says(BREAK_GLASS_REQUEST_FAILED, host))
        }
    }

    func testANewerPendingRequestNeverHidesALinkStillHeld() async throws {
        let waiting = Self.request("req-3", "mem-9", "Maya Ellison", status: "pending")
        try await withPanel(requests: "[\(waiting),\(Self.held.dropFirst())") { host in
            try await host.waitFor { self.says("Pending until", host) && self.says("24h delay", host) && self.says("Earlier link, released ", host) }
            XCTAssertEqual(count("Open report", host), 1)
            XCTAssertEqual(count(BREAK_GLASS_NEW_LINK, host), 0)
        }
    }

    func testANewerReleaseWithNoLinkHereNeverHidesALinkStillHeld() async throws {
        let issuedElsewhere = Self.request("req-3", "mem-9", "Maya Ellison")
        try await withPanel(requests: "[\(issuedElsewhere),\(Self.held.dropFirst())") { host in
            try await host.waitFor { self.says("the one-time link was already issued.", host) }
            XCTAssertEqual(count("Open report", host), 1)
            XCTAssertEqual(count(BREAK_GLASS_NEW_LINK, host), 1)
        }
    }

    func testSomeoneWhoCannotManageIsNotOfferedAReplacement() async throws {
        try await withPanel(role: "viewer", requests: Self.held) { host in
            try await host.waitFor { self.count("Open report", host) == 1 && self.says("24h delay", host) }
            XCTAssertEqual(count(BREAK_GLASS_NEW_LINK, host), 0)
        }
    }

    func testSomeoneWhoCannotAskIsToldWhoCan() async throws {
        try await withPanel(role: "viewer", requests: "[\(Self.request("req-1", "mem-9", "Maya Ellison"))]") { host in
            try await host.waitFor { self.says("the one-time link was already issued.", host) && self.says(BREAK_GLASS_ASK_ADMIN, host) }
            for label in [BREAK_GLASS_NEW_LINK, BREAK_GLASS_REQUEST_AGAIN, "Request"] {
                XCTAssertEqual(count(label, host), 0, label)
            }
        }
    }

    /// One login can belong to both connected families, so the open family decides the side.
    func testAnotherFamilyNeverShowsTheFirstFamilysLink() async throws {
        let requests = "[\(Self.request("req-1", "mem-9", "Maya Ellison", url: "https://example.test/report#token=t"))]"
        try await withPanel(requests: requests, nextFamily: "family-2") { host in
            try await host.waitFor { self.count("Open report", host) == 1 }
            try await host.activate("Switch family")
            try await host.waitFor { self.count("Request", host) == 2 }
            XCTAssertEqual(count("Open report", host), 0)
            XCTAssertTrue(AuthStubURLProtocol.requests.contains {
                $0.url!.path.hasSuffix(Self.requestsPath) && $0.url!.query == "family_id=family-2"
            })
        }
    }

    func testAReleasedLinkShowsWhileTheGrantsCannotBeRead() async throws {
        let requests = "[\(Self.request("req-1", "mem-9", "Maya Ellison", url: "https://example.test/report#token=t"))]"
        try await withPanel(requests: requests, grants: Self.json(#"{"detail":"down"}"#, status: 500)) { host in
            try await host.waitFor {
                self.count("Open report", host) == 1 && self.says("Maya Ellison", host)
                    && self.says("Couldn't check emergency access just now.", host)
            }
        }
    }
}

struct BreakGlassPanelHarness: View {
    let repo: DossierMDRepository
    let session: Session
    /// The family "Switch family" opens, for a test of the same connection from its other side.
    var next: Session?
    @State private var switched = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading) {
                if next != nil { Button("Switch family") { switched = true } }
                BreakGlassPanel(repo: repo, session: switched ? next ?? session : session, connection: ConnectionOut(
                    id: "conn-1", status: "accepted", direction: "outgoing", other_family_id: "fam-2", other_family_name: "The Nolans"
                ))
            }
        }
        // A hosted view reads its scene as in the background, where the panel pauses its reads.
        .environment(\.scenePhase, .active)
    }
}
