import XCTest
#if canImport(UIKit)
import SwiftUI
import UIKit
import UniformTypeIdentifiers
#endif
@testable import DossierMD

final class SharePasswordsTests: XCTestCase {
    override func tearDown() { clearTestFamilyKeys() }

#if canImport(UIKit)
    @MainActor
    func testSecretClipboardUsesLocalPlainTextWithoutExpiry() {
        let secret = "dmk_clipboard_secret"
        var copiedItems: [[String: Any]] = []
        var copiedOptions: [UIPasteboard.OptionsKey: Any] = [:]
        copyShareText(secret) { items, options in copiedItems = items; copiedOptions = options }
        XCTAssertEqual(secret, copiedItems.first?[UTType.plainText.identifier] as? String)
        XCTAssertEqual(true, copiedOptions[.localOnly] as? Bool)
        XCTAssertNil(copiedOptions[.expirationDate])
        copyShareText(secret)
        XCTAssertEqual(secret, UIPasteboard.general.string)
    }

    @MainActor
    func testSensitiveClipboardIsLocalOnlyAndExpiresAfterOneMinute() throws {
        let before = Date()
        var copiedItems: [[String: Any]] = []
        var copiedOptions: [UIPasteboard.OptionsKey: Any] = [:]
        copyShareText("example-secret", sensitive: true) { items, options in
            copiedItems = items; copiedOptions = options
        }
        XCTAssertEqual("example-secret", copiedItems.first?[UTType.plainText.identifier] as? String)
        XCTAssertEqual(true, copiedOptions[.localOnly] as? Bool)
        let expiry = try XCTUnwrap(copiedOptions[.expirationDate] as? Date)
        XCTAssertGreaterThanOrEqual(expiry, before.addingTimeInterval(60))
        XCTAssertLessThanOrEqual(expiry, Date().addingTimeInterval(60))
    }
#endif

    func testTotpSecretUsesSensitiveCopyWithoutSystemSelection() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: root.appendingPathComponent("Screens/TwoFactorSettings.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("copyShareText(setup.secret, sensitive: true)"))
        XCTAssertTrue(source.contains("keyCopied ? TOTP_KEY_COPIED : TOTP_COPY_KEY"))
        XCTAssertTrue(source.contains("copyShareText(step.codes.joined(separator: \"\\n\"), sensitive: true)"))
        XCTAssertFalse(source.contains(".textSelection(.enabled)"))
        XCTAssertFalse(source.contains("UIPasteboard"))
    }

    func testEmailInAddressUsesSensitiveCopyWithoutSystemSelection() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: root.appendingPathComponent("Screens/EmailInSettings.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("copyShareText(value, sensitive: true)"))
        XCTAssertTrue(source.contains(".accessibilityLabel(\"Copy Your address\")"))
        XCTAssertTrue(source.contains("toast = \"Address copied\""))
        XCTAssertFalse(source.contains(".textSelection(.enabled)"))
        XCTAssertFalse(source.contains("UIPasteboard"))
    }

    func testEmailInCopyMethodIsMainActorIsolated() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: root.appendingPathComponent("Screens/EmailInSettings.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("@MainActor\n    private func copyAddress(_ value: String)"))
    }

    func testSharedCreatedReportLinkUsesClipboardPolicyForPersonAndDocumentShares() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let person = try String(contentsOf: root.appendingPathComponent("Screens/PersonScreen.swift"), encoding: .utf8)
        let shared = String(person[person.range(of: "struct CreatedReportLink: View")!.lowerBound...])
        XCTAssertTrue(shared.contains("copyShareText(value, sensitive: true)"))
        XCTAssertFalse(shared.contains("UIPasteboard"))
        // Person and document shares are ONE DoctorSharingFlow; its show-once result is
        // the shared CreatedReportLink, and neither former owner keeps a second copy.
        let flow = try String(contentsOf: root.appendingPathComponent("UI/DoctorSharingFlow.swift"), encoding: .utf8)
        XCTAssertTrue(flow.contains("CreatedReportLink(link: link, onCopied:"))
        XCTAssertFalse(flow.contains("UIPasteboard"))
        XCTAssertFalse(person.contains("struct ReportLinkDialog"))
    }

    func testEveryShareAndReportLinkIsCopiedAsSensitive() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let helper = try String(contentsOf: root.appendingPathComponent("UI/SharePasswords.swift"), encoding: .utf8)
        XCTAssertTrue(helper.contains("func copyShareLink(_ url: String) { copyShareText(url, sensitive: true) }"))
        for (file, url) in [("DocumentRows", "link.url"), ("PersonScreen", "link.url"), ("IntakeWizard", "url")] {
            let source = try String(contentsOf: root.appendingPathComponent("Screens/\(file).swift"), encoding: .utf8)
            XCTAssertTrue(source.contains("onClick: { copyShareLink(\(url)); "), file)
            XCTAssertTrue(source.contains("ShareSecretButton(value: \(url))"), file)
            XCTAssertFalse(source.contains("ShareLink(item: \(url))"), file)
        }
        let invites = try String(contentsOf: root.appendingPathComponent("UI/Invites.swift"), encoding: .utf8)
        XCTAssertTrue(invites.contains("ShareSecretButton(value: link)"))
        XCTAssertFalse(invites.contains("ShareLink("))
    }

    func testCodesAndTheSecretKeyAreCopiedOnlyByTheirSensitiveCopyButton() throws {
        let screens = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        for (file, copy) in [
            ("ClaimGrantDialog", "copyShareText(result.token, sensitive: true)"),
            ("ConnectionsScreen", "copyShareText(issued.code, sensitive: true)"),
            ("SecurityScreen", "copyShareText(sk, sensitive: true)"),
        ] {
            let source = try String(contentsOf: screens.appendingPathComponent("\(file).swift"), encoding: .utf8)
            XCTAssertFalse(source.contains(".textSelection(.enabled)"), file)
            XCTAssertTrue(source.contains(copy), file)
        }
        // Assistant tokens and the commands that hold them; the server address stays selectable.
        let assistants = try String(contentsOf: screens.appendingPathComponent("AiAssistantsScreen.swift"), encoding: .utf8)
        XCTAssertTrue(assistants.contains("if sensitive { text } else { text.textSelection(.enabled) }"))
        XCTAssertEqual(assistants.components(separatedBy: ".textSelection(.enabled)").count, 2)
        XCTAssertTrue(assistants.contains("if sensitive { ShareSecretButton(value: value)"))
        XCTAssertFalse(assistants.contains("ShareLink("))
        let sharing = try String(
            contentsOf: screens.deletingLastPathComponent().appendingPathComponent("UI/SharePasswords.swift"), encoding: .utf8)
        XCTAssertTrue(sharing.contains("excluding: [.copyToPasteboard]"))
        // An ending that is then aborted posts no session boundary, so the hook closes the sheet too.
        let model = try String(
            contentsOf: screens.deletingLastPathComponent().appendingPathComponent("App/MainViewModel.swift"), encoding: .utf8)
        XCTAssertTrue(model.contains("McpTokenState.clearAll()\n            OpenShareSheets.closeAll()"))
    }

    /// Nothing can close SwiftUI's `ShareLink` when the app locks, and a sheet opened past
    /// `present(shareSheet:over:)` is not tracked.
    func testEveryShareSheetIsOneTheAppCanClose() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let files = try XCTUnwrap(FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil))
            .compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" }
        XCTAssertGreaterThan(files.count, 100)
        for file in files {
            let source = try String(contentsOf: file, encoding: .utf8)
            XCTAssertNil(source.range(of: #"\bShareLink\("#, options: .regularExpression), file.lastPathComponent)
            XCTAssertFalse(source.contains("UIActivityViewController("), file.lastPathComponent)
            let sheets = source.components(separatedBy: " FileShareSheet(").count - 1
            XCTAssertEqual(sheets, file.lastPathComponent == "DataExportScreen.swift" ? 2 : 0, file.lastPathComponent)
        }
    }

#if canImport(UIKit)
    @MainActor
    func testASessionBoundaryClosesEveryOpenShareSheet() {
        final class Presenter: UIViewController {
            var dismissed = false
            override func dismiss(animated flag: Bool, completion: (() -> Void)? = nil) { dismissed = true }
        }
        final class Sheet: FileShareSheet {
            var presenter: UIViewController?
            override var presentingViewController: UIViewController? { presenter }
        }
        // Two windows on an iPad, each with its own sheet.
        let sheets = (0..<2).map { _ in Sheet(activityItems: ["x"], applicationActivities: nil) }
        let presenters = [Presenter(), Presenter()]
        for (sheet, presenter) in zip(sheets, presenters) {
            sheet.presenter = presenter
            OpenShareSheets.track(sheet)
        }
        XCTAssertEqual([false, false], presenters.map(\.dismissed))
        NotificationCenter.default.post(name: TokenStore.sessionBoundaryChanged, object: nil)
        XCTAssertEqual([true, true], presenters.map(\.dismissed))

        // Dropping a minted assistant token closes its sheet without waiting for a boundary, and no other sheet.
        let token = McpTokenState()
        XCTAssertTrue(token.publish(owner: "owner", generation: token.begin(owner: "owner"), token: "dmc_x"))
        // A closed sheet keeps asking until its presenter is gone, so the first two are finished here.
        sheets.forEach { $0.presenter = nil }
        let later = (0..<2).map { _ in Sheet(activityItems: ["x"], applicationActivities: nil) }
        let laterPresenters = [Presenter(), Presenter()]
        for (sheet, presenter) in zip(later, laterPresenters) { sheet.presenter = presenter }
        later[0].text = "command --token dmc_x"
        later[1].text = "https://app.example.test/share#token=y"
        later.forEach { OpenShareSheets.track($0) }
        token.clear()
        XCTAssertEqual([true, false], laterPresenters.map(\.dismissed))
        later.forEach { $0.presenter = nil }
    }

    @MainActor
    func testALockClosesAShareSheetThatIsStillOpeningAndKeepsItsPagesFile() async throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = try XCTUnwrap(scene.keyWindow)
        let previous = window.rootViewController
        let root = UIViewController()
        window.rootViewController = root
        defer { window.rootViewController = previous }
        // A text, then a document original: its page can share that one again, so the sheet never deletes it.
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).bin")
        try Data("original".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        for item in ["Allergies: penicillin", file] as [Any] {
            presentShareSheet(item, over: scene)
            NotificationCenter.default.post(name: TokenStore.sessionBoundaryChanged, object: nil)
            // UIKit ignores a dismissal while the sheet is on its way up, so give it time to arrive.
            try await Task.sleep(nanoseconds: 1_500_000_000)
            for _ in 0..<200 where root.presentedViewController != nil { try await Task.sleep(nanoseconds: 50_000_000) }
            XCTAssertNil(root.presentedViewController)
        }
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))
    }

    @MainActor
    func testACreatedLinkRowGrowsToShowTheWholeLink() {
        func height(_ title: String) -> CGFloat {
            UIHostingController(rootView: RowItem(title: title, subtitle: "Tap to copy link", onClick: {}))
                .sizeThatFits(in: CGSize(width: 328, height: CGFloat.greatestFiniteMagnitude)).height
        }
        let link = "https://app.example.test/share#token=" + String(repeating: "a1B2c3D4", count: 12)
        XCTAssertGreaterThan(height(link), height("Link") + 2 * UIFont.preferredFont(forTextStyle: .body).lineHeight)
    }
#endif

    func testApiKeyRevealUsesLocalOnlyCopyWithoutSystemSelection() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: root.appendingPathComponent("Screens/ApiKeysScreen.swift"), encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "private struct CreateApiKeyDialog: View"))
        let end = try XCTUnwrap(source.range(of: "/// Small muted status pill", range: start.upperBound..<source.endIndex))
        let dialog = String(source[start.lowerBound..<end.lowerBound])
        XCTAssertTrue(dialog.contains("copyShareText(token, sensitive: true)"))
        XCTAssertFalse(dialog.contains(".textSelection(.enabled)"))
        XCTAssertFalse(dialog.contains("UIPasteboard"))
    }

    func testRecipientComparisonMatchesWebNormalization() {
        XCTAssertEqual(comparableRecipient("Dr Smith <Smith@Clinic.example.org>"), comparableRecipient("smith@clinic.example.org"))
        XCTAssertEqual(comparableRecipient("recipient@xn--bcher-kva.example"), comparableRecipient("recipient@bücher.example"))
        XCTAssertEqual(comparableRecipient("recipient@BÜCHER.example"), comparableRecipient("recipient@bücher.example"))
        XCTAssertEqual(comparableRecipient(" e\u{0301}@CLINIC.EXAMPLE.ORG "), comparableRecipient("é@clinic.example.org"))
        XCTAssertEqual(comparableRecipient("recipient@faß.example"), comparableRecipient("recipient@xn--fa-hia.example"))
        XCTAssertEqual(comparableRecipient("bad address@"), "bad address@")
        XCTAssertEqual(comparableRecipient("not-an-address"), "not-an-address")
        XCTAssertEqual(comparableRecipient("@bücher.example"), "@bücher.example")
    }

    /// No password goes either way: it is made on this device and only its keys are sent.
    func testScheduleBodiesCarryNoPasswordAndReadPasswordState() throws {
        let json = #"{"id":"s1","template_id":"t1","member_id":"m1","template_name":"Report","recipient_email":"recipient@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01","last_status":"Set a password to resume sending this schedule."}"#
        XCTAssertEqual(try JSONDecoder().decode(ReportScheduleOut.self, from: Data(json.utf8)).password_set, true)
        let paused = json.replacingOccurrences(of: #""password_set":true"#, with: #""password_set":false"#)
        XCTAssertEqual(try JSONDecoder().decode(ReportScheduleOut.self, from: Data(paused.utf8)).password_set, false)
        let missing = json.replacingOccurrences(of: #""password_set":true,"#, with: "")
        let null = json.replacingOccurrences(of: #""password_set":true"#, with: #""password_set":null"#)
        for unknown in [missing, null] {
            XCTAssertNil(try JSONDecoder().decode(ReportScheduleOut.self, from: Data(unknown.utf8)).password_set)
        }
        let request = ReportScheduleCreate(template_id: "t1", recipient_email: "recipient@example.test", cadence: "weekly")
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as! [String: Any]
        XCTAssertEqual(Set(body.keys), ["template_id", "recipient_email", "cadence"])
    }

    func testPasswordFailuresUseUnknownOutcomeExceptForExplicitRefusal() async {
        for error in [URLError(.networkConnectionLost) as Error, URLError(.notConnectedToInternet),
                      ApiError.http(status: 503, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)] {
            XCTAssertTrue(passwordWriteOutcomeUnknown(error))
            XCTAssertEqual(passwordWriteFailure(error, SCHEDULE_CREATE_FAILED), UNCONFIRMED_WRITE_MESSAGE)
        }
        let refusal = ApiError.http(status: 422, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertFalse(passwordWriteOutcomeUnknown(refusal))
        XCTAssertEqual(passwordWriteFailure(refusal, SCHEDULE_CREATE_FAILED), SCHEDULE_CREATE_FAILED)
        let offline = KnownOfflineError()
        XCTAssertFalse(passwordWriteOutcomeUnknown(offline))
        XCTAssertEqual(passwordWriteFailure(offline, SCHEDULE_CREATE_FAILED), OFFLINE_WRITE_MESSAGE)
        let expired = await runFormWrite(key: "stable-key", failure: SCHEDULE_CREATE_FAILED, deadline: 0.02) { _ in
            try await Task.sleep(nanoseconds: 1_000_000_000)
        }
        XCTAssertEqual(expired, UNCONFIRMED_WRITE_MESSAGE)
    }

    func testNextRunAccountDayAtUtcBoundary() {
        let oldZone = DateFormatPrefs.timeZone
        let oldStyle = DateFormatPrefs.dateStyle
        defer { DateFormatPrefs.timeZone = oldZone; DateFormatPrefs.dateStyle = oldStyle }
        DateFormatPrefs.timeZone = "Pacific/Honolulu"
        DateFormatPrefs.dateStyle = "ymd"
        XCTAssertEqual(isoMillis("2026-10-11T00:30:00Z").map { fmtDay($0) }, "2026-10-10")
    }

    @MainActor
    func testSubmitGuardAndMemoryOnlyNewState() {
        var submit = CreateSubmit()
        let key = submit.begin()
        XCTAssertNotNil(key)
        XCTAssertNil(submit.begin())
        submit.end(UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(submit.begin(), key)
        let state = ReportScheduleWrites()
        XCTAssertNil(state.password)
        XCTAssertFalse(state.passwordBusy)
    }

    private let scheduleJSON = #"{"id":"s1","template_id":"t1","member_id":"m1","template_name":"Report","recipient_email":"recipient@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01"}"#

    private func testRepo() -> DossierMDRepository {
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(),
            baseURL: { URL(string: "https://fixture.invalid/")! })
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    @MainActor
    private func settle(_ state: ReportScheduleWrites) async throws {
        let deadline = Date().addingTimeInterval(30)
        while state.createBusy {
            guard Date() < deadline else { XCTFail("Password write did not settle"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
    }

    @MainActor
    private func openCreate(_ state: ReportScheduleWrites, email: String = "recipient@example.test") {
        state.open(ReportTemplateOut(id: "t1", member_id: "m1", name: "Report", created_at: "2026-10-01"))
        state.email = email
    }

    @MainActor
    func testUnknownCreateRetryKeepsKeyAndNamesRecoveredRecipient() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state, email: "changed@example.test")
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertEqual(state.createError, KEYED_WRITE_UNKNOWN, "the canonical unknown-outcome copy")
        XCTAssertTrue(state.createOutcomeUnknown)
        XCTAssertTrue(state.createFieldsReadOnly)
        XCTAssertEqual(state.refresh, 1, "an unknown create re-reads schedules")
        state.cadence = "weekly"
        state.dismissCreate()
        XCTAssertEqual(state.refresh, 2, "closing an unknown create re-reads schedules")
        state.open(ReportTemplateOut(id: "t2", member_id: "m1", name: "Other", created_at: "2026-10-01"))
        XCTAssertFalse(state.createOutcomeUnknown)
        state.email = "other@example.test"
        state.dismissCreate()
        state.open(ReportTemplateOut(id: "t1", member_id: "m1", name: "Report", created_at: "2026-10-01"))
        XCTAssertEqual(state.email, "changed@example.test")
        XCTAssertEqual(state.cadence, "monthly", "an unknown create retains its first submitted cadence")
        XCTAssertTrue(state.createOutcomeUnknown)
        let retainedKey = state.submit.key
        state.email = "ignored-edit@example.test"
        state.cadence = "fortnightly"
        RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.notConnectedToInternet)) }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertEqual(state.createError, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(state.createOutcomeUnknown, "an offline replay cannot resolve the original unknown create")
        XCTAssertEqual(state.submit.key, retainedKey)
        XCTAssertEqual(state.email, "changed@example.test")
        XCTAssertEqual(state.cadence, "monthly")
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: answer) }
        state.create(repo, "f1")
        try await settle(state)
        let requests = RepoStubURLProtocol.requests(pathSuffix: "/report-schedules")
        XCTAssertEqual(requests.count, 3)
        XCTAssertNotNil(requests[0].request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual(requests[0].request.value(forHTTPHeaderField: "Idempotency-Key"), requests[1].request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual(requests[0].request.value(forHTTPHeaderField: "Idempotency-Key"), requests[2].request.value(forHTTPHeaderField: "Idempotency-Key"))
        let body = try JSONSerialization.jsonObject(with: XCTUnwrap(requests[2].body)) as! [String: Any]
        XCTAssertEqual(Set(body.keys), ["template_id", "recipient_email", "cadence"])
        let firstBody = try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(requests[0].body))
        for sent in requests.dropFirst() {
            XCTAssertEqual(try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(sent.body)), firstBody,
                "every unknown retry must replay the complete first submitted body")
        }
        XCTAssertNotNil(state.password?.password)
        XCTAssertEqual(state.password?.recipient, "recipient@example.test")
        XCTAssertEqual(state.password?.recoveredRecipient, true)
    }

    @MainActor
    func testRefusedUnknownCreateReplayUnlocksDraftAndKeepsKey() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        for status in [422, 400] {
            RepoStubURLProtocol.reset()
            let repo = testRepo(), state = ReportScheduleWrites()
            openCreate(state, email: " bad address@ ")
            state.cadence = "weekly"
            RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost)) }
            // A malformed body can only be frozen by an older build (no preflight then).
            let preflight = state.recipientPreflight
            state.recipientPreflight = { _ in nil }
            state.create(repo, "f1")
            try await settle(state)
            state.recipientPreflight = preflight
            XCTAssertTrue(state.createFieldsReadOnly)
            let key = state.submit.key
            state.dismissCreate()
            state.open(ReportTemplateOut(id: "t1", member_id: "m1", name: "Report", created_at: "2026-10-01"))
            RepoStubURLProtocol.respond { _ in .init(status: status, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertEqual(state.createError, SCHEDULE_CREATE_FAILED)
            XCTAssertFalse(state.createOutcomeUnknown)
            XCTAssertFalse(state.createFieldsReadOnly)
            XCTAssertEqual(state.email, "bad address@")
            XCTAssertEqual(state.cadence, "weekly")
            XCTAssertEqual(state.createAttemptKey, key, "a definite refusal keeps the draft key")
            state.dismissCreate()
            state.open(ReportTemplateOut(id: "t1", member_id: "m1", name: "Report", created_at: "2026-10-01"))
            XCTAssertFalse(state.createFieldsReadOnly)
            XCTAssertEqual(state.email, "bad address@")
            XCTAssertEqual(state.cadence, "weekly")
            state.email = "corrected@example.test"
            let answer = scheduleJSON.replacingOccurrences(of: "recipient@example.test", with: "corrected@example.test")
            RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: answer) }
            state.create(repo, "f1")
            try await settle(state)
            let requests = RepoStubURLProtocol.requests(pathSuffix: "/report-schedules")
            XCTAssertEqual(requests.count, 3)
            XCTAssertTrue(requests.allSatisfy { $0.request.value(forHTTPHeaderField: "Idempotency-Key") == key })
            let bodies = try requests.map { try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap($0.body)) }
            XCTAssertEqual(bodies[0], bodies[1])
            XCTAssertEqual(bodies[2], ReportScheduleCreate(template_id: "t1", recipient_email: "corrected@example.test", cadence: "weekly"))
            XCTAssertEqual(state.password?.recipient, "corrected@example.test")
        }
    }

    @MainActor
    func testNonJSONUnknownCreateReplayKeepsFieldsReadOnly() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state)
        state.cadence = "weekly"
        RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost)) }
        state.create(repo, "f1")
        try await settle(state)
        let key = state.submit.key
        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "text/html", body: "<html>Portal</html>") }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertTrue(state.createOutcomeUnknown)
        XCTAssertTrue(state.createFieldsReadOnly)
        XCTAssertEqual(state.email, "recipient@example.test")
        XCTAssertEqual(state.cadence, "weekly")
        XCTAssertEqual(state.submit.key, key)
        let requests = RepoStubURLProtocol.requests(pathSuffix: "/report-schedules")
        XCTAssertEqual(requests.count, 2)
        XCTAssertTrue(requests.allSatisfy { $0.request.value(forHTTPHeaderField: "Idempotency-Key") == key })
        XCTAssertEqual(try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(requests[0].body)),
            try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(requests[1].body)))
    }

    @MainActor
    func testQueuedCreateCannotDispatchAfterClearInTheSameActorTurn() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state)
        state.create(repo, "f1")
        let queued = try XCTUnwrap(state.writeTask)
        state.clear()
        await queued.value
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/report-schedules").isEmpty)
        XCTAssertNil(state.password)
    }

    @MainActor
    func testQueuedReplacementCannotDispatchAfterClearInTheSameActorTurn() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        let schedule = try JSONDecoder().decode(ReportScheduleOut.self, from: Data(scheduleJSON.utf8))
        state.replace(repo, "f1", schedule)
        let queued = try XCTUnwrap(state.writeTask)
        state.clear()
        await queued.value
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/report-schedules/s1").isEmpty)
        XCTAssertNil(state.password)
    }

    @MainActor
    func testNonJSONMissingOrConflictReplyCannotRetireTheFrozenCreateKey() async throws {
        for status in [404, 409] {
            RepoStubURLProtocol.reset()
            let repo = testRepo(), state = ReportScheduleWrites()
            openCreate(state)
            state.cadence = "weekly"
            RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            let key = state.submit.key
            RepoStubURLProtocol.respond { _ in .init(status: status, contentType: "text/html", body: "<html>Gateway</html>") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertTrue(state.createOutcomeUnknown)
            XCTAssertEqual(state.submit.key, key)
            state.dismissCreate()
            openCreate(state)
            XCTAssertEqual(state.submit.key, key)
            XCTAssertEqual(state.email, "recipient@example.test")
            XCTAssertEqual(state.cadence, "weekly")
        }
        RepoStubURLProtocol.reset()
    }

    @MainActor
    func testRateLimitedUnknownCreateReplayKeepsFieldsReadOnly() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state)
        state.cadence = "weekly"
        RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost)) }
        state.create(repo, "f1")
        try await settle(state)
        let key = state.submit.key
        RepoStubURLProtocol.respond { _ in .init(status: 429, contentType: "application/json", body: "{}") }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertTrue(state.createOutcomeUnknown)
        XCTAssertTrue(state.createFieldsReadOnly)
        XCTAssertEqual(state.email, "recipient@example.test")
        XCTAssertEqual(state.cadence, "weekly")
        XCTAssertEqual(state.submit.key, key)
        let requests = RepoStubURLProtocol.requests(pathSuffix: "/report-schedules")
        XCTAssertEqual(requests.count, 2)
        XCTAssertTrue(requests.allSatisfy { $0.request.value(forHTTPHeaderField: "Idempotency-Key") == key })
        XCTAssertEqual(try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(requests[0].body)),
            try JSONDecoder().decode(ReportScheduleCreate.self, from: XCTUnwrap(requests[1].body)))
    }

    @MainActor
    func testCreateKeysResetOnlyAfterResolutionOrMissingTemplate() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let repo = testRepo(), state = ReportScheduleWrites()
        for refusal in [404, 409] {
            openCreate(state)
            let key = state.submit.key
            RepoStubURLProtocol.respond { _ in .init(status: refusal, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertNotEqual(state.submit.key, key)
            XCTAssertFalse(state.createOutcomeUnknown)
            XCTAssertFalse(state.createFieldsReadOnly)
            state.dismissCreate()
            openCreate(state)
            XCTAssertNotEqual(state.submit.key, key)
            XCTAssertEqual(state.cadence, "monthly")
            state.dismissCreate()
        }
        openCreate(state)
        let key = state.submit.key
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: answer) }
        state.create(repo, "f1")
        try await settle(state)
        state.done()
        openCreate(state)
        XCTAssertNotEqual(state.submit.key, key, "success starts the next intentional create with a fresh key")
    }

    @MainActor
    func testKnownOfflineCreateKeepsDefiniteCopyWithoutUnknownRecovery() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        defer { RecoveryURLProtocol.reset(); OfflineState.shared.markOnline() }
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let state = ReportScheduleWrites()
        openCreate(state)
        // The real local gate, not a URLProtocol failure after dispatch.
        OfflineState.shared.markOffline(nil)
        state.create(fixture.repository, "f1")
        try await settle(state)
        XCTAssertEqual(state.createError, OFFLINE_WRITE_MESSAGE)
        XCTAssertFalse(state.createOutcomeUnknown)
        XCTAssertFalse(state.createFieldsReadOnly)
        XCTAssertEqual(state.refresh, 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/report-schedules"), 0)
    }

    @MainActor
    func testTransportOfflineCreateKeepsUnknownRecoveryAndFrozenFields() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        defer { RecoveryURLProtocol.reset(); OfflineState.shared.markOnline() }
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let state = ReportScheduleWrites()
        openCreate(state)
        RecoveryURLProtocol.route("/report-schedules", .init(failure: .notConnectedToInternet))
        state.create(fixture.repository, "f1")
        try await settle(state)
        XCTAssertEqual(state.createError, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(state.createOutcomeUnknown)
        XCTAssertTrue(state.createFieldsReadOnly)
        XCTAssertEqual(state.refresh, 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/report-schedules"), 1)
    }

    func testRetryNotesAndPasswordDialogKeepOneIdentity() throws {
        XCTAssertEqual(SCHEDULE_CREATE_RETRY_NOTE, "Press Schedule again to finish — it won't create a second schedule, and you'll see its password.")
        XCTAssertEqual(SCHEDULE_PASSWORD_RETRY_NOTE, "Press New password again — the password you see next is the one that works.")
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/ReportsScreen.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        XCTAssertFalse(source.contains(".id(password.password)"))
        XCTAssertTrue(source.contains(".onChange(of: password) { _, _ in copied = false }"))
        XCTAssertTrue(source.contains("WriteErrorText(message: scheduleRecoveredRecipient(result.recipient))"))
        XCTAssertTrue(source.contains("reportSchedulePaused(s.active, s.password_set) ? \" · paused\""))
        // A known status gets its plain sentence (outward-sharing copy or a policy refusal); any
        // other status is shown verbatim.
        XCTAssertTrue(source.contains("} else if let status = s.last_status, !status.isEmpty {"), "server status is no longer shown")
        XCTAssertTrue(source.contains("?? policyDeniedMessage(status) ?? status)"), "server status is shown verbatim")
        XCTAssertFalse(source.contains("Set a password to resume sending this schedule."), "the client does not invent or suppress server status")
        XCTAssertTrue(source.contains(".disabled(writes.createFieldsReadOnly)"))
    }

    func testOnlyExplicitPasswordAbsencePausesAnActiveSchedule() {
        XCTAssertFalse(reportSchedulePaused(true, nil), "an older server omitted the flag; its password state is unknown")
        XCTAssertFalse(reportSchedulePaused(true, true))
        XCTAssertTrue(reportSchedulePaused(true, false))
        for flag: Bool? in [nil, true, false] { XCTAssertTrue(reportSchedulePaused(false, flag)) }
    }

    @MainActor
    func testDefiniteFirstRefusalAllowsCorrectionsAndUnknownDropDiscardsSnapshot() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let repo = testRepo(), state = ReportScheduleWrites()
        for refusal in [404, 409] {
            openCreate(state)
            state.cadence = "weekly"
            RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertFalse(state.createFieldsReadOnly)
            state.email = "corrected@example.test"
            state.cadence = "fortnightly"
            RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertTrue(state.createFieldsReadOnly)
            let key = state.submit.key
            RepoStubURLProtocol.respond { _ in .init(status: refusal, contentType: "application/json", body: "{}") }
            state.create(repo, "f1")
            try await settle(state)
            XCTAssertFalse(state.createFieldsReadOnly)
            XCTAssertNotEqual(state.submit.key, key)
            state.dismissCreate()
            state.open(ReportTemplateOut(id: "t1", member_id: "m1", name: "Report", created_at: "2026-10-01"))
            XCTAssertEqual(state.email, "", "a dropped snapshot must not be restored when reopened")
            XCTAssertEqual(state.cadence, "monthly")
            XCTAssertNotEqual(state.submit.key, key)
            state.dismissCreate()
        }
    }

    @MainActor
    func testFirstCreateHasNoRecoveryWarningAndRefusedKeysShowNoPassword() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state, email: "different@example.test")
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: answer) }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertEqual(state.password?.recoveredRecipient, false)
        state.done()
        openCreate(state)
        // The schedule exists, but the server refused its keys: no password works, so none is shown.
        RepoStubURLProtocol.respond { request in
            request.httpMethod == "PATCH"
                ? .init(status: 422, contentType: "application/json", body: "{}")
                : .init(status: 201, contentType: "application/json", body: answer)
        }
        state.create(repo, "f1")
        try await settle(state)
        XCTAssertEqual(state.needsNewPassword, ["s1"])
        XCTAssertNil(state.password)
        XCTAssertNil(state.template)
        XCTAssertEqual(state.refresh, 2)
    }

    /// The schedule exists before its password does: the form stays locked until its keys are
    /// bound, so a second tap never creates a second schedule.
    @MainActor
    func testTheCreateFormStaysLockedWhileTheKeysAreBound() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        openCreate(state)
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { request in
            .init(status: 200, contentType: "application/json", body: answer, delay: request.httpMethod == "PATCH" ? 0.5 : 0)
        }
        state.create(repo, "f1")
        let deadline = Date().addingTimeInterval(30)
        while !state.sealingKeys, Date() < deadline { try await Task.sleep(nanoseconds: 1_000_000) }
        XCTAssertTrue(state.sealingKeys)
        XCTAssertTrue(state.passwordBusy)
        XCTAssertTrue(state.createFieldsReadOnly)
        state.create(repo, "f1")
        state.dismissCreate()
        XCTAssertNotNil(state.template, "the sheet can't close before the password is shown")
        try await settle(state)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/report-schedules", method: "POST").count, 1)
        XCTAssertNotNil(state.password?.password)
        XCTAssertNil(state.template)
    }

    @MainActor
    func testReplacementBlocksConcurrentWritesAndRetainsPasswordUntilDone() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        let schedule = try JSONDecoder().decode(ReportScheduleOut.self, from: Data(scheduleJSON.utf8))
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: answer, delay: 0.1) }
        state.replace(repo, "f1", schedule)
        XCTAssertTrue(state.passwordBusy)
        state.replace(repo, "f1", schedule)
        try await settle(state)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/report-schedules/s1", method: "PATCH").count, 1)
        XCTAssertNotNil(state.password?.password)
        XCTAssertEqual(state.password?.recipient, schedule.recipient_email)
        state.replace(repo, "f1", schedule)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/report-schedules/s1", method: "PATCH").count, 1)
        state.done()
        XCTAssertFalse(state.passwordBusy)
    }

    @MainActor
    func testSessionClearDiscardsLatePassword() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        try storeTestFamilyKeys("f1")
        let repo = testRepo(), state = ReportScheduleWrites()
        let schedule = try JSONDecoder().decode(ReportScheduleOut.self, from: Data(scheduleJSON.utf8))
        let answer = scheduleJSON
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: answer, delay: 0.1) }
        state.replace(repo, "f1", schedule)
        let pending = try XCTUnwrap(state.writeTask)
        state.clear()
        await pending.value
        XCTAssertNil(state.password)
        XCTAssertFalse(state.passwordBusy)
        XCTAssertEqual(state.refresh, 0)
    }

}
