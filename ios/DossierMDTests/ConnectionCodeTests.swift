import XCTest
import SwiftUI
import UIKit
import CryptoKit
@testable import DossierMD

// Twins: Android ConnectionCodeStateTest/ConnectionCodeTransportTest; web ConnectionsPage.test.tsx.
@MainActor
final class ConnectionCodeTests: XCTestCase {
    private let issued = ConnectionCodeIssued(code: "DC1-0123-4567-89AB-CDEF-GHJK", expires_at: "2099-11-17T12:00:00Z")

    func testALateMintCannotPublishAfterOwnerChange() {
        for boundary in ["family", "account", "role", "lock", "dismiss"] {
            let state = ConnectionCodeState()
            let generation = state.begin(owner: "1|login-a|family-a|owner")
            state.clear()
            _ = state.begin(owner: "2|login-b|family-b|" + boundary)
            XCTAssertFalse(state.publish(owner: "1|login-a|family-a|owner", generation: generation, issued: issued))
            XCTAssertNil(state.issued)
        }
    }
    func testOnlyTheLatestOperationCanPublish() {
        let state = ConnectionCodeState()
        let old = state.begin(owner: "owner")
        let next = state.begin(owner: "owner")
        XCTAssertFalse(state.publish(owner: "owner", generation: old, issued: issued))
        XCTAssertTrue(state.publish(owner: "owner", generation: next, issued: issued))
        state.clear()
        XCTAssertNil(state.issued)
    }
    func testExpiredResponseCannotPublish() {
        let state = ConnectionCodeState()
        XCTAssertFalse(state.publish(owner: "owner", generation: state.begin(owner: "owner"), issued:
            ConnectionCodeIssued(code: issued.code, expires_at: "2000-01-01T00:00:00Z")))
    }
    func testDisplayExpiryDoesNotRetireThePendingReplacement() {
        let state = ConnectionCodeState()
        let first = state.begin(owner: "owner")
        XCTAssertTrue(state.publish(owner: "owner", generation: first, issued: issued))
        let replacement = state.begin(owner: "owner")
        state.expire()
        XCTAssertNil(state.issued)
        XCTAssertTrue(state.isCurrent(owner: "owner", generation: replacement))
        XCTAssertTrue(state.publish(owner: "owner", generation: replacement, issued: issued))
        state.clear()
        XCTAssertFalse(state.isCurrent(owner: "owner", generation: replacement))
    }
    func testTheTimerOfAReplacedCodeLeavesTheNewCode() {
        let state = ConnectionCodeState()
        XCTAssertTrue(state.publish(owner: "owner", generation: state.begin(owner: "owner"), issued: issued))
        let next = ConnectionCodeIssued(code: "DC1-1111-2222-3333-4444-5555", expires_at: issued.expires_at)
        XCTAssertTrue(state.publish(owner: "owner", generation: state.begin(owner: "owner"), issued: next))
        state.expire(issued)
        XCTAssertEqual(state.issued?.code, next.code)
        state.expire(next)
        XCTAssertNil(state.issued)
    }
    func testExpiryUsesAccountTimeAndFormats() {
        let old = (DateFormatPrefs.timeZone, DateFormatPrefs.dateStyle, DateFormatPrefs.timeStyle)
        defer { DateFormatPrefs.timeZone = old.0; DateFormatPrefs.dateStyle = old.1; DateFormatPrefs.timeStyle = old.2 }
        DateFormatPrefs.dateStyle = "dmy"; DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "Europe/London"
        XCTAssertEqual(fmtDateTime("2026-10-25T01:30:00Z"), "25/10/2026 01:30")
        DateFormatPrefs.timeZone = "Asia/Kathmandu"
        XCTAssertEqual(fmtDateTime("2026-10-25T01:30:00Z"), "25/10/2026 07:15")
    }
    func testRealTransportAndNoPersistedRawCode() async throws {
        OfflineState.shared.markOnline()
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        AuthStubURLProtocol.reset()
        let code = issued.code
        AuthStubURLProtocol.respond { request in
            let body: String
            let status: Int
            switch request.httpMethod {
            case "GET": status = 200; body = #"{"exists":false,"expires_at":null,"revoked_at":null}"#
            case "DELETE": status = 204; body = ""
            default:
                status = 201
                body = request.url!.path.hasSuffix("/connection-code")
                    ? "{\"code\":\"\(code)\",\"expires_at\":\"2099-11-17T12:00:00Z\"}"
                    : #"{"id":"c1","status":"pending","direction":"outgoing","other_family_id":"other","other_family_name":"Relative"}"#
            }
            return .init(status: status, contentType: "application/json", body: body)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("p07-connection-vault")
        try? FileManager.default.removeItem(at: root)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root) { SymmetricKey(data: Data(repeating: 7, count: 32)) }
        vault.setActiveScope("user", "family")
        XCTAssertTrue(vault.write("user", "family", "members", "[]"))
        let before = try snapshotFiles(root)
        let api = OfflineFallbackApi(tokens: tokens, session: URLSession(configuration: config), vault: vault)
        let status = try await api.connectionCodeStatus("family")
        XCTAssertFalse(status.exists)
        let response = try await api.createConnectionCode("family")
        XCTAssertEqual(response, issued)
        let state = ConnectionCodeState()
        XCTAssertTrue(state.publish(owner: "owner", generation: state.begin(owner: "owner"), issued: response))
        try await api.deleteConnectionCode("family")
        state.clear()
        XCTAssertNil(state.issued)
        _ = try await api.requestConnection("family", ConnectionCreate(connection_code: code))
        XCTAssertEqual(AuthStubURLProtocol.requests.map { $0.httpMethod! }, ["GET", "POST", "DELETE", "POST"])
        XCTAssertTrue(AuthStubURLProtocol.requests.dropLast().allSatisfy { $0.url!.path.hasSuffix("/units/family/connection-code") })
        XCTAssertEqual(vault.read("user", "family", "members")?.json, "[]")
        XCTAssertEqual(try snapshotFiles(root), before)
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        let data = try bodyData(sent)
        let json = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        XCTAssertEqual(json["connection_code"] as? String, code)
        XCTAssertNil(json["target_family_id"])
        XCTAssertFalse(String(describing: UserDefaults.standard.dictionaryRepresentation()).contains(code))
        XCTAssertFalse((tokens.accessToken() ?? "").contains(code))
        XCTAssertFalse((tokens.refreshToken() ?? "").contains(code))
    }
    /// URLSession hands a protocol the body as a stream.
    private func bodyData(_ request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open(); defer { stream.close() }
        var data = Data(), buffer = [UInt8](repeating: 0, count: 1024)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }
    func testRetryRefusalsKeepTheSession() async throws {
        OfflineState.shared.markOnline()
        for status in [429, 503] {
            let tokens = TokenStore()
            tokens.clear(); try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
            let before = tokens.refreshOwner()
            defer { tokens.clear(); AuthStubURLProtocol.reset() }
            AuthStubURLProtocol.respond { _ in .init(status: status, contentType: "application/json", body: #"{"detail":{"message":"Wait before trying again."}}"#) }
            let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [AuthStubURLProtocol.self]
            let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
            do { _ = try await api.createConnectionCode("family"); XCTFail("Expected refusal") }
            catch { XCTAssertEqual((error as? ApiError)?.status, status); XCTAssertEqual(friendlyWriteError(error, "fallback"), "Wait before trying again.") }
            XCTAssertEqual(tokens.refreshOwner(), before)
        }
    }

    private func elements(_ root: NSObject) -> [NSObject] {
        var visited = Set<ObjectIdentifier>()
        var result: [NSObject] = []
        func walk(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            result.append(object)
            if let view = object as? UIView { view.subviews.forEach(walk) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count {
                    if let child = object.accessibilityElement(at: index) as? NSObject { walk(child) }
                }
            }
        }
        walk(root)
        return result
    }
    private func settle(_ condition: () -> Bool) async throws {
        for _ in 0..<1500 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Connection view did not settle")
    }
    func testHostedOwnerLoadsMetadataOnlyAndViewerNeverReadsIt() async throws {
        let tokens = TokenStore()
        tokens.clear(); try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in .init(status: 200, contentType: "application/json", body:
            request.url!.path.hasSuffix("/connection-code") ? #"{"exists":false}"# : "[]") }
        let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user","email":"synthetic@example.test","display_name":"Synthetic","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family", selfMemberId: nil, featureFlags: ["break_glass": false], role: "owner", flagResolution: .resolved)
        let host = UIHostingController(rootView: ConnectionsScreen(repo: repo, session: session))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1200))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await settle { AuthStubURLProtocol.count(pathSuffix: "/connection-code") == 1 }
        host.view.layoutIfNeeded()
        try await settle { self.elements(host.view).contains { $0.accessibilityLabel == "Create code" } }
        XCTAssertTrue(AuthStubURLProtocol.requests.allSatisfy { $0.httpMethod == "GET" })
        XCTAssertFalse(elements(host.view).contains { $0.accessibilityLabel == "Copy code" })
        var viewer = session; viewer.role = "viewer"
        host.rootView = ConnectionsScreen(repo: repo, session: viewer)
        host.view.layoutIfNeeded()
        try await settle { !self.elements(host.view).contains { $0.accessibilityLabel == "Create code" } }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/connection-code"), 1)
    }
    func testHostedScannerNamesTheTypePasteAlternativeWithoutACamera() async throws {
        let host = UIHostingController(rootView: BarcodeScannerDialog(onDetected: { _ in }, onDismiss: {}, connectionCode: true))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        host.view.layoutIfNeeded()
        try await settle { self.elements(host.view).contains { $0.accessibilityLabel == "Use code" } }
        let labels = elements(host.view).compactMap { $0.accessibilityLabel }
        XCTAssertTrue(labels.contains { $0.contains("Connection code") })
        XCTAssertTrue(labels.contains { $0.contains(CONNECTION_COPY["scanAlternative"]!) })
    }

    private func hostedCodeScreen(_ check: (UIHostingController<ConnectionsScreen>, ConnectionCodeServer) async throws -> Void) async throws {
        OfflineState.shared.markOnline()
        let tokens = TokenStore()
        tokens.clear(); try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear() }
        let server = ConnectionCodeServer(first: issued)
        let repo = DossierMDRepository(api: ConnectionCodeTestApi(tokens: tokens, server: server), tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user","email":"synthetic@example.test","display_name":"Synthetic","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family", selfMemberId: nil, featureFlags: ["break_glass": false], role: "owner", flagResolution: .resolved)
        let host = UIHostingController(rootView: ConnectionsScreen(repo: repo, session: session))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1200))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true; server.releaseWrite(); server.releaseRead() }
        try await settle { server.reads > 0 && self.button("Create code", in: host) != nil }
        try await check(host, server)
    }
    private func button(_ label: String, in host: UIViewController) -> NSObject? {
        let root = host.presentedViewController?.view ?? host.view!
        return elements(root).first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
    }
    private func activate(_ label: String, in host: UIViewController) async throws {
        try await settle { self.button(label, in: host)?.accessibilityTraits.contains(.notEnabled) == false }
        let target = try XCTUnwrap(button(label, in: host))
        XCTAssertFalse(target.accessibilityTraits.contains(.notEnabled), label)
        if let control = target as? UIControl { control.sendActions(for: .touchUpInside) }
        else { XCTAssertTrue(target.accessibilityActivate(), label) }
    }
    private func confirmCodeAction(_ label: String, in host: UIViewController) async throws {
        try await activate(label, in: host)
        try await settle { AlertActions.presentedAlert() != nil }
        XCTAssertTrue(AlertActions.choose(label), label)
        try await settle { host.presentedViewController == nil }
    }
    private func primeCode(_ host: UIViewController, _ server: ConnectionCodeServer) async throws {
        try await activate("Create code", in: host)
        try await settle { self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code } && server.reads >= 2 && self.button("Replace code", in: host)?.accessibilityTraits.contains(.notEnabled) == false }
    }
    func testHostedProxy503ClearsRetiredCodeAndWaitsForMetadata() async throws {
        let failures: [ApiError] = [
            .http(status: 503, body: "<h1>Unavailable</h1>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            .http(status: 503, body: #"{"detail":{"code":"security_store_unavailable","message":"Unavailable"}}"#, contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            .http(status: 503, body: #"{"detail":{"message":"Unavailable"}}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            .http(status: 503, body: #"{"detail":{"code":"upstream_failed","message":"Unavailable"}}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        ]
        for failure in failures {
            try await hostedCodeScreen { host, server in
                try await self.primeCode(host, server)
                server.failure = failure; server.holdRead = true
                let reads = server.reads
                try await self.confirmCodeAction("Replace code", in: host)
                // The read starts before the message is drawn, so wait for both.
                try await self.settle { server.reads > reads && self.elements(host.view).contains { $0.accessibilityLabel == UNCONFIRMED_WRITE_MESSAGE } }
                XCTAssertFalse(self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code })
                XCTAssertTrue(try XCTUnwrap(self.button("Replace code", in: host)).accessibilityTraits.contains(.notEnabled))
                XCTAssertTrue(try XCTUnwrap(self.button("Stop sharing this code", in: host)).accessibilityTraits.contains(.notEnabled))
                server.releaseRead()
                try await self.settle { self.button("Replace code", in: host)?.accessibilityTraits.contains(.notEnabled) == false }
                XCTAssertEqual(server.mints, 2)
            }
        }
    }
    func testHostedTypedAdmissionRefusalKeepsTheDisplayedCode() async throws {
        try await hostedCodeScreen { host, server in
            try await self.primeCode(host, server)
            let reads = server.reads
            server.failure = ApiError.http(status: 503, body: #"{"detail":{"code":"security_store_unavailable","message":"Wait before trying again."}}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            try await self.confirmCodeAction("Replace code", in: host)
            try await self.settle { self.elements(host.view).contains { $0.accessibilityLabel == SECURITY_STORE_UNAVAILABLE } }
            XCTAssertTrue(self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code })
            XCTAssertEqual(server.reads, reads)
        }
    }
    func testHostedLostStopResponseReconcilesDeletion() async throws {
        try await hostedCodeScreen { host, server in
            try await self.primeCode(host, server)
            let reads = server.reads
            server.failure = URLError(.networkConnectionLost)
            try await self.confirmCodeAction("Stop sharing this code", in: host)
            try await self.settle { server.reads > reads && self.button("Create code", in: host)?.accessibilityTraits.contains(.notEnabled) == false }
            XCTAssertTrue(self.elements(host.view).contains { $0.accessibilityLabel == UNCONFIRMED_WRITE_MESSAGE })
            XCTAssertFalse(self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code })
            XCTAssertEqual(server.stops, 1)
        }
    }
    func testHostedStopDeadlineReconcilesDeletionAndReleasesBusy() async throws {
        try await hostedCodeScreen { host, server in
            try await self.primeCode(host, server)
            let reads = server.reads
            server.holdWrite = true
            try await self.confirmCodeAction("Stop sharing this code", in: host)
            // Exercise the real form-write deadline, not a preconstructed timeout error.
            let end = Date().addingTimeInterval(OfflinePolicy.formWriteDeadline + 3)
            while server.reads == reads && Date() < end { try await Task.sleep(for: .milliseconds(50)) }
            XCTAssertGreaterThan(server.reads, reads)
            try await self.settle { self.button("Create code", in: host)?.accessibilityTraits.contains(.notEnabled) == false }
            XCTAssertTrue(self.elements(host.view).contains { $0.accessibilityLabel == UNCONFIRMED_WRITE_MESSAGE })
            XCTAssertFalse(self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code })
            XCTAssertEqual(server.stops, 1)
        }
    }
    func testHostedExpiryDuringDeferredReplaceAndStopDoesNotRetireOperationOrStickBusy() async throws {
        for stop in [false, true] {
            try await hostedCodeScreen { host, server in
                server.first.expires_at = ISO8601DateFormatter().string(from: Date().addingTimeInterval(5))
                try await self.primeCode(host, server)
                server.holdWrite = true
                try await self.confirmCodeAction(stop ? "Stop sharing this code" : "Replace code", in: host)
                try await self.settle { server.pendingWrite != nil }
                let expiry = try XCTUnwrap(isoMillis(server.first.expires_at))
                // Up to a second of the app's own turns after the expiry. Not a clock time: when the
                // simulator stalls, it passes before the app has had a turn to take the code away.
                var turns = 0
                while turns < 50, self.elements(host.view).contains(where: { $0.accessibilityLabel == self.issued.code }) {
                    try await Task.sleep(for: .milliseconds(20))
                    if Int64(Date().timeIntervalSince1970 * 1000) >= expiry { turns += 1 }
                }
                XCTAssertFalse(self.elements(host.view).contains { $0.accessibilityLabel == self.issued.code })
                server.releaseWrite()
                try await self.settle { self.button(stop ? "Create code" : "Replace code", in: host)?.accessibilityTraits.contains(.notEnabled) == false }
                if !stop { try await self.settle { self.elements(host.view).contains { $0.accessibilityLabel == server.next.code } } }
                XCTAssertEqual(server.stops, stop ? 1 : 0)
                XCTAssertEqual(server.mints, stop ? 1 : 2)
            }
        }
    }

    func testAScanRetiredAtDismissalCannotDeliverALateDetection() {
        let scan = ScanGeneration()
        let generation = scan.begin()
        scan.clear()
        XCTAssertFalse(scan.isCurrent(generation))
        let next = scan.begin()
        XCTAssertFalse(scan.isCurrent(generation))
        XCTAssertTrue(scan.isCurrent(next))
    }

    private func snapshotFiles(_ root: URL) throws -> [String: Data] {
        let paths = FileManager.default.enumerator(at: root, includingPropertiesForKeys: [.isRegularFileKey])!
        var files: [String: Data] = [:]
        for case let file as URL in paths {
            if try file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true {
                files[file.path] = try Data(contentsOf: file)
            }
        }
        return files
    }
}

@MainActor
private final class ConnectionCodeServer {
    var first: ConnectionCodeIssued
    let next = ConnectionCodeIssued(code: "DC1-1111-2222-3333-4444-5555", expires_at: "2099-11-17T12:00:00Z")
    var mints = 0, stops = 0, reads = 0
    var exists = false
    var failure: Error?
    var holdRead = false, holdWrite = false
    var pendingWrite: CheckedContinuation<Void, Never>?
    private var pendingRead: CheckedContinuation<Void, Never>?
    init(first: ConnectionCodeIssued) { self.first = first }
    func status() async -> ConnectionCodeStatus {
        reads += 1
        if holdRead { await withCheckedContinuation { pendingRead = $0 } }
        return ConnectionCodeStatus(exists: exists)
    }
    func mint() async throws -> ConnectionCodeIssued {
        mints += 1; exists = true
        if mints == 1 { return first }
        if holdWrite { await withCheckedContinuation { pendingWrite = $0 } }
        if let failure { throw failure }
        return next
    }
    func stop() async throws {
        stops += 1; exists = false
        if holdWrite { await withCheckedContinuation { pendingWrite = $0 } }
        if let failure { throw failure }
    }
    func releaseWrite() { holdWrite = false; pendingWrite?.resume(); pendingWrite = nil }
    func releaseRead() { holdRead = false; pendingRead?.resume(); pendingRead = nil }
}

private final class ConnectionCodeTestApi: ApiService, @unchecked Sendable {
    let server: ConnectionCodeServer
    init(tokens: TokenStore, server: ConnectionCodeServer) { self.server = server; super.init(tokens: tokens) }
    override func connectionCodeStatus(_ familyId: String) async throws -> ConnectionCodeStatus { await server.status() }
    override func createConnectionCode(_ familyId: String, stepUpToken: String? = nil) async throws -> ConnectionCodeIssued { try await server.mint() }
    override func deleteConnectionCode(_ familyId: String) async throws { try await server.stop() }
    override func connections(_ familyId: String) async throws -> [ConnectionOut] { [] }
}
