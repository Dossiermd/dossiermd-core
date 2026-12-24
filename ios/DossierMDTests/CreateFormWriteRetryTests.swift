import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// TWIN: Android CreateFormWriteRetryTest / web CreateFormWriteRetry.test.tsx.
final class CreateFormWriteRetryTests: XCTestCase {
    struct SentWrite: Equatable { let key: String; let path: String; let body: Data }
    @MainActor struct CreateRetryCase {
        let id: String
        let group: String
        let mount: () async throws -> Void
        let fill: () async throws -> Void
        let submit: () async throws -> Void
        let retry: () async throws -> Void
        let wire: () -> [SentWrite]
        let savedCount: () -> Int
        let lossAfterCommit: () -> Void
        let assertFieldsLocked: () -> Void
        let changeLiveContext: () -> Void
        let assertRecoveryVisible: () -> Void
        var submitRaw: () async throws -> Void = {}
        var failNext: (Int) -> Void = { _ in }
        var releaseResponse: () -> Void = {}
        /// Shows another person in the host (a person switch), where the editor supports it.
        var switchPerson: (String) -> Void = { _ in }
    }
    private final class CommittedRows: @unchecked Sendable {
        private let lock = NSLock()
        private var rows = Set<String>()
        private var unexpected: [String] = []
        private var lose = false
        func lossAfterCommit() { lock.lock(); defer { lock.unlock() }; lose = true }
        func commit(_ key: String?) -> Bool {
            lock.lock(); defer { lock.unlock() }
            rows.insert(key ?? UUID().uuidString)
            let result = lose; lose = false; return result
        }
        var count: Int { lock.lock(); defer { lock.unlock() }; return rows.count }
        func unmatched(_ request: URLRequest) {
            lock.lock(); defer { lock.unlock() }
            unexpected.append("\(request.httpMethod ?? "?") \(request.url?.path ?? "?")")
        }
        var unmatchedRequests: [String] { lock.lock(); defer { lock.unlock() }; return unexpected }
    }
    @MainActor private final class Defaults: ObservableObject {
        @Published var metric = "weight"
        @Published var memberId = "m"
        var completed = 0
    }
    private struct Editor: View {
        let repo: DossierMDRepository
        @ObservedObject var defaults: Defaults
        var body: some View {
            AddMeasurementDialog(memberId: defaults.memberId, onDismiss: {},
                onSave: { _ in XCTFail("The real keyed repository path must send") }, defaultMetric: defaults.metric,
                repo: repo, familyId: "family-1", userId: "user-1", onCreated: { defaults.completed += 1 })
        }
    }
    private static let measurementIds = [
        // One closure-valued sender (dispatch) for Save and Retry: one rendered case.
        "ios:ios/DossierMD/Screens/PersonScreen.swift:AddMeasurementDialog:submitMeasurement:2",
    ]
    @MainActor private func measurementCase(id: String, window: UIWindow, repo: DossierMDRepository) -> CreateRetryCase {
        let defaults = Defaults(), rows = CommittedRows()
        let host = UIHostingController(rootView: Editor(repo: repo, defaults: defaults))
        let reads = CreateRetryFixtures.baseReads
        var field: UITextField?
        return CreateRetryCase(
            id: id,
            group: "tracking",
            mount: {
                RepoStubURLProtocol.respond { request in
                    if request.httpMethod == "POST", request.url?.path.hasSuffix("/measurements") == true {
                        let lost = rows.commit(request.value(forHTTPHeaderField: "Idempotency-Key"))
                        return .init(status: 200, contentType: "application/json",
                            body: #"{"id":"saved-1","idempotent_replay":true}"#,
                            error: lost ? URLError(.networkConnectionLost) : nil)
                    }
                    if request.httpMethod == "GET", let path = request.url?.path,
                       let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                        return .init(status: 200, contentType: "application/json", body: body)
                    }
                    rows.unmatched(request)
                    return .init(status: 404, contentType: "application/json", body: #"{"detail":"No measurement fixture for this request"}"#)
                }
                window.rootViewController = host; window.makeKeyAndVisible()
                try await self.waitFor { self.descendant(host.view, UITextField.self) != nil }
                field = self.descendant(host.view, UITextField.self)
            },
            fill: {
                let input = try XCTUnwrap(field)
                input.becomeFirstResponder(); UIPasteboard.general.string = "72.5"; input.paste(nil); input.resignFirstResponder()
            },
            submit: {
                try await self.activate("Save", in: host.view)
                try await self.waitFor { rows.count == 1 }
                XCTAssertEqual(rows.unmatchedRequests, [])
                try await self.waitFor { self.accessible(host.view).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
            },
            retry: {
                try await self.activate("Retry", in: host.view)
                try await self.waitFor { defaults.completed == 1 }
            },
            wire: {
                RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").map {
                    SentWrite(key: $0.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "",
                        path: $0.request.url?.path ?? "", body: $0.body ?? Data())
                }
            },
            savedCount: { rows.count }, lossAfterCommit: { rows.lossAfterCommit() },
            assertFieldsLocked: { XCTAssertEqual(field?.text, "72.5"); XCTAssertEqual(field?.isEnabled, false) },
            changeLiveContext: { defaults.metric = "height" },
            assertRecoveryVisible: {
                let elements = self.accessible(host.view)
                XCTAssertEqual(elements.filter { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN }.count, 1)
                let retry = elements.filter { $0.accessibilityLabel == "Retry" }
                XCTAssertEqual(retry.count, 1); XCTAssertFalse(retry.first?.accessibilityTraits.contains(.notEnabled) ?? true)
            }, switchPerson: { defaults.memberId = $0 })
    }
    /// Rendered: a person switch hides the unresolved reading (another
    /// person's form is fresh), and returning restores the SAME attempt — the form reseeded from it,
    /// locked, Retry visible — whose Retry resends the identical key and bytes.
    /// TWIN: Android CreateFormMemoryTest aPersonSwitchHidesAndReturnRestoresTheSameAttempt.
    @MainActor func testAPersonSwitchHidesTheReadingAndReturnRestoresTheSameAttempt() async throws {
        // A slow simulator can take over a minute here.
        executionTimeAllowance = 300
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            let first = site.wire()
            site.switchPerson("m2")
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            XCTAssertEqual(self.descendant(window, UITextField.self)?.text ?? "", "", "another person never sees the attempt")
            site.switchPerson("m")
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            XCTAssertEqual(self.descendant(window, UITextField.self)?.text, "72.5", "the form reseeds from the retained attempt")
            site.assertRecoveryVisible()
            XCTAssertEqual(site.wire(), first, "Switching person must not send or retire the attempt")
            try await site.retry()
            XCTAssertEqual(site.wire().count, 2); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in self.measurementCase(id: Self.measurementIds[0], window: window, repo: repo) }
    }
    /// Seam: the tip re-keys `RegimenScreenContent` per person, so a "Log earlier" dialog
    /// reopened after a person switch and return must read its day and time from the RETAINED
    /// snapshot — exactly what Retry sends — never today/now.
    @MainActor func testLogEarlierReopensOnTheSentDayAndTimeAfterAPersonSwitch() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/Screens/SupplementsScreen.swift:RegimenScreenContent:logSupplementIntake:2") })
        spec.view = { AnyView(SupplementsSwitchHost(context: $0)) }
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            let first = site.wire()
            let sent = try XCTUnwrap(first.first)
            let draft = try XCTUnwrap(logEarlierDraft(JSONDecoder().decode(SupplementIntakeCreate.self, from: sent.body)))
            try await self.activate("Cancel", in: window)
            try await self.activate("Leave form", in: window)
            // The left sheet must be gone first: its Retry would otherwise pass for the reopened one.
            try await self.waitFor { window.rootViewController?.presentedViewController == nil }
            try await self.activate("Switch person", in: window)
            try await self.activate("Return to person", in: window)
            try await self.activate("Earlier…", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            let date = self.accessible(window).first { $0.accessibilityLabel == "Date" && $0.accessibilityTraits.contains(.button) }
            let time = self.accessible(window).first { $0.accessibilityLabel == "Time" && $0.accessibilityTraits.contains(.button) }
            XCTAssertEqual(date?.accessibilityValue, fmtDate(draft.date), "the reopened dialog shows the sent day")
            XCTAssertEqual(time?.accessibilityValue, fmtTime(draft.time), "the reopened dialog shows the sent time")
            XCTAssertEqual(site.wire(), first, "switching and reopening must not send")
            try await site.retry()
            XCTAssertEqual(site.wire().count, 2); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }
    /// Re-keys the real SupplementsScreen per person, the way the active-person switcher does.
    private struct SupplementsSwitchHost: View {
        let context: CreateRetryFixtures.Context
        @State private var memberId = "m"
        var body: some View {
            VStack {
                Button("Switch person") { memberId = "m2" }
                Button("Return to person") { memberId = "m" }
                SupplementsScreen(vm: context.vm, session: context.session, kind: "supplement", preselectMemberId: memberId)
            }
        }
    }
    /// The inverse of `isoAtLocal`, in the account zone: the sent day and wall clock come back.
    @MainActor func testLogEarlierDraftReadsBackTheSentDayAndClock() throws {
        let body = SupplementIntakeCreate(taken_on: "2026-10-15", taken_at: isoAtLocal("2026-10-15", "09:05"))
        XCTAssertEqual(logEarlierDraft(body), LogEarlierDraft(date: "2026-10-15", time: "09:05"))
        XCTAssertNil(logEarlierDraft(SupplementIntakeCreate(taken_on: "2026-10-15")))
        XCTAssertNil(logEarlierDraft(nil as WriteSnapshot?))
    }
    /// The quick-add sheet reaches the same keyed dose send
    /// (DoseLogState.deferDose) as the checklist, so it shares the registry's deferDose id; its
    /// rendered lost-answer → Retry journey is pinned here through the real QuickDoseSheet.
    /// TWIN: Android CreateFormWriteRetryTest quickDose case.
    @MainActor func testQuickDoseSheetRecoversTheCommittedOriginal() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/UI/DoseLogState.swift:deferDose:logSupplementIntake:2") })
        spec.prepare = [.tap("Fixture supplement")]
        spec.fill = [.text("Dose", "2 tablets")]
        spec.view = { AnyView(QuickDoseSheet(repo: $0.repo, session: $0.session, defaultMemberId: "m", onDismiss: {}, onAddNew: { _, _ in })) }
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            // The sheet hands the frozen body to the checklist's sender and clears its form at
            // once: the held attempt and its Retry live in the undo bar, not in editable fields.
            XCTAssertFalse(self.accessible(window).contains { ($0 as? UITextField)?.placeholder == "Dose" })
            let first = site.wire()
            try await self.activate("Retry", in: window)
            try await self.waitFor { site.wire().count == 2 }
            site.releaseResponse()
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            XCTAssertEqual(site.wire().first, first.first); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }
    @MainActor func testPeopleRecoversTheCommittedOriginal() async throws { try await run("people") }
    // Twin: Android recordPrivacyRetry and web AddRecordDialog's privacy matrix.
    @MainActor func testRecordRetryPreservesPrivacy() async throws {
        for privacy in [nil, false, true] as [Bool?] {
            var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/records" })
            let usagePath = "/families/family-1/usage"
            if let privacy {
                var usage = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(CreateRetryFixtures.baseReads[usagePath]!.utf8)) as? [String: Any])
                usage["default_private"] = privacy
                spec.reads[usagePath] = String(decoding: try JSONSerialization.data(withJSONObject: usage), as: UTF8.self)
            } else {
                // A failed default read leaves privacy unset; the create still inherits.
                spec.reads[usagePath] = "null"
            }
            try await runCase(journey: { window, _, site in
                if privacy != nil {
                    try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == "Uses the family privacy default." } }
                }
                site.lossAfterCommit(); try await site.submit(); site.assertFieldsLocked()
                let first = try XCTUnwrap(site.wire().first)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: first.body) as? [String: Any])
                // An untouched "off" is left to the server, which applies the default as it is by then.
                XCTAssertEqual(body["exclude_from_processing"] as? Bool, privacy == true ? true : nil)
                site.changeLiveContext(); try await site.retry()
                XCTAssertEqual(site.wire(), [first, first]); XCTAssertEqual(site.savedCount(), 1)
            }) { window, repo in
                CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo)
            }
        }
    }
    /// A new treatment follows the family's "Private by default"; an "off" nobody chose is left out, so
    /// the server applies the setting as it is at save time.
    /// TWIN: Android TreatmentActionRetryTest / web TreatmentsPage.privacy.test.tsx.
    @MainActor func testANewTreatmentFollowsTheFamilyPrivacyDefault() async throws {
        // The session's default, whether the person flips the toggle, and what is sent.
        for (family, flips, sent) in [(true, false, true), (nil, false, true), (false, false, nil), (true, true, false)] as [(Bool?, Bool, Bool?)] {
            var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/treatment-cycles" })
            if flips { spec.fill += [.toggle("Keep private")] }
            spec.view = { context in
                let session = context.session
                let usage = family.map { try! JSONDecoder().decode(UsageOut.self, from: Data("{\"default_private\":\($0)}".utf8)) }
                return AnyView(TreatmentScreen(repo: context.repo, session: Session(me: session.me,
                    activeFamilyId: session.activeFamilyId, selfMemberId: session.selfMemberId,
                    featureFlags: session.featureFlags, role: session.role, usage: usage,
                    flagResolution: session.flagResolution)))
            }
            try await runCase(journey: { _, _, site in
                site.lossAfterCommit(); try await site.submit()
                let first = try XCTUnwrap(site.wire().first)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: first.body) as? [String: Any])
                XCTAssertEqual(body["exclude_from_processing"] as? Bool, sent, "family default \(String(describing: family)), flipped \(flips)")
                try await site.retry()
                XCTAssertEqual(site.wire(), [first, first])
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
    }
    /// A new pregnancy follows the family's "Private by default"; an "off" nobody chose is left out, so
    /// the server applies the setting as it is at save time.
    /// TWIN: Android PregnancyActionRetryTest / web PregnancyPage.test.tsx.
    @MainActor func testANewPregnancyFollowsTheFamilyPrivacyDefault() async throws {
        // The session's default, whether the person flips the toggle, and what is sent.
        for (family, flips, sent) in [(true, false, true), (nil, false, true), (false, false, nil), (true, true, false)] as [(Bool?, Bool, Bool?)] {
            var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/pregnancies" })
            if flips { spec.fill += [.toggle("Keep private")] }
            spec.view = { context in
                let session = context.session
                let usage = family.map { try! JSONDecoder().decode(UsageOut.self, from: Data("{\"default_private\":\($0)}".utf8)) }
                return AnyView(PregnancyScreen(repo: context.repo, session: Session(me: session.me,
                    activeFamilyId: session.activeFamilyId, selfMemberId: session.selfMemberId,
                    featureFlags: session.featureFlags, role: session.role, usage: usage,
                    flagResolution: session.flagResolution), preselectMemberId: "m"))
            }
            try await runCase(journey: { _, _, site in
                site.lossAfterCommit(); try await site.submit()
                let first = try XCTUnwrap(site.wire().first)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: first.body) as? [String: Any])
                XCTAssertEqual(body["exclude_from_processing"] as? Bool, sent, "family default \(String(describing: family)), flipped \(flips)")
                try await site.retry()
                XCTAssertEqual(site.wire(), [first, first])
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
    }
    @MainActor func testClinicalRecoversTheCommittedOriginal() async throws { try await run("clinical") }
    @MainActor func testClinicalGeneticsKeepsPrivateSubjectOnRetry() async throws {
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios/genetics-create") })
        try await runCase(journey: { _, _, site in
            site.lossAfterCommit(); try await site.submit(); site.assertFieldsLocked(); site.assertRecoveryVisible()
            site.changeLiveContext(); try await site.retry()
            let sent = site.wire()
            XCTAssertEqual(sent.count, 2); XCTAssertEqual(sent.first, sent.last)
            let last = try XCTUnwrap(sent.last)
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: last.body) as? [String: Any])
            XCTAssertEqual(body["exclude_from_processing"] as? Bool, true)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }
    private static let clinicalEndpoints: Set<String> = [
        "/care-providers", "/genetic-variants", "/lab-panels", "/treatment-cycles", "/members/m/hubs",
        "/insurance-policies", "/insurance-claims", "/medical-expenses", "/immunizations",
        "/assessments", "/pregnancies", "/measurement-annotations",
    ]
    /// A refusal the person can correct is on screen, without a Retry of the refused body.
    @MainActor private func refusedForCorrection(_ message: String, in window: UIWindow) async throws {
        try await waitFor { self.accessible(window).contains { ($0.accessibilityLabel ?? "").contains(message) } }
        XCTAssertFalse(accessible(window).contains { $0.accessibilityLabel == "Retry" }, "Retry would resend the refused body")
    }
    @MainActor func testClinicalRefusalsPreserveDraftAndLogin() async throws {
        executionTimeAllowance = Self.groupAllowance
        for spec in CreateRetryFixtures.specs where Self.clinicalEndpoints.contains(spec.endpoint) && spec.initialRejections == 0 {
            for status in [403, 404, 409, 422, 429, 503] {
                try await runCase(journey: { window, repo, site in
                    let owner = repo.tokens.refreshOwner()
                    site.failNext(status); try await site.submitRaw()
                    try await self.waitFor { site.wire().count == 1 }
                    // A travel vaccine is one tap with nothing to correct, so its Retry stays.
                    let correctable = status == 422 && !spec.ids[0].contains("TravelScreen")
                    if correctable { try await self.refusedForCorrection("Fixture definite refusal", in: window) }
                    else { try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == (status == 404 || status == 409 ? "Start a new entry" : "Retry") } } }
                    XCTAssertEqual(site.savedCount(), 0, spec.endpoint)
                    XCTAssertEqual(repo.tokens.refreshOwner(), owner, "A resource refusal must not clear the session")
                    if status == 404 || status == 409 {
                        XCTAssertFalse(self.accessible(window).contains { $0.accessibilityLabel == "Retry" })
                        try await self.activate("Start a new entry", in: window)
                        try await self.activate("Start new entry", in: window)
                        XCTAssertEqual(site.wire().count, 1, "Review never sends a replacement")
                    } else if correctable {
                        // The form's own button sends it again, under the same key.
                        try await site.submitRaw()
                        defer { site.releaseResponse() }
                        try await self.waitFor { site.savedCount() == 1 }
                        XCTAssertEqual(site.wire().first?.key, site.wire().last?.key)
                    } else {
                        try await site.retry()
                        XCTAssertEqual(site.wire().first, site.wire().last)
                        XCTAssertEqual(site.savedCount(), 1)
                    }
                }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
            }
        }
    }
    @MainActor func testClinicalFirstValidationCanCorrectTheSameAttempt() async throws {
        var endpoints = Set<String>()
        for spec in CreateRetryFixtures.specs where Self.clinicalEndpoints.contains(spec.endpoint) && spec.initialRejections == 0 {
            guard !endpoints.contains(spec.endpoint), let edit = spec.fill.first(where: { if case .text = $0 { return true }; return false }) else { continue }
            endpoints.insert(spec.endpoint)
            try await runCase(journey: { window, _, site in
                site.failNext(422); try await site.submitRaw()
                try await self.refusedForCorrection("Fixture definite refusal", in: window)
                if case let .text(label, value) = edit {
                    let corrected = Double(value) == nil ? value + " corrected" : "4"
                    try await CreateRetryFixtures.perform([.text(label, corrected)], in: window)
                }
                try await site.submitRaw()
                defer { site.releaseResponse() }
                try await self.waitFor { site.wire().count == 2 }
                XCTAssertEqual(site.wire().first?.key, site.wire().last?.key)
                XCTAssertNotEqual(site.wire().first?.body, site.wire().last?.body)
                XCTAssertEqual(site.savedCount(), 1)
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
        XCTAssertEqual(endpoints, Self.clinicalEndpoints)
    }
    @MainActor func testClinicalUnknownThenValidationRemainsLocked() async throws {
        for spec in CreateRetryFixtures.specs where Self.clinicalEndpoints.contains(spec.endpoint) && spec.initialRejections == 0 {
            try await runCase(journey: { window, _, site in
                site.lossAfterCommit(); try await site.submit(); site.failNext(422)
                try await self.activate("Retry", in: window)
                try await self.waitFor { site.wire().count == 2 }
                try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
                site.assertFieldsLocked(); site.assertRecoveryVisible()
                XCTAssertEqual(site.wire().first, site.wire().last); XCTAssertEqual(site.savedCount(), 1)
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
    }
    @MainActor func testClinicalProviderSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/CareTeamScreen.swift:CareTeamScreen:createCareProvider:1", launcher: "Add provider")
    }
    @MainActor func testClinicalGeneticsSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios/genetics-create", launcher: "Add variant")
    }
    @MainActor func testClinicalLabSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/LabsScreen.swift:LabsScreen:createLabPanel:1", launcher: "Add lab panel")
    }
    // TWIN: Android TreatmentActionRetryTest / web ClinicalFormWriteRetry control-lock cases.
    @MainActor func testClinicalClaimLocksAmountsDatesAndSelectorsAfterResponseLoss() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/insurance-claims" })
        spec.fill += [.text("Billed (optional)", "6.2"), .date("Service date (optional)"), .tap("Approved")]
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            site.assertFieldsLocked()
            let editor = try XCTUnwrap(window.rootViewController?.presentedViewController?.view)
            for label in ["Approved", "Denied", "Whole family", "Add claim"] {
                let control = try XCTUnwrap(self.accessible(editor).first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) })
                XCTAssertTrue(control.accessibilityTraits.contains(.notEnabled), label)
            }
            let first = try XCTUnwrap(site.wire().first)
            try await site.retry()
            XCTAssertEqual(site.wire().last, first)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    @MainActor func testClinicalClaimCannotCancelWhileTheResponseIsPending() async throws {
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/insurance-claims" })
        try await runCase(journey: { window, _, site in
            defer { site.releaseResponse() }
            try await site.submitRaw()
            try await self.waitFor { site.wire().count == 1 }
            let editor = try XCTUnwrap(window.rootViewController?.presentedViewController?.view)
            let cancel = try XCTUnwrap(self.accessible(editor).first { $0.accessibilityLabel == "Cancel" && $0.accessibilityTraits.contains(.button) })
            XCTAssertTrue(cancel.accessibilityTraits.contains(.notEnabled))
            site.assertFieldsLocked()
            site.releaseResponse()
            try await self.waitFor { window.rootViewController?.presentedViewController == nil }
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    // TWIN: Android clinical*CreateSurvivesEdit / web InsurancePage tab-retention tests.
    @MainActor func testClinicalCreatesSurviveEditingAnotherRow() async throws {
        let cases: [(String, String, String)] = [
            ("/care-providers", "Add provider", "Edit Dr Fixture"),
            ("/genetic-variants", "Add variant", "Edit BRCA1"),
            ("/treatment-cycles", "Add treatment", "Edit Fixture regimen"),
            ("/insurance-policies", "Add policy", "Edit Fixture insurer"),
            ("/insurance-claims", "Add claim", "Edit claim"),
            ("/medical-expenses", "Add expense", "Edit expense"),
        ]
        for (endpoint, launcher, edit) in cases {
            var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == endpoint })
            spec.reads["/families/family-1" + endpoint] = "[" + spec.response.replacingOccurrences(of: #""id":"saved-1""#, with: #""id":"existing""#) + "]"
            try await runCase(journey: { window, _, site in
                site.lossAfterCommit(); try await site.submit()
                let first = site.wire()
                try await self.activate("Cancel", in: window)
                try await self.activate("Leave form", in: window)
                try await self.waitFor { window.rootViewController?.presentedViewController == nil }
                try await self.activate(edit, in: window)
                try await self.activate("Cancel", in: window)
                try await self.waitFor { window.rootViewController?.presentedViewController == nil }
                if endpoint.contains("insurance") || endpoint == "/medical-expenses" {
                    try await self.activate("Overview", in: window)
                    let tab = endpoint == "/insurance-policies" ? "Policies" : endpoint == "/insurance-claims" ? "Claims" : "Expenses"
                    try await self.activate(tab, in: window)
                }
                try await self.activate(launcher, in: window)
                try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
                site.assertFieldsLocked(); site.assertRecoveryVisible()
                XCTAssertEqual(site.wire(), first)
                try await site.retry()
                XCTAssertEqual(site.wire().first, site.wire().last)
                XCTAssertEqual(site.savedCount(), 1)
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
    }

    @MainActor func testClinicalLockedSheetsRemainScrollableAndAnnounceOneError() async throws {
        executionTimeAllowance = Self.groupAllowance
        for endpoint in ["/care-providers", "/genetic-variants", "/treatment-cycles", "/insurance-claims", "/lab-panels", "/assessments", "/members/m/hubs"] {
            let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == endpoint })
            try await stage(endpoint) { try await self.runCase(journey: { window, _, site in
                // Shorter than every editor's content (the hub editor's fits in 300 pt).
                window.frame.size.height = 240
                window.layoutIfNeeded()
                site.lossAfterCommit(); try await site.submit()
                site.assertRecoveryVisible()
                // The topmost sheet: an editor can be presented over another presentation.
                func root() -> UIView {
                    var controller = window.rootViewController!
                    while let next = controller.presentedViewController { controller = next }
                    return controller.view
                }
                func scrolls(_ view: UIView) -> [UIScrollView] {
                    (view as? UIScrollView).map { [$0] } ?? view.subviews.flatMap(scrolls)
                }
                // A presented sheet lays out at the shorter window on its next pass, not at once. An
                // editor hosted as the window's own root follows the window only when told to.
                window.rootViewController?.view.frame = window.bounds
                do {
                    try await self.waitFor { root().layoutIfNeeded(); return scrolls(root()).contains { $0.contentSize.height > $0.bounds.height } }
                } catch {
                    XCTFail("\(endpoint): nothing scrolls at a 240 pt window. Scroll views: \(scrolls(root()).map { "\(type(of: $0)) content \($0.contentSize.height) in \($0.bounds.height)" })")
                    throw error
                }
                let scroll = try XCTUnwrap(scrolls(root()).first { $0.contentSize.height > $0.bounds.height })
                XCTAssertTrue(scroll.isScrollEnabled, endpoint)
                var ancestor: UIView? = scroll
                while let view = ancestor { XCTAssertTrue(view.isUserInteractionEnabled, endpoint); ancestor = view.superview }
                XCTAssertEqual(self.accessible(window).filter { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN }.count, 1)
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) } }
        }
    }

    @MainActor func testClinicalAssessmentHelpRemainsEnabledDuringSaveAndRecovery() async throws {
        // A slow simulator can take over a minute here.
        executionTimeAllowance = 300
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/assessments" })
        let path = "/families/family-1/questionnaire-catalog"
        var catalog = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(try XCTUnwrap(spec.reads[path]).utf8)) as? [String: Any])
        var definitions = try XCTUnwrap(catalog["questionnaires"] as? [[String: Any]])
        definitions[0]["item_flags"] = [["question_id": "q1", "min_value": 1, "label": "Fixture help flag", "advice": "Reach out for help", "severity": "severe", "crisis": true]]
        catalog["questionnaires"] = definitions
        spec.reads[path] = String(decoding: try JSONSerialization.data(withJSONObject: catalog), as: UTF8.self)
        for failure in [0, -1, 403] {
            try await runCase(journey: { window, _, site in
                defer { site.releaseResponse() }
                @MainActor func assertHelp() throws {
                    let help = try XCTUnwrap(self.accessible(window).first { $0.accessibilityLabel == "Find a helpline near you" })
                    XCTAssertFalse(help.accessibilityTraits.contains(.notEnabled))
                }
                try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Find a helpline near you" } }
                if failure == -1 { site.lossAfterCommit() }
                if failure > 0 { site.failNext(failure) }
                try await site.submitRaw()
                try await self.waitFor { site.wire().count == 1 }
                if failure == 0 {
                    try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Saving…" } }
                } else {
                    try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
                }
                try assertHelp()
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
        }
    }

    private struct HiddenHubHost: View {
        let context: CreateRetryFixtures.Context
        @State private var open = false
        var body: some View {
            Button("Open hub") { open = true }
                .background {
                    NewHubDialog(repo: context.repo, familyId: "family-1", memberId: "m", isPresented: $open,
                        onDismiss: { open = false }, onCreated: { _ in })
                }
        }
    }
    @MainActor func testClinicalHiddenHubDoesNotReadOptionsUntilOpened() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/members/m/hubs" })
        spec.fill = []; spec.view = { AnyView(HiddenHubHost(context: $0)) }
        try await runCase(journey: { window, _, _ in
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Open hub" } }
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/records", method: "GET").isEmpty)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/hub-templates", method: "GET").isEmpty)
            try await self.activate("Open hub", in: window)
            // The dialog sends both reads at once, in either order.
            try await self.waitFor {
                ["/records", "/hub-templates"].allSatisfy { !RepoStubURLProtocol.requests(pathSuffix: $0, method: "GET").isEmpty }
            }
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/hub-templates", method: "GET").count, 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }
    // TWIN: Android HubCreateRetryTest / web NewHubDialog availability-recheck journeys.
    @MainActor func testClinicalHubRetrySurvivesAvailabilityError() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.endpoint == "/members/m/hubs" })
        var context: CreateRetryFixtures.Context?
        spec.view = { c in
            context = c
            return AnyView(NewHubDialog(repo: c.repo, familyId: "family-1", memberId: "m",
                onDismiss: {}, onCreated: { _ in c.saved() })
                .environment(\.currentFeatureSession, { c.session }))
        }
        try await runCase(journey: { _, _, site in
            site.lossAfterCommit(); try await site.submit()
            let original = site.wire().first
            let owner = try XCTUnwrap(context)
            owner.session.featureFlagsError = true
            await Task.yield()
            site.assertFieldsLocked(); site.assertRecoveryVisible()
            XCTAssertEqual(site.wire().count, 1)
            try await site.retry()
            XCTAssertEqual(site.wire().last, original)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }
    @MainActor func testClinicalTravelRecoveryNamesTheOriginalPersonAndVaccine() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/Screens/TravelScreen.swift:record:createImmunization:1") })
        spec.view = { AnyView(TravelScreen(repo: $0.repo, session: $0.session)) }
        // After the switch the other person's page is on screen: success is the original
        // person's pending line going away.
        spec.successWhenGone = "Fixture Person · Fixture vaccine"
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            ActivePerson.shared.memberId = "n"
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Fixture Person · Fixture vaccine" } }
            XCTAssertEqual(site.wire().count, 1)
            try await site.retry()
            XCTAssertEqual(site.wire().first, site.wire().last)
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == "Fixture Person · Fixture vaccine" } }
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    @MainActor func testClinicalOwnerResetRestoresInsuranceAndLabDefaults() async throws {
        for endpoint in ["/insurance-claims", "/medical-expenses", "/lab-panels"] {
            // The Labs screen's own editor (the onboarding lab step posts to the same endpoint).
            let spec = try XCTUnwrap(CreateRetryFixtures.specs.first {
                endpoint == "/lab-panels" ? $0.ids.contains("ios:ios/DossierMD/Screens/LabsScreen.swift:LabsScreen:createLabPanel:1") : $0.endpoint == endpoint
            })
            try await stage(endpoint) { try await self.runCase(journey: { window, repo, site in
                NotificationCenter.default.post(name: TokenStore.formBoundaryChanged, object: repo.tokens)
                try await self.stage("closed") {
                    do { try await self.waitFor { window.rootViewController?.presentedViewController == nil } } catch {
                        var chain: [String] = []
                        var shown = window.rootViewController?.presentedViewController
                        while let current = shown { chain.append(NSStringFromClass(type(of: current))); shown = current.presentedViewController }
                        let labels = self.accessible(window).compactMap(\.accessibilityLabel).prefix(30)
                        func fields(_ view: UIView) -> [String] {
                            ((view as? UITextField).map { ["\($0.placeholder ?? "?")=\($0.text ?? "")"] } ?? []) + view.subviews.flatMap(fields)
                        }
                        let typed = window.rootViewController?.presentedViewController?.viewIfLoaded.map(fields) ?? []
                        XCTFail("still presented after the boundary: \(chain); fields: \(typed); on screen: \(Array(labels))")
                        throw error
                    }
                }
                let launcher = endpoint == "/insurance-claims" ? "Add claim" : endpoint == "/medical-expenses" ? "Add expense" : "Add lab panel"
                try await self.stage("reopen") { try await self.activate(launcher, in: window) }
                if endpoint == "/lab-panels" {
                    try await CreateRetryFixtures.perform([.text("Analyte name", "Fresh analyte"), .text("Value", "7.5")], in: window)
                } else { try await site.fill() }
                defer { site.releaseResponse() }
                try await site.submitRaw()
                try await self.stage("sent") { try await self.waitFor { site.wire().count == 1 } }
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(site.wire().first?.body)) as? [String: Any])
                if endpoint == "/insurance-claims" { XCTAssertEqual(body["status"] as? String, "submitted") }
                if endpoint == "/medical-expenses" {
                    XCTAssertEqual(body["category"] as? String, "copay")
                    XCTAssertEqual(body["expense_date"] as? String, today())
                }
                if endpoint == "/lab-panels" {
                    XCTAssertEqual(body["collected_on"] as? String, today())
                    XCTAssertEqual((body["results"] as? [[String: Any]])?.count, 1)
                }
            }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) } }
        }
    }

    @MainActor func testClinicalLabResourceRefusalCanLeaveAndReopenWithoutResending() async throws {
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/Screens/LabsScreen.swift:LabsScreen:createLabPanel:1") })
        try await runCase(journey: { window, repo, site in
            let owner = repo.tokens.refreshOwner()
            site.failNext(403); try await site.submitRaw()
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            let first = site.wire()
            try await self.activate("Cancel", in: window)
            try await self.activate("Leave form", in: window)
            try await self.waitFor { AlertActions.presentedAlert() == nil && !self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            try await self.activate("Add lab panel", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            site.assertFieldsLocked()
            XCTAssertEqual(site.wire(), first)
            XCTAssertEqual(repo.tokens.refreshOwner(), owner)
            try await site.retry()
            XCTAssertEqual(site.wire().first, site.wire().last)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    @MainActor func testClinicalMarkGivenSendsTheChosenDate() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/Screens/ImmunizationsScreen.swift:ImmunizationsScreen:markGiven:1") })
        spec.prepare = [.tap(spec.submit), .tap("Date given")]
        spec.submitActions = [.tap("Record dose")]
        try await runCase(journey: { window, _, site in
            try await self.waitFor { self.descendant(window, UIDatePicker.self) != nil }
            let picker = try XCTUnwrap(self.descendant(window, UIDatePicker.self))
            XCTAssertLessThan(try XCTUnwrap(picker.maximumDate), Date().addingTimeInterval(86_400), "A future date must not be offered")
            picker.setDate(Date(timeIntervalSince1970: 1_767_268_800), animated: false)
            picker.sendActions(for: .valueChanged)
            try await CreateRetryFixtures.perform([.tap("OK")], in: window)
            XCTAssertEqual(site.wire().count, 0, "Nothing is saved before the date is confirmed")
            site.lossAfterCommit(); try await site.submit(); try await site.retry()
            XCTAssertEqual(site.wire().first, site.wire().last)
            let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(site.wire().first).body) as? [String: Any])
            XCTAssertEqual(sent["vaccine_code"] as? String, "hepb")
            XCTAssertEqual(sent["given_on"] as? String, "2026-01-01")
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    @MainActor func testClinicalLabSuccessReopensAsAFreshEntry() async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains("ios:ios/DossierMD/Screens/LabsScreen.swift:LabsScreen:createLabPanel:1") })
        spec.fill += [.toggle("Keep private"), .toggle("Fasting sample"), .text("Lab / provider (optional)", "Fixture lab"), .text("Notes (optional)", "Completed notes")]
        try await runCase(journey: { window, _, site in
            try await self.activate("Collected on", in: window)
            try await self.waitFor { self.descendant(window, UIDatePicker.self) != nil }
            let picker = try XCTUnwrap(self.descendant(window, UIDatePicker.self))
            picker.setDate(Date(timeIntervalSince1970: 1_767_268_800), animated: false)
            picker.sendActions(for: .valueChanged)
            try await self.activate("OK", in: window)
            site.lossAfterCommit(); try await site.submit(); try await site.retry()
            let first = try XCTUnwrap(site.wire().first)
            let original = try XCTUnwrap(JSONSerialization.jsonObject(with: first.body) as? [String: Any])
            XCTAssertNotEqual(original["collected_on"] as? String, today())
            try await self.activate("Add lab panel", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Save results" } }
            let fields = self.accessible(window).compactMap { $0 as? UITextField }
            XCTAssertFalse(fields.contains { ["Fixture panel", "Fixture analyte", "5.2", "Fixture lab"].contains($0.text ?? "") })
            XCTAssertFalse(self.accessible(window).compactMap { $0 as? UITextView }.contains { $0.text == "Completed notes" })
            let save = try XCTUnwrap(self.accessible(window).first { $0.accessibilityLabel == "Save results" && $0.accessibilityTraits.contains(.button) })
            XCTAssertTrue(save.accessibilityTraits.contains(.notEnabled), "A completed panel cannot be saved again without new results")
            XCTAssertEqual(site.wire().count, 2, "Reopening alone must not write")
            try await CreateRetryFixtures.perform([.tap("Add analyte"), .text("Analyte name", "Fresh analyte"), .text("Value", "7.5")], in: window)
            try await site.submitRaw()
            try await self.waitFor { site.wire().count == 3 }
            site.releaseResponse()
            let fresh = try XCTUnwrap(site.wire().last)
            XCTAssertNotEqual(fresh.key, first.key)
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: fresh.body) as? [String: Any])
            XCTAssertEqual(body["collected_on"] as? String, today())
            // Untouched, the fresh entry leaves the flag to the unit's "Private by default".
            XCTAssertNil(body["exclude_from_processing"])
            XCTAssertEqual(body["fasting"] as? Bool, false)
            XCTAssertNil(body["notes"] as? String)
            XCTAssertNil(body["lab_name"] as? String)
            let rows = try XCTUnwrap(body["results"] as? [[String: Any]])
            XCTAssertEqual(rows.count, 1)
            XCTAssertEqual(rows.first?["analyte"] as? String, "fresh_analyte")
            XCTAssertEqual(rows.first?["value"] as? Double, 7.5)
        }) { window, repo in CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo) }
    }

    @MainActor func testTrackingRecoversTheCommittedOriginal() async throws { try await run("tracking") }
    @MainActor func testExerciseUploadsRecoversTheCommittedOriginal() async throws { try await run("exercise_uploads") }
    /// The already-adopted control can be run alone while domain groups remain RED.
    @MainActor func testMeasurementControlRecoversTheCommittedOriginal() async throws {
        try await runCase { window, repo in self.measurementCase(id: Self.measurementIds[0], window: window, repo: repo) }
    }

    @MainActor private func recoverAfterReopen(id: String, launcher: String, close: String = "Cancel", beforeReopen: String? = nil) async throws {
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        try await runCase(reopen: launcher, close: close, beforeReopen: beforeReopen) { window, repo in
            CreateRetryFixtures.make(spec, id: id, window: window, repo: repo)
        }
    }
    private struct NavigationHost: View {
        let content: AnyView
        var body: some View {
            NavigationStack {
                content.toolbar {
                    NavigationLink("Open navigation destination") { NavigationDestination() }
                }
            }
        }
    }
    private struct NavigationDestination: View {
        @Environment(\.dismiss) private var dismiss
        var body: some View { Button("Return to form launcher") { dismiss() } }
    }
    /// The covered page reports that it left only when the slide ends. Reopening the form before that
    /// would hide the reopened attempt, which no person is quick enough to do.
    @MainActor private func settleNavigation(in window: UIWindow, showing destination: Bool) async throws {
        func sliding(_ controller: UIViewController?) -> Bool {
            guard let controller else { return false }
            if controller is UINavigationController, controller.transitionCoordinator != nil { return true }
            return controller.children.contains { sliding($0) }
        }
        try await waitFor {
            self.accessible(window).contains { $0.accessibilityLabel == "Return to form launcher" } == destination
                && !sliding(window.rootViewController)
        }
    }
    @MainActor private func recoverAfterNavigation(id: String, launcher: String, beforeReopen: String? = nil) async throws {
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        let build = spec.view
        spec.view = { AnyView(NavigationHost(content: build($0))) }
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            let first = site.wire()
            try await self.activate("Cancel", in: window)
            try await self.activate("Leave form", in: window)
            try await self.waitFor { AlertActions.presentedAlert() == nil && !self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            try await self.activate("Open navigation destination", in: window)
            try await self.settleNavigation(in: window, showing: true)
            try await self.activate("Return to form launcher", in: window)
            try await self.settleNavigation(in: window, showing: false)
            try await self.reopen(launcher, from: beforeReopen, in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            site.assertFieldsLocked(); site.assertRecoveryVisible()
            XCTAssertEqual(site.wire(), first, "Navigation must not send or retire the attempt")
            try await site.retry()
            XCTAssertEqual(site.wire().count, 2); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }
    @MainActor func testPersonAttemptSurvivesNavigationPushAndReturn() async throws {
        try await recoverAfterNavigation(id: "ios:ios/DossierMD/Screens/TreeScreen.swift:TreeScreen:createMember:1", launcher: "Add person")
    }
    @MainActor func testRecordAttemptSurvivesNavigationPushAndReturn() async throws {
        try await recoverAfterNavigation(id: "ios:ios/DossierMD/Screens/AllergiesScreen.swift:AllergiesScreen:createRecord:1", launcher: "Add allergy or intolerance")
    }
    @MainActor func testEventAttemptSurvivesNavigationPushAndReturn() async throws {
        try await recoverAfterNavigation(id: "ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:createEvent:2", launcher: "Add event")
    }

    @MainActor func testMemberDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/TreeScreen.swift:TreeScreen:createMember:1", launcher: "Add person")
    }
    @MainActor func testRelationshipDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/PersonScreen.swift:PersonScreen:createRelationship:1", launcher: "Add relationship")
    }

    @MainActor func testAllergyDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/AllergiesScreen.swift:AllergiesScreen:createRecord:1", launcher: "Add allergy or intolerance")
    }
    @MainActor func testHistoryDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/MedicalHistoryScreen.swift:MedicalHistoryScreen:createRecord:1", launcher: "Add a record")
    }

    @MainActor func testOnboardingMemberDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/Onboarding.swift:save:createMember:1", launcher: "Reopen setup", close: "Finish later")
    }
    @MainActor func testOnboardingRecordDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/Onboarding.swift:OnboardRecordForm:createRecord:1", launcher: "Reopen setup", close: "Finish later")
    }
    @MainActor func testOnboardingMedicationDraftSurvivesHideAndReopen() async throws {
        let spec = CreateRetryFixtures.onboardingRecordMedication
        try await runCase(reopen: "Reopen setup", close: "Finish later") { window, repo in
            CreateRetryFixtures.make(spec, id: spec.ids[0], window: window, repo: repo)
        }
    }

    @MainActor func testCalendarDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:createEvent:2", launcher: "Add event")
    }

    @MainActor func testResolvedEventSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:resolveEvent:1", launcher: "Fixture appointment", close: "Close")
    }
    @MainActor func testRescheduledEventSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/CalendarScreen.swift:EventAgenda:createEvent:1", launcher: "Fixture appointment", close: "Close")
    }

    @MainActor func testClassBookingDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/ExerciseScreen.swift:content:createEvent:2", launcher: "Book a class")
    }

    @MainActor private func correctClassRecurrence(afterAcknowledgement: Bool) async throws {
        let id = "ios:ios/DossierMD/Screens/ExerciseScreen.swift:content:createEvent:2"
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        let relative = #"{"id":"n","display_name":"Fixture relative","journal_visibility":"private"}"#
        spec.reads["/families/family-1/members"] = "[\(CreateRetryFixtures.member),\(relative)]"
        spec.fill += [.tap("Fixture relative"), .text("Every N (blank = no repeat)", "0")]
        try await runCase(journey: { window, _, _ in
            let reads = CreateRetryFixtures.baseReads.merging(spec.reads) { _, custom in custom }
            // RepoStubURLProtocol serializes its responder under its lock.
            var calls = 0
            let rejectedCall = afterAcknowledgement ? 2 : 1
            RepoStubURLProtocol.respond { request in
                let path = request.url?.path ?? ""
                if request.httpMethod == "POST", path.hasSuffix("/events") {
                    calls += 1
                    if calls == rejectedCall {
                        return .init(status: 422, contentType: "application/json", body: #"{"detail":"recurrence_interval must be positive"}"#)
                    }
                    return .init(status: 201, contentType: "application/json", body: spec.response)
                }
                if request.httpMethod == "GET", let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                    return .init(status: 200, contentType: "application/json", body: body)
                }
                XCTFail("Unexpected request: \(request.httpMethod ?? "?") \(path)")
                return .init(status: 404, contentType: "application/json", body: "{}")
            }
            try await self.activate("Save", in: window)
            try await self.refusedForCorrection("recurrence_interval must be positive", in: window)
            let status = self.accessible(window).compactMap(\.accessibilityLabel)
            XCTAssertTrue(status.contains("Booked for \(afterAcknowledgement ? 1 : 0) of 2"))
            XCTAssertTrue(status.contains("Fixture Person: \(afterAcknowledgement ? "Booked" : "Not confirmed")"))
            XCTAssertTrue(status.contains("Fixture relative: Not confirmed"))
            try await CreateRetryFixtures.perform([.text("Every N (blank = no repeat)", "2"), .tap("Save")], in: window)
            // The button reads "Saving…" while the corrected children send; the sheet closes once
            // every booking is acknowledged.
            try await self.waitFor { !self.accessible(window).contains { ["Save", "Saving…"].contains($0.accessibilityLabel) } }
            let writes = RepoStubURLProtocol.requests(pathSuffix: "/events", method: "POST")
            XCTAssertEqual(writes.count, 3)
            let refused = try XCTUnwrap(writes.dropFirst(rejectedCall - 1).first)
            let corrected = try XCTUnwrap(writes.dropFirst(rejectedCall).first)
            XCTAssertNotNil(refused.request.value(forHTTPHeaderField: "Idempotency-Key"))
            XCTAssertEqual(refused.request.value(forHTTPHeaderField: "Idempotency-Key"), corrected.request.value(forHTTPHeaderField: "Idempotency-Key"))
            var expected = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(refused.body)) as? [String: Any])
            expected["recurrence_interval"] = 2
            let actual = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(corrected.body)) as? [String: Any])
            XCTAssertEqual(actual as NSDictionary, expected as NSDictionary)
            let lastBody = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(writes.last?.body)) as? [String: Any])
            XCTAssertEqual(lastBody["recurrence_interval"] as? Int, 2)
            XCTAssertEqual(Set(writes.compactMap { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }).count, 2)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }
    @MainActor func testInvalidClassRecurrenceCanBeCorrectedWithTheOriginalKey() async throws {
        try await correctClassRecurrence(afterAcknowledgement: false)
    }
    @MainActor func testCorrectingClassRecurrenceSkipsAcknowledgedChildren() async throws {
        try await correctClassRecurrence(afterAcknowledgement: true)
    }

    @MainActor func testAssessmentReminderDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:2", launcher: "Reminders")
    }
    @MainActor func testAssessmentRetakeDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:1", launcher: "Reminders", close: "No thanks")
    }
    @MainActor func testPersonAssessmentRetakeDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:ScopedAssessmentsPersonSection:createEvent:1", launcher: "Continue reminder", close: "No thanks")
    }
    @MainActor func testScreeningDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/ScreeningScreen.swift:content:createEvent:1", launcher: "Schedule")
    }

    @MainActor func testIntakeDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/IntakeWizard.swift:submit:submitIntake:1", launcher: "Reopen intake", close: "Close")
    }

    @MainActor func testVoiceDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/VoiceAssistant.swift:confirm:voiceIntentApplyBatch:1", launcher: "Reopen voice")
    }

    @MainActor func testParkedVoiceCanLeaveAndReopenWithoutSendingAgain() async throws {
        let id = "ios:ios/DossierMD/Screens/VoiceAssistant.swift:confirm:voiceIntentApplyBatch:1"
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            let reads = CreateRetryFixtures.baseReads.merging(spec.reads) { _, custom in custom }
            RepoStubURLProtocol.respond { request in
                let path = request.url?.path ?? ""
                if request.httpMethod == "POST", path.hasSuffix(spec.endpoint) {
                    return .init(status: 409, contentType: "application/json", body: #"{"detail":"Fixture spent attempt"}"#)
                }
                if request.httpMethod == "PATCH", let response = spec.followingPatches.first(where: { path.hasSuffix($0.key) }) {
                    return .init(status: 200, contentType: "application/json", body: response.value)
                }
                if request.httpMethod == "GET", let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                    return .init(status: 200, contentType: "application/json", body: body)
                }
                XCTFail("Unexpected request: \(request.httpMethod ?? "?") \(path)")
                return .init(status: 404, contentType: "application/json", body: "{}")
            }
            try await self.activate("Retry", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_SPENT } }
            let writes = site.wire()
            try await self.activate("Cancel", in: window)
            try await self.activate("Leave form", in: window)
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_SPENT } }
            try await self.activate("Reopen voice", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_SPENT } }
            XCTAssertFalse(self.accessible(window).contains { $0.accessibilityLabel == "Retry" })
            site.assertFieldsLocked()
            XCTAssertEqual(site.wire(), writes)
            try await self.activate("Start a new entry", in: window)
            XCTAssertEqual(site.wire(), writes)
            try await self.activate("Start new entry", in: window)
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_SPENT } }
            XCTAssertEqual(site.wire(), writes, "Review unlocks the retained draft without applying it")
            try await self.activate("Cancel", in: window)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    /// The relationship rides in the member body, so a corrected relationship is refrozen into
    /// the SAME keyed member POST and no edge request is ever sent.
    @MainActor func testOnboardingCorrectionRefreezesRelationshipWithMemberBody() async throws {
        let id = "ios:ios/DossierMD/Screens/Onboarding.swift:save:createMember:1"
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        try await runCase(journey: { window, _, _ in
            let reads = CreateRetryFixtures.baseReads.merging(spec.reads) { _, custom in custom }
            var calls = 0
            RepoStubURLProtocol.respond { request in
                let path = request.url?.path ?? ""
                if request.httpMethod == "POST", path.hasSuffix("/members") {
                    calls += 1
                    return .init(status: calls == 1 ? 422 : 201, contentType: "application/json",
                        body: calls == 1 ? #"{"detail":"Correct the relationship"}"# : spec.response)
                }
                if request.httpMethod == "GET", let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                    return .init(status: 200, contentType: "application/json", body: body)
                }
                XCTFail("Unexpected request: \(request.httpMethod ?? "?") \(path)")
                return .init(status: 404, contentType: "application/json", body: "{}")
            }
            try await self.activate("Save", in: window)
            try await self.refusedForCorrection("Correct the relationship", in: window)
            try await self.activate("Son", in: window)
            try await self.activate("Save", in: window)
            try await self.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/members", method: "POST").count == 2 }
            let writes = RepoStubURLProtocol.requests(pathSuffix: "/members", method: "POST")
            XCTAssertEqual(writes.first?.request.value(forHTTPHeaderField: "Idempotency-Key"), writes.last?.request.value(forHTTPHeaderField: "Idempotency-Key"))
            let person = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(writes.last?.body)) as? [String: Any])
            XCTAssertEqual(person["sex"] as? String, "male")
            let edge = try XCTUnwrap(person["relationship"] as? [String: Any])
            XCTAssertEqual(edge["other_member_id"] as? String, "m")
            XCTAssertEqual(edge["relation_type"] as? String, "parent")
            XCTAssertEqual(edge["new_is_parent"] as? Bool, false)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/relationships", method: "POST").count, 0)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    @MainActor func testRetakeCannotFollowTheActivePersonToAnotherMember() async throws {
        let id = "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:1"
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        spec.reads["/families/family-1/members"] = "[\(CreateRetryFixtures.member)," + #"{"id":"n","display_name":"Fixture relative","journal_visibility":"private"}]"#
        spec.view = { AnyView(AssessmentsScreen(repo: $0.repo, session: $0.session, initialTakeKey: "fixture")) }
        try await runCase(journey: { window, _, _ in
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "No thanks" } }
            ActivePerson.shared.memberId = "n"
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == "No thanks" } }
            try await self.activate("Reminders", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Assessment reminders" } }
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/events", method: "POST").count, 0)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    @MainActor func testPendingClassResolutionOnlyAppearsForItsPerson() async throws {
        let id = "ios:ios/DossierMD/Screens/ExerciseScreen.swift:attend:resolveEvent:1"
        var spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        spec.reads["/families/family-1/members"] = "[\(CreateRetryFixtures.member)," + #"{"id":"n","display_name":"Fixture relative","journal_visibility":"private"}]"#
        spec.view = { AnyView(ExerciseScreen(repo: $0.repo, session: $0.session, view: "classes")) }
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            ActivePerson.shared.memberId = "n"
            try await self.waitFor { !self.accessible(window).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
            XCTAssertFalse(self.accessible(window).contains { $0.accessibilityLabel == "Fixture class" })
            XCTAssertEqual(site.wire().count, 1)
            ActivePerson.shared.memberId = "m"
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            try await site.retry()
            XCTAssertEqual(site.wire().count, 2); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    @MainActor func testDeclinedRetakeDoesNotReopenFromReminders() async throws {
        let id = "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:1"
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        try await runCase(journey: { window, _, _ in
            try await self.activate("No thanks", in: window)
            try await self.activate("Reminders", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Assessment reminders" } }
            XCTAssertFalse(self.accessible(window).contains { $0.accessibilityLabel == "No thanks" })
            let events = RepoStubURLProtocol.requests(pathSuffix: "/events", method: "POST")
            XCTAssertEqual(events.count, 0, "Declining sent: \(events.map { String(decoding: $0.body ?? Data(), as: UTF8.self) })")
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    @MainActor func testTakingAnotherAssessmentDoesNotReplaceAnUnresolvedRetake() async throws {
        let id = "ios:ios/DossierMD/Screens/AssessmentsScreen.swift:AssessmentsScreen:createEvent:1"
        let spec = try XCTUnwrap(CreateRetryFixtures.specs.first { $0.ids.contains(id) })
        try await runCase(journey: { window, _, site in
            site.lossAfterCommit(); try await site.submit()
            try await self.activate("No thanks", in: window)
            try await self.activate("Leave form", in: window)
            try await self.activate("Take questionnaire", in: window)
            try await self.activate("Cancel", in: window)
            try await self.activate("Reminders", in: window)
            try await self.waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } }
            site.assertRecoveryVisible()
            try await site.retry()
            XCTAssertEqual(site.wire().count, 2); XCTAssertEqual(site.wire().first, site.wire().last)
            XCTAssertEqual(site.savedCount(), 1)
        }) { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }
    }

    @MainActor func testInvitationDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/UsersScreen.swift:UsersScreen:inviteMember:1", launcher: "Invite")
    }
    @MainActor func testLoginInviteAttemptSurvivesNavigationPushAndReturn() async throws {
        try await recoverAfterNavigation(id: "ios:ios/DossierMD/Screens/PersonScreen.swift:create:inviteMember:1", launcher: "Give login access", beforeReopen: "More")
    }
    @MainActor func testLoginInviteDraftSurvivesHideAndReopen() async throws {
        try await recoverAfterReopen(id: "ios:ios/DossierMD/Screens/PersonScreen.swift:create:inviteMember:1", launcher: "Give login access", beforeReopen: "More")
    }

    /// A group test drives every registered site of its group in turn, so it outlives the
    /// one-minute per-test default; the CI cap (ios.yml) allows this much.
    static let groupAllowance: TimeInterval = 900
    /// A clone's first test also waits for the cold simulator and test host: one minute is too
    /// little for a whole form journey there.
    override func invokeTest() {
        executionTimeAllowance = 180
        super.invokeTest()
    }

    @MainActor private func run(_ group: String) async throws {
        executionTimeAllowance = Self.groupAllowance
        let factories: [(String, [String], (UIWindow, DossierMDRepository) -> CreateRetryCase)] =
            CreateRetryFixtures.specs.filter { $0.group == group }.flatMap { spec in
                spec.ids.map { id in (id, spec.followingDeletes, { window, repo in CreateRetryFixtures.make(spec, id: id, window: window, repo: repo) }) }
            } + (group == "tracking" ? Self.measurementIds.map { id in
                (id, [], { window, repo in self.measurementCase(id: id, window: window, repo: repo) })
            } : [])
        for (id, deletes, factory) in factories {
            do { try await runCase(closingDeletes: deletes, factory) }
            catch { XCTFail("\(id): \(error)") }
        }
    }

    /// Names the step a thrown error came from, so a failure says where it happened.
    @MainActor private func stage(_ name: String, _ body: () async throws -> Void) async throws {
        do { try await body() } catch {
            XCTFail("\(name) threw: \(error)")
            throw error
        }
    }

    @MainActor private func runCase(reopen: String? = nil, close: String = "Cancel", beforeReopen: String? = nil,
        closingDeletes: [String] = [],
        journey: ((UIWindow, DossierMDRepository, CreateRetryCase) async throws -> Void)? = nil,
        _ factory: (UIWindow, DossierMDRepository) -> CreateRetryCase) async throws {
        let tokens = TokenStore()
        tokens.clear(); try await stage("tokens") { try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer")) }
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); ActivePerson.shared.clear(); DoseLogState.shared.reset()
        CreateSubmitStore.shared.clearAll()
        let clipboard = UIPasteboard.general.items
        let managedAcknowledgement = UserDefaults.standard.object(forKey: "managed_person_ack")
        UserDefaults.standard.removeObject(forKey: "managed_person_ack")
        WorkoutDraftStore.clear()
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        defer {
            WelcomeWizard.shared.forceOpen = false
            window.isHidden = true; window.rootViewController = nil; UIPasteboard.general.items = clipboard
            if let managedAcknowledgement { UserDefaults.standard.set(managedAcknowledgement, forKey: "managed_person_ack") }
            else { UserDefaults.standard.removeObject(forKey: "managed_person_ack") }
            WorkoutDraftStore.clear(); PendingUploads.shared.clear()
            tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); ActivePerson.shared.clear(); DoseLogState.shared.reset()
            CreateSubmitStore.shared.clearAll()
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: CreateRetryFixtures.Health())
        let site = factory(window, repo)
        try await stage("mount") { try await site.mount() }
        try await stage("fill") { try await site.fill() }
        if let journey { try await stage("journey") { try await journey(window, repo, site) }; return }
        site.lossAfterCommit(); try await stage("submit") { try await site.submit() }
        XCTAssertEqual(site.savedCount(), 1, site.id); site.assertFieldsLocked(); site.assertRecoveryVisible()
        if let reopen {
            let first = site.wire()
            try await stage("close") { try await activate(close, in: window) }
            try await stage("leave") { try await activate("Leave form", in: window) }
            // An alert over the form also hides its Retry: the form is hidden once the alert has gone too.
            try await stage("hidden") { try await waitFor { AlertActions.presentedAlert() == nil && !self.accessible(window).contains { $0.accessibilityLabel == "Retry" } } }
            try await stage("reopen") { try await self.reopen(reopen, from: beforeReopen, in: window) }
            try await stage("reopened") {
                do { try await waitFor { self.accessible(window).contains { $0.accessibilityLabel == "Retry" } } }
                catch {
                    XCTFail("No Retry after reopening. On screen: \(self.accessible(window).compactMap(\.accessibilityLabel).prefix(40))")
                    throw error
                }
            }
            site.assertFieldsLocked(); site.assertRecoveryVisible()
            XCTAssertEqual(site.wire(), first, "Reopening must not resend")
        }
        site.changeLiveContext(); await Task.yield(); site.assertFieldsLocked()
        try await stage("retry") { try await site.retry() }
        let sent = site.wire()
        XCTAssertEqual(sent.count, 2, site.id)
        XCTAssertFalse(try XCTUnwrap(sent.first).key.isEmpty, site.id)
        XCTAssertEqual(sent.first, sent.last, site.id); XCTAssertEqual(site.savedCount(), 1, site.id)
        guard !closingDeletes.isEmpty else { return }
        // A clean-up the editor sends at a session boundary (a discarded upload) is answered by
        // this case's fixture, before the stub is reset, rather than reaching the next case
        // unanswered. Clearing the tokens here is what this case's teardown does anyway.
        tokens.clear()
        for path in closingDeletes {
            try await stage("clean-up \(path)") { try await waitFor { !RepoStubURLProtocol.requests(pathSuffix: path, method: "DELETE").isEmpty } }
        }
    }
    @MainActor func testRegistryCoversEveryListedSender() throws {
        let source = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("web/src/lib/formWriteSites.json")
        let manifest = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: source)) as? [String: Any])
        let senders = try XCTUnwrap(manifest["senders"] as? [String: [String: String]])
        // A sender's rendered case has the sender's own ID, unless the list names another.
        let expected = Set(senders.filter { $0.key.hasPrefix("ios:") }.map { $0.value["case"] ?? $0.key })
        let ids = Self.measurementIds + CreateRetryFixtures.specs.flatMap(\.ids)
        XCTAssertEqual(ids.count, Set(ids).count)
        XCTAssertEqual(Set(ids), expected, "Every listed sender needs a rendered retry case")
    }
    @MainActor private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<750 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
        throw NSError(domain: "CreateFormWriteRetryTests", code: 1,
            userInfo: [NSLocalizedDescriptionKey: "Timed out waiting for the real editor"])
    }
    /// Opens [launcher], first from the [menu] it lives in when there is one. A menu opened
    /// before the screen's reads landed lists the rows of that moment ("Give login access" needs
    /// the person read): it is closed and opened again, as a person would.
    @MainActor private func reopen(_ launcher: String, from menu: String?, in root: UIView) async throws {
        guard let menu else { return try await activate(launcher, in: root) }
        try await activate(menu, in: root)
        func shown() -> Bool { buttonMenuAction(launcher, in: root) != nil }
        for _ in 0..<50 where !shown() { try await Task.sleep(nanoseconds: 20_000_000) }
        if !shown(), let presented = presentedContextMenu() {
            await withCheckedContinuation { done in presented.presentingViewController?.dismiss(animated: false) { done.resume() } ?? done.resume() }
            try await Task.sleep(nanoseconds: 300_000_000)
            try await activate(menu, in: root)
            for _ in 0..<50 where !shown() { try await Task.sleep(nanoseconds: 20_000_000) }
        }
        // The row runs from the menu that holds it, even when the open menu isn't found on screen.
        guard let row = buttonMenuAction(launcher, in: root) else {
            XCTFail("\(launcher) is not in the \(menu) menu. Shown menus: \(menuInventory(in: root.window ?? root))")
            return try await activate(launcher, in: root)
        }
        await performMenuAction(row)
    }
    @MainActor private func activate(_ label: String, in root: UIView) async throws {
        // An enabled control, not just a container that shares its name (a toolbar item's host).
        // A row reads its title first ("Fixture appointment, Scheduled · …"), as VoiceOver says it.
        func named(_ object: NSObject) -> Bool {
            object.accessibilityLabel == label || object.accessibilityLabel?.hasPrefix(label + ", ") == true
        }
        func enabled() -> [NSObject] {
            accessible(root).filter { named($0) && !$0.accessibilityTraits.contains(.notEnabled) }
        }
        // A row of a menu on screen runs from the menu itself: activated in place it does nothing.
        func menuRow() -> UIAction? { shownMenus().isEmpty ? nil : buttonMenuAction(label, in: root) }
        func usable() -> Bool { menuRow() != nil || enabled().contains { $0.isAccessibilityElement } || AlertActions.presentedAlert()?.actions.contains { $0.title == label && $0.isEnabled } == true }
        do { try await waitFor { usable() } } catch {
            let all = accessible(root).filter(named)
            XCTFail("\(label) never became an enabled control: \(all.map { "\(type(of: $0)) element \($0.isAccessibilityElement) traits \($0.accessibilityTraits.rawValue)" })")
            throw error
        }
        if let action = menuRow() { await performMenuAction(action); return }
        // An alert or confirmation dialog's action is chosen as UIKit chooses it.
        if AlertActions.choose(label) { await Task.yield(); return }
        // A toolbar button's text label and the button itself share the name; only the button
        // activates (VoiceOver focuses the button). Try buttons first, then any match.
        let matches = enabled().filter(\.isAccessibilityElement)
        let ordered = matches.filter { $0.accessibilityTraits.contains(.button) } + matches.filter { !$0.accessibilityTraits.contains(.button) }
        var activated = ordered.contains { $0.accessibilityActivate() }
        if !activated, let view = ordered.compactMap({ $0 as? UIView }).first {
            var ancestor: UIView? = view
            while let current = ancestor, !(current is UIControl) { ancestor = current.superview }
            if let control = ancestor as? UIControl { control.sendActions(for: .touchUpInside); activated = true }
        }
        let all = accessible(root).filter(named)
        XCTAssertTrue(activated, "\(label): \(all.map { "\(type(of: $0)) element \($0.isAccessibilityElement) traits \($0.accessibilityTraits.rawValue)" })")
    }
    @MainActor private func descendant<T: UIView>(_ root: UIView, _ type: T.Type) -> T? {
        if let result = root as? T { return result }
        for child in root.subviews { if let result = descendant(child, type) { return result } }
        return nil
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
