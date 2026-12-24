import XCTest
import SwiftUI
@testable import DossierMD

// Temporary measurement, removed before merge.
@MainActor final class ZThemeProbeTests: XCTestCase {
    private var scene: UIWindowScene { UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first! }
    private func name(_ s: UIUserInterfaceStyle) -> String { s == .dark ? "dark" : s == .light ? "light" : "none" }
    private func log(_ stage: String, _ extra: UIWindow? = nil) {
        var line = "PROBE \(stage): screen=\(name(UIScreen.main.traitCollection.userInterfaceStyle)) scene=\(name(scene.traitCollection.userInterfaceStyle))"
        for w in scene.windows {
            line += " | \(w === extra ? "PROBEWINDOW" : String(describing: type(of: w.rootViewController ?? UIViewController())).prefix(40).description)"
            line += " override=\(name(w.overrideUserInterfaceStyle)) trait=\(name(w.traitCollection.userInterfaceStyle)) vc=\(name(w.rootViewController?.overrideUserInterfaceStyle ?? .unspecified))/\(name(w.rootViewController?.traitCollection.userInterfaceStyle ?? .unspecified))"
        }
        print(line)
    }
    private func wait(_ s: Double) async throws { try await Task.sleep(nanoseconds: UInt64(s * 1_000_000_000)) }

    final class Flag: ObservableObject { @Published var on = true }
    struct Pref: View { @ObservedObject var f: Flag
        var body: some View { Color.red.preferredColorScheme(f.on ? .dark : nil) } }
    struct Win: UIViewRepresentable { let dark: Bool
        func makeUIView(context: Context) -> V { V() }
        func updateUIView(_ v: V, context: Context) { v.dark = dark; v.apply() }
        final class V: UIView { var dark = false
            func apply() { window?.overrideUserInterfaceStyle = dark ? .dark : .unspecified }
            override func didMoveToWindow() { super.didMoveToWindow(); apply() } } }
    struct Direct: View { @ObservedObject var f: Flag
        var body: some View { Color.red.background { Win(dark: f.on) } } }

    private func window(_ v: some View) -> UIWindow {
        let w = UIWindow(windowScene: scene); w.rootViewController = UIHostingController(rootView: v); w.makeKeyAndVisible(); return w
    }

    func testMeasure() async throws {
        try await wait(2); log("app signed out")
        ClientUpgradeState.shared.raise(); try await wait(1); log("app cover gone")
        try await wait(3); log("app cover gone +3s")
        let a = Flag(), wa = window(Pref(f: a)); try await wait(1); log("pref dark (app nil)", wa)
        a.on = false; try await wait(1); log("pref nil (app nil)", wa); wa.isHidden = true; wa.windowScene = nil
        let b = Flag(), wb = window(Direct(f: b)); try await wait(1); log("direct dark (app nil)", wb)
        b.on = false; try await wait(1); log("direct off (app nil)", wb); wb.isHidden = true; wb.windowScene = nil
        ClientUpgradeState.shared.clear(); try await wait(1); log("app cover back")
        ClientUpgradeState.shared.raise(); try await wait(1); log("app cover gone again")
        ClientUpgradeState.shared.clear(); try await wait(1); log("app signed out again")
        let c = Flag(), wc = window(Pref(f: c)); try await wait(1); log("pref dark (app dark)", wc)
        c.on = false; try await wait(1); log("pref nil (app dark)", wc); wc.isHidden = true; wc.windowScene = nil
    }
}
