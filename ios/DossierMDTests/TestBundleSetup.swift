import Foundation
import XCTest
import SwiftUI
import UIKit

/// The test bundle's principal class (`NSPrincipalClass`), created by XCTest before any test runs.
///
/// SwiftUI publishes a hosted view's accessibility tree only while an assistive technology or UI
/// automation is on. A Mac running Xcode or Accessibility Inspector usually has it on; a fresh CI
/// simulator does not, so every test that finds controls by their accessible label saw an empty
/// tree. Turning automation on here gives every run the same tree.
@objc(DossierMDTestBundleSetup) final class TestBundleSetup: NSObject {
    override init() {
        super.init()
        TestBundleSetup.enableAccessibilityAutomation()
        XCTestObservationCenter.shared.addTestObserver(SceneDiag.shared)
        TestBundleSetup.attachSceneLessWindows()
    }

    /// Tests host views in `UIWindow(frame:)`. In a scene-based app such a window belongs to no
    /// scene, so it is never laid out or displayed and none of its controls can become first
    /// responder. Give it the app's own window scene when it is shown.
    static func attachSceneLessWindows() {
        let cls: AnyClass = UIWindow.self
        guard let original = class_getInstanceMethod(cls, #selector(UIWindow.makeKeyAndVisible)),
              let replacement = class_getInstanceMethod(cls, #selector(UIWindow.dm_test_makeKeyAndVisible))
        else { return }
        method_exchangeImplementations(original, replacement)
    }

    static func enableAccessibilityAutomation() {
        guard let handle = dlopen("/usr/lib/libAccessibility.dylib", RTLD_NOW),
              let symbol = dlsym(handle, "_AXSSetAutomationEnabled") else { return }
        typealias SetEnabled = @convention(c) (Int32) -> Void
        unsafeBitCast(symbol, to: SetEnabled.self)(1)
    }
}

final class SceneDiag: NSObject, XCTestObservation {
    static let shared = SceneDiag()
    var current = "launch", events: [String] = [], reported = 0
    override init() {
        super.init()
        for name in [UIScene.willDeactivateNotification, UIScene.didEnterBackgroundNotification, UIScene.didActivateNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { note in
                self.events.append("\(name.rawValue) in \(self.current) object \(type(of: note.object ?? "nil"))")
            }
        }
    }
    func testCaseWillStart(_ testCase: XCTestCase) { current = testCase.name }
    func testCaseDidFinish(_ testCase: XCTestCase) {
        guard events.count > reported else { return }
        reported = events.count
        let text = events.joined(separator: " | ")
        try? text.write(toFile: "/tmp/scene-diag-\(ProcessInfo.processInfo.processIdentifier).txt", atomically: true, encoding: .utf8)
    }
}

extension UIWindow {
    @objc fileprivate func dm_test_makeKeyAndVisible() {
        if windowScene == nil,
           let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first {
            let frame = self.frame
            windowScene = scene
            self.frame = frame
        }
        dm_test_makeKeyAndVisible() // the original, after the exchange
    }
}

/// Guards the harness above: a hosted SwiftUI view must expose its labels, or every hosted-view
/// test fails with "did not settle" instead of saying why.
@MainActor final class HostedAccessibilityTests: XCTestCase {
    private struct Probe: View {
        var body: some View {
            VStack {
                Text("Probe label")
                Button("Probe button") {}
            }
        }
    }

    private func labels(_ root: NSObject) -> [String] {
        var seen = Set<ObjectIdentifier>()
        func walk(_ object: NSObject) -> [String] {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return [] }
            var out = object.accessibilityLabel.map { [$0] } ?? []
            if let view = object as? UIView { out += view.subviews.flatMap { walk($0) } }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count { if let child = object.accessibilityElement(at: i) as? NSObject { out += walk(child) } }
            }
            return out
        }
        return walk(root)
    }

    func testHostedSwiftUIViewsExposeTheirAccessibleLabels() async throws {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = UIHostingController(rootView: Probe())
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for _ in 0..<100 {
            window.layoutIfNeeded()
            if labels(window).contains("Probe button") { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        let found = labels(window)
        XCTAssertTrue(found.contains("Probe label"), "Accessible labels: \(found)")
        XCTAssertTrue(found.contains("Probe button"), "Accessible labels: \(found)")
    }

    func testSceneLessWindowsAreShownInTheAppScene() async throws {
        let field = UITextField(frame: CGRect(x: 0, y: 0, width: 200, height: 44))
        let controller = UIViewController()
        controller.view.addSubview(field)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = controller
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        XCTAssertNotNil(window.windowScene)
        XCTAssertEqual(window.frame, CGRect(x: 0, y: 0, width: 390, height: 844))
        XCTAssertTrue(field.becomeFirstResponder())
        field.resignFirstResponder()
    }

    @MainActor private final class Chain: ObservableObject {
        @Published var first = false
        @Published var second = false
        @Published var alert = false
        var dismissals = 0
    }
    private struct ChainHost: View {
        @ObservedObject var chain: Chain
        var body: some View {
            Text("Chain root")
                .sheet(isPresented: $chain.first, onDismiss: { chain.dismissals += 1; chain.second = true }) { Text("First sheet") }
                .background { Color.clear.frame(width: 0, height: 0).sheet(isPresented: $chain.second) { Text("Second sheet") } }
                .alert("Chain alert", isPresented: $chain.alert) { Button("Chain OK") {} }
        }
    }

    /// The shell opens a sheet or alert from the previous sheet's onDismiss; the harness must
    /// show it as a phone does.
    func testAPresentationOpenedWhenASheetHasGoneIsShown() async throws {
        let chain = Chain()
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        let root = UIHostingController(rootView: ChainHost(chain: chain))
        window.rootViewController = root
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func top() -> UIViewController? { var c: UIViewController? = root; while let n = c?.presentedViewController { c = n }; return c }
        func until(_ what: String, _ condition: () -> Bool) async throws {
            for _ in 0..<500 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
            XCTFail("\(what): dismissals \(chain.dismissals), top \(String(describing: top().map { type(of: $0) })), labels \(labels(window))")
        }
        chain.first = true
        try await until("first sheet") { labels(window).contains("First sheet") }
        chain.first = false
        try await until("onDismiss ran") { chain.dismissals == 1 }
        try await until("second sheet") { labels(window).contains("Second sheet") }
        chain.second = false
        try await until("second gone") { root.presentedViewController == nil }
        chain.alert = true
        try await until("alert") { labels(window).contains("Chain OK") }
    }
}
