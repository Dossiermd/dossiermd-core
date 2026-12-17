import XCTest
import SwiftUI
import UIKit

// TEMPORARY CI diagnostic for the hosted SwiftUI harness. Removed before merge.
@MainActor final class ZzHostDiagnosticTests: XCTestCase {
    private struct Probe: View {
        @State private var text = "abc"
        var body: some View {
            VStack {
                Text("Probe label")
                TextField("Probe field", text: $text)
                Button("Probe button") {}
            }
        }
    }

    private func count<T: UIView>(_ view: UIView, _ type: T.Type) -> Int {
        (view is T ? 1 : 0) + view.subviews.reduce(0) { $0 + count($1, type) }
    }

    private func accessibleLabels(_ root: NSObject) -> [String] {
        var seen = Set<ObjectIdentifier>()
        func walk(_ o: NSObject) -> [String] {
            guard seen.insert(ObjectIdentifier(o)).inserted else { return [] }
            var out = o.accessibilityLabel.map { [$0] } ?? []
            if let v = o as? UIView { out += v.subviews.flatMap { walk($0) } }
            let n = o.accessibilityElementCount()
            if n > 0 && n != NSNotFound { for i in 0..<n { if let c = o.accessibilityElement(at: i) as? NSObject { out += walk(c) } } }
            return out
        }
        return walk(root)
    }

    private func report(_ name: String, inScene: Bool) async throws -> String {
        let scenes = UIApplication.shared.connectedScenes
        let scene = scenes.compactMap { $0 as? UIWindowScene }.first
        let host = UIHostingController(rootView: Probe())
        let window: UIWindow
        if inScene, let scene { window = UIWindow(windowScene: scene); window.frame = CGRect(x: 0, y: 0, width: 390, height: 844) }
        else { window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844)) }
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for _ in 0..<50 { window.layoutIfNeeded(); try await Task.sleep(nanoseconds: 20_000_000) }
        var lines = [String]()
        lines.append("[\(name)] appState=\(UIApplication.shared.applicationState.rawValue) scenes=\(scenes.map { "\(type(of: $0)):\($0.activationState.rawValue)" })")
        lines.append("windowScene=\(window.windowScene != nil) key=\(window.isKeyWindow) hidden=\(window.isHidden) hostViewBounds=\(host.view.bounds) subviews=\(host.view.subviews.count)")
        lines.append("textFields=\(count(window, UITextField.self)) views=\(count(window, UIView.self)) voiceOver=\(UIAccessibility.isVoiceOverRunning)")
        lines.append("labels=\(accessibleLabels(window).prefix(20)) hostA11yCount=\(host.view.accessibilityElementCount())")
        lines.append("tree=\(String(host.view.description.prefix(300)))")
        return lines.joined(separator: "\n")
    }

    func testReportHostedSwiftUIState() async throws {
        var out = [try await report("noScene", inScene: false), try await report("inScene", inScene: true)]
        if let handle = dlopen("/usr/lib/libAccessibility.dylib", RTLD_NOW),
           let sym = dlsym(handle, "_AXSSetAutomationEnabled") {
            typealias SetFn = @convention(c) (Int32) -> Void
            unsafeBitCast(sym, to: SetFn.self)(1)
            try await Task.sleep(nanoseconds: 500_000_000)
            out.append(try await report("noScene+AX", inScene: false))
            out.append(try await report("inScene+AX", inScene: true))
        } else { out.append("libAccessibility unavailable") }
        XCTFail("HOSTDIAG\n" + out.joined(separator: "\n"))
    }
}
