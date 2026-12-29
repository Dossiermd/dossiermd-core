import CryptoKit
import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

// TWIN: Android MeasurementWriteRetryTest. Hosted real editor and shared keyed capture feedback.
final class MeasurementWriteRetryTests: XCTestCase {
    @MainActor func testExtractedReadingReviewAndShellOfferExactlyOneRetryForTheSameCapture() async throws {
        let clock = MutableRetryClock(), tokens = TokenStore()
        tokens.clear(); defer { tokens.clear() }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key }, retryClock: clock.clock)
        vault.setActiveScope("u", "f")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = vault.queue("u")
        let original = OfflineQueue.PendingWrite(idempotencyKey: "extracted-reading", kind: "measurement",
            familyId: "f", pathSuffix: "measurements",
            bodyJson: #"{"member_id":"m","metric_type":"weight","value":71,"unit":"kg"}"#,
            capturedAtEpochMs: clock.wall, sourceDocumentId: "review-fixture")
        try await queue.enqueue(original)
        try await queue.setFailure(original.idempotencyKey, 422)
        let rows = await queue.snapshot()
        let refused = try XCTUnwrap(rows.first)
        var reviewed = false
        let host = UIHostingController(rootView: VStack {
            CaptureFeedback(repo: repo, writes: rows, familyId: "f", memberId: nil, kinds: ["measurement"])
            RefusedCaptureReceipt(repo: repo, write: refused, title: "Reading refused", noun: "reading",
                reviewLabel: "Review reading", onReview: { reviewed = true })
        })
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1200))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == "Review reading" } }
        XCTAssertEqual(accessible(host.view).filter { $0.accessibilityLabel == "Retry sync" }.count, 1)
        XCTAssertTrue(accessible(host.view).contains { $0.accessibilityLabel == "Discard" })
        try await activate("Review reading", in: host.view)
        XCTAssertTrue(reviewed)
        let retained = await queue.snapshot()
        XCTAssertEqual(retained.count, 1)
        XCTAssertEqual(retained.first?.idempotencyKey, original.idempotencyKey)
        XCTAssertEqual(retained.first?.bodyJson, original.bodyJson)
    }

    @MainActor func testAmbiguous401ThenRefreshFailureKeepsEditorLockedAndRetryBytesUnchanged() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        OfflineState.shared.markOnline()
        defer { tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline() }
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 503, contentType: "application/json", body: #"{"detail":"Unavailable"}"#)
            }
            if request.httpMethod == "POST" {
                return .init(status: 401, contentType: "text/html", body: "<html>Appliance</html>")
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        var completed = 0
        let host = UIHostingController(rootView: AddMeasurementDialog(memberId: "m", onDismiss: {},
            onSave: { _ in XCTFail("Must use the keyed repository path") }, defaultMetric: "weight",
            repo: repo, familyId: "family-1", userId: "user-1", onCreated: { completed += 1 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        let clipboard = UIPasteboard.general.items
        defer { window.isHidden = true; UIPasteboard.general.items = clipboard }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        field.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; field.paste(nil); field.resignFirstResponder()
        try await activate("Save", in: host.view)
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
        XCTAssertFalse(field.isEnabled); XCTAssertEqual(field.text, "72.5"); XCTAssertEqual(completed, 0)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/auth/refresh", method: "POST").count, 1)
        XCTAssertNotNil(tokens.refreshOwner())
        let pendingId = try XCTUnwrap(tokens.pendingRefreshRequestId())
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 200, contentType: "application/json",
                    body: #"{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}"#)
            }
            return .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1","idempotent_replay":true}"#)
        }
        try await activate("Retry", in: host.view)
        try await waitFor { completed == 1 }
        let refreshes = RepoStubURLProtocol.requests(pathSuffix: "/auth/refresh", method: "POST")
        XCTAssertEqual(refreshes.count, 2)
        for refresh in refreshes {
            let request = try JSONDecoder().decode(NativeRefreshRequest.self, from: XCTUnwrap(refresh.body))
            XCTAssertEqual(request.request_id, pendingId)
            XCTAssertEqual(request.refresh_token, "refresh")
        }
        XCTAssertNil(tokens.pendingRefreshRequestId())
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2)
        let first = try XCTUnwrap(sent.first), last = try XCTUnwrap(sent.last)
        let originalBody = try XCTUnwrap(first.body)
        let originalKey = try XCTUnwrap(first.request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertFalse(originalKey.isEmpty)
        let body = try XCTUnwrap(try JSONSerialization.jsonObject(with: originalBody) as? [String: Any])
        XCTAssertEqual(body["value"] as? Double, 72.5)
        XCTAssertEqual(originalBody, last.body)
        XCTAssertEqual(originalKey, last.request.value(forHTTPHeaderField: "Idempotency-Key"))
    }

    @MainActor func testLongCaptureBacklogLeavesCurrentScreenReachableAtAccessibilitySize() async throws {
        let tokens = TokenStore(), api = ApiService(tokens: TokenStore(), session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        let body = MeasurementCreate(member_id: "m", metric_type: "weight", value: 72.5,
            notes: String(repeating: "Fictional long note ", count: 50))
        let json = String(decoding: try JSONEncoder().encode(body), as: UTF8.self)
        let writes = (0..<8).map { index in OfflineQueue.PendingWrite(idempotencyKey: "backlog-\(index)",
            kind: "measurement", familyId: "f", pathSuffix: "measurements", bodyJson: json,
            capturedAtEpochMs: MutableRetryClock().wall) }
        let host = UIHostingController(rootView: VStack {
            CaptureFeedback(repo: repo, writes: writes, familyId: "f", memberId: nil, kinds: ["measurement"])
            Button("Current screen action") {}
        }.environment(\.dynamicTypeSize, .accessibility3))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == "Current screen action" } }
        host.view.layoutIfNeeded()
        let action = try XCTUnwrap(accessible(host.view).first { $0.accessibilityLabel == "Current screen action" })
        XCTAssertLessThanOrEqual(action.accessibilityFrame.maxY, window.frame.maxY)
        let scroll = try XCTUnwrap(descendant(host.view, UIScrollView.self))
        XCTAssertLessThanOrEqual(scroll.bounds.height, 240)
        XCTAssertGreaterThan(scroll.contentSize.height, scroll.bounds.height)
        scroll.setContentOffset(CGPoint(x: 0, y: scroll.contentSize.height - scroll.bounds.height), animated: false)
        XCTAssertTrue(accessible(host.view).contains { $0.accessibilityLabel == "Retry sync" })
    }

    @MainActor private final class EditorOwner: ObservableObject {
        @Published var user = "user-1"
        var completed = 0
    }
    private struct OwnedEditorFixture: View {
        let repo: DossierMDRepository
        @ObservedObject var owner: EditorOwner
        @StateObject private var captures = PendingCaptures()
        var body: some View {
            VStack {
                CaptureFeedback(repo: repo, writes: captures.current(repo).writes, familyId: "family-1",
                    memberId: nil, kinds: ["measurement"], includeConfirmed: true)
                AddMeasurementDialog(memberId: "m", onDismiss: {}, onSave: { _ in }, defaultMetric: "weight",
                    repo: repo, familyId: "family-1", userId: owner.user, onCreated: { owner.completed += 1 })
            }.observeCaptures(repo, captures, "\(owner.user)|family-1")
        }
    }

    @MainActor func testOwnerReplacementDuringRealSendClearsDraftAndSuppressesLatePublication() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore(), release = DispatchSemaphore(value: 0)
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { release.signal(); tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { request in
            if request.httpMethod == "POST" {
                return .init(status: 201, contentType: "application/json", body: #"{"id":"old-owner-reading"}"#,
                    beforeResponse: { _ = release.wait(timeout: .now() + 30) })
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens), owner = EditorOwner()
        let host = UIHostingController(rootView: OwnedEditorFixture(repo: repo, owner: owner))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        let clipboard = UIPasteboard.general.items
        defer { window.isHidden = true; UIPasteboard.general.items = clipboard }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        field.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; field.paste(nil); field.resignFirstResponder()
        try await activate("Save", in: host.view)
        try await waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").isEmpty }
        tokens.clear(); try tokens.save(TokenPair(access_token: "replacement", refresh_token: "replacement", token_type: "bearer"))
        owner.user = "user-2"
        // Before the held request can time out: the new owner clears the draft, not the end of the write.
        try await waitFor(turns: 250) { field.text?.isEmpty == true && field.isEnabled }
        release.signal()
        // A subsequent UI turn sees the replacement owner; no old key/receipt is presented.
        await Task.yield()
        XCTAssertEqual(owner.completed, 0)
        XCTAssertFalse(accessible(host.view).contains { ["Retry", "Saved", MEASUREMENT_CAPTURE_RECEIPT].contains($0.accessibilityLabel ?? "") })
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").count, 1)
    }

    @MainActor func testACustomSeriesReminderOpensInTheUnitItWasLastLoggedIn() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); RepoStubURLProtocol.reset() }
        let events = #"[{"id":"reminder-1","member_id":"m","event_type":"measurement","metric_type":"other","custom_metric":"Ketones","scheduled_for":"2026-10-16","status":"scheduled","title":"Ketones"}]"#
        let last = #"[{"id":"k","member_id":"m","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","measured_at":"2026-08-30T08:00:00Z","value":1.1}]"#
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let body = path.hasSuffix("/events") ? events : path.hasSuffix("/measurements") ? last : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user-1","email":"alex@example.test","display_name":"Alex","units":[]}"#.utf8))
        let host = UIHostingController(rootView: LogMeasurementScreen(repo: repo,
            session: Session(me: me, activeFamilyId: "family-1", selfMemberId: "m", flagResolution: .resolved), eventId: "reminder-1", onDone: {}))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func fields(_ view: UIView) -> [UITextField] {
            (view as? UITextField).map { [$0] } ?? view.subviews.flatMap(fields)
        }
        try await waitFor { fields(window).contains { $0.text == "mmol/L" } }
    }

    @MainActor func testReminderUsesSharedEditorAndRetriesOriginalSubjectBodyAndKey() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); RepoStubURLProtocol.reset() }
        let events = #"[{"id":"reminder-1","member_id":"m","event_type":"measurement","metric_type":"weight","scheduled_for":"2026-10-16","status":"scheduled","title":"Weight"}]"#
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/events") == true { return .init(status: 200, contentType: "application/json", body: events) }
            return .init(status: request.httpMethod == "POST" ? 503 : 200, contentType: "application/json",
                body: request.httpMethod == "POST" ? #"{"detail":"Synthetic unavailable"}"# : "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user-1","email":"alex@example.test","display_name":"Alex","units":[]}"#.utf8))
        var done = 0
        let host = UIHostingController(rootView: LogMeasurementScreen(repo: repo,
            session: Session(me: me, activeFamilyId: "family-1", selfMemberId: "m", flagResolution: .resolved), eventId: "reminder-1", onDone: { done += 1 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        let clipboard = UIPasteboard.general.items
        defer { window.isHidden = true; UIPasteboard.general.items = clipboard }
        try await waitFor { self.descendant(window, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(window, UITextField.self))
        field.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; field.paste(nil); field.resignFirstResponder()
        try await activate("Save", in: window)
        try await waitFor { self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
        let first = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").first)
        let body = try XCTUnwrap(try JSONSerialization.jsonObject(with: first.body!) as? [String: Any])
        XCTAssertEqual(body["member_id"] as? String, "m"); XCTAssertEqual(done, 0)
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1","idempotent_replay":true}"#) }
        try await activate("Retry", in: window)
        try await waitFor { done == 1 }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2); XCTAssertEqual(sent[0].body, sent[1].body)
        XCTAssertEqual(sent[0].request.value(forHTTPHeaderField: "Idempotency-Key"), sent[1].request.value(forHTTPHeaderField: "Idempotency-Key"))
    }

    @MainActor func testSpentCaptureRequiresReviewAndRetainsOriginalDetails() async throws {
        let tokens = TokenStore(), api = ApiService(tokens: TokenStore(), session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        let write = OfflineQueue.PendingWrite(idempotencyKey: "spent-reading", kind: "measurement", familyId: "f",
            pathSuffix: "measurements", bodyJson: #"{"member_id":"m","metric_type":"weight","value":72.5,"notes":"Fictional note"}"#,
            capturedAtEpochMs: MutableRetryClock().wall, failureStatus: 409)
        let host = UIHostingController(rootView: CaptureFeedback(repo: repo, writes: [write],
            familyId: "f", memberId: nil, kinds: ["measurement"], includeConfirmed: true))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1200))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == KEYED_WRITE_SPENT } }
        XCTAssertTrue(accessible(host.view).contains { $0.accessibilityLabel == "Fictional note" })
        XCTAssertFalse(accessible(host.view).contains { $0.accessibilityLabel == "Retry sync" })
        try await activate("I've checked saved history", in: host.view)
        try await waitFor { self.accessible(host.view).contains {
            $0.accessibilityLabel == "Starting a new entry could create a duplicate if the earlier save completed."
        } }
    }

    @MainActor func testActualEditorRetainsUnknownFieldsAndRetriesTheFrozenBodyAtAccessibilitySize() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { request in
            if request.httpMethod == "POST" {
                return .init(status: 503, contentType: "application/json", body: #"{"detail":"Synthetic unavailable"}"#)
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        var completed = 0
        let host = UIHostingController(rootView: AddMeasurementDialog(memberId: "m", onDismiss: {},
            onSave: { _ in XCTFail("create must use the shared repository adapter") },
            defaultMetric: "weight", repo: repo, familyId: "family-1",
            initialCapturedAt: Date(timeIntervalSince1970: 1_792_138_500), userId: "user-1",
            onCreated: { completed += 1 }).environment(\.dynamicTypeSize, .accessibility3))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        let clipboard = UIPasteboard.general.items
        defer { window.isHidden = true; UIPasteboard.general.items = clipboard }
        try await waitFor { self.descendant(host.view, UITextField.self)?.placeholder == "Tap to enter" }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        field.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; field.paste(nil); field.resignFirstResponder()
        try await waitFor { field.text == "72.5" }
        if let notes = descendant(host.view, UITextView.self) {
            notes.text = "Fictional note"; notes.delegate?.textViewDidChange?(notes)
        } else { XCTFail("The actual notes field must be present") }
        try await activate("Save", in: host.view)
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
        XCTAssertEqual(completed, 0); XCTAssertEqual(field.text, "72.5"); XCTAssertFalse(field.isEnabled)
        let first = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").first)
        XCTAssertTrue(String(data: first.body ?? Data(), encoding: .utf8)?.contains("Fictional note") == true)
        RepoStubURLProtocol.respond { request in .init(status: 201, contentType: "application/json",
            body: request.httpMethod == "POST" ? #"{"id":"saved-1","idempotent_replay":true}"# : "[]") }
        try await activate("Retry", in: host.view)
        try await waitFor { completed == 1 }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent[0].body, sent[1].body)
        XCTAssertEqual(sent[0].request.value(forHTTPHeaderField: "Idempotency-Key"), sent[1].request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertFalse(accessible(host.view).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN })
        XCTAssertNotNil(tokens.refreshOwner())
    }

    @MainActor func testQueuedEditorClosesButShellReceiptCanRetryTheOriginalCapture() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore(), key = SymmetricKey(size: .bits256), clock = MutableRetryClock()
        tokens.clear(); try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let previousRepository = Reminders.repository
        Reminders.repository = nil
        defer {
            Reminders.repository = previousRepository; tokens.clear(); RepoStubURLProtocol.reset()
            try? FileManager.default.removeItem(at: root)
        }
        let vault = OfflineVault(baseDir: root, key: { key }, retryClock: clock.clock)
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        RepoStubURLProtocol.respond { request in .init(status: 503, contentType: "application/json",
            body: #"{"detail":"Synthetic unavailable"}"#) }
        let host = UIHostingController(rootView: MeasurementEditorFixture(repo: repo))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        let clipboard = UIPasteboard.general.items
        defer { window.isHidden = true; UIPasteboard.general.items = clipboard }
        await MainActor.run { OfflineState.shared.markOnline() }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        field.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; field.paste(nil); field.resignFirstResponder()
        try await activate("Save", in: host.view)
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == MEASUREMENT_CAPTURE_RECEIPT } && OfflineState.shared.offline }
        // The durable handoff closes the editor, a render or two after its receipt shows.
        try await waitFor { self.descendant(host.view, UITextField.self) == nil }
        let originalRows = await vault.queue("user-1").snapshot()
        let original = try XCTUnwrap(originalRows.first)
        RepoStubURLProtocol.respond { request in .init(status: request.httpMethod == "POST" ? 201 : 503,
            contentType: "application/json", body: request.httpMethod == "POST"
                ? #"{"id":"saved-1","idempotent_replay":true}"# : #"{"detail":"Hold history handoff"}"#) }
        Reminders.repository = repo
        try await activate("Retry sync", in: host.view)
        try await waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == "Saved" } }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2); XCTAssertEqual(sent[0].body, sent[1].body)
        XCTAssertEqual(sent.last?.request.value(forHTTPHeaderField: "Idempotency-Key"), original.idempotencyKey)
        let confirmed = await vault.queue("user-1").projectionSnapshot()
        XCTAssertEqual(confirmed.first?.confirmedId, "saved-1")
        XCTAssertNotNil(tokens.refreshOwner())
        await OfflineState.shared.markOnline()
    }

    private struct MeasurementEditorFixture: View {
        let repo: DossierMDRepository
        @StateObject private var captures = PendingCaptures()
        @State private var open = true
        var body: some View {
            VStack {
                CaptureFeedback(repo: repo, writes: captures.current(repo).writes, familyId: "family-1",
                    memberId: nil, kinds: ["measurement"], includeConfirmed: true)
                if open {
                    AddMeasurementDialog(memberId: "m", onDismiss: { open = false }, onSave: { _ in },
                        defaultMetric: "weight", repo: repo, familyId: "family-1",
                        initialCapturedAt: Date(timeIntervalSince1970: 1_792_138_500), userId: "user-1",
                        onCreated: { open = false })
                }
            }.observeCaptures(repo, captures, "user-1|family-1")
        }
    }

    @MainActor private func waitFor(turns: Int = 1500, _ condition: () -> Bool) async throws {
        for _ in 0..<turns {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Hosted measurement state did not settle")
    }

    @MainActor private func activate(_ label: String, in view: UIView) async throws {
        // The button itself, not the toolbar item's host that shares its name and is there first.
        func enabled() -> [NSObject] {
            accessible(view).filter { $0.isAccessibilityElement && $0.accessibilityLabel == label && !$0.accessibilityTraits.contains(.notEnabled) }
        }
        try await waitFor { !enabled().isEmpty }
        // A toolbar button's text label shares its name but does not activate: buttons first, then
        // any match, then the control around it.
        let matches = enabled()
        let ordered = matches.filter { $0.accessibilityTraits.contains(.button) } + matches.filter { !$0.accessibilityTraits.contains(.button) }
        var activated = ordered.contains { $0.accessibilityActivate() }
        if !activated, var ancestor = ordered.compactMap({ $0 as? UIView }).first {
            while !(ancestor is UIControl), let next = ancestor.superview { ancestor = next }
            if let control = ancestor as? UIControl { control.sendActions(for: .touchUpInside); activated = true }
        }
        XCTAssertTrue(activated, "\(label): \(matches.map { "\(type(of: $0)) traits \($0.accessibilityTraits.rawValue)" })")
    }

    @MainActor private func descendant<T: UIView>(_ view: UIView, _ type: T.Type) -> T? {
        if let value = view as? T { return value }
        return view.subviews.lazy.compactMap { self.descendant($0, type) }.first
    }

    @MainActor func testLocalParkingNoticeDoesNotClaimServerRefusalOrOfferRetry() async throws {
        let clock = MutableRetryClock()
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let queue = OfflineQueue(baseDir: root, key: { key }, userId: "u", retryClock: clock.clock)
        let original = OfflineQueue.PendingWrite(idempotencyKey: "parked-reading", kind: "measurement", familyId: "f",
            pathSuffix: "measurements", bodyJson: #"{"value":83.2}"#, capturedAtEpochMs: clock.wall - 358 * 86_400_000)
        try await queue.enqueue(original)
        _ = try await queue.prepareForSend(original.idempotencyKey, clock.wall)
        let rows = await queue.snapshot()
        XCTAssertEqual(queuedWrites(rows).locallyParked, 1)
        XCTAssertEqual(queuedWrites(rows).needsReview, 0)
        let host = UIHostingController(rootView: ParkedCaptureNotice(queue: queue, writes: rows, familyId: "f").environment(\.dynamicTypeSize, .accessibility3))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        var elements: [NSObject] = []
        for _ in 0..<1500 {
            host.view.layoutIfNeeded(); elements = accessible(host.view)
            if elements.contains(where: { $0.accessibilityLabel == "I've checked saved history" }) { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        let labels = elements.compactMap(\.accessibilityLabel).joined(separator: " ")
        XCTAssertTrue(labels.contains("This attempt is too old to retry safely. Check your saved history before starting a new entry."))
        XCTAssertTrue(labels.contains("1 saved entry needs history review"))
        XCTAssertFalse(labels.contains("server refused")); XCTAssertFalse(labels.contains("Retry sync"))
        let action = try XCTUnwrap(elements.first { $0.accessibilityLabel == "I've checked saved history" })
        XCTAssertTrue(action.accessibilityActivate())
        for _ in 0..<1500 {
            host.view.layoutIfNeeded()
            if accessible(host.view).contains(where: { $0.accessibilityLabel?.contains("Starting a new entry could create a duplicate") == true }) { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertTrue(accessible(host.view).contains { $0.accessibilityLabel?.contains("Starting a new entry could create a duplicate") == true })
        let retained = await queue.snapshot()
        XCTAssertEqual(retained.first?.retryBlockedReason, "expired")
        XCTAssertEqual(retained.first?.bodyJson, original.bodyJson)
    }

    @MainActor func testAgeParkedWorkoutHasHistoryReviewAndNoRetrySync() async throws {
        let clock = MutableRetryClock()
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(size: .bits256), tokens = TokenStore()
        tokens.clear(); defer { tokens.clear() }
        let vault = OfflineVault(baseDir: root, key: { key }, retryClock: clock.clock)
        vault.setActiveScope("u", "f")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = vault.queue("u")
        let entry = OfflineQueue.PendingWrite(idempotencyKey: "parked-workout-key", kind: "workout", familyId: "f",
            pathSuffix: "workout-sessions", bodyJson: #"{"member_id":"m","performed_on":"2026-10-16","title":"Fictional workout","exercises":[]}"#,
            capturedAtEpochMs: clock.wall - 358 * 86_400_000)
        try await queue.enqueue(entry)
        _ = try await queue.prepareForSend(entry.idempotencyKey, clock.wall)
        let host = UIHostingController(rootView: PendingWorkouts(repo: repo, familyId: "f", memberId: "m", editable: true))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        var labels = ""
        for _ in 0..<1500 {
            host.view.layoutIfNeeded(); labels = accessible(host.view).compactMap(\.accessibilityLabel).joined(separator: " ")
            if labels.contains("Saved on this device · check your saved history") { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertTrue(labels.contains("Saved on this device · check your saved history"))
        XCTAssertFalse(labels.contains("Retry sync")); XCTAssertFalse(labels.contains("awaiting sync"))
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.first?.retryBlockedReason, "expired")
    }

    @MainActor private func accessible(_ root: NSObject) -> [NSObject] {
        var seen = Set<ObjectIdentifier>(), result: [NSObject] = []
        func collect(_ object: NSObject) {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return }
            result.append(object)
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count { if let child = object.accessibilityElement(at: i) as? NSObject { collect(child) } }
            }
        }
        collect(root); return result
    }
}
