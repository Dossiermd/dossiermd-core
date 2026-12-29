import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Twin: Android CaptureSearchIdentityTest search-hit decoding cases.
final class SearchRoutingTests: XCTestCase {
    func testSearchHitDecodesMissingNullAndKnownRegimenKinds() throws {
        for kind in ["record", "supplement"] {
            for extra in ["", #", "regimen_kind": null"#] {
                let old = try JSONDecoder().decode(
                    SearchHit.self,
                    from: Data(#"{"kind":"\#(kind)","id":"s1","title":"Fixture"\#(extra)}"#.utf8)
                )
                XCTAssertNil(old.regimen_kind)
                XCTAssertEqual(old.kind, kind)
            }
        }
        for regimenKind in ["medication", "supplement"] {
            let hit = try JSONDecoder().decode(
                SearchHit.self,
                from: Data(#"{"kind":"supplement","id":"s1","title":"Fixture","member_id":"m1","regimen_kind":"\#(regimenKind)"}"#.utf8)
            )
            XCTAssertEqual(hit.regimen_kind, regimenKind)
            XCTAssertEqual(hit.kind, "supplement")
            XCTAssertEqual(hit.member_id, "m1")
        }
        XCTAssertNil(SearchHit(kind: "record", id: "r1", title: "Fixture", subtitle: nil, member_id: nil).regimen_kind)
    }
    // Twins: web api.test.ts / Android CaptureSearchIdentityTest.
    func testPrivateRegimenSearchRequiresExplicitOptIn() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "search-access", refresh_token: "search-refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"query":"Zinnia & fixture","hits":[],"truncated":false}"#)
        }
        _ = try await api.search("family-1", q: "Zinnia & fixture")
        _ = try await api.search("family-1", q: "Zinnia & fixture", includeOwnPrivateRegimen: false)
        _ = try await api.search("family-1", q: "Zinnia & fixture", includeOwnPrivateRegimen: true)
        let requests = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/search") == true }
        let values = requests.map { URLComponents(url: $0.url!, resolvingAgainstBaseURL: false)!.queryItems! }
        XCTAssertEqual(values.map { $0.first { $0.name == "include_own_private_regimen" }?.value }, ["false", "false", "true"])
        XCTAssertTrue(values.allSatisfy { $0.first { $0.name == "q" }?.value == "Zinnia & fixture" })
    }
    func testRegimenRoutesKeepExactSubtypeAndEncodedIdentity() {
        XCTAssertEqual(regimenSearchRoute("medication", "p/2", "m/2"), "medications/p%2F2?item=m%2F2")
        XCTAssertEqual(regimenSearchRoute("supplement", "p2", "s2"), "supplements/p2?item=s2")
        XCTAssertNil(regimenSearchRoute("custom", "p2", "s2"))
        let parsed = parseRoute(regimenSearchRoute("medication", "p/2", "m/2")!)
        XCTAssertEqual(parsed.args.first?.removingPercentEncoding, "p/2")
        XCTAssertEqual(parsed.query["item"], "m/2")
    }

    @MainActor func testMountedRegimenResultLabelsRespectSubtype() throws {
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        defer { tokens.clear(); RepoStubURLProtocol.reset() }
        for (kind, expected) in [("medication", "Medication"), ("supplement", "Supplement")] {
            for subtitle in [nil, "Supplement"] as [String?] {
                let hit = SearchHit(kind: "supplement", id: "r2", title: "Fixture \(kind)",
                                    subtitle: subtitle, member_id: "mem-2", regimen_kind: kind)
                let labels = renderedLabels(in: SearchResultRow(repo: repo, familyId: "family-1", hit: hit, onClick: {}))
                XCTAssertTrue(labels.contains { $0.contains(expected) && !$0.contains("reminder") })
                XCTAssertTrue(labels.contains { $0.contains("Fixture \(kind)") })
                if kind == "medication" { XCTAssertFalse(labels.contains { $0 == "Supplement" }) }
            }
        }
    }

    @MainActor private func routeFixture(role: String = "viewer", flags: FlagResolution = .pending) async throws -> (TokenStore, MainViewModel, Session) {
        // An earlier test in the same process can leave the app known-offline, which answers the
        // search from the short-circuit without a request.
        OfflineState.shared.markOnline()
        let tokens = TokenStore()
        tokens.clear()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vm = MainViewModel(repo: DossierMDRepository(api: api, rawApi: api, tokens: tokens), startBackgroundWork: false)
        // Its own sign-in, saved once the model has found no session to restore: a restore that saw
        // these tokens would read /me through the test's stub.
        for _ in 0..<3000 {
            if case .Loading = vm.auth { try await Task.sleep(nanoseconds: 10_000_000) } else { break }
        }
        if case .Loading = vm.auth { XCTFail("The model never finished restoring") }
        try tokens.save(TokenPair(access_token: "search-access", refresh_token: "search-refresh", token_type: "bearer"))
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"fixture@example.com","display_name":"Sam","units":[],"country":"GB"}"#.utf8))
        return (tokens, vm, Session(me: me, activeFamilyId: "family-1", selfMemberId: "mem-1",
                                   featureFlags: ["medications": true, "supplements": true], role: role,
                                   // A RouteView test passes .resolved: every flagged route waits for a
                                   // resolved flag read (RequireFlag).
                                   flagResolution: flags))
    }

    // Twins: Android CaptureSearchIdentityTest / web GlobalSearch.failure.test.tsx.
    @MainActor func testEmptyTruncatedSearchWarnsAndWhitespaceEditStartsAFreshRead() async throws {
        RepoStubURLProtocol.reset()
        let (tokens, vm, session) = try await routeFixture()
        defer { vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"query":"fixture","truncated":true,"hits":[]}"#)
        }
        let host = DecimalFormHost(SearchScreen(repo: vm.repo, session: session, selfId: "mem-1", gotoTargets: [],
            onOpenPerson: { _ in }, onOpen: { _ in }, onJump: { _ in }, onQuickAdd: { _, _ in }))
        defer { host.close() }
        try await host.reveal("Search or jump to…")
        try await host.paste("fixture", into: host.field("Search or jump to…"))
        try await host.reveal("Some results are not shown. Refine your search.")
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "No matches." })

        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"query":"fixture","truncated":false,"hits":[{"kind":"document","id":"fresh","title":"Refreshed fixture"}]}"#)
        }
        try await host.paste("fixture ", into: host.field("Search or jump to…"))
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Refreshed fixture") } }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Some results are not shown. Refine your search." })
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/search").count, 2)
    }

    @MainActor func testEmptyCompleteSearchDoesNotClaimTruncation() async throws {
        RepoStubURLProtocol.reset()
        let (tokens, vm, session) = try await routeFixture()
        defer { vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"query":"fixture","truncated":false,"hits":[]}"#)
        }
        let host = DecimalFormHost(SearchScreen(repo: vm.repo, session: session, selfId: "mem-1", gotoTargets: [],
            onOpenPerson: { _ in }, onOpen: { _ in }, onJump: { _ in }, onQuickAdd: { _, _ in }))
        defer { host.close() }
        try await host.reveal("Search or jump to…")
        try await host.paste("fixture", into: host.field("Search or jump to…"))
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/search").count == 1 }
        try await host.reveal("No matches.")
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Some results are not shown. Refine your search." })
    }

    @MainActor func testFlagRefreshRefiltersWithoutErasingQueryOrResults() async throws {
        RepoStubURLProtocol.reset()
        let (tokens, vm, session) = try await routeFixture()
        let owner = SearchFixtureOwner(session)
        defer { vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"query":"fixture","hits":[{"kind":"document","id":"doc","title":"Fixture document"},{"kind":"supplement","regimen_kind":"medication","id":"med","member_id":"mem-1","title":"Fixture medicine"}]}"#)
        }
        let host = DecimalFormHost(SearchFixtureView(owner: owner, repo: vm.repo, onOpen: { _ in }))
        defer { host.close() }
        try await host.reveal("Search or jump to…")
        try await host.paste("fixture", into: host.field("Search or jump to…"))
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture medicine") } }
        owner.session.featureFlags["medications"] = false
        try await host.waitFor { !host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture medicine") } }
        XCTAssertEqual(try host.field("Search or jump to…").text, "fixture")
        XCTAssertTrue(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture document") })
        owner.session.featureFlags["medications"] = true
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture medicine") } }
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/search").count, 1)
    }

    @MainActor func testFlagChangeDuringLegacyLookupUsesCurrentPolicy() async throws {
        RepoStubURLProtocol.reset()
        let (tokens, vm, session) = try await routeFixture()
        let owner = SearchFixtureOwner(session)
        let gate = RecoveryResponseGate()
        defer { gate.release(); vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { request in
            let isSearch = request.url!.path.hasSuffix("/search")
            return .init(status: 200, contentType: "application/json", body: isSearch
                ? #"{"query":"fixture","hits":[{"kind":"supplement","id":"old","member_id":"mem-1","title":"Legacy fixture"},{"kind":"supplement","regimen_kind":"medication","id":"med","member_id":"mem-1","title":"Known fixture"}]}"#
                : #"[{"id":"old","member_id":"mem-1","kind":"medication","name":"Legacy fixture"}]"#,
                gate: isSearch ? nil : gate)
        }
        var opened = false
        let host = DecimalFormHost(SearchFixtureView(owner: owner, repo: vm.repo, onOpen: { _ in opened = true }))
        defer { host.close() }
        try await host.reveal("Search or jump to…")
        try await host.paste("fixture", into: host.field("Search or jump to…"))
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Legacy fixture") && $0.accessibilityTraits.contains(.button) } }
        let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Legacy fixture") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
        try await host.activate(label)
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/supplements").isEmpty }
        owner.session.featureFlags["medications"] = false
        try await host.waitFor { !host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Known fixture") } }
        gate.release()
        try await host.reveal("This item is currently unavailable.")
        XCTAssertFalse(opened)
        XCTAssertEqual(try host.field("Search or jump to…").text, "fixture")
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/search").count, 1)
    }

    @MainActor func testExactStoppedRouteOpensCanonicalHistoryAndMissingTargetDoesNot() async throws {
        for kind in ["medication", "supplement"] {
            for item in ["stopped", "missing"] {
                RepoStubURLProtocol.reset()
                let (tokens, vm, session) = try await routeFixture(flags: .resolved)
                defer { vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
                RepoStubURLProtocol.respond { request in
                    let body: String
                    if request.url!.path.hasSuffix("/members") {
                        body = #"[{"id":"mem-1","display_name":"Sam","is_self":true},{"id":"mem-2","display_name":"Pat"}]"#
                    } else if request.url!.path.hasSuffix("/supplements") {
                        body = #"[{"id":"first","member_id":"mem-2","kind":"\#(kind)","name":"Same name","active":true,"started_on":"2026-09-01"},{"id":"stopped","member_id":"mem-2","kind":"\#(kind)","name":"Same name","active":false,"started_on":"2026-09-01","ended_on":"2026-09-06"}]"#
                    } else { body = "[]" }
                    return .init(status: 200, contentType: "application/json", body: body)
                }
                let host = DecimalFormHost(RouteView(route: regimenSearchRoute(kind, "mem-2", item)!, session: session,
                    navigate: { _ in XCTFail("Inspection must not navigate") }, goTop: { _ in XCTFail("No redirect") }, notifChanged: {})
                    .environmentObject(vm))
                defer { host.close() }
                if item == "missing" {
                    try await host.reveal("This item is no longer available.")
                    XCTAssertNil(host.presentedController)
                } else {
                    try await host.waitFor { host.presentedController != nil }
                    try await host.waitFor { RepoStubURLProtocol.requests.contains {
                        URLComponents(url: $0.request.url!, resolvingAgainstBaseURL: false)?.queryItems?.contains {
                            $0.name == "supplement_id" && $0.value == "stopped"
                        } == true
                    } }
                    XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Log dose" })
                    try await host.activate("Close")
                }
                XCTAssertFalse(RepoStubURLProtocol.requests.contains { ["POST", "PATCH", "DELETE"].contains($0.request.httpMethod ?? "") })
                XCTAssertFalse(RepoStubURLProtocol.requests.contains {
                    URLComponents(url: $0.request.url!, resolvingAgainstBaseURL: false)?.queryItems?.contains {
                        $0.name == "supplement_id" && $0.value == "first"
                    } == true
                })
            }
        }
    }

    @MainActor func testLegacySearchResolvesExactIdentityAndRetriesReadFailure() async throws {
        RepoStubURLProtocol.reset()
        let (tokens, vm, session) = try await routeFixture()
        defer { vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
        var reads = 0
        RepoStubURLProtocol.respond { request in
            if request.url!.path.hasSuffix("/search") {
                return .init(status: 200, contentType: "application/json", body: #"{"hits":[{"kind":"supplement","id":"old","member_id":"mem-2","title":"Fixture result"}],"query":"fixture"}"#)
            }
            reads += 1
            return reads == 1
                ? .init(status: 503, contentType: "application/json", body: #"{"detail":"Unavailable"}"#)
                : .init(status: 200, contentType: "application/json", body: #"[{"id":"first","member_id":"mem-2","kind":"supplement","name":"Same name"},{"id":"old","member_id":"mem-2","kind":"medication","name":"Same name","active":false}]"#)
        }
        var opened: SearchHit?
        let host = DecimalFormHost(SearchScreen(repo: vm.repo, session: session, selfId: "mem-1", gotoTargets: [],
            onOpenPerson: { _ in XCTFail("Must open item") }, onOpen: { opened = $0 }, onJump: { _ in }, onQuickAdd: { _, _ in }))
        defer { host.close() }
        try await host.reveal("Search or jump to…")
        try await host.paste("fixture", into: host.field("Search or jump to…"))
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) } }
        let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
        try await host.activate(label)
        try await host.reveal("Couldn't open this item. Try again.")
        XCTAssertNil(opened)
        try await host.activate("Retry")
        try await host.waitFor { opened != nil }
        XCTAssertEqual(opened?.regimen_kind, "medication")
        XCTAssertEqual(opened?.id, "old")
        let lookup = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/supplements").last?.request.url)
        let args = URLComponents(url: lookup, resolvingAgainstBaseURL: false)!.queryItems!
        XCTAssertTrue(args.contains { $0.name == "member_id" && $0.value == "mem-2" })
        XCTAssertTrue(args.contains { $0.name == "include_inactive" && $0.value == "true" })
        XCTAssertFalse(args.contains { $0.name == "kind" })
        let search = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/search").first?.request.url)
        XCTAssertTrue(URLComponents(url: search, resolvingAgainstBaseURL: false)!.queryItems!.contains {
            $0.name == "include_own_private_regimen" && $0.value == "true"
        })
    }

    @MainActor func testHiddenRegimenRestoreKeepsExactSearchTargetThroughTheRealShell() async throws {
        for (kind, flag, title) in [("medication", "medications", "Medications"), ("supplement", "supplements", "Supplements")] {
            let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [flag], role: "viewer")
            defer { h.close() }
            h.vm.onAppBackgrounded()
            RecoveryURLProtocol.route("/search", .init(body: #"{"query":"fixture","hits":[{"kind":"supplement","regimen_kind":"\#(kind)","id":"target","member_id":"member-2","title":"Fixture result"}]}"#))
            RecoveryURLProtocol.route("/supplements", .init(body: #"[{"id":"first","member_id":"member-2","kind":"\#(kind)","name":"Same name","started_on":"2026-09-01"},{"id":"target","member_id":"member-2","kind":"\#(kind)","name":"Same name","active":false,"started_on":"2026-09-01","ended_on":"2026-09-06"}]"#))
            h.go("search")
            try await h.edit("Search or jump to…", value: "fixture")
            try await h.activate("Fixture result")
            try await h.assertText("\(title) is switched off")
            // The search target's lookup names its person; the shell's own regimen reads do not.
            let lookups = h.requests.filter { request in
                request.url?.path.hasSuffix("/supplements") == true &&
                    URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.contains { $0.name == "member_id" } == true
            }
            XCTAssertTrue(lookups.isEmpty, "No target lookup while \(title) is off: \(lookups.compactMap(\.url?.query))")
            guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
            var restored = session.me
            restored.hidden_features = []
            RecoveryURLProtocol.route("/me",
                .init(body: String(decoding: try JSONEncoder().encode(session.me), as: UTF8.self)),
                .init(body: String(decoding: try JSONEncoder().encode(restored), as: UTF8.self)))
            try await h.activate("Turn \(title) on")
            try await waitUntil { h.requests.contains { request in
                URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.contains {
                    $0.name == "supplement_id" && $0.value == "target"
                } == true
            } }
            // The shell takes the route's person once its own roster read has landed.
            try await waitUntil { ActivePerson.shared.memberId == "member-2" }
            let patches = h.requests.filter { $0.httpMethod == "PATCH" }
            XCTAssertEqual(patches.count, 1)
            XCTAssertTrue(patches.allSatisfy { $0.url!.path.hasSuffix("/me") })
            XCTAssertFalse(h.requests.contains { ["POST", "DELETE"].contains($0.httpMethod ?? "") })
            XCTAssertFalse(h.requests.contains { request in
                URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.contains {
                    $0.name == "supplement_id" && $0.value == "first"
                } == true
            })
        }
    }

    @MainActor func testOperatorDisabledRegimenRoutesCannotOfferRestore() async throws {
        for (kind, flag) in [("medication", "medications"), ("supplement", "supplements")] {
            RepoStubURLProtocol.reset()
            let (tokens, vm, base) = try await routeFixture(flags: .resolved)
            var session = base
            session.featureFlags[flag] = false
            var redirect: String?
            let host = DecimalFormHost(RouteView(route: regimenSearchRoute(kind, "mem-2", "target")!, session: session,
                navigate: { _ in XCTFail("No navigation") }, goTop: { redirect = $0 }, notifChanged: {}).environmentObject(vm))
            defer { host.close(); vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
            try await host.waitFor { redirect != nil }
            XCTAssertEqual(redirect, Dest.Me.route)
            XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").hasPrefix("Turn ") })
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/supplements").isEmpty)
        }
    }

    @MainActor func testPendingSearchAndLegacyLookupRetireAtEveryOwnerBoundary() async throws {
        for pendingLookup in [false, true] {
            // Not an app lock: the search waits behind it (AppLockKeepsPlaceTests).
            for boundary in ["account", "family", "self", "person", "signout", "close"] {
                RepoStubURLProtocol.reset()
                ActivePerson.shared.memberId = "mem-1"
                let (tokens, vm, session) = try await routeFixture()
                let owner = SearchFixtureOwner(session)
                let gate = RecoveryResponseGate()
                let suffix = pendingLookup ? "/supplements" : "/search"
                RepoStubURLProtocol.respond { request in
                    let isSearch = request.url!.path.hasSuffix("/search")
                    return .init(status: 200, contentType: "application/json", body: isSearch
                        ? #"{"query":"fixture","hits":[{"kind":"supplement","id":"old","member_id":"mem-2","title":"Fixture result"}]}"#
                        : #"[{"id":"old","member_id":"mem-2","kind":"medication","name":"Fixture result"}]"#,
                        gate: request.url!.path.hasSuffix(suffix) ? gate : nil)
                }
                var opened = false
                let host = DecimalFormHost(SearchFixtureView(owner: owner, repo: vm.repo, onOpen: { _ in opened = true }))
                defer { gate.release(); host.close(); vm.onAppBackgrounded(); tokens.clear(); ActivePerson.shared.clear(); RepoStubURLProtocol.reset() }
                try await host.reveal("Search or jump to…")
                try await host.paste("fixture", into: host.field("Search or jump to…"))
                if pendingLookup {
                    try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) } }
                    let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
                    try await host.activate(label)
                }
                try await host.waitFor { gate.isPending }
                var me = session.me
                if boundary == "account" { me.id = "replacement" }
                if ["account", "family", "self"].contains(boundary) {
                    owner.session = Session(me: me, activeFamilyId: boundary == "family" ? "replacement" : session.activeFamilyId,
                        selfMemberId: boundary == "self" ? "mem-2" : session.selfMemberId, featureFlags: session.featureFlags, role: session.role)
                } else if boundary == "person" { ActivePerson.shared.memberId = "mem-2" }
                else if boundary == "signout" { tokens.clear() }
                else { owner.visible = false }
                try await host.waitFor { RepoStubURLProtocol.aborted(pathSuffix: suffix) > 0 }
                gate.release()
                await Task.yield()
                XCTAssertFalse(opened, "Retired \(boundary) result must not navigate")
                // The retired screen redraws on its next pass; give it that pass before judging.
                for _ in 0..<50 where host.accessibleObjects.contains(where: { ($0.accessibilityLabel ?? "").contains("Fixture result") }) {
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture result") },
                    "Retired \(boundary) result must leave the screen (pending lookup: \(pendingLookup))")
            }
        }
    }

    @MainActor func testLegacyMissingForeignAndOperatorDisabledItemsStayInSearch() async throws {
        for state in ["missing", "foreign", "disabled"] {
            RepoStubURLProtocol.reset()
            let (tokens, vm, base) = try await routeFixture()
            var session = base
            if state == "disabled" { session.featureFlags["medications"] = false }
            RepoStubURLProtocol.respond { request in
                .init(status: 200, contentType: "application/json", body: request.url!.path.hasSuffix("/search")
                    ? #"{"query":"fixture","hits":[{"kind":"supplement","id":"old","member_id":"mem-2","title":"Fixture result"}]}"#
                    : state == "missing" ? "[]" : #"[{"id":"old","member_id":"\#(state == "foreign" ? "foreign" : "mem-2")","kind":"medication","name":"Same name"}]"#)
            }
            let host = DecimalFormHost(SearchScreen(repo: vm.repo, session: session, selfId: "mem-1", gotoTargets: [],
                onOpenPerson: { _ in XCTFail("Unavailable") }, onOpen: { _ in XCTFail("Unavailable") }, onJump: { _ in }, onQuickAdd: { _, _ in XCTFail("Viewer cannot write") }))
            defer { host.close(); vm.onAppBackgrounded(); tokens.clear(); RepoStubURLProtocol.reset() }
            try await host.reveal("Search or jump to…")
            try await host.paste("fixture", into: host.field("Search or jump to…"))
            try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) } }
            let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Fixture result") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
            try await host.activate(label)
            try await host.reveal(state == "disabled" ? "This item is currently unavailable." : "This item is no longer available.")
            XCTAssertFalse(RepoStubURLProtocol.requests.contains { ($0.request.httpMethod ?? "GET") != "GET" })
        }
    }

    @MainActor
    private func renderedLabels<V: View>(in view: V) -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        var labels: [String] = []
        var visited = Set<ObjectIdentifier>()
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            if let label = object.accessibilityLabel { labels.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count {
                    if let element = object.accessibilityElement(at: index) as? NSObject { collect(element) }
                }
            }
        }
        collect(host.view)
        window.isHidden = true
        return labels
    }

}

@MainActor private final class SearchFixtureOwner: ObservableObject {
    @Published var session: Session
    @Published var visible = true
    init(_ session: Session) { self.session = session }
}

private struct SearchFixtureView: View {
    @ObservedObject var owner: SearchFixtureOwner
    let repo: DossierMDRepository
    let onOpen: (SearchHit) -> Void
    var body: some View {
        if owner.visible {
            SearchScreen(repo: repo, session: owner.session, selfId: owner.session.selfMemberId, gotoTargets: [],
                onOpenPerson: { _ in XCTFail("Must open item") }, onOpen: onOpen, onJump: { _ in }, onQuickAdd: { _, _ in })
        }
    }
}
