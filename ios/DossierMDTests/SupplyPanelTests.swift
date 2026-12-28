import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// The regimen card's supply block (UI/SupplyPanel.swift) — TWIN: Android `SupplyPanelTest.kt` ↔ web
/// `SupplyPanel.test.tsx`. offline mobile states show the supply line with NO actions —
/// no Refilled / Count… — and nothing is read or written to show it. Back online, the actions return.
///
/// Needs the app target: run it with `xcodebuild test` on a Mac.
@MainActor final class SupplyPanelTests: XCTestCase {
    private let supply = SupplyOut(unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23,
                                   status: "low", as_needed: false, days_left: 2, beyond_horizon: false)

    override func tearDown() {
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.reset()
        super.tearDown()
    }

    private func labels(_ object: NSObject, visited: inout Set<ObjectIdentifier>) -> [String] {
        guard visited.insert(ObjectIdentifier(object)).inserted else { return [] }
        var result = object.accessibilityLabel.map { [$0] } ?? []
        if let view = object as? UIView {
            for child in view.subviews { result += labels(child, visited: &visited) }
        }
        let count = object.accessibilityElementCount()
        if count > 0 && count != NSNotFound {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject { result += labels(child, visited: &visited) }
            }
        }
        return result
    }

    private func rendered(offline: Bool, editable: Bool = true) -> [String] {
        RepoStubURLProtocol.reset()
        if offline { OfflineState.shared.markOffline(nil) } else { OfflineState.shared.markOnline() }
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "http://localhost/")! })
        var item = SupplementOut(id: "s1", member_id: "m", name: "Metformin")
        item.kind = "medication"
        item.supply = supply
        var opened: [String] = []
        let host = UIHostingController(rootView: SupplyPanel(
            repo: DossierMDRepository(api: api, tokens: tokens), familyId: "family-1", supplement: item,
            editable: editable, onStock: { opened.append($0) }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 800))
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        defer { window.isHidden = true }
        var visited = Set<ObjectIdentifier>()
        XCTAssertEqual(opened, [], "rendering opens nothing")
        return labels(host.view, visited: &visited)
    }

    func testOfflineTheLineStaysButRefilledAndCountGo() {
        let offline = rendered(offline: true)
        XCTAssertTrue(offline.contains { $0.contains("Running low · about 2 days left") }, "\(offline)")
        XCTAssertFalse(offline.contains(SUPPLY_COPY.action_refill), "\(offline)")
        XCTAssertFalse(offline.contains(SUPPLY_COPY.action_count), "\(offline)")
        // The history disclosure (a read) stays.
        XCTAssertTrue(offline.contains { $0.contains(SUPPLY_COPY.action_history) }, "\(offline)")
        let online = rendered(offline: false)
        XCTAssertTrue(online.contains(SUPPLY_COPY.action_refill), "\(online)")
        XCTAssertTrue(online.contains(SUPPLY_COPY.action_count), "\(online)")
        // A viewer never gets them, online or not.
        XCTAssertFalse(rendered(offline: false, editable: false).contains(SUPPLY_COPY.action_refill))
        XCTAssertTrue(RepoStubURLProtocol.requests.isEmpty, "showing the line reads and writes nothing")
    }

    // TWIN: Android SupplyAttemptRetentionTest. A refill whose answer was lost is
    // held by the ITEM's owner in the session's store — the item's own person and stock endpoint,
    // whichever scope the screen shows — so a switch of person or leaving the screen (both hide the
    // dialog's owner) and coming back finds it frozen, and its Retry resends the SAME key.
    func testALostRefillIsHeldByTheItemAcrossAScopeSwitchAndLeavingTheScreen() throws {
        let store = CreateSubmitStore(observeSessionBoundary: false)
        let owner = WriteOwner(epoch: 1, userId: "user-1", familyId: "family-1", subjectId: "m", endpoint: "supplements/s1/stock")
        let sent = WriteSnapshot(owner: owner, bodyJson: #"{"kind":"refill","quantity":30}"#, key: "stock-key-1",
                                 capturedAtEpochMs: RetryClock.system.wallMs())
        var write = store[owner]
        let frozen = try XCTUnwrap(write.begin(snapshot: sent))
        store[owner] = write
        XCTAssertTrue(store.settle(frozen, attempt: write.attempt, FormWriteResult(outcome: nil, error: URLError(.networkConnectionLost))))
        // The screen switches to another person, then the dialog leaves the screen entirely.
        store.hideSubject(WriteOwner(epoch: 1, userId: "user-1", familyId: "family-1", subjectId: "other", endpoint: "supplements/s1/stock"))
        store.hide(owner)
        let held = try XCTUnwrap(store.peek(owner), "hidden, never erased")
        XCTAssertEqual(held.snapshot, frozen)
        XCTAssertEqual(try held.snapshot?.decoded(StockEventIn.self), StockEventIn(kind: "refill", quantity: 30))
        XCTAssertTrue(held.canRetry)
        XCTAssertTrue(held.editsLocked, "the frozen amount cannot be edited")
        var retry = held
        XCTAssertEqual(retry.begin(snapshot: try XCTUnwrap(held.snapshot))?.key, "stock-key-1", "Retry reuses the lost refill's key")
    }

    // A refill refused because tracking was switched off elsewhere (or a locked
    // entry) leads with the server's own sentence, ahead of the form's recovery copy.
    func testASupplyRefusalLeadsWithTheServersSentence() throws {
        let message = "Supply tracking is off for this item."
        let refused = ApiError.http(status: 409, body: #"{"detail":{"code":"supply_not_tracked","message":"\#(message)"}}"#,
                                    contentType: "application/json")
        XCTAssertEqual(supplyRefusalMessage(refused), message)
        XCTAssertEqual(supplyRefusalMessage(ApiError.http(status: 409,
            body: #"{"detail":{"code":"supply_event_locked","message":"That entry can't be removed. Count what you have instead."}}"#,
            contentType: "application/json")), "That entry can't be removed. Count what you have instead.")
        // Another code, a gateway's page, or no failure at all: the form's own copy stands.
        XCTAssertNil(supplyRefusalMessage(ApiError.http(status: 409, body: #"{"detail":"Idempotency-Key reused for another item"}"#,
                                                        contentType: "application/json")))
        XCTAssertNil(supplyRefusalMessage(ApiError.http(status: 409, body: "<html>conflict</html>", contentType: "text/html")))
        XCTAssertNil(supplyRefusalMessage(nil))
        let owner = WriteOwner(epoch: 1, userId: "user-1", familyId: "family-1", subjectId: "m", endpoint: "supplements/s1/stock")
        var submit = CreateSubmit()
        _ = try XCTUnwrap(submit.begin(snapshot: WriteSnapshot(owner: owner, bodyJson: #"{"kind":"refill","quantity":30}"#,
            key: "stock-key-2", capturedAtEpochMs: RetryClock.system.wallMs())))
        submit.end(outcome: nil, error: refused)
        XCTAssertEqual(submit.phase, .PARKED)
        XCTAssertEqual(stockWriteError(submit), "\(message) \(KEYED_WRITE_SPENT)")
    }

    // 30 typed as tablets must not be recorded as 30 ml. TWIN: web SupplyPanel.test.tsx / Android SupplyPanelTest.
    func testAUnitChangedElsewhereIsRefusedAndTheCheckedAmountGoesUnderTheSameKey() throws {
        let message = "This item is now counted in another unit. Check the amount, then save again."
        let refused = ApiError.http(status: 409, body: #"{"detail":{"code":"supply_unit_changed","message":"\#(message)","unit":"ml"}}"#,
                                    contentType: "application/json")
        XCTAssertEqual(supplyUnitNow(refused), "ml")
        XCTAssertNil(supplyUnitNow(ApiError.http(status: 409, body: "<html>conflict</html>", contentType: "text/html")))
        let owner = WriteOwner(epoch: 1, userId: "user-1", familyId: "family-1", subjectId: "m", endpoint: "supplements/s1/stock")
        var submit = CreateSubmit()
        func snapshot(_ body: StockEventIn, _ key: String) throws -> WriteSnapshot {
            WriteSnapshot(owner: owner, bodyJson: try captureBodyJson(body), key: key, capturedAtEpochMs: RetryClock.system.wallMs())
        }
        _ = try XCTUnwrap(submit.begin(snapshot: snapshot(StockEventIn(kind: "refill", quantity: 30, expected_unit: "tablet"), "stock-key-3")))
        submit.end(outcome: nil, error: refused)
        XCTAssertEqual(submit.phase, .FAILED)
        XCTAssertEqual(stockWriteError(submit), message)
        XCTAssertFalse(submit.editsLocked)
        XCTAssertFalse(submit.canRetry)
        let checked = StockEventIn(kind: "refill", quantity: 200, expected_unit: "ml")
        let next = try XCTUnwrap(submit.begin(snapshot: snapshot(checked, "another-key")))
        XCTAssertEqual(next.key, "stock-key-3")
        XCTAssertEqual(try next.decoded(StockEventIn.self), checked)
    }

    func testTheActionGateIsWritersOnlineOnly() {
        XCTAssertTrue(supplyWritesOffered(editable: true, offline: false))
        XCTAssertFalse(supplyWritesOffered(editable: true, offline: true))
        XCTAssertFalse(supplyWritesOffered(editable: false, offline: false))
        XCTAssertFalse(supplyWritesOffered(editable: false, offline: true))
    }
}
