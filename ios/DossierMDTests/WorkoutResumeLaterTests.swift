import CryptoKit
import XCTest
@testable import DossierMD

/// A workout whose first save stored nothing: what the editor shows is what is saved, also after the
/// draft is opened again, and a live one keeps the time it was first finished.
/// TWIN: Android WorkoutCaptureWorkflowTest.
@MainActor final class WorkoutResumeLaterTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var tokens: TokenStore!
    private var vault: OfflineVault!
    private var directory: URL!
    private var keyAvailable = true

    override func setUp() async throws {
        executionTimeAllowance = 600
        RepoStubURLProtocol.reset(); WorkoutDraftStore.clear()
        tokens = TokenStore(); tokens.clear()
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        vault = OfflineVault(baseDir: directory, key: { self.keyAvailable ? key : nil })
        vault.setActiveScope("u1", "f1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        repo.sessionUserId = "u1"
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
    }
    override func tearDown() async throws {
        vault.wipeAll(); tokens.clear(); WorkoutDraftStore.clear(); RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: directory)
    }

    func testACorrectionAfterAStorageFailureIsSavedFromTheReopenedDraft() async throws {
        OfflineState.shared.markOffline(nil)
        keyAvailable = false
        try await correctedAfterRefusal { host in
            try await host.activate("Finish")
        }
    }

    func testALiveWorkoutCorrectedAfterARefusalKeepsWhenItWasFinished() async throws {
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.respond { request in
            request.httpMethod == "POST"
                ? .init(status: 422, contentType: "application/json", body: #"{"detail":"Check value"}"#)
                : .init(status: 200, contentType: "application/json", body: "[]")
        }
        try await correctedAfterRefusal { host in
            try await host.activate("Finish"); try await host.activate("Done")
            try await host.waitFor { WorkoutDraftStore.load()?.finishedAtMs != nil && WorkoutDraftStore.load()?.submissionBody == nil }
            try await host.activate("Keep editing")
        }
    }

    private func correctedAfterRefusal(_ finish: (DecimalFormHost<AddWorkoutDialog>) async throws -> Void) async throws {
        let draft = WorkoutDraftData(familyId: "f1", memberId: "m1", day: "2026-10-01", live: true,
            startedAtMs: Int64(Date().timeIntervalSince1970 * 1000) - 3_600_000, title: "Evening strength",
            exercises: [WorkoutDraftExercise(name: "Squat", sets: [WorkoutDraftSet(completed: true, weight: "40", reps: "8")])],
            submissionKey: "resume-later-capture", ownerUserId: "u1")
        var saved = 0
        let first = editor(draft) { saved += 1 }
        try await first.waitFor { first.fields.contains { $0.accessibilityLabel == "Workout name" } }
        try await finish(first)
        // Nothing was stored, so the first body is forgotten and the first finish is kept.
        try await first.waitFor { WorkoutDraftStore.load()?.finishedAtMs != nil && WorkoutDraftStore.load()?.submissionBody == nil }
        let finished = try XCTUnwrap(WorkoutDraftStore.load()?.finishedAtMs)
        XCTAssertEqual(saved, 0)
        try await first.paste("Corrected strength", into: first.field("Workout name"))
        try await first.waitFor { WorkoutDraftStore.load()?.title == "Corrected strength" }
        first.close()

        keyAvailable = true
        OfflineState.shared.markOffline(nil)
        let reopened = editor(try XCTUnwrap(WorkoutDraftStore.load())) { saved += 1 }
        defer { reopened.close() }
        try await reopened.waitFor { reopened.fields.contains { $0.text == "Corrected strength" } }
        try await reopened.activate("Finish")
        try await reopened.waitFor { saved == 1 }
        let queue = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(queue.map(\.idempotencyKey), ["resume-later-capture"])
        let body = try JSONDecoder().decode(WorkoutSessionCreate.self, from: Data(XCTUnwrap(queue.first).bodyJson.utf8))
        XCTAssertEqual(body.title, "Corrected strength")
        XCTAssertEqual(body.ended_at, isoInstantW(finished))
    }

    private func editor(_ draft: WorkoutDraftData, onSaved: @escaping () -> Void) -> DecimalFormHost<AddWorkoutDialog> {
        DecimalFormHost(AddWorkoutDialog(repo: repo, familyId: "f1", memberId: "m1", day: draft.day, existing: nil,
            priorSessions: [], live: true, initialDraft: draft, onDismiss: {}, onSaved: onSaved))
    }
}
