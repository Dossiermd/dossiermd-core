import CryptoKit
import XCTest
@testable import DossierMD

/// Twins: Android ui/IntakeExportPolicyTest and web BackgroundExports/IntakeWizard tests.
@MainActor
final class IntakeExportPolicyTests: XCTestCase {
    private let family = "family-1"
    private let jobId = "job-1"
    private let jobJSON = #"{"id":"job-1","kind":"archive","status":"ready","created_at":"2026-10-21T12:00:00Z","expires_at":"2099-01-01T00:00:00Z"}"#

    private struct Fixture {
        let directory: URL
        let key: SymmetricKey
        let tokens: TokenStore
        let vault: OfflineVault
        let repo: DossierMDRepository

        @MainActor static func make() async throws -> Fixture {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
            let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            let key = SymmetricKey(size: .bits256)
            let tokens = TokenStore()
            tokens.clear()
            try tokens.save(TokenPair(access_token: "valid-access", refresh_token: "valid-refresh"))
            let vault = OfflineVault(baseDir: directory) { key }
            vault.setActiveScope("user-1", "family-1")
            vault.write("user-1", "family-1", VaultDatasets.SLEEP_ENTRIES, "saved-history")
            var queued = OfflineQueue.PendingWrite(idempotencyKey: "unrelated-log-key", kind: "measurement",
                familyId: "family-1", pathSuffix: "measurements",
                bodyJson: #"{"member_id":"mem-1","metric_type":"weight","value":70}"#,
                capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000))
            queued.failureStatus = 422
            queued.failureBody = "Keep this correction"
            queued.serverFailures = 2
            try await vault.queue("user-1").enqueue(queued)
            let session = RecoveryURLProtocol.session()
            let repo = DossierMDRepository(api: OfflineFallbackApi(tokens: tokens, session: session, vault: vault),
                rawApi: ApiService(tokens: tokens, session: session), tokens: tokens, vault: vault)
            // No loadSession/MainViewModel: no unrelated replay or sweep is started.
            return Fixture(directory: directory, key: key, tokens: tokens, vault: vault, repo: repo)
        }

        func reopen() -> OfflineVault { OfflineVault(baseDir: directory) { [key] in key } }

        func disk() throws -> [String: Data] {
            let files = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: [.isRegularFileKey])!
            var contents: [String: Data] = [:]
            for case let url as URL in files {
                if try url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true {
                    contents[url.path.replacingOccurrences(of: directory.path, with: "")] = try Data(contentsOf: url)
                }
            }
            return contents
        }

        func queueBytes(_ vault: OfflineVault) async throws -> Data {
            let entries = await vault.queue("user-1").snapshot()
            let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
            return try encoder.encode(entries)
        }

        @MainActor func tearDown() {
            tokens.onSessionEnding = nil
            tokens.clear()
            try? FileManager.default.removeItem(at: directory)
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    /// The deadline test abandons a delete of this same export. Without this, a request that starts
    /// late is counted in the next test.
    override func tearDown() async throws { await RecoveryURLProtocol.cancelAll() }

    func testExportDelete503KeepsQueueSessionAndVault() async throws {
        let f = try await Fixture.make()
        defer { f.tearDown() }
        let repo = f.repo
        let before = try f.disk()
        let queued = try await f.queueBytes(f.vault)
        let generation = f.tokens.displayGeneration()
        let scope = f.vault.scopeStamp()
        var endings = 0
        f.tokens.onSessionEnding = { endings += 1 }
        let path = "/families/\(family)/exports/\(jobId)"
        RecoveryURLProtocol.route("/exports", .init(body: "[\(jobJSON)]"))
        RecoveryURLProtocol.route(path, .init(status: 503, contentType: "application/json", body: #"{"detail":"artifact_cleanup_deferred"}"#))
        let initial = try await repo.api.listExports(family)
        XCTAssertEqual(initial.map(\.id), [jobId])
        do {
            try await boundedFormWrite { [family, jobId] in try await repo.api.deleteExport(family, jobId) }
            XCTFail("A 503 must retain the row for manual retry")
        } catch {
            XCTAssertEqual(friendlyWriteError(error, "Could not delete the export."),
                           "We couldn't delete this export yet; please try again shortly.")
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
        RecoveryURLProtocol.route("/exports", .init(body: "[\(jobJSON.replacingOccurrences(of: "2099", with: "2020"))]"))
        let retained = try await repo.api.listExports(family)
        XCTAssertEqual(retained.map(\.id), [jobId])
        XCTAssertTrue(exportJobExpired(try XCTUnwrap(retained.first)))
        let afterFailureQueue = try await f.queueBytes(f.reopen())
        XCTAssertEqual(afterFailureQueue, queued)
        XCTAssertEqual(try f.disk(), before)
        XCTAssertEqual(f.tokens.displayGeneration(), generation)
        XCTAssertEqual(f.vault.scopeStamp(), scope)
        XCTAssertEqual(f.tokens.accessToken(), "valid-access")
        XCTAssertEqual(f.tokens.refreshToken(), "valid-refresh")
        XCTAssertNil(f.reopen().heldUser())
        XCTAssertEqual(f.reopen().activeScope()?.family, family)
        XCTAssertEqual(f.reopen().read("user-1", family, VaultDatasets.SLEEP_ENTRIES)?.json, "saved-history")
        XCTAssertEqual(endings, 0)
        let firstDelete = RecoveryURLProtocol.requests().filter { $0.httpMethod == "DELETE" }
        XCTAssertEqual(firstDelete.count, 1)
        XCTAssertTrue(firstDelete[0].url!.path.hasSuffix(path))

        RecoveryURLProtocol.route(path, .init(status: 204, body: ""))
        try await boundedFormWrite { [family, jobId] in try await repo.api.deleteExport(family, jobId) }
        RecoveryURLProtocol.route("/exports", .init(body: "[]"))
        let remaining = try await repo.api.listExports(family)
        XCTAssertTrue(remaining.isEmpty)
        let reopened = f.reopen()
        let afterSuccessQueue = try await f.queueBytes(reopened)
        XCTAssertEqual(afterSuccessQueue, queued)
        XCTAssertEqual(try f.disk(), before)
        XCTAssertEqual(reopened.read("user-1", family, VaultDatasets.SLEEP_ENTRIES)?.json, "saved-history")
        XCTAssertEqual(reopened.activeScope()?.user, "user-1")
        XCTAssertEqual(reopened.activeScope()?.family, family)
        XCTAssertNil(reopened.heldUser())
        XCTAssertEqual(f.vault.scopeStamp(), scope)
        XCTAssertEqual(f.tokens.accessToken(), "valid-access")
        XCTAssertEqual(f.tokens.refreshToken(), "valid-refresh")
        XCTAssertEqual(f.tokens.displayGeneration(), generation)
        XCTAssertEqual(endings, 0)
        let requests = RecoveryURLProtocol.requests()
        XCTAssertEqual(requests.filter { $0.httpMethod == "DELETE" }.map { $0.url!.path }, [firstDelete[0].url!.path, firstDelete[0].url!.path])
        XCTAssertFalse(requests.contains { $0.httpMethod == "POST" || $0.httpMethod == "PUT" || $0.url!.path.hasSuffix("/auth/refresh") })
    }

    func testTransportFailureNeverQueuesExportDelete() async throws { try await failedDelete("transport") }
    func testDeadlineNeverQueuesExportDelete() async throws { try await failedDelete("deadline") }
    func testKnownOfflineNeverQueuesExportDelete() async throws { try await failedDelete("offline") }

    private func failedDelete(_ mode: String) async throws {
        let f = try await Fixture.make()
        defer { f.tearDown() }
        let repo = f.repo
        let before = try f.disk()
        let queued = try await f.queueBytes(f.vault)
        if mode == "transport" { RecoveryURLProtocol.route("/job-1", .init(failure: .networkConnectionLost)) }
        if mode == "deadline" { RecoveryURLProtocol.route("/job-1", .init(delay: 10)) }
        if mode == "offline" { OfflineState.shared.markOffline(nil) }
        do {
            try await boundedFormWrite(deadline: mode == "deadline" ? 0.02 : OfflinePolicy.formWriteDeadline) { [family, jobId] in
                try await repo.api.deleteExport(family, jobId)
            }
            XCTFail("No failure may be reported as saved offline")
        } catch {
            XCTAssertEqual(friendlyWriteError(error, "Could not delete the export."), OFFLINE_WRITE_MESSAGE)
        }
        let persisted = try await f.queueBytes(f.reopen())
        XCTAssertEqual(persisted, queued)
        XCTAssertEqual(try f.disk(), before)
        let requests = RecoveryURLProtocol.requests()
        XCTAssertFalse(requests.contains { $0.httpMethod == "POST" || $0.httpMethod == "PUT" })
        if mode == "offline" { XCTAssertTrue(requests.isEmpty) }
    }

    func testIntake404AndDownload409RetainCurrentSessionAndVault() async throws {
        let f = try await Fixture.make()
        defer { f.tearDown() }
        let before = try f.disk()
        let generation = f.tokens.displayGeneration()
        RecoveryURLProtocol.route("/intake-submissions", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        do { _ = try await f.repo.intakeSubmissionHistory(family, memberId: "mem-1", status: "pending"); XCTFail("Expected current authority refusal") }
        catch { XCTAssertFalse(OfflinePolicy.isSessionRejected(error)) }
        for (detail, expected) in [("export_authority_changed", "Prepare a new archive."), ("export expired", "This export has expired — prepare a new one.")] {
            RecoveryURLProtocol.route("/download", .init(status: 409, body: #"{"detail":"\#(detail)"}"#))
            do { _ = try await f.repo.api.downloadExportJob(family, jobId, stepUpToken: "existing-step-up"); XCTFail("Expected 409") }
            catch {
                XCTAssertEqual(exportDownloadFailure(error), expected)
                if detail == "export_authority_changed" {
                    XCTAssertEqual(syncBuildFailureMessage(error, "archive", canPrepare: true, passphraseSet: false), expected)
                }
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            }
        }
        XCTAssertEqual(try f.disk(), before)
        XCTAssertEqual(f.tokens.displayGeneration(), generation)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
    }

    func testImportSourceCleanupTtlDoesNotExpireCompletedImport() throws {
        var job = try JSONDecoder().decode(ExportJobOut.self, from: Data(jobJSON.utf8))
        XCTAssertFalse(exportJobExpired(job))
        job.expires_at = "2020-01-01T00:00:00Z"
        XCTAssertTrue(exportJobExpired(job))
        job.kind = "import"; job.result = ["members": 2]; job.suggested_self_member_id = "mem-1"
        XCTAssertFalse(exportJobExpired(job))
        XCTAssertEqual(job.result, ["members": 2])
        XCTAssertEqual(job.suggested_self_member_id, "mem-1")
    }

    func testExpiryUsesInstantsAtLondonDstAndKathmanduBoundaries() throws {
        var job = try JSONDecoder().decode(ExportJobOut.self, from: Data(jobJSON.utf8))
        for expiry in ["2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00Z", "2026-10-25T06:15:00+05:45"] {
            let at = try XCTUnwrap(isoMillis(expiry))
            job.kind = "archive"; job.expires_at = expiry
            XCTAssertFalse(exportJobExpired(job, nowMs: at - 1))
            XCTAssertTrue(exportJobExpired(job, nowMs: at))
            job.kind = "import"
            XCTAssertFalse(exportJobExpired(job, nowMs: at))
        }
    }

    func testCurrentRoleGuardAndDeleteRetryViewWiring() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let intake = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/IntakeWizard.swift"), encoding: .utf8)
        XCTAssertTrue(intake.contains("if session.activeFamilyId == familyId && canManage(session)"))
        XCTAssertTrue(intake.contains("Couldn't load intake submissions. Try again."))
        let person = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/PersonScreen.swift"), encoding: .utf8)
        XCTAssertTrue(person.contains("session: session,\n                familyId: fid"))
        let exports = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/BackgroundExports.swift"), encoding: .utf8)
        XCTAssertTrue(exports.contains("boundedFormWrite { try await repo.api.deleteExport(familyId, jobId) }"))
        XCTAssertTrue(exports.contains("writeError = friendlyWriteError(error, \"Could not delete the export.\")"))
        XCTAssertFalse(exports.contains("Couldn't delete the "))
        XCTAssertTrue(exports.contains("if editable {\n                Button(action: onDelete)"))
        XCTAssertTrue(exports.contains("job.kind == \"import\" && job.status == \"ready\""))
    }
}
