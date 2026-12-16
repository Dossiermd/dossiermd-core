import CryptoKit
import XCTest
@testable import DossierMD

/// Real transport/repository checks plus explicitly source-only SwiftUI tripwires.
/// Full Keyboard Access / VoiceOver still require the named owner device run.
@MainActor
final class ConditionCatalogRepairTests: XCTestCase {
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var vault: OfflineVault!
    private var directory: URL!
    private let row = #"{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy","code":"Z91.018","exclude_from_processing":true}"#
    override func setUpWithError() throws {
        AuthStubURLProtocol.reset()
        OfflineState.shared.markOnline()
        tokens = TokenStore(); tokens.clear()
        try tokens.save(TokenPair(access_token: "catalog-access", refresh_token: "catalog-refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        vault = OfflineVault(baseDir: directory, key: { SymmetricKey(data: Data(repeating: 5, count: 32)) })
        vault.setActiveScope("u1", "f1")
        XCTAssertTrue(vault.write("u1", "f1", VaultDatasets.RECORDS, "[]"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        repo = DossierMDRepository(api: api, tokens: tokens, vault: vault)
    }
    override func tearDownWithError() throws {
        tokens.clear(); AuthStubURLProtocol.reset(); OfflineState.shared.markOnline()
        try? FileManager.default.removeItem(at: directory)
    }
    private func success() {
        let row = row
        AuthStubURLProtocol.respond { request in
            .init(status: 200, contentType: "application/json", body: request.httpMethod == "POST" ? row : "[\(row)]")
        }
    }
    func testExplicitPostPreservesPrivacyAndRefreshesWithoutPatchOrQueue() async throws {
        success()
        let updated = try await repo.repairCatalogRecord("f1", "r1")
        XCTAssertEqual(updated.code, "Z91.018"); XCTAssertTrue(updated.exclude_from_processing)
        XCTAssertNil(updated.catalog_repair_status)
        let post = try XCTUnwrap(AuthStubURLProtocol.requests.first)
        XCTAssertEqual(post.httpMethod, "POST"); XCTAssertEqual(post.url?.path, "/families/f1/records/r1/repair-catalog")
        XCTAssertNil(post.httpBody)
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.httpMethod == "PATCH" })
        XCTAssertTrue(vault.read("u1", "f1", VaultDatasets.RECORDS)?.json.contains("Z91.018") == true)
        let queued = await repo.offlineQueue()?.size()
        XCTAssertEqual(queued, 0)
    }
    func testOldCacheHasNoHintAndNewHintRoundTrips() throws {
        var saved = try JSONDecoder().decode(RecordOut.self, from: Data(row.utf8))
        XCTAssertNil(saved.catalog_repair_status)
        saved.catalog_repair_status = "available"
        XCTAssertEqual(saved, try JSONDecoder().decode(RecordOut.self, from: JSONEncoder().encode(saved)))
    }
    func testOfflineNeverPostsOrQueues() async {
        OfflineState.shared.markOffline(nil)
        do { _ = try await repo.repairCatalogRecord("f1", "r1"); XCTFail("Offline repair must fail") } catch {}
        XCTAssertTrue(AuthStubURLProtocol.requests.isEmpty)
        let queued = await repo.offlineQueue()?.size()
        XCTAssertEqual(queued, 0)
    }
    func testAmbiguousAndServerFailuresKeepTheSavedRecord() async {
        for status in [409, 503] {
            AuthStubURLProtocol.respond { _ in .init(status: status, contentType: "application/json", body: #"{"detail":{"code":"catalog_repair_ambiguous"}}"#) }
            do { _ = try await repo.repairCatalogRecord("f1", "r1"); XCTFail("Expected refusal") }
            catch { XCTAssertEqual((error as? ApiError)?.status, status) }
            XCTAssertEqual(vault.read("u1", "f1", VaultDatasets.RECORDS)?.json, "[]")
        }
    }
    func testFailedRefreshRetainsCacheAndRetryIsSafe() async throws {
        let row = row
        AuthStubURLProtocol.respond { request in .init(status: request.httpMethod == "POST" ? 200 : 503,
            contentType: "application/json", body: request.httpMethod == "POST" ? row : "{}") }
        do { _ = try await repo.repairCatalogRecord("f1", "r1"); XCTFail("Refresh must finish before success") } catch {}
        XCTAssertEqual(vault.read("u1", "f1", VaultDatasets.RECORDS)?.json, "[]")
        success(); let updated = try await repo.repairCatalogRecord("f1", "r1")
        XCTAssertEqual(updated.code, "Z91.018")
    }
    func testFamilyChangeDiscardsLateResponse() async { await lateResponse("family") }
    func testSessionChangeDiscardsLateResponse() async { await lateResponse("session") }
    func testClearedVaultIsNeverRepopulated() async { await lateResponse("wipe") }
    private func lateResponse(_ change: String) async {
        let vault = vault!, tokens = tokens!, row = row
        AuthStubURLProtocol.respond { _ in
            if change == "family" { vault.setActiveScope("u1", "f2") }
            else if change == "session" { tokens.clear() }
            else { vault.wipeAll() }
            return .init(status: 200, contentType: "application/json", body: row)
        }
        do { _ = try await repo.repairCatalogRecord("f1", "r1"); XCTFail("Must discard an old scope") } catch {}
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 1)
        if change == "wipe" { XCTAssertNil(vault.read("u1", "f1", VaultDatasets.RECORDS)) }
        else { XCTAssertEqual(vault.read("u1", "f1", VaultDatasets.RECORDS)?.json, "[]") }
    }
    private func source(_ relative: String) throws -> String {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: root.appendingPathComponent("DossierMD/\(relative)"), encoding: .utf8)
    }
    private func dialogSource() throws -> String {
        let text = try source("Screens/WriteDialogs.swift")
        let start = try XCTUnwrap(text.range(of: "struct AddRecordDialog: View"))
        let end = try XCTUnwrap(text.range(of: "// --- Add relationship", range: start.upperBound..<text.endIndex))
        return String(text[start.lowerBound..<end.lowerBound])
    }
    func testRepairSheetUsesNativeKeyboardButton() throws {
        let text = try dialogSource()
        XCTAssertTrue(text.contains("Button(\"Correct catalogue code\")"))
        XCTAssertTrue(text.contains("try await onRepairCatalogCode()"))
        XCTAssertTrue(text.contains(".disabled(submit.saving || offlineState.offline || repairDirty)"))
        XCTAssertTrue(text.contains("Save or discard your changes before correcting the code."))
        XCTAssertTrue(text.contains("repairTask?.cancel()"))
        XCTAssertTrue(text.contains(".disabled(submit.saving && repairRequested)"),
                      "Notes, dates and privacy cannot change while correction will close the sheet")
        for path in ["Screens/PersonSections.swift", "Screens/AllergiesScreen.swift"] {
            let caller = try source(path)
            XCTAssertTrue(caller.contains("onRepairCatalogCode:")); XCTAssertTrue(caller.contains("repo.repairCatalogRecord(fid, rec.id)"))
        }
    }
    func testRepairFailureUsesAnnouncedWriteError() throws {
        let text = try dialogSource()
        XCTAssertTrue(text.contains("WriteErrorText(message: repairError)"))
        XCTAssertTrue(text.contains("Couldn't correct the code. Try again."))
        XCTAssertTrue(text.contains("This code may need review"))
        let common = try source("UI/Common.swift")
        XCTAssertTrue(common.contains("AccessibilityNotification.Announcement(message).post()"))
        XCTAssertTrue(common.contains("AccessibilityNotification.Announcement(new).post()"))
    }
}
