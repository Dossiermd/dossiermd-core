import CryptoKit
import XCTest
@testable import DossierMD

/// Twin of Android's OfflineResponsivenessTest: once offline is known, ordinary reads must not
/// enter URLSession. Vaulted reads resolve immediately from encrypted storage and server-only
/// reads fail immediately so their screens can render an offline state instead of timing out.
final class OfflineResponsivenessTests: XCTestCase {
    private var tmp: URL!
    private var vault: OfflineVault!
    private var api: OfflineFallbackApi!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))

    @MainActor override func setUpWithError() throws {
        MockURLProtocol.reset()
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("offline-responsiveness-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        vault = OfflineVault(baseDir: tmp) { [key] in key }
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", VaultDatasets.MEMBERS,
                    #"[{"id":"member-1","display_name":"Saved person","is_self":true,"journal_visibility":"private"}]"#)

        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        api = OfflineFallbackApi(
            tokens: TokenStore(),
            session: URLSession(configuration: config),
            vault: vault
        )
        OfflineState.shared.markOffline(123)
    }

    @MainActor override func tearDownWithError() throws {
        OfflineState.shared.markOnline()
        try? FileManager.default.removeItem(at: tmp)
    }

    @MainActor func testKnownOfflineVaultReadDoesNotStartARequest() async throws {
        let members = try await api.members("family-1")

        XCTAssertEqual("Saved person", members.first?.display_name)
        XCTAssertEqual(0, MockURLProtocol.requests.count)
    }

    @MainActor func testKnownOfflineServerOnlyReadDoesNotStartARequest() async {
        do {
            _ = try await api.documents("family-1")
            XCTFail("expected the server-only read to fail offline")
        } catch {
            XCTAssertTrue(error is KnownOfflineError)
            XCTAssertTrue(OfflinePolicy.isUnreachable(error))
        }
        XCTAssertEqual(0, MockURLProtocol.requests.count)
    }

    @MainActor func testKnownOfflineCreateHasAPreDispatchSentinelAndNoRequest() async {
        do {
            _ = try await api.createMeasurement("family-1", idempotencyKey: "reading-key-0001",
                bodyJson: #"{"member_id":"m","metric_type":"weight","value":72.5}"#)
            XCTFail("expected the local pre-dispatch refusal")
        } catch {
            XCTAssertTrue(error is KnownOfflineError)
            XCTAssertTrue(OfflinePolicy.isTransportFailure(error))
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
        XCTAssertEqual(0, MockURLProtocol.requests.count)
    }

    /// "Retry" on the offline banner arms `OfflineState.retry()`: the next vaulted read must reach
    /// the network rather than answer from the snapshot, or the tap only repeats the answer it was
    /// tapped on. A failed retry puts the short-circuit straight back. Twin of Android
    /// OfflineVaultDomainReadTest `aRetryTakesTheNetworkFirstPathAndItsFailurePutsTheSnapshotBack`.
    @MainActor func testARetriedVaultedReadIsAttemptedAndAFailureRestoresTheShortCircuit() async throws {
        MockURLProtocol.enqueue("<html>Service Unavailable</html>", status: 503)
        OfflineState.shared.retry()

        let members = try await api.members("family-1")

        XCTAssertEqual("Saved person", members.first?.display_name)
        XCTAssertEqual(1, MockURLProtocol.requests.count, "the retry must actually be attempted")
        XCTAssertTrue(OfflineState.shared.offline, "a failed retry is still offline")
        XCTAssertFalse(OfflineState.shared.retryArmed, "answered: the short-circuit goes straight back on")

        // And the next read is served from the snapshot again, with no second attempt.
        _ = try await api.members("family-1")
        XCTAssertEqual(1, MockURLProtocol.requests.count)
    }

    /// A retried read that is answered ends the offline episode at once (no dwell) and still bumps
    /// `recoveryVersion`, so every other mounted read re-runs. Twin of Android
    /// OfflineVaultDomainReadTest `aRetryThatSucceedsIsAnOrdinaryRecovery`.
    @MainActor func testARetryThatSucceedsIsAnOrdinaryRecovery() async throws {
        MockURLProtocol.enqueue(#"[{"id":"member-1","display_name":"Live person","is_self":true,"journal_visibility":"private"}]"#)
        let version = OfflineState.shared.recoveryVersion
        OfflineState.shared.retry()

        let members = try await api.members("family-1")

        XCTAssertEqual("Live person", members.first?.display_name)
        XCTAssertFalse(OfflineState.shared.offline)
        XCTAssertFalse(OfflineState.shared.retryArmed)
        XCTAssertEqual(version + 1, OfflineState.shared.recoveryVersion,
                       "the success after a retry must still sweep every mounted read")
    }

    /// A server-only read has no vault answer: after a Retry it goes straight to `ApiService.execute`,
    /// whose known-offline gate must honour the retry arm (`shortCircuit`), or the Retry throws
    /// without sending anything. Twin of Android KnownOfflineApiTest
    /// `aRetryTheUserAskedForReachesTheDelegateWhileStillKnownOffline`.
    @MainActor func testARetryTheUserAskedForReachesTheServerWhileStillKnownOffline() async throws {
        OfflineState.shared.retry()
        MockURLProtocol.enqueue("[]")

        _ = try await api.documents("family-1")

        XCTAssertEqual(1, MockURLProtocol.requests.count)
    }

    // TWIN: Android OfflineVaultDomainReadTest.singleRecordUsesTheExistingScopedSnapshotWhileLinksRemainUnavailable.
    @MainActor func testSingleRecordRemainsReadableWhileAssociationsAreUnavailable() async throws {
        vault.write("user-1", "family-1", VaultDatasets.RECORDS,
                    #"[{"id":"record-a","member_id":"member-1","record_type":"condition","title":"Saved asthma","body":"Saved record body"}]"#)
        let row = try await api.record("family-1", "record-a")
        XCTAssertEqual(row.title, "Saved asthma")
        XCTAssertEqual(row.body, "Saved record body")
        XCTAssertEqual(MockURLProtocol.requests.count, 0)
        do {
            _ = try await api.recordDocumentLinks("family-1", "record-a")
            XCTFail("associations were never vaulted")
        } catch {
            XCTAssertTrue(OfflinePolicy.isUnreachable(error))
        }
        let again = try await api.record("family-1", "record-a")
        XCTAssertEqual(again.title, "Saved asthma")
        XCTAssertEqual(MockURLProtocol.requests.count, 0)
        do {
            _ = try await api.record("family-1", "missing")
            XCTFail("a missing row is no saved copy, never another record")
        } catch {}
    }
}
