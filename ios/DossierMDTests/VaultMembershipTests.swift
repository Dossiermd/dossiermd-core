import XCTest
@testable import DossierMD

/// TWIN: android/app/src/test/java/com/dossiermd/data/VaultMembershipTest.kt.
/// Only a live /me can revoke a vault; a later session-read failure must not delay the wipe.
final class VaultMembershipTests: XCTestCase {
    private var fixture: VMFixture!
    private let exports = FileManager.default.temporaryDirectory.appendingPathComponent("exports", isDirectory: true)
    private let unrelated = FileManager.default.temporaryDirectory.appendingPathComponent("vault-membership-unrelated.txt")

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        for key in ["pending_export_cleanup", "pending_export_cleanup_generation", "export_cleanup_generation"] {
            UserDefaults.standard.removeObject(forKey: key)
        }
        fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        try await fixture.vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "pending-1", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1_788_851_100_000
        ))
        try FileManager.default.createDirectory(at: exports.appendingPathComponent("nested"), withIntermediateDirectories: true)
        try Data("synthetic archive".utf8).write(to: exports.appendingPathComponent("archive.zip"))
        try Data("{}".utf8).write(to: exports.appendingPathComponent("nested/export.json"))
        try Data("keep".utf8).write(to: unrelated)
    }

    override func tearDown() async throws {
        await MainActor.run {
            fixture?.tearDown()
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
        try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)
        try? FileManager.default.removeItem(at: exports)
        for key in ["pending_export_cleanup", "pending_export_cleanup_generation", "export_cleanup_generation"] {
            UserDefaults.standard.removeObject(forKey: key)
        }
        try? FileManager.default.removeItem(at: unrelated)
    }

    func testRemovedFamilyIsWipedEvenWhenTheNextSessionReadFails() async {
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Live account")
            .replacingOccurrences(of: "family-1", with: "family-2")))
        RecoveryURLProtocol.route("/members", .init(status: 503))

        await assertSessionReadFails()

        assertWiped()
    }

    func testNoMembershipsWipesBeforeTryingToSelectAFamily() async {
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))

        await assertSessionReadFails()

        assertWiped()
    }

    func testHeldFamilyIsCheckedAfterTheSameUserClaimsIt() async {
        fixture.repository.retainOfflineVault()
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))

        await assertSessionReadFails()

        assertWiped()
        XCTAssertNil(fixture.vault.heldUser())
    }

    func testFailedExportDeletionRetriesAfterTheNextSuccessfulMeEvenAfterRestart() async throws {
        let files = FileManager.default
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))
        try files.setAttributes([.posixPermissions: 0o500], ofItemAtPath: exports.path)
        defer { try? files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path) }
        await assertSessionReadFails()
        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertTrue(files.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertGreaterThan(UserDefaults.standard.integer(forKey: "pending_export_cleanup_generation"), 0)
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)

        // A new repository has no scope to revoke; only the persisted retry generation remains.
        let repo = DossierMDRepository(api: fixture.repository.api, rawApi: fixture.repository.rawApi,
                                       tokens: fixture.tokens, vault: fixture.vault)
        RecoveryURLProtocol.route("/me", .init(status: 503))
        do {
            _ = try await repo.loadSession(refreshVault: false)
            XCTFail("expected an unreachable session read")
        } catch {}
        XCTAssertTrue(files.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertGreaterThan(UserDefaults.standard.integer(forKey: "pending_export_cleanup_generation"), 0)
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Live account")))
        _ = try await repo.loadSession(refreshVault: false)

        assertWiped()
        XCTAssertNil(UserDefaults.standard.object(forKey: "pending_export_cleanup_generation"))
        _ = try await repo.loadSession(refreshVault: false)
        assertWiped()
    }

    func testAnOlderCleanupCannotAcknowledgeANewerFailedRequestFromAnotherRepository() async throws {
        let repo = fixture.repository
        let files = FileManager.default
        let defaults = UserDefaults.standard
        let parked = expectation(description: "older cleanup reached acknowledgement")
        let resume = DispatchSemaphore(value: 0)
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))
        repo.beforeExportCleanupAcknowledged = {
            parked.fulfill()
            XCTAssertEqual(resume.wait(timeout: .now() + 15), .success)
        }
        let older = Task.detached {
            do {
                _ = try await repo.loadSession(refreshVault: false)
                return false
            } catch { return true }
        }
        defer {
            resume.signal()
            try? files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)
        }
        await fulfillment(of: [parked], timeout: 15)
        XCTAssertEqual(try files.contentsOfDirectory(atPath: exports.path), [])
        let checked = defaults.integer(forKey: "pending_export_cleanup_generation")
        XCTAssertGreaterThan(checked, 0)
        // A second repository publishes and wipes another vault while the old retry is paused.
        fixture.vault.setActiveScope("user-1", "family-1")
        XCTAssertTrue(fixture.vault.write("user-1", "family-1", VaultDatasets.ME, RecoveryURLProtocol.me("Saved account")))
        let remaining = exports.appendingPathComponent("newer-archive.zip")
        try Data("synthetic newer archive".utf8).write(to: remaining)
        let newer = DossierMDRepository(api: repo.api, rawApi: repo.rawApi, tokens: fixture.tokens, vault: fixture.vault)
        try files.setAttributes([.posixPermissions: 0o500], ofItemAtPath: exports.path)
        do {
            _ = try await newer.loadSession(refreshVault: false)
            XCTFail("expected an account with no memberships")
        } catch {}
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)
        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertTrue(files.fileExists(atPath: remaining.path))
        let latest = defaults.integer(forKey: "pending_export_cleanup_generation")
        XCTAssertGreaterThan(latest, checked)
        resume.signal()
        let olderFailed = await older.value
        XCTAssertTrue(olderFailed)
        XCTAssertEqual(defaults.integer(forKey: "pending_export_cleanup_generation"), latest)

        // The old acknowledgement must leave the new request available to the next live /me.
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Live account")))
        _ = try await newer.loadSession(refreshVault: false)
        XCTAssertFalse(files.fileExists(atPath: remaining.path), "the older cleanup lost the newer retry request")
        assertWiped()
        XCTAssertNil(defaults.object(forKey: "pending_export_cleanup_generation"))
        XCTAssertEqual(defaults.integer(forKey: "export_cleanup_generation"), latest)
    }

    func testCleanupGenerationsKeepIncreasingAfterSuccessAcrossRepositories() async throws {
        let defaults = UserDefaults.standard
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))
        await assertSessionReadFails()
        let completed = defaults.integer(forKey: "export_cleanup_generation")
        XCTAssertGreaterThan(completed, 0)
        XCTAssertNil(defaults.object(forKey: "pending_export_cleanup_generation"))
        fixture.seedVault()
        try Data("synthetic archive".utf8).write(to: exports.appendingPathComponent("archive.zip"))
        let newer = DossierMDRepository(api: fixture.repository.api, rawApi: fixture.repository.rawApi,
                                       tokens: fixture.tokens, vault: fixture.vault)
        try FileManager.default.setAttributes([.posixPermissions: 0o500], ofItemAtPath: exports.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path) }
        do {
            _ = try await newer.loadSession(refreshVault: false)
            XCTFail("expected an account with no memberships")
        } catch {}
        XCTAssertEqual(defaults.integer(forKey: "export_cleanup_generation"), completed + 1)
        XCTAssertEqual(defaults.integer(forKey: "pending_export_cleanup_generation"), completed + 1)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Live account")))
        _ = try await newer.loadSession(refreshVault: false)
        assertWiped()
        XCTAssertEqual(defaults.integer(forKey: "export_cleanup_generation"), completed + 1)
        XCTAssertNil(defaults.object(forKey: "pending_export_cleanup_generation"))
    }

    func testAnExistingBooleanRequestMigratesWithoutLosingAFailedCleanup() async throws {
        let defaults = UserDefaults.standard
        defaults.set(true, forKey: "pending_export_cleanup")
        try FileManager.default.setAttributes([.posixPermissions: 0o500], ofItemAtPath: exports.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path) }
        _ = try await fixture.repository.loadSession(refreshVault: false)
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertGreaterThan(defaults.integer(forKey: "pending_export_cleanup_generation"), 0)
        XCTAssertNil(defaults.object(forKey: "pending_export_cleanup"))
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: exports.path)
        _ = try await fixture.repository.loadSession(refreshVault: false)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: exports.path), [])
        XCTAssertNil(defaults.object(forKey: "pending_export_cleanup_generation"))
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        let queued = await fixture.vault.queue("user-1").snapshot()
        XCTAssertEqual(queued.count, 1)
    }

    func testAnExistingMembershipKeepsTheVaultQueueAndExports() async throws {
        _ = try await fixture.repository.loadSession(refreshVault: false)

        await assertPreserved()
    }

    func testAMembershipOutsideThePersonalFamilyKeepsTheVault() async throws {
        RecoveryURLProtocol.route("/me", .init(body:
            #"{"id":"user-1","email":"test@example.com","display_name":"Live account","units":[{"id":"family-2","name":"Personal","is_personal":true,"role":"owner"},{"id":"family-1","name":"Family","is_personal":false,"role":"owner"}]}"#))

        let session = try await fixture.repository.loadSession(refreshVault: false)

        XCTAssertEqual(session.activeFamilyId, "family-2")
        await assertPreserved()
    }

    func testAnUnreachableOrUndecodableMeNeverWipes() async {
        let replies: [RecoveryURLProtocol.Reply] = [
            .init(status: 503, contentType: "text/html", body: "<html>Down</html>"),
            .init(status: 403, contentType: "text/html", body: "<html>Sign in</html>"),
            .init(contentType: "text/html", body: "<html>Sign in</html>"),
            // The right account, but no word about its families: not "in none".
            .init(body: #"{"id":"user-1","email":"test@example.com","display_name":"Live account"}"#),
            .init(body: #"{"id":"user-1","email":"test@example.com","display_name":"Live account","units":null}"#),
            .init(failure: .timedOut)
        ]
        for reply in replies {
            RecoveryURLProtocol.route("/me", reply)

            await assertSessionReadFails()

            await assertPreserved()
            let offline = await fixture.repository.loadSessionOffline()
            XCTAssertNotNil(offline)
            await MainActor.run { OfflineState.shared.markOnline() }
        }
    }

    func testAMeDeadlineNeverWipes() async {
        RecoveryURLProtocol.route("/me", .init(body: noMemberships, delay: 2))

        await assertSessionReadFails(callDeadline: 0.1)

        await assertPreserved()
    }

    func testAnotherAccountsVaultIsNotWipedByAnOlderSessionRead() async {
        fixture.vault.setActiveScope("new-account", "new-family")
        RecoveryURLProtocol.route("/me", .init(body: noMemberships))

        await assertSessionReadFails()

        XCTAssertEqual(fixture.vault.activeScope()?.user, "new-account")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "new-family")
        XCTAssertTrue(FileManager.default.fileExists(atPath: fixture.directory.appendingPathComponent("user-1").path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("nested/export.json").path))
    }

    func testAnAccountSwitchBetweenMembershipCheckAndWipeKeepsTheNewSnapshotAndQueue() async throws {
        let checked = fixture.vault.scopeStamp()
        XCTAssertEqual(checked.user, "user-1")
        XCTAssertFalse(OfflinePolicy.vaultFamilyStillMember(checked.family, []))
        fixture.vault.setActiveScope("new-account", "new-family")
        XCTAssertTrue(fixture.vault.write("new-account", "new-family", VaultDatasets.ME, "new-account-data"))
        let queue = fixture.vault.queue("new-account")
        try await queue.enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "other-pending", kind: "measurement", familyId: "new-family",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1_788_851_100_000
        ))

        XCTAssertFalse(fixture.vault.wipeIfScope(checked,
            beforeWipe: { XCTFail("stale scope must not request export cleanup") },
            afterWipe: { XCTFail("stale scope must not delete the key") }
        ))
        XCTAssertFalse(fixture.repository.wipeOfflineVaultIfScope(checked))

        XCTAssertEqual(fixture.vault.activeScope()?.user, "new-account")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "new-family")
        XCTAssertEqual(fixture.vault.read("new-account", "new-family", VaultDatasets.ME)?.json, "new-account-data")
        let queued = await queue.snapshot()
        XCTAssertEqual(queued.map(\.idempotencyKey), ["other-pending"])
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertNil(UserDefaults.standard.object(forKey: "pending_export_cleanup_generation"))
    }

    func testAStaleGenerationCannotWipeEvenAfterReturningToTheSameScope() async {
        let checked = fixture.vault.scopeStamp()
        fixture.vault.setActiveScope("new-account", "new-family")
        fixture.vault.setActiveScope("user-1", "family-1")

        XCTAssertFalse(fixture.vault.wipeIfScope(checked,
            beforeWipe: { XCTFail("stale generation must not request export cleanup") },
            afterWipe: { XCTFail("stale generation must not delete the key") }
        ))
        XCTAssertFalse(fixture.repository.wipeOfflineVaultIfScope(checked))

        await assertPreserved()
    }

    private var noMemberships: String {
        #"{"id":"user-1","email":"test@example.com","display_name":"Live account","units":[]}"#
    }

    private func assertSessionReadFails(callDeadline: TimeInterval? = nil) async {
        do {
            _ = try await fixture.repository.loadSession(refreshVault: false, callDeadline: callDeadline)
            XCTFail("expected the session read to fail")
        } catch {}
    }

    private func assertWiped() {
        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.directory.appendingPathComponent("user-1").path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.path))
        XCTAssertEqual(try? FileManager.default.contentsOfDirectory(atPath: exports.path), [])
        XCTAssertTrue(FileManager.default.fileExists(atPath: unrelated.path))
        XCTAssertTrue(fixture.repository.hasSession())
    }

    private func assertPreserved() async {
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await fixture.vault.queue("user-1").snapshot()
        XCTAssertEqual(queued.count, 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("archive.zip").path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: exports.appendingPathComponent("nested/export.json").path))
    }
}
