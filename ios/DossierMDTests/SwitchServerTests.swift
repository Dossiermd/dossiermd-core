import XCTest
@testable import DossierMD

/// Switching server clears the tokens, the saved copy and the unsent entries before the new address is
/// in use, by both routes (a region, "Your own server"), and an address that fails its check changes
/// nothing. TWIN: Android ui/SwitchServerTest.kt.
final class SwitchServerTests: XCTestCase {
    /// What of the previous server is still on the device.
    private struct Left: Equatable {
        var tokens = true
        var snapshot = true
        var queue = true
        static let nothing = Left(tokens: false, snapshot: false, queue: false)
    }

    private let ownServer = "https://health.example.org/api/"
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private var original: ApiEnv!
    private var originalUrl: String?

    override func setUp() async throws {
        try await start()
    }

    override func tearDown() async throws {
        await MainActor.run {
            ApiEnvironment.store(original, customBaseUrl: originalUrl)
            fixture.tearDown()
        }
        await RecoveryURLProtocol.cancelAll()
        RecoveryURLProtocol.reset()
    }

    @MainActor private func start() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        original = ApiEnvironment.current()
        originalUrl = ApiEnvironment.customBaseUrl()
        fixture = VMFixture.make()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        // What a previous server left behind.
        try fixture.tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh"))
        fixture.seedVault()
        try await fixture.vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "key-1-aaaaaaaa", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1_000
        ))
        XCTAssertEqual(left(), Left())
    }

    private func left() -> Left {
        Left(tokens: fixture.tokens.refreshToken() != nil,
             snapshot: fixture.vault.hasSnapshot("user-1", "family-1", VaultDatasets.MEMBERS),
             queue: FileManager.default.fileExists(atPath: fixture.directory.appendingPathComponent("user-1/queue.bin").path))
    }

    private func waitUntil(_ condition: @MainActor @escaping () -> Bool) async throws {
        for _ in 0 ..< 1_000 {
            if await condition() { return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("condition did not hold in time")
    }

    /// Runs `change`, looking at what is left at the moment the stored server becomes `target`
    /// (UserDefaults tells its observers during the write itself).
    @MainActor private func assertClearedBeforeUse(_ target: ApiEnv, _ change: () async throws -> Void) async throws {
        var atSwitch: Left?
        let observer = NotificationCenter.default.addObserver(forName: UserDefaults.didChangeNotification, object: nil, queue: nil) { _ in
            if atSwitch == nil, ApiEnvironment.current() == target { atSwitch = self.left() }
        }
        defer { NotificationCenter.default.removeObserver(observer) }
        try await change()
        XCTAssertEqual(atSwitch, .nothing, "everything must go before the switch")
        XCTAssertEqual(left(), .nothing)
        XCTAssertEqual(vm.apiEnv, target)
    }

    @MainActor func testPickingARegionClearsEverythingFirst() async throws {
        let region: ApiEnv = original == .prodUs ? .prodEu : .prodUs
        try await assertClearedBeforeUse(region) { vm.switchEnvironment(region) }
    }

    @MainActor func testConnectingToAnOwnServerClearsEverythingFirst() async throws {
        RecoveryURLProtocol.route("/client-policy", .init(body: #"{"minimum_versions":{}}"#))
        let session = RecoveryURLProtocol.session()
        var checked: (address: String, left: Left)?
        vm.probe = { base in
            checked = (base, self.left())
            return await probeServer(base, session: session)
        }
        try await assertClearedBeforeUse(.custom) {
            var connected = false
            vm.connectOwnServer("health.example.org") { connected = true }
            try await waitUntil { connected }
        }
        XCTAssertEqual(checked?.address, ownServer)
        XCTAssertEqual(checked?.left, Left(), "nothing is cleared while the address is only being checked")
        XCTAssertEqual(ApiEnvironment.customBaseUrl(), ownServer)
    }

    @MainActor func testAnAddressThatFailsItsCheckChangesNothing() async throws {
        let session = RecoveryURLProtocol.session()
        vm.probe = { await probeServer($0, session: session) }
        // Refused, not a DossierMD server, unreachable.
        for reply in [RecoveryURLProtocol.Reply(status: 403, body: "{}"), .init(body: "{}"), .init(failure: .cannotConnectToHost)] {
            RecoveryURLProtocol.route("/client-policy", reply)
            vm.connectOwnServer("health.example.org") { XCTFail("must not connect") }
            try await waitUntil { !self.vm.ownServerChecking }
            XCTAssertEqual(vm.ownServerError, ServerAddressCopy.errorUnreachable("health.example.org"))
            assertUnchanged()
            vm.clearOwnServerError()
        }
        // Not an address at all: never even checked.
        vm.probe = { _ in XCTFail("must not check"); return true }
        vm.connectOwnServer("http://health.example.org") { XCTFail("must not connect") }
        XCTAssertNotNil(vm.ownServerError)
        XCTAssertFalse(vm.ownServerChecking)
        assertUnchanged()
    }

    @MainActor private func assertUnchanged() {
        XCTAssertEqual(ApiEnvironment.current(), original)
        XCTAssertEqual(vm.apiEnv, original)
        XCTAssertEqual(left(), Left())
    }
}
