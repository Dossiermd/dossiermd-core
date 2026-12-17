import XCTest
@testable import DossierMD

// TEMPORARY diagnostic (removed before merge): where do shell presentations go missing?
@MainActor final class ZzShellPresentationProbeTests: XCTestCase {
    func testIntimacyOpensWithoutADraft() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        RecoveryURLProtocol.route("/cycle-logs", .init(body: "[]"))
        try await h.activate("Add"); try await h.activate("Intimacy")
        try await h.assertText("View intimacy history")
    }
    func testDirtyMenuExitState() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        let dirtyBefore = h.vm.settingsDraftGuard.dirty
        try await h.activate("Menu"); try await h.activate("Dashboard")
        try await Task.sleep(nanoseconds: 3_000_000_000)
        XCTFail("dirtyBefore=\(dirtyBefore) dirty=\(h.vm.settingsDraftGuard.dirty) pending=\(h.vm.settingsDraftGuard.pending != nil) alert=\(h.containsText("Keep editing"))")
    }
    func testDirtyInPageExitState() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        try await h.activate("Back to settings")
        try await Task.sleep(nanoseconds: 3_000_000_000)
        XCTFail("in-page: dirty=\(h.vm.settingsDraftGuard.dirty) pending=\(h.vm.settingsDraftGuard.pending != nil) alert=\(h.containsText("Keep editing"))")
    }
}
