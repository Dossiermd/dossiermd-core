import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Real-screen matrix: web DataExportPage.test.tsx ↔ Android RecentAuthDialogTest.
// Run in the Apple XCTest app host: no controller/API operation substitutes for a UI tap.
@MainActor final class DataExportPlanControlsTests: XCTestCase {
    private var files: Set<String> {
        Set((try? FileManager.default.contentsOfDirectory(atPath: LocalPHI.exports.path)) ?? [])
    }
    private var operations: [RepoStubURLProtocol.Seen] {
        RepoStubURLProtocol.requests.filter {
            let path = $0.request.url!.path
            return path.hasSuffix("/archive") || path.hasSuffix("/backup") || path.hasSuffix("/download") ||
                (path.hasSuffix("/exports") && $0.request.httpMethod == "POST")
        }
    }

    func testFourPlanStatesKeepAllSixActualControlsEnabledAndBehindProof() async throws {
        executionTimeAllowance = 600 // four plans × six controls, each cancelled and then confirmed
        // An earlier test's system prompt can leave the test host's scene inactive, and the app shares
        // a file only over an active one.
        UIScene.countAsActive(true)
        defer { UIScene.countAsActive(false) }
        for usage in try portabilityUsageStates() {
            for control in ["archive", "backup", "prepare-archive", "prepare-backup", "ready-archive", "ready-backup"] {
                try await exercise(usage, control)
            }
        }
    }

    private func exercise(_ usage: UsageOut, _ control: String) async throws {
        RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline()
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let wifiOnly = tokens.bgWifiOnly()
        tokens.setBgWifiOnly(false)
        let before = files
        defer {
            tokens.setBgWifiOnly(wifiOnly)
            tokens.clear()
            RepoStubURLProtocol.reset()
            for name in files.subtracting(before) { try? FileManager.default.removeItem(at: LocalPHI.exports.appendingPathComponent(name)) }
        }
        let kind = control.hasSuffix("backup") ? "backup" : "archive"
        let jobId = "0b6f2c1e-5d1a-4c55-9a3e-2f7d8c9b1a40" // a stored file is named only by a full UUID
        let usageJSON = String(decoding: try JSONEncoder().encode(usage), as: UTF8.self)
        let job = #"{"id":"JOB","kind":"KIND","status":"ready","created_at":"2026-10-20T12:00:00Z","byte_size":4}"#.replacingOccurrences(of: "KIND", with: kind).replacingOccurrences(of: "JOB", with: jobId)
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/me") {
                return .init(status: 200, contentType: "application/json", body: #"{"id":"u1","email":"synthetic@example.com","display_name":"Alex","units":[],"country":"GB"}"#)
            }
            if path.hasSuffix("/usage") { return .init(status: 200, contentType: "application/json", body: usageJSON) }
            if path.hasSuffix("/auth/2fa/status") {
                return .init(status: 200, contentType: "application/json", body: #"{"enabled":false,"recovery_acknowledged":true,"recovery_codes_remaining":0}"#)
            }
            if path.hasSuffix("/auth/step-up") {
                return .init(status: 200, contentType: "application/json", body: #"{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}"#)
            }
            if path.hasSuffix("/exports"), request.httpMethod == "GET" {
                return .init(status: 200, contentType: "application/json", body: "[\(job)]")
            }
            if path.hasSuffix("/exports"), request.httpMethod == "POST" {
                return .init(status: 200, contentType: "application/json", body: job)
            }
            if path.hasSuffix("/archive") || path.hasSuffix("/backup") || path.hasSuffix("/download") {
                return .init(status: 200, contentType: "application/zip", body: "file")
            }
            XCTFail("Unexpected request: \(request.httpMethod ?? "") \(path)")
            return .init(status: 404, contentType: "application/json", body: "{}")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vm = MainViewModel(repo: DossierMDRepository(api: api.provingPasswords(), tokens: tokens), startBackgroundWork: false)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Alex","units":[],"country":"GB"}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family", selfMemberId: nil, role: "owner", usage: usage, flagResolution: .resolved)
        let host = DecimalFormHost(
            // A hosted view reads its scene as in the background, where the export list pauses its reads.
            DataExportScreen(vm: vm, session: session).environment(\.scenePhase, .active), inScene: true)
        defer { host.close() }
        XCTAssertTrue(host.hasWindowScene, "A scene is required to exercise the real share sheet")
        XCTAssertFalse(usage.archive_import_enabled)
        if control == "archive" {
            // Twin: web DataExportPage.test.tsx ↔ Android DataExportCopyTest.
            // Read the expanded screen, not just the copy constants.
            try await host.reveal(DataPortabilityCopy.advancedTitle)
            try await host.activate(DataPortabilityCopy.advancedTitle)
            try await host.reveal("JSON includes people, relationships, medical records and document metadata, without original file bytes.")
            try await host.reveal("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.")
        }
        let label: String
        switch control {
        case "archive":
            label = DataPortabilityCopy.archiveAction
            try await host.reveal(label)
            XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.notEnabled) })
            try await host.toggle("\(DataPortabilityCopy.plainAck) \(DataPortabilityCopy.plainAckDetail)")
            // Off again forgets the agreement: it was given for a protected file.
            try await host.toggle("Protect with a passphrase")
            try await host.toggle("Protect with a passphrase")
            try await host.reveal(label)
            XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.notEnabled) })
            try await host.toggle("Protect with a passphrase")
            try await host.reveal("Archive passphrase")
            try await host.paste("captured-passphrase", into: host.field("Archive passphrase"))
            try await host.toggle("\(DataPortabilityCopy.protectedAck) \(DataPortabilityCopy.protectedAckDetail)")
        case "backup": label = DataPortabilityCopy.backupAction
        case "prepare-archive": label = "Prepare archive"
        case "prepare-backup": label = "Prepare backup"
        default: label = "Download export"
        }
        try await host.reveal(label)
        try await host.activate(label)
        try await host.reveal("Cancel")
        try await host.activate("Cancel")
        try await host.waitFor { host.presentedController == nil }
        XCTAssertTrue(operations.isEmpty, "\(control), \(usage.plan ?? "") cancellation")
        XCTAssertEqual(files, before)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/auth/step-up").count, 0)

        try await host.reveal(label)
        try await host.activate(label)
        try await host.reveal("Current password")
        try await host.paste("synthetic-password", into: host.field("Current password"))
        try await host.activate("Confirm")
        try await host.waitFor { self.operations.count == 1 }
        let sent = try XCTUnwrap(operations.first)
        XCTAssertEqual(sent.request.value(forHTTPHeaderField: "X-Step-Up-Token"), "receipt")
        let expectedPath = control.hasPrefix("prepare") ? "/exports" :
            control.hasPrefix("ready") ? "/exports/\(jobId)/download" : "/\(kind)"
        XCTAssertTrue(sent.request.url!.path.hasSuffix("/families/family\(expectedPath)"))
        XCTAssertEqual(sent.request.httpMethod, control.hasPrefix("prepare") ? "POST" : "GET")
        XCTAssertNil(sent.request.value(forHTTPHeaderField: "X-Archive-Passphrase"), "the passphrase stays on the phone")
        if control.hasPrefix("prepare") {
            let body = try JSONDecoder().decode(ExportRequest.self, from: XCTUnwrap(sent.body))
            XCTAssertEqual(body.kind, kind)
            try await host.waitFor { host.presentedController == nil }
            XCTAssertEqual(files, before)
        } else {
            try await host.waitFor { host.presentedController is UIActivityViewController }
            XCTAssertEqual(files.subtracting(before).count, 1)
            if control == "archive" {
                let name = try XCTUnwrap(files.subtracting(before).first)
                let shared = try Data(contentsOf: LocalPHI.exports.appendingPathComponent(name))
                XCTAssertTrue(shared.starts(with: Data("DMARC1".utf8)), "protected on the phone")
            }
            let share = try XCTUnwrap(host.presentedController as? UIActivityViewController)
            share.completionWithItemsHandler?(nil, false, nil, nil)
            share.dismiss(animated: false)
            try await host.waitFor { self.files == before && host.presentedController == nil }
        }
        XCTAssertEqual(operations.count, 1)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/auth/step-up").count, 1)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/billing").count, 0)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Import archive (.zip or .enc)" })
    }
}

private extension UIScene {
    private static var countedAsActive = false

    static func countAsActive(_ on: Bool) {
        guard on != countedAsActive,
              let original = class_getInstanceMethod(UIScene.self, #selector(getter: UIScene.activationState)),
              let replacement = class_getInstanceMethod(UIScene.self, #selector(UIScene.dm_test_activationState))
        else { return }
        method_exchangeImplementations(original, replacement)
        countedAsActive = on
    }

    @objc func dm_test_activationState() -> UIScene.ActivationState { .foregroundActive }
}
