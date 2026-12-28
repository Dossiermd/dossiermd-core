import XCTest
@testable import DossierMD

/// The upload claim: ONE upload at a time per family and login (`MainViewModel.uploadUiState`),
/// released on every exit, bounded at the long-request deadline, and never closing the sheet on
/// nothing. Twin: Android `ui/MainViewModel.kt` `uploadDocument` / `claimUpload` / `uploadTimedOut`.
final class UploadClaimTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private var file: URL!

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            fixture?.tearDown()
            if let file { try? FileManager.default.removeItem(at: file) }
            RecoveryURLProtocol.reset()
        }
    }

    @MainActor private func ready() async throws -> Session {
        fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).pdf")
        try Data("%PDF-1.4 test".utf8).write(to: file)
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Account").utf8))
        return Session(
            me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
            featureFlags: [:], role: "owner", usage: nil, flagResolution: .resolved
        )
    }

    /// One frozen document attempt: the sheet reads the file ONCE into the part.
    @MainActor private func frozenDocument(_ session: Session, key: String = "k-doc-0001") throws -> WriteSnapshot {
        let part = try readUploadPart(file, field: "file")
        let fields = DocumentUploadFields(member_id: "member-1", document_type: "other")
        return WriteSnapshot(owner: vm.uploadWriteOwner(session, endpoint: "documents"),
            bodyJson: String(decoding: try JSONEncoder().encode(fields), as: UTF8.self),
            key: key, capturedAtEpochMs: 1, upload: WriteUpload(parts: [part]))
    }

    /// The optional friendly name rides the frozen attempt (Twin: Android RepositoryCreateKeyTest
    /// `uploadDocumentSendsTheOptionalNameOnlyWhenGiven`, web UploadDialogs.test).
    func testTheOptionalNameSurvivesTheFrozenFields() throws {
        let named = DocumentUploadFields(member_id: "member-1", document_type: "other", display_name: "Sleep test results")
        let json = String(decoding: try JSONEncoder().encode(named), as: UTF8.self)
        let back = try JSONDecoder().decode(DocumentUploadFields.self, from: Data(json.utf8))
        XCTAssertEqual(back.display_name, "Sleep test results")
        XCTAssertNil(DocumentUploadFields(member_id: "member-1", document_type: "other").display_name)
    }

    @MainActor private func upload(_ session: Session) async -> UploadOutcome {
        let frozen = try! frozenDocument(session)
        return await vm.uploadDocument(session: session, frozen: frozen, idempotencyKey: frozen.key)
    }

    @MainActor private func stubbedVM(_ body: String) {
        AuthStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: body) }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: fixture.tokens, session: URLSession(configuration: config),
                             baseURL: { URL(string: "http://localhost/")! })
        vm = MainViewModel(
            repo: DossierMDRepository(api: api, rawApi: api, tokens: fixture.tokens, vault: fixture.vault),
            startBackgroundWork: false
        )
    }

    /// The sheet's frozen attempt carries one key and passes it down, so a retry after a lost answer
    /// replays the stored document instead of storing (and OCR-ing) it again. Twin: Android
    /// `MainViewModel.uploadDocument(session, frozen, idempotencyKey)`.
    @MainActor func testAnUploadCarriesTheKeyItWasGiven() async throws {
        let session = try await ready()
        // RecoveryURLProtocol keeps paths only; AuthStubURLProtocol (ApiServiceAuthTests) keeps the
        // whole request, headers included.
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        stubbedVM(#"[{"id":"doc-1","member_id":"member-1","filename":"scan.pdf","content_type":"application/pdf","document_type":"other"}]"#)

        let outcome = await vm.uploadDocument(session: session, frozen: try frozenDocument(session, key: "k-123456789"),
                                              idempotencyKey: "k-123456789")

        guard case .Success = outcome else { return XCTFail("the upload did not land: \(outcome)") }
        let sent = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/families/family-1/documents") == true }
        XCTAssertEqual(sent.count, 1)
        XCTAssertEqual(sent.first?.value(forHTTPHeaderField: "Idempotency-Key"), "k-123456789")
    }

    /// A study is keyed too — its frozen files and fields go out under the attempt's
    /// key, so a Retry after a lost answer replays the stored collection. Twin: Android
    /// `MainViewModel.uploadCollection(session, frozen, idempotencyKey)` / web UploadCollectionDialog.
    @MainActor func testACollectionUploadCarriesTheKeyItWasGiven() async throws {
        let session = try await ready()
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        stubbedVM(#"{"id":"col-1","member_id":"member-1","name":"Brain MRI","document_type":"imaging","document_count":1}"#)
        let fields = CollectionUploadFields(member_id: "member-1", name: "Brain MRI", document_type: "imaging")
        let frozen = WriteSnapshot(owner: vm.uploadWriteOwner(session, endpoint: "collections"),
            bodyJson: String(decoding: try JSONEncoder().encode(fields), as: UTF8.self),
            key: "k-study-0001", capturedAtEpochMs: 1, upload: WriteUpload(parts: [try readUploadPart(file, field: "files")]))

        let outcome = await vm.uploadCollection(session: session, frozen: frozen, idempotencyKey: frozen.key)

        guard case .Success = outcome else { return XCTFail("the study did not land: \(outcome)") }
        let sent = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/families/family-1/collections") == true }
        XCTAssertEqual(sent.count, 1)
        XCTAssertEqual(sent.first?.value(forHTTPHeaderField: "Idempotency-Key"), "k-study-0001")
    }

    /// (TWIN: Android UploadDeadlineTest.aWrongZipPasswordRepromptsAndADefiniteRefusalIsCorrectable):
    /// a wrong ZIP password (400 `zip_password_invalid`) re-prompts like a wrong file password, and
    /// a definite refusal that stored nothing reaches the sheet as a correctable LocalWriteRefusal.
    @MainActor func testAWrongZipPasswordRepromptsAndADefiniteRefusalIsCorrectable() async throws {
        let session = try await ready()
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        stubbedVM("[]")
        AuthStubURLProtocol.respond { _ in
            .init(status: 400, contentType: "application/json", body: #"{"detail":{"code":"zip_password_invalid","message":"Wrong ZIP password"}}"#)
        }
        guard case .PasswordIncorrect = await upload(session) else { return XCTFail("a wrong ZIP password did not re-prompt") }
        for status in [400, 413, 415] {
            AuthStubURLProtocol.respond { _ in
                .init(status: status, contentType: "application/json", body: #"{"detail":{"code":"unreadable","message":"Fictional refusal"}}"#)
            }
            guard case .Failed(_, let cause) = await upload(session) else { return XCTFail("\(status) did not fail") }
            XCTAssertTrue(cause is LocalWriteRefusal, "\(status): \(String(describing: cause))")
        }
        AuthStubURLProtocol.respond { _ in .init(status: 400, contentType: "text/html", body: "<html>Gateway</html>") }
        guard case .Failed(_, let gateway) = await upload(session) else { return XCTFail("a gateway page did not fail") }
        XCTAssertFalse(gateway is LocalWriteRefusal, "a gateway page proves nothing about the write")
        XCTAssertFalse(vm.uploadUiState(session).uploading)
    }

    /// A second upload while one holds the claim is refused, and the sheet that asked says so. The
    /// running upload keeps the slot: the refusal is not published over it.
    @MainActor func testARejectedSecondUploadExplainsWhy() async throws {
        let session = try await ready()
        RecoveryURLProtocol.route("/documents", .init(delay: 2))
        let first = Task { await self.upload(session) }
        try await waitUntil { self.vm.uploadUiState(session).uploading }
        let second = await upload(session)
        guard case .Failed(let message, let cause) = second else { return XCTFail("a second upload ran: \(second)") }
        XCTAssertEqual(message, "An upload is already in progress.")
        // Nothing was sent: a definite refusal the keyed sheet keeps correctable.
        XCTAssertEqual(cause as? LocalWriteRefusal, LocalWriteRefusal(message: "An upload is already in progress."))
        XCTAssertEqual(vm.uploadUiState(session), UploadUiState(uploading: true, message: nil))
        _ = await first.value
    }

    /// An upload that never finishes gives up at the deadline, releases the claim, and says the
    /// outcome is unknown — a retry without the sheet's key stores a copy, so "failed" must not invite one.
    @MainActor func testAStalledUploadGivesUpAtTheDeadline() async throws {
        let session = try await ready()
        vm.deadlines.upload = 0.5
        RecoveryURLProtocol.route("/documents", .init(delay: 30))
        let started = Date()
        let outcome = await upload(session)
        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "the upload was not bounded")
        guard case .Failed(let message, let cause) = outcome else { return XCTFail("a stalled upload reported \(outcome)") }
        XCTAssertEqual(message, MainViewModel.unconfirmedWriteMessage)
        // A transport cause, so the keyed sheet reads it as UNKNOWN and offers Retry of the same key.
        XCTAssertEqual((cause as? URLError)?.code, .timedOut)
        XCTAssertEqual(vm.uploadUiState(session).message, MainViewModel.unconfirmedWriteMessage)
        XCTAssertFalse(vm.uploadUiState(session).uploading, "the claim was kept")
    }

    /// The sheet going away cancels the upload: the claim is released at once, and — the request
    /// having gone out — the message says it may still have landed.
    @MainActor func testACancelledUploadReleasesTheUploadClaim() async throws {
        let session = try await ready()
        RecoveryURLProtocol.route("/documents", .init(delay: 30))
        let task = Task { await self.upload(session) }
        try await waitUntil { RecoveryURLProtocol.count("/documents") == 1 }
        task.cancel()
        _ = await task.value
        XCTAssertFalse(vm.uploadUiState(session).uploading, "a cancelled upload kept the claim")
        XCTAssertEqual(vm.uploadUiState(session).message, MainViewModel.cancelledUploadMessage)
        RecoveryURLProtocol.route("/documents", .init())
        let next = await upload(session)
        guard case .Success = next else { return XCTFail("the claim was not free again: \(next)") }
    }

    // --- Whose upload it is ----------------------------------------------------

    private func inFamily(_ id: String, _ session: Session) -> Session {
        Session(me: session.me, activeFamilyId: id, selfMemberId: session.selfMemberId,
                featureFlags: session.featureFlags, role: session.role, usage: nil, flagResolution: .resolved)
    }

    /// A file chosen in one family is never sent to the next: a family switch under an open sheet
    /// refuses the attempt before anything goes out.
    @MainActor func testAnAttemptFrozenInOneFamilyIsNeverSentToAnother() async throws {
        let first = try await ready()
        let second = inFamily("family-2", first)
        let frozen = try frozenDocument(first)

        let outcome = await vm.uploadDocument(session: second, frozen: frozen, idempotencyKey: frozen.key)

        guard case .Failed(_, let cause) = outcome else { return XCTFail("the other family's file went out: \(outcome)") }
        XCTAssertTrue(cause is LocalWriteRefusal, "nothing was sent, so the sheet must not offer Retry")
        XCTAssertEqual(RecoveryURLProtocol.count("/documents"), 0)
        XCTAssertEqual(vm.uploadUiState(first), UploadUiState())
        XCTAssertEqual(vm.uploadUiState(second), UploadUiState())
    }

    /// One family's running upload neither shows in, blocks, nor later overwrites another's.
    @MainActor func testOneFamilysUploadNeverShowsInOrBlocksAnother() async throws {
        let first = try await ready()
        let second = inFamily("family-2", first)
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/families/family-1/documents", .init(gate: held))
        let slow = Task { await self.upload(first) }
        try await waitUntil { held.isPending }
        XCTAssertTrue(vm.uploadUiState(first).uploading)
        XCTAssertEqual(vm.uploadUiState(second), UploadUiState())

        guard case .Success = await upload(second) else { return XCTFail("the first family's upload blocked the second") }
        let shown = vm.uploadUiState(second)
        XCTAssertNotNil(shown.message)

        held.release()
        _ = await slow.value
        XCTAssertEqual(vm.uploadUiState(second), shown, "the first family's late answer replaced the second's message")
    }

    /// Signing out clears the uploader's local copies and the slot; an answer that arrives later
    /// puts nothing back, so the next person on this phone finds neither the file nor the message.
    @MainActor func testAnAnswerAfterSignOutLeavesNothingBehind() async throws {
        let session = try await ready()
        PendingUploads.shared.clear()
        let held = RecoveryResponseGate()
        RecoveryURLProtocol.route("/documents", .init(
            body: #"[{"id":"doc-late","member_id":"member-1","filename":"\#(file.lastPathComponent)","content_type":"application/pdf","document_type":"other","scan_status":"pending"}]"#,
            gate: held))
        let slow = Task { await self.upload(session) }
        try await waitUntil { held.isPending }
        fixture.tokens.clear()
        held.release()
        _ = await slow.value
        XCTAssertNil(PendingUploads.shared.get("doc-late"), "a signed-out person's file was kept in memory")
        XCTAssertEqual(vm.uploadUiState(session), UploadUiState())
    }

    /// Closing the sheet stops the read before the next file: a study is often hundreds of slices.
    func testReadingStopsBetweenFilesOnceCancelled() async throws {
        let urls = (0..<3).map { URL(fileURLWithPath: "/slice-\($0).dcm") }
        let started = expectation(description: "the first file is being read")
        let resume = DispatchSemaphore(value: 0)
        let reads = ReadCount()
        let task = Task {
            try await readUploadParts(urls, field: "files") { url, field in
                reads.add()
                started.fulfill()
                resume.wait()
                return WriteUploadPart(fieldName: field, filename: url.lastPathComponent, contentType: "application/dicom", bytes: Data())
            }
        }
        await fulfillment(of: [started], timeout: 10)
        task.cancel()
        resume.signal()
        do {
            _ = try await task.value
            XCTFail("a cancelled read handed its files over")
        } catch { XCTAssertTrue(error is CancellationError, "\(error)") }
        XCTAssertEqual(reads.value, 1)
    }
}

private final class ReadCount: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    func add() { lock.withLock { count += 1 } }
    var value: Int { lock.withLock { count } }
}
