import XCTest
@testable import DossierMD

// Twins: SecurityCards.test.tsx ↔ DevicesListStateTest/DevicesAdaptiveTest.kt.
@MainActor
final class DevicesHistoryTests: XCTestCase {
    private func row(_ id: String = "00000000-0000-4000-8000-1234ABCDEF01") -> DeviceOut {
        DeviceOut(id: id, label: "Laptop", created_at: "2026-03-29T00:30:00Z",
                  last_seen_at: "2026-03-29T01:30:00Z", last_ip: "2001:db8:1:2::7",
                  ip_source: "direct", os_name: "Linux", browser_name: "Firefox", current: true)
    }

    func testActualRowPresentationUsesAccountDates() {
        let oldDate = DateFormatPrefs.dateStyle
        let oldTime = DateFormatPrefs.timeStyle
        let oldZone = DateFormatPrefs.timeZone
        defer {
            DateFormatPrefs.dateStyle = oldDate
            DateFormatPrefs.timeStyle = oldTime
            DateFormatPrefs.timeZone = oldZone
        }
        let vectors = [
            ("Europe/London", "dmy", "h24", "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "29/03/2026 00:30", "29/03/2026 02:30"),
            ("Europe/London", "dmy", "h24", "2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "25/10/2026 01:30", "25/10/2026 01:30"),
            ("Asia/Kathmandu", "ymd", "h24", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "2026-10-19 02:15", "2026-10-19 02:15"),
            ("Asia/Kathmandu", "mdy", "h12", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "10/19/2026 2:15 AM", "10/19/2026 2:15 AM"),
        ]
        for (zone, date, time, created, last, firstExpected, lastExpected) in vectors {
            DateFormatPrefs.timeZone = zone
            DateFormatPrefs.dateStyle = date
            DateFormatPrefs.timeStyle = time
            var first = row()
            first.created_at = created
            first.last_seen_at = last
            let rows = [first, row("00000000-0000-4000-8000-1234ABCDEF02")]
            let lines = deviceHistoryLines(first, rows)
            XCTAssertTrue(lines.contains("First seen \(fmtDateTime(created))"))
            XCTAssertTrue(lines.contains("Last active \(fmtDateTime(last))"))
            XCTAssertTrue(lines.contains("First seen \(firstExpected)"))
            XCTAssertTrue(lines.contains("Last active \(lastExpected)"))
            XCTAssertTrue(lines.contains("Device reference abcdef01"))
            XCTAssertTrue(lines.contains("Firefox on Linux"))
            XCTAssertTrue(lines.contains("IP 2001:db8:1:2::7"))
            XCTAssertNil(deviceRowReference(first, [first]))
        }
    }

    private func owner(_ boundary: String = "original") -> DevicesHistoryOwner {
        DevicesHistoryOwner(repository: ObjectIdentifier(self), sessionGeneration: boundary == "session" ? 2 : 1,
                            accountId: boundary == "account" ? "b" : "a",
                            familyId: boundary == "family" ? "g" : "f",
                            role: boundary == "role" ? "viewer" : "owner")
    }

    // Source tripwires pin the SwiftUI wiring, like ReadRetryTripwireTests; the tests below
    // exercise the actual card state and known-offline API gate over an isolated transport.
    private func deviceCardSource() throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/SecurityScreen.swift")
        let text = try String(contentsOf: file, encoding: .utf8)
        let start = try XCTUnwrap(text.range(of: "private struct DevicesCardContent: View {"))
        let end = try XCTUnwrap(text.range(of: "/// Human name for a device's platform tag"))
        return String(text[start.lowerBound..<end.lowerBound])
    }

    func testDeviceListTaskObservesConnectivityRecovery() throws {
        let card = try deviceCardSource()
        XCTAssertTrue(card.contains("@ObservedObject private var offline = OfflineState.shared"))
        XCTAssertTrue(card.contains(#".task(id: "\(state.refresh)|\(offline.recoveryVersion)")"#),
                      "A mounted failed device read must re-run when connectivity recovers")
    }

    func testDeviceListRetryArmsTheKnownOfflineRead() throws {
        XCTAssertTrue(try deviceCardSource().contains(#"Button("Try again") { retryRead { state.refresh += 1 } }"#),
                      "The device retry must arm the API's known-offline bypass before re-reading")
    }

    func testOfflineDeviceListCanRefetchAfterConnectivityRecovery() async throws {
        let fixture = VMFixture.make()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        defer {
            fixture.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        let body = String(decoding: try JSONEncoder().encode([row()]), as: UTF8.self)
        RecoveryURLProtocol.route("/me/devices", .init(body: body))
        let initial = owner()
        let state = DevicesHistoryState(owner: initial)
        state.appear()
        OfflineState.shared.markOffline(nil)
        let version = OfflineState.shared.recoveryVersion
        await state.load(currentOwner: { initial }) { try await fixture.repository.devices() }
        XCTAssertNotNil(state.devices.error)
        XCTAssertEqual(RecoveryURLProtocol.count("/me/devices"), 0)

        OfflineState.shared.markOnline()
        XCTAssertEqual(OfflineState.shared.recoveryVersion, version + 1)
        await state.load(currentOwner: { initial }) { try await fixture.repository.devices() }
        XCTAssertEqual(state.devices.value?.map(\.label), ["Laptop"])
        XCTAssertNil(state.devices.error)
        XCTAssertEqual(RecoveryURLProtocol.count("/me/devices"), 1)
        XCTAssertEqual(state.refresh, 0, "Recovery needs no explicit retry or remount")
    }

    func testDeviceListExplicitRetryReachesTheServerWhileKnownOffline() async throws {
        let fixture = VMFixture.make()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        defer {
            fixture.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        let body = String(decoding: try JSONEncoder().encode([row()]), as: UTF8.self)
        RecoveryURLProtocol.route("/me/devices", .init(body: body))
        let initial = owner()
        let state = DevicesHistoryState(owner: initial)
        state.appear()
        OfflineState.shared.markOffline(nil)
        await state.load(currentOwner: { initial }) { try await fixture.repository.devices() }
        XCTAssertNotNil(state.devices.error)
        XCTAssertEqual(RecoveryURLProtocol.count("/me/devices"), 0)

        retryRead { state.refresh += 1 }
        XCTAssertTrue(OfflineState.shared.offline, "A retry must not claim connectivity recovered")
        await state.load(currentOwner: { initial }) { try await fixture.repository.devices() }
        XCTAssertEqual(state.devices.value?.map(\.label), ["Laptop"])
        XCTAssertNil(state.devices.error)
        XCTAssertEqual(RecoveryURLProtocol.count("/me/devices"), 1)
        XCTAssertEqual(state.refresh, 1)
    }

    func testLateReadsAndRevokesCannotPublishOrLogoutAfterOwnerReplacement() async {
        // Repository replacement uses a different live identity, just like the other fields.
        let otherRepository = NSObject()
        for boundary in ["account", "family", "role", "session", "repository", "disappear"] {
            for action in ["read", "revoke", "all"] {
                let initial = owner()
                var live: DevicesHistoryOwner? = initial
                let state = DevicesHistoryState(owner: initial)
                state.appear()
                var response: CheckedContinuation<Void, Never>?
                let entered = expectation(description: "\(boundary)/\(action) started")
                var loggedOut = false
                let work = Task { @MainActor in
                    let wait: () async -> Void = {
                        await withCheckedContinuation {
                            response = $0
                            entered.fulfill()
                        }
                    }
                    if action == "read" {
                        await state.load(currentOwner: { live }) { await wait(); return [self.row()] }
                    } else {
                        await state.revoke(all: action == "all", currentOwner: { live }, request: { await wait() },
                                           logout: { loggedOut = true })
                    }
                }
                await fulfillment(of: [entered], timeout: 5)
                guard let response else {
                    work.cancel()
                    XCTFail("Request did not start: \(boundary)/\(action)")
                    continue
                }
                live = owner(boundary)
                if boundary == "repository" { live?.repository = ObjectIdentifier(otherRepository) }
                if boundary == "disappear" { state.disappear() }
                response.resume()
                await work.value
                XCTAssertFalse(loggedOut, "\(boundary)/\(action)")
                XCTAssertNil(state.message, "\(boundary)/\(action)")
                if case .loaded = state.devices { XCTFail("Old rows published: \(boundary)") }
            }
        }
    }

    func testRejectedReadNeverBecomesEmptyAndRevokeCannotKeepProtectedRows() async {
        let initial = owner()
        let state = DevicesHistoryState(owner: initial)
        state.appear()
        await state.load(currentOwner: { initial }) { [self.row()] }
        await state.revoke(all: false, currentOwner: { initial }, request: {
            throw ApiError.http(status: 403, body: "{\"detail\":\"Rejected\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }, logout: { XCTFail("Rejected revoke logged out") })
        if case .failed = state.devices {} else { XCTFail("Protected rows survived rejection") }
        await state.load(currentOwner: { initial }) { throw URLError(.notConnectedToInternet) }
        if case .failed = state.devices {} else { XCTFail("Failure masquerades as empty") }
        await state.load(currentOwner: { initial }) { [] }
        if case .loaded(let rows) = state.devices { XCTAssertTrue(rows.isEmpty) } else { XCTFail("Retry failed") }
    }
    func testANewDeviceHoldKeepsTheRowsAndSaysWhy() async {
        let initial = owner()
        let state = DevicesHistoryState(owner: initial)
        state.appear()
        await state.load(currentOwner: { initial }) { [self.row()] }
        let sentence = "For your safety, this change is available 7 minutes after signing in on a new device."
        await state.revoke(all: false, currentOwner: { initial }, request: {
            throw ApiError.http(status: 403,
                body: #"{"detail":{"code":"security_hold","message":"\#(sentence)","retry_after_seconds":420}}"#,
                contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }, logout: { XCTFail("Held revoke logged out") })
        if case .loaded = state.devices {} else { XCTFail("A hold dropped the device list") }
        XCTAssertEqual(state.message, sentence)
    }
    func testNullableSoftwareAndProvenanceUseActualRowHelper() {
        var legacy = row()
        legacy.os_name = nil
        legacy.browser_name = nil
        legacy.ip_source = nil
        XCTAssertTrue(deviceHistoryLines(legacy, [legacy]).contains("OS/browser unavailable"))
        XCTAssertTrue(deviceHistoryLines(legacy, [legacy]).contains("IP unavailable"))
        legacy.last_ip = "100.101.102.103"
        legacy.ip_source = "tailnet"
        XCTAssertTrue(deviceHistoryLines(legacy, [legacy]).contains("Tailnet IP 100.101.102.103"))
    }

    func testCurrentOwnerRevokeRefreshesAndRevokeAllLogsOut() async {
        let initial = owner()
        let state = DevicesHistoryState(owner: initial)
        state.appear()
        var requests = 0
        var logouts = 0
        await state.revoke(all: false, currentOwner: { initial }, request: { requests += 1 }, logout: { logouts += 1 })
        XCTAssertEqual(requests, 1)
        XCTAssertEqual(state.refresh, 1)
        XCTAssertEqual(state.message, "Device signed out.")
        XCTAssertEqual(logouts, 0)
        XCTAssertFalse(state.busy)
        await state.revoke(all: true, currentOwner: { initial }, request: { requests += 1 }, logout: { logouts += 1 })
        XCTAssertEqual(requests, 2)
        XCTAssertEqual(logouts, 1)
    }

}
