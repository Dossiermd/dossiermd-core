import XCTest
import UIKit
@testable import DossierMD

// TEMPORARY diagnostic (removed before merge): where do shell presentations go missing?
@MainActor final class ZzShellPresentationProbeTests: XCTestCase {
    private func chain(_ h: SettingsShellHarness) -> String {
        var parts: [String] = []
        var vc: UIViewController? = h.window.rootViewController
        while let next = vc?.presentedViewController {
            parts.append("\(type(of: next))\(next.isBeingPresented ? "+" : "")\(next.isBeingDismissed ? "-" : "")")
            vc = next
        }
        let g = h.vm.settingsDraftGuard
        return "[\(parts.joined(separator: ">"))] d=\(g.dirty) p=\(g.pending != nil)"
    }
    /// Samples the presentation chain every 100 ms for `seconds`, collapsing repeats.
    private func record(_ h: SettingsShellHarness, _ log: inout [String], _ tag: String, seconds: Double = 3) async {
        let start = Date()
        var last = ""
        while Date().timeIntervalSince(start) < seconds {
            let now = chain(h)
            if now != last { log.append("\(tag)@\(Int(Date().timeIntervalSince(start) * 1000)): \(now)"); last = now }
            try? await Task.sleep(nanoseconds: 100_000_000)
        }
    }
    func testIntimacyFromCleanSettings() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        RecoveryURLProtocol.route("/cycle-logs", .init(body: "[]"))
        var log: [String] = []
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.activate("Add"); await record(h, &log, "add", seconds: 1)
        try await h.activate("Intimacy"); await record(h, &log, "intimacy")
        XCTFail("clean: seen=\(h.containsText("View intimacy history")) \(log) labels=\(h.visibleLabels())")
    }
    func testIntimacyFromDirtySettings() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        RecoveryURLProtocol.route("/cycle-logs", .init(body: "[]"))
        var log: [String] = []
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        try await h.activate("Add"); await record(h, &log, "add", seconds: 1)
        try await h.activate("Intimacy"); await record(h, &log, "intimacy")
        XCTFail("dirty: seen=\(h.containsText("View intimacy history")) \(log) labels=\(h.visibleLabels())")
    }
    func testDirtyMenuExit() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        var log: [String] = []
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        log.append("edited \(chain(h))")
        do { try await h.activate("Menu") } catch { log.append("menu failed") }
        await record(h, &log, "menu", seconds: 1)
        log.append("labels \(h.visibleLabels())")
        do { try await h.activate("Dashboard") } catch { log.append("dashboard failed") }
        await record(h, &log, "dashboard")
        XCTFail("menu: alert=\(h.containsText("Keep editing")) \(log) labels=\(h.visibleLabels())")
    }
}
