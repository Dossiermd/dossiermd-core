import XCTest
import SwiftUI
import UIKit
import CryptoKit
@testable import DossierMD

/// The day editor is made before the day's first read lands (a read shows no logs until then).
/// It seeds again when that read lands, so saving a saved day names its revision instead of
/// being refused as changed on another device. TWIN: Android CycleScreen DayEditorCard, which
/// keeps the previous read on screen while a read runs.
@MainActor final class CycleDayEditorSeedTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var session: Session!
    private var tokens: TokenStore!
    private let revision = "2026-10-01T08:00:00.000001Z"

    override func setUp() async throws {
        RepoStubURLProtocol.reset(); tokens = TokenStore(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Maya","units":[],"country":"GB","onboarding":{}}"#.utf8))
        session = Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", featureFlags: [:], role: "owner", flagResolution: .resolved)
        let day = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"light","symptoms":[],"exclude_from_processing":false,"updated_at":"\#(revision)"}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"# }
            else if path.hasSuffix("/cycle-preference") { body = #"{"member_id":"m1"}"# }
            else if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
            else if path.hasSuffix("/cycle-logs") { body = request.httpMethod == "POST" ? day : "[" + day + "]" }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    override func tearDown() async throws { tokens?.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); repo = nil; tokens = nil }

    func testASavedDaySavesUnderItsRevisionOnceTheReadLands() async throws {
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"))
        defer { host.close() }
        // "Update day" is offered once the saved day's read has landed.
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "GET").isEmpty }
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").last)
        let saved = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
        XCTAssertEqual(saved["expected_updated_at"] as? String, revision)
        // The fields came from the saved day too, not the blank editor made before the read.
        XCTAssertEqual(saved["flow"] as? String, "light")
    }

    /// A damaged day says so, and is replaced only after the question.
    func testADamagedDayIsReplacedOnlyAfterAQuestion() async throws {
        let day = #"[{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r1","unreadable":"damaged"}]"#
        let saved = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r2"}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (request.httpMethod == "POST" ? saved : day) : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(JournalUnreadableCopy.DAMAGED) == true } }
        try await host.reveal(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(JournalUnreadableCopy.REPLACE_BODY) == true } }
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").isEmpty)
        try await host.activate(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").last)
        let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
        XCTAssertEqual(sent["replace_unreadable"] as? Bool, true)
        XCTAssertEqual(sent["expected_updated_at"] as? String, "r1")
    }

    /// Clearing names the revision the form was filled from; a refusal shows the newer day instead.
    func testClearingADayThatChangedShowsTheNewerDayFirst() async throws {
        let answers = DayAnswers(cycleTodayIso())
        serve(answers)
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.reveal("Clear this day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Clear this day")
        try await host.activate("Delete day")
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(CYCLE_DAY_DELETE_CONFLICT) == true } }
        XCTAssertEqual(answers.asked, ["r1"])
        try await Task.sleep(nanoseconds: 500_000_000)
        try await host.activate("Clear this day")
        try await host.activate("Delete day")
        try await host.waitFor { answers.asked.count == 2 }
        XCTAssertEqual(answers.asked, ["r1", "r2"])
    }

    /// The form empties with the day: what is entered before the list is read again is a new day's.
    func testAClearedDayLeavesAnEmptyForm() async throws { try await deletedDayLeavesAnEmptyForm(changedBefore: true, delete: "Clear this day") }
    func testClearingAnUntouchedDayLeavesAnEmptyForm() async throws { try await deletedDayLeavesAnEmptyForm(changedBefore: false, delete: "Clear this day") }
    func testDeletingTheOpenDayFromTheListLeavesAnEmptyForm() async throws { try await deletedDayLeavesAnEmptyForm(changedBefore: true, delete: "Delete entry") }

    private final class Flag: @unchecked Sendable {
        private let lock = NSLock()
        private var value = false
        var isSet: Bool { lock.lock(); defer { lock.unlock() }; return value }
        func set() { lock.lock(); value = true; lock.unlock() }
    }

    private func deletedDayLeavesAnEmptyForm(changedBefore: Bool, delete: String) async throws {
        let damaged = #"[{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r1","unreadable":"damaged"}]"#
        let saved = #"{"id":"c2","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r2"}"#
        let gate = RecoveryResponseGate()
        let deleted = Flag()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if request.httpMethod == "DELETE" { deleted.set(); return .init(status: 204, contentType: "application/json", body: "") }
            if path.hasSuffix("/cycle-logs"), request.httpMethod == "GET", deleted.isSet {
                return .init(status: 200, contentType: "application/json", body: "[]", gate: gate)
            }
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (request.httpMethod == "POST" ? saved : damaged) : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { gate.release(); host.close() }
        try await host.reveal(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await Task.sleep(nanoseconds: 300_000_000)
        if changedBefore { try await host.activate("cramps") }
        try await host.reveal(delete)
        try await host.activate(delete)
        try await host.activate("Delete day")
        try await host.waitFor { gate.isPending }
        try await host.reveal("Save day")
        try await host.activate("Heavy")
        gate.release()
        try await host.reveal("Save day")
        try await Task.sleep(nanoseconds: 500_000_000)
        try await host.activate("Save day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let sent = try posted()
        XCTAssertEqual(sent["flow"] as? String, "heavy")
        XCTAssertEqual(sent["symptoms"] as? [String], [])
        XCTAssertNil(sent["expected_updated_at"])
        XCTAssertNil(sent["replace_unreadable"])
    }

    /// "Try again" could only resend the refused revision: the list shows the newer day instead.
    func testDeletingAListedDayThatChangedAsksAgainAboutTheNewerDay() async throws {
        let answers = DayAnswers(cycleTodayIso())
        serve(answers)
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.reveal("Delete entry")
        try await host.activate("Delete entry")
        try await host.activate("Delete day")
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(CYCLE_DAY_DELETE_CONFLICT) == true } }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Try again" })
        try await Task.sleep(nanoseconds: 500_000_000)
        try await host.reveal("Delete entry")
        try await host.activate("Delete entry")
        try await host.activate("Delete day")
        try await host.waitFor { answers.asked.count == 2 }
        XCTAssertEqual(answers.asked, ["r1", "r2"])
    }

    /// The form shows the person's own refused capture, so clearing must show the saved day first.
    func testClearingWhileReviewingARefusedCaptureShowsTheSavedDayFirst() async throws {
        let answers = DayAnswers(cycleTodayIso())
        serve(answers)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u1", "f1")
        defer { vault.wipeAll(); try? FileManager.default.removeItem(at: directory) }
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vaultRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(vaultRepo.offlineQueue())
        let capture = #"{"member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"notes":"My capture","exclude_from_processing":false,"expected_updated_at":"r0"}"#
        try await queue.enqueue(.init(idempotencyKey: "refused-day", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: capture, capturedAtEpochMs: 1, failureStatus: 409))
        let vm = MainViewModel(repo: vaultRepo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.activate("Review day")
        // What an update would replace is on screen before anything is saved.
        try await host.reveal(CYCLE_DAY_REPLACES)
        try await host.reveal("Flow: Light")
        try await host.reveal("Clear this day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Clear this day")
        try await host.activate("Delete day")
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(CYCLE_DAY_DELETE_CONFLICT) == true } }
        XCTAssertEqual(answers.asked, [])
        try await Task.sleep(nanoseconds: 500_000_000)
        try await host.activate("Clear this day")
        try await host.activate("Delete day")
        try await host.waitFor { answers.asked.count == 1 }
        XCTAssertEqual(answers.asked, ["r1"])
    }

    /// A reviewed capture builds on the saved day, so the list doesn't delete that day under it.
    func testTheListKeepsADayWhoseRefusedCaptureIsOpen() async throws {
        let day = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"light","symptoms":[],"exclude_from_processing":false,"updated_at":"r2"}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (request.httpMethod == "POST" ? day : "[" + day + "]") : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u1", "f1")
        defer { vault.wipeAll(); try? FileManager.default.removeItem(at: directory) }
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vaultRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(vaultRepo.offlineQueue())
        let capture = #"{"member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"notes":"My capture","exclude_from_processing":false,"expected_updated_at":"r1"}"#
        try await queue.enqueue(.init(idempotencyKey: "refused-day", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: capture, capturedAtEpochMs: 1, failureStatus: 409))
        let vm = MainViewModel(repo: vaultRepo, startBackgroundWork: false)
        // The model's own session read finds nobody here and clears the user: sign in once it has ended.
        for _ in 0..<500 where vm.restoreError == nil { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertNotNil(vm.restoreError)
        vaultRepo.sessionUserId = "u1"
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.activate("Review day")
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Heavy")
        try await host.reveal("Delete entry")
        try await host.activate("Delete entry")
        try await host.activate("Delete day")
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(CYCLE_DAY_ENTRY_OPEN) == true } }
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs/c1", method: "DELETE").isEmpty)
        try await host.reveal("Update day")
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let sent = try posted()
        XCTAssertEqual(sent["flow"] as? String, "heavy")
        XCTAssertEqual(sent["notes"] as? String, "My capture")
        XCTAssertEqual(sent["expected_updated_at"] as? String, "r2")
    }

    /// A discarded refusal is no longer under review, so its day can be deleted.
    func testTheListDeletesADayWhoseRefusedCaptureWasDiscarded() async throws {
        let day = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"light","symptoms":[],"exclude_from_processing":false,"updated_at":"r2"}"#
        let deleted = Flag()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if request.httpMethod == "DELETE" { deleted.set(); return .init(status: 204, contentType: "application/json", body: "") }
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (deleted.isSet ? "[]" : "[" + day + "]") : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u1", "f1")
        defer { vault.wipeAll(); try? FileManager.default.removeItem(at: directory) }
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vaultRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(vaultRepo.offlineQueue())
        let capture = #"{"member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"notes":"My capture","exclude_from_processing":false,"expected_updated_at":"r1"}"#
        try await queue.enqueue(.init(idempotencyKey: "refused-day", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: capture, capturedAtEpochMs: 1, failureStatus: 409))
        let vm = MainViewModel(repo: vaultRepo, startBackgroundWork: false)
        // The model's own session read finds nobody here and clears the user: sign in once it has ended.
        for _ in 0..<500 where vm.restoreError == nil { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertNotNil(vm.restoreError)
        vaultRepo.sessionUserId = "u1"
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.activate("Review day")
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await queue.remove("refused-day")
        try await host.waitFor { !host.accessibleObjects.contains { $0.accessibilityLabel == "Review day" } }
        try await host.reveal("Delete entry")
        try await host.activate("Delete entry")
        try await host.activate("Delete day")
        try await host.waitFor { deleted.isSet }
        // The form lets go of the discarded capture with the day.
        try await host.reveal("Save day")
        try await host.activate("Save day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let sent = try posted()
        XCTAssertNil(sent["notes"])
        XCTAssertNil(sent["expected_updated_at"])
    }

    /// Deleting another day leaves the review of this one open.
    func testDeletingAnotherDayKeepsTheReview() async throws {
        let saved = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r2"}"#
        let other = #"{"id":"c9","member_id":"m1","logged_on":"2026-06-01","symptoms":[],"exclude_from_processing":false,"updated_at":"r1"}"#
        let deleted = Flag()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if request.httpMethod == "DELETE" { deleted.set(); return .init(status: 204, contentType: "application/json", body: "") }
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (request.httpMethod == "POST" ? saved : deleted.isSet ? "[" + saved + "]" : "[" + saved + "," + other + "]") : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u1", "f1")
        defer { vault.wipeAll(); try? FileManager.default.removeItem(at: directory) }
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vaultRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(vaultRepo.offlineQueue())
        let capture = #"{"member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"notes":"My capture","exclude_from_processing":false,"expected_updated_at":"r1"}"#
        try await queue.enqueue(.init(idempotencyKey: "refused-day", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: capture, capturedAtEpochMs: 1, failureStatus: 409))
        let vm = MainViewModel(repo: vaultRepo, startBackgroundWork: false)
        // The model's own session read finds nobody here and clears the user: sign in once it has ended.
        for _ in 0..<500 where vm.restoreError == nil { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertNotNil(vm.restoreError)
        vaultRepo.sessionUserId = "u1"
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.activate("Review day")
        try await host.reveal("Delete entry")
        // The list is below the calendar, which can show the same date, and has the newest day first.
        func lowest(_ label: String) throws -> NSObject {
            try XCTUnwrap(host.accessibleObjects
                .filter { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
                .max { $0.accessibilityFrame.minY < $1.accessibilityFrame.minY })
        }
        XCTAssertTrue(try lowest(fmtDate("2026-06-01")).accessibilityActivate())
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.reveal("Delete entry")
        XCTAssertTrue(try lowest("Delete entry").accessibilityActivate())
        try await host.activate("Delete day")
        try await host.waitFor { deleted.isSet }
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs/c9", method: "DELETE").count, 1)
        try await host.reveal("Delete entry")
        XCTAssertTrue(try lowest(fmtDate(cycleTodayIso())).accessibilityActivate())
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        XCTAssertEqual(try posted()["notes"] as? String, "My capture")
    }

    /// An unconfirmed save holds its own day only.
    func testAnUnconfirmedSaveDoesNotKeepAnotherDay() async throws {
        let other = #"[{"id":"c9","member_id":"m1","logged_on":"2026-06-01","symptoms":[],"exclude_from_processing":false,"updated_at":"r1"}]"#
        let deleted = Flag()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if request.httpMethod == "DELETE" { deleted.set(); return .init(status: 204, contentType: "application/json", body: "") }
            if request.httpMethod == "POST" { return .init(status: 503, contentType: "application/json", body: #"{"detail":"Unavailable"}"#) }
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"#
                : path.hasSuffix("/cycle-logs") ? (deleted.isSet ? "[]" : other) : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.reveal("Save day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Save day")
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(KEYED_WRITE_UNKNOWN) == true } }
        try await host.reveal("Delete entry")
        try await host.activate("Delete entry")
        try await host.activate("Delete day")
        try await host.waitFor { deleted.isSet }
    }

    /// The day is corrected before its last save has sent: only the newer content waits to go out.
    /// TWIN: Android CycleDayCaptureTest.anUnsentDayIsChangedInPlaceAndOnlyTheNewerContentIsSent.
    func testAnUnsentDayIsChangedInPlace() async throws {
        serve(DayAnswers(cycleTodayIso()))
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u1", "f1")
        defer { vault.wipeAll(); try? FileManager.default.removeItem(at: directory) }
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vaultRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(vaultRepo.offlineQueue())
        let capture = #"{"member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"heavy","symptoms":[],"notes":"My capture","exclude_from_processing":false,"expected_updated_at":"r0"}"#
        try await queue.enqueue(.init(idempotencyKey: "unsent-day", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs", bodyJson: capture, capturedAtEpochMs: RetryClock.system.wallMs()))
        let vm = MainViewModel(repo: vaultRepo, startBackgroundWork: false)
        // The model's own session read finds nobody here and clears the user: sign in once it has ended.
        for _ in 0..<500 where vm.restoreError == nil { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertNotNil(vm.restoreError)
        vaultRepo.sessionUserId = "u1"
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"), inScene: true)
        defer { host.close() }
        try await host.activate(CYCLE_DAY_EDIT_UNSENT)
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Spotting")
        // Offline from here, so the save stays in the queue to be looked at.
        OfflineState.shared.markOffline(nil)
        try await host.reveal("Update day")
        try await host.activate("Update day")
        try await host.waitFor { queue.openedProjection()?.first?.idempotencyKey != "unsent-day" }
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.count, 1)
        let saved = try JSONDecoder().decode(CycleLogCreate.self, from: Data(try XCTUnwrap(rows.first).bodyJson.utf8))
        XCTAssertNotEqual(rows.first?.idempotencyKey, "unsent-day")
        XCTAssertEqual(saved.flow, "spotting")
        XCTAssertEqual(saved.notes, "My capture")
        XCTAssertEqual(saved.expected_updated_at, "r0", "made against the day the first save was made against")
    }

    private func serve(_ answers: DayAnswers) {
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if request.httpMethod == "DELETE" { return answers.delete(request) }
            if path.hasSuffix("/cycle-logs") { return .init(status: 200, contentType: "application/json", body: answers.list) }
            let body = path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#
                : path.hasSuffix("/cycle-preference") ? #"{"member_id":"m1"}"#
                : path.hasSuffix("/usage") ? #"{"default_private":false}"# : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    /// Holds a day that changes to "r2" just before its first delete.
    private final class DayAnswers: @unchecked Sendable {
        private let lock = NSLock()
        private let day: String
        private var revision: String? = "r1"
        private var _asked: [String] = []
        init(_ day: String) { self.day = day }
        var asked: [String] { lock.lock(); defer { lock.unlock() }; return _asked }
        var list: String {
            lock.lock(); defer { lock.unlock() }
            return revision.map { #"[{"id":"c1","member_id":"m1","logged_on":"\#(day)","flow":"light","symptoms":[],"exclude_from_processing":false,"updated_at":"\#($0)"}]"# } ?? "[]"
        }
        func delete(_ request: URLRequest) -> RepoStubURLProtocol.Reply {
            lock.lock(); defer { lock.unlock() }
            _asked.append(URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "expected_updated_at" }?.value ?? "")
            if _asked.count == 1 {
                revision = "r2"
                return .init(status: 409, contentType: "application/json", body: #"{"detail":{"code":"cycle_day_conflict","message":"x"}}"#)
            }
            revision = nil
            return .init(status: 204, contentType: "application/json", body: "")
        }
    }

    /// An edited editor takes a landed revision only when it shows that day, allowing for what a
    /// save normalises (trimmed notes, how a temperature was typed). TWIN: Android `showsSameCycleDay`.
    func testAnEditedEditorShowsTheSavedDayOnlyWhenItsFieldsMatch() {
        let saved = DayFields(flow: "light", symptoms: ["cramps"], mood: nil, notes: "tired", bbt: "36.5",
                              lhTest: nil, mucus: nil, activity: nil, keepPrivate: false)
        func shows(notes: String = "tired ", bbt: String = "36,50", keepPrivate: Bool = false,
                   symptoms: Set<String> = ["cramps"]) -> Bool {
            DayFields(flow: "light", symptoms: symptoms, mood: nil, notes: notes, bbt: bbt, lhTest: nil,
                      mucus: nil, activity: nil, keepPrivate: keepPrivate).showsSameDay(as: saved)
        }
        XCTAssertTrue(shows())
        XCTAssertFalse(shows(notes: "tired, later"))
        XCTAssertFalse(shows(bbt: "36.7"))
        XCTAssertFalse(shows(bbt: "36.48"))
        XCTAssertFalse(shows(bbt: ""))
        XCTAssertFalse(shows(keepPrivate: true))
        XCTAssertFalse(shows(symptoms: []))
    }

    // #672: Save waits for the family's privacy default and for the day's own read; a late default
    // seeds a new day's "Keep private", a failed read offers a retry, and the person's own choice wins.

    /// Replies taken in order for each path suffix; the last one repeats.
    private final class Script: @unchecked Sendable {
        private let lock = NSLock()
        private var queues: [String: [RepoStubURLProtocol.Reply]]
        init(_ queues: [String: [RepoStubURLProtocol.Reply]]) { self.queues = queues }
        func next(_ suffix: String) -> RepoStubURLProtocol.Reply? {
            lock.lock(); defer { lock.unlock() }
            guard var queue = queues[suffix], !queue.isEmpty else { return nil }
            let reply = queue.count > 1 ? queue.removeFirst() : queue[0]
            queues[suffix] = queue
            return reply
        }
    }

    private func ok(_ body: String, delay: TimeInterval = 0) -> RepoStubURLProtocol.Reply {
        .init(status: 200, contentType: "application/json", body: body, delay: delay)
    }
    private var refused: RepoStubURLProtocol.Reply { .init(status: 404, contentType: "application/json", body: #"{"detail":"Not found"}"#) }

    private func script(usage: [RepoStubURLProtocol.Reply], logs: [RepoStubURLProtocol.Reply]) {
        let script = Script(["/usage": usage, "/cycle-logs": logs])
        let saved = #"{"id":"c9","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":true,"updated_at":"r9"}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/cycle-logs"), request.httpMethod == "POST" {
                return .init(status: 200, contentType: "application/json", body: saved)
            }
            for suffix in ["/usage", "/cycle-logs"] where path.hasSuffix(suffix) { if let reply = script.next(suffix) { return reply } }
            if path.hasSuffix("/members") { return .init(status: 200, contentType: "application/json", body: #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"#) }
            if path.hasSuffix("/cycle-preference") { return .init(status: 200, contentType: "application/json", body: #"{"member_id":"m1"}"#) }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
    }

    private func button(_ label: String, in host: DecimalFormHost<CycleScreen>) -> NSObject? {
        host.accessibleObjects.first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
    }
    private func posted() throws -> [String: Any] {
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").last)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
    }

    func testANewDayWaitsForASlowPrivacyDefaultAndTakesIt() async throws {
        script(usage: [ok(#"{"default_private":true}"#, delay: 2)], logs: [ok("[]")])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await host.reveal("Save day")
        try await host.waitFor { self.button("Save day", in: host)?.accessibilityTraits.contains(.notEnabled) == true }
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Loading privacy default. You can choose privacy for this day." })
        try await host.activate("Save day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        XCTAssertEqual(try posted()["exclude_from_processing"] as? Bool, true)
    }

    /// An "off" nobody chose is left out: the server applies the setting as it is when the day is saved.
    func testAnOffNobodyChoseIsLeftToTheServer() async throws {
        script(usage: [ok(#"{"default_private":false}"#)], logs: [ok("[]")])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await host.reveal("Save day")
        try await host.activate("Save day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        XCTAssertNil(try posted()["exclude_from_processing"])
    }

    func testAFailedPrivacyDefaultOffersARetryAndAChoiceWins() async throws {
        // Refused until the retry: a read the screen repeats by itself must not use the refusal up.
        script(usage: [refused], logs: [ok("[]")])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await host.reveal("Retry privacy default")
        XCTAssertEqual(button("Save day", in: host)?.accessibilityTraits.contains(.notEnabled), true)
        script(usage: [ok(#"{"default_private":false}"#, delay: 2)], logs: [ok("[]")])
        let reads = RepoStubURLProtocol.requests(pathSuffix: "/usage", method: "GET").count
        try await host.activate("Retry privacy default")
        // While the retried default is on its way, the person chooses private themselves. The
        // late default of "not private" never changes it.
        try await host.toggle("Keep this day private")
        try await host.toggle("Keep this day private")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/usage", method: "GET").count > reads }
        try await Task.sleep(nanoseconds: 2_500_000_000)
        try await host.activate("Save day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        XCTAssertEqual(try posted()["exclude_from_processing"] as? Bool, true)
    }

    func testAFailedDayReadHoldsSaveUntilARetryLands() async throws {
        let day = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"light","symptoms":[],"exclude_from_processing":true,"updated_at":"\#(revision)"}"#
        script(usage: [ok(#"{"default_private":false}"#)], logs: [refused])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await host.reveal("Load this day again")
        XCTAssertEqual(button("Save day", in: host)?.accessibilityTraits.contains(.notEnabled), true)
        script(usage: [ok(#"{"default_private":false}"#)], logs: [ok("[" + day + "]")])
        try await host.activate("Load this day again")
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let saved = try posted()
        XCTAssertEqual(saved["expected_updated_at"] as? String, revision)
        // The stored day was private, and the editor kept it so.
        XCTAssertEqual(saved["exclude_from_processing"] as? Bool, true)
    }

    // The list read holds the newest days only (two years, 2,000 rows). A day from before it is
    // read by itself when it is opened. TWIN: web CyclePage.test.tsx, Android CycleOlderDayTest.

    /// The 15th of last month, with a list that reaches back to today only.
    private var oldDay: String {
        YearMonth.from(LocalDate.parse(cycleTodayIso())!).minusMonths(1).atDay(15).description
    }

    /// `oldDay` is answered only by a read of that one day, from `replies` in order.
    private func scriptOldDay(_ replies: [RepoStubURLProtocol.Reply]) {
        let day = oldDay
        let script = Script(["/cycle-logs": replies])
        let recent = #"[{"id":"c-new","member_id":"m1","logged_on":"\#(cycleTodayIso())","symptoms":[],"exclude_from_processing":false,"updated_at":"r0"}]"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/cycle-logs") {
                let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
                let bounds = ["since", "until"].map { name in query.first { $0.name == name }?.value }
                if request.httpMethod == "GET", bounds == [day, day], let reply = script.next("/cycle-logs") { return reply }
                body = request.httpMethod == "POST"
                    ? #"{"id":"c1","member_id":"m1","logged_on":"\#(day)","symptoms":[],"exclude_from_processing":true,"updated_at":"r2"}"# : recent
            } else if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"# }
            else if path.hasSuffix("/cycle-preference") { body = #"{"member_id":"m1"}"# }
            else if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    private var oldDayReply: RepoStubURLProtocol.Reply {
        ok(#"[{"id":"c1","member_id":"m1","logged_on":"\#(oldDay)","flow":"light","notes":"years ago","symptoms":[],"exclude_from_processing":true,"updated_at":"\#(revision)"}]"#)
    }

    private func openOldDay(in host: DecimalFormHost<CycleScreen>) async throws {
        try await host.activate("Previous month")
        let label = fmtDate(oldDay)
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.hasPrefix(label) == true } }
        let cell = try XCTUnwrap(host.accessibleObjects.compactMap(\.accessibilityLabel).first { $0.hasPrefix(label) })
        try await host.activate(cell)
    }

    private func updateAndCheckOldDay(in host: DecimalFormHost<CycleScreen>) async throws {
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let saved = try posted()
        XCTAssertEqual(saved["logged_on"] as? String, oldDay)
        XCTAssertEqual(saved["flow"] as? String, "light")
        XCTAssertEqual(saved["notes"] as? String, "years ago")
        XCTAssertEqual(saved["expected_updated_at"] as? String, revision)
        XCTAssertEqual(saved["exclude_from_processing"] as? Bool, true)
    }

    func testADayFromBeforeTheListSavesUnderItsRevisionAndStaysPrivate() async throws {
        scriptOldDay([oldDayReply])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await openOldDay(in: host)
        try await updateAndCheckOldDay(in: host)
    }

    func testAFailedReadOfADayFromBeforeTheListHoldsSaveUntilARetryLands() async throws {
        scriptOldDay([refused])
        let host = DecimalFormHost(CycleScreen(vm: MainViewModel(repo: repo, startBackgroundWork: false), session: session, preselectMemberId: "m1"))
        defer { host.close() }
        try await openOldDay(in: host)
        try await host.reveal("Load this day again")
        XCTAssertEqual(button("Save day", in: host)?.accessibilityTraits.contains(.notEnabled), true)
        scriptOldDay([oldDayReply])
        try await host.activate("Load this day again")
        try await updateAndCheckOldDay(in: host)
    }

    /// A capture reviewed over a day saved private stays private unless the person chooses
    /// otherwise. Same vectors: Android CycleOlderDayTest.
    func testAReviewedCaptureNeverUndoesASavedDaysPrivacy() {
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: false, stored: true, familyDefault: false), true)
        XCTAssertEqual(cycleDayPrivacy(chosen: false, reviewed: false, stored: true, familyDefault: false), false)
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: true, stored: false, familyDefault: false), true)
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: false, stored: nil, familyDefault: true), false)
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: nil, stored: false, familyDefault: true), false)
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: nil, stored: nil, familyDefault: false), false)
        XCTAssertEqual(cycleDayPrivacy(chosen: nil, reviewed: nil, stored: nil, familyDefault: nil), true)
    }

    /// A refused capture fills only the person and day it was made for. TWIN: Android RefusedReviewScopeTest.
    func testAReviewedCaptureNeverFillsAnotherDay() {
        let write = OfflineQueue.PendingWrite(idempotencyKey: "refused-day-aaaa", kind: "cycle_log", familyId: "f1", pathSuffix: "cycle-logs",
            bodyJson: #"{"member_id":"m1","logged_on":"2023-05-04","symptoms":[]}"#, capturedAtEpochMs: 1, failureStatus: 409)
        XCTAssertEqual(reviewDayFor(write, memberId: "m1", date: "2023-05-04")?.idempotencyKey, "refused-day-aaaa")
        XCTAssertNil(reviewDayFor(write, memberId: "m1", date: "2023-05-05"))
        XCTAssertNil(reviewDayFor(write, memberId: "m2", date: "2023-05-04"))
        XCTAssertNil(reviewDayFor(nil, memberId: "m1", date: "2023-05-04"))
    }

    /// Same vectors: web cycle.test.ts, Android CycleOlderDayTest.
    func testOnlyADayTheListCannotSpeakForIsReadByItself() throws {
        let listed = try JSONDecoder().decode([CycleLogOut].self, from: Data("""
        [{"id":"a","member_id":"m1","logged_on":"2026-08-30","symptoms":[],"exclude_from_processing":false},
         {"id":"b","member_id":"m1","logged_on":"2026-08-10","symptoms":[],"exclude_from_processing":false}]
        """.utf8))
        let today = "2026-08-30"
        XCTAssertTrue(cycleDayNeedsRead("2023-05-04", listed, today))
        XCTAssertTrue(cycleDayNeedsRead("2026-08-09", listed, today))
        XCTAssertFalse(cycleDayNeedsRead("2026-08-10", listed, today))
        XCTAssertFalse(cycleDayNeedsRead("2026-08-20", listed, today))
        XCTAssertFalse(cycleDayNeedsRead("2026-08-30", [], today))
        XCTAssertTrue(cycleDayNeedsRead("2026-08-29", [], today))
    }
}
