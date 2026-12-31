import XCTest
import SwiftUI
import UIKit

/// Test-only UI discovery and interaction; real forms retain their save logic.
@MainActor final class DecimalFormHost<Content: View> {
    private let window: UIWindow
    private let controller: UIHostingController<Content>
    private var closed = false
    private weak var previousWindow: UIWindow?

    init(_ content: Content, inScene: Bool = false) {
        previousWindow = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            .flatMap(\.windows).first { $0.isKeyWindow }
        controller = UIHostingController(rootView: content)
        if inScene, let scene = previousWindow?.windowScene {
            window = UIWindow(windowScene: scene)
            window.frame = CGRect(x: 0, y: 0, width: 390, height: 844)
        } else {
            window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        }
        window.rootViewController = controller
        window.makeKeyAndVisible()
    }

    var accessibleObjects: [NSObject] { accessibleObjects(in: window) }
    func accessibleObjects(in root: UIView) -> [NSObject] {
        var visited = Set<ObjectIdentifier>()
        func walk(_ object: NSObject) -> [NSObject] {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return [] }
            var result = [object]
            if let view = object as? UIView { result += view.subviews.flatMap { walk($0) } }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count {
                    if let child = object.accessibilityElement(at: i) as? NSObject { result += walk(child) }
                }
            }
            return result
        }
        return walk(root)
    }

    /// Fields a person could see: a lazily recycled or mid-transition copy that SwiftUI keeps
    /// hidden (or outside the window) is not a second field.
    var fields: [UITextField] {
        // Through the accessibility tree, not the views alone: reading it is what makes SwiftUI put
        // the current label and hint on the field.
        accessibleObjects.compactMap { $0 as? UITextField }.filter { $0.window === window && isShown($0) }
    }
    /// What the window shows now, kept in the result bundle for a person to look at.
    func picture(_ name: String) -> XCTAttachment {
        let shown = XCTAttachment(image: UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        })
        shown.name = name
        shown.lifetime = .keepAlways
        return shown
    }

    var presentedController: UIViewController? { controller.presentedViewController }
    var hasWindowScene: Bool { window.windowScene != nil }

    /// Discover lazily published SwiftUI controls and bring their full frame into view. Waits as long
    /// as `waitFor`, because the control may depend on a read that has not been answered yet.
    func reveal(_ label: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        var initialized = Set<ObjectIdentifier>()
        for _ in 0..<1500 {
            window.layoutIfNeeded()
            let scrolls = accessibleObjects.compactMap { $0 as? UIScrollView }
            for scroll in scrolls where initialized.insert(ObjectIdentifier(scroll)).inserted {
                scroll.setContentOffset(CGPoint(x: 0, y: -scroll.adjustedContentInset.top), animated: false)
            }
            if let element = accessibleObjects.first(where: { $0.accessibilityLabel == label }) {
                let frame = window.screen.coordinateSpace.convert(element.accessibilityFrame, to: window)
                for scroll in scrolls { scroll.scrollRectToVisible(scroll.convert(frame, from: window), animated: false) }
                try await Task.sleep(nanoseconds: 20_000_000)
                return
            }
            for scroll in scrolls {
                let bottom = max(-scroll.adjustedContentInset.top, scroll.contentSize.height - scroll.bounds.height + scroll.adjustedContentInset.bottom)
                let next = scroll.contentOffset.y + scroll.bounds.height / 2
                scroll.setContentOffset(CGPoint(x: 0, y: next > bottom ? -scroll.adjustedContentInset.top : next), animated: false)
            }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        let shown = accessibleObjects.compactMap(\.accessibilityLabel).filter { !$0.isEmpty }.prefix(40)
        XCTFail("Control did not render: \(label)\(where_(file, line)). On screen: \(Array(shown))", file: file, line: line)
        throw NSError(domain: "DecimalFormHost.reveal", code: 1)
    }

    func toggle(_ label: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        try await reveal(label, file: file, line: line)
        let element = try XCTUnwrap(accessibleObjects.first { $0.accessibilityLabel == label && ($0 is UISwitch || $0.accessibilityValue != nil) })
        if let control = element as? UISwitch {
            control.setOn(!control.isOn, animated: false)
            control.sendActions(for: .valueChanged)
        } else { XCTAssertTrue(element.accessibilityActivate()) }
        try await settle()
    }

    /// Lets SwiftUI render the state the last action wrote. A text field resigned before its form
    /// redraws falls back to the text SwiftUI last gave it, and a tab's fields exist only after a redraw.
    func settle() async throws {
        for _ in 0..<2 {
            window.layoutIfNeeded()
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        window.layoutIfNeeded()
        // A person cannot act on a sheet that is still opening or closing; UIKit drops what is presented then.
        for _ in 0..<150 where transitioning { try await Task.sleep(nanoseconds: 20_000_000) }
    }

    private var transitioning: Bool {
        var next = controller.presentedViewController
        while let shown = next {
            if shown.isBeingPresented || shown.isBeingDismissed { return true }
            next = shown.presentedViewController
        }
        return false
    }

    func field(_ label: String, file: StaticString = #filePath, line: UInt = #line) throws -> UITextField {
        let matches = fields.filter { $0.accessibilityLabel == label || $0.placeholder == label }
        let described = matches.map { "\($0.text ?? "nil")@\($0.convert($0.bounds, to: window).integral)" }
        XCTAssertEqual(matches.count, 1, "Expected one field labelled \(label)\(where_(file, line)): \(described)", file: file, line: line)
        guard matches.count == 1 else { throw NSError(domain: "DecimalFormHost.field", code: 1) }
        return matches[0]
    }

    /// Replaces the whole text of `field`. The field is told what the keyboard would tell it, but
    /// never becomes first responder: on a shared CI simulator the system keyboard can hang for
    /// minutes. Call `endTyping` once the form has rendered.
    static func enterText(_ text: String, into field: UITextField) {
        let delegate = field.delegate
        _ = delegate?.textFieldShouldBeginEditing?(field)
        delegate?.textFieldDidBeginEditing?(field)
        field.sendActions(for: .editingDidBegin)
        let all = NSRange(location: 0, length: (field.text ?? "").utf16.count)
        if delegate?.textField?(field, shouldChangeCharactersIn: all, replacementString: text) ?? true {
            field.text = text
            field.sendActions(for: .editingChanged)
            delegate?.textFieldDidChangeSelection?(field)
        }
    }

    static func endTyping(in field: UITextField) {
        let delegate = field.delegate
        _ = delegate?.textFieldShouldEndEditing?(field)
        delegate?.textFieldDidEndEditing?(field)
        field.sendActions(for: .editingDidEnd)
    }

    func paste(_ text: String, into field: UITextField, file: StaticString = #filePath, line: UInt = #line) async throws {
        // A form that has just saved keeps its fields locked until the answer is applied.
        try await waitFor(file: file, line: line) { field.isEnabled }
        // Some forms focus a field as they open. Put that keyboard away first.
        window.endEditing(true)
        try await settle()
        Self.enterText(text, into: field)
        try await waitFor(file: file, line: line) { field.text == text }
        try await settle()
        Self.endTyping(in: field)
        try await settle()
        XCTAssertEqual(field.text, text, "after resigning\(where_(file, line))", file: file, line: line)
    }

    func activate(_ label: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        try await settle()
        if AlertActions.choose(label) { try await settle(); return }
        try await waitFor(file: file, line: line) { AlertActions.presentedAlert()?.actions.contains { $0.title == label && $0.isEnabled } == true || self.accessibleObjects.contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) && !$0.accessibilityTraits.contains(.notEnabled) } }
        try await settle()
        if AlertActions.choose(label) { try await settle(); return }
        let matches = accessibleObjects.filter { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
        XCTAssertEqual(matches.count, 1, "Expected one button labelled \(label)\(where_(file, line))", file: file, line: line)
        guard matches.count == 1 else { throw NSError(domain: "DecimalFormHost.activate", code: 1) }
        let button = matches[0]
        XCTAssertFalse(button.accessibilityTraits.contains(.notEnabled))
        if let control = button as? UIButton { control.sendActions(for: .touchUpInside) }
        else { XCTAssertTrue(button.accessibilityActivate()) }
        try await settle()
    }

    func waitFor(file: StaticString = #filePath, line: UInt = #line, _ predicate: () -> Bool) async throws {
        // At least thirty seconds: on an overloaded CI simulator running two clones a save or a read
        // has taken over ten; a settled form returns at once. Counted in checks, so a stall of the
        // whole simulator doesn't use up the wait.
        for _ in 0..<1500 {
            if predicate() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        // Name what is on screen and what was sent, so a stuck form says where it stopped.
        let shown = accessibleObjects.compactMap(\.accessibilityLabel).filter { !$0.isEmpty }.prefix(40)
        let sent = RepoStubURLProtocol.requests.map { "\($0.request.httpMethod ?? "") \($0.request.url?.path ?? "")" }
        let typed = fields.map { "\($0.accessibilityLabel ?? $0.placeholder ?? "")=\($0.text ?? "")" }
        let disabled = accessibleObjects.filter { $0.accessibilityTraits.contains(.button) && $0.accessibilityTraits.contains(.notEnabled) }
            .compactMap(\.accessibilityLabel)
        var presented: [String] = []
        var next = controller.presentedViewController
        while let shown = next { presented.append("\(type(of: shown))\(shown.isBeingDismissed ? " (dismissing)" : "")"); next = shown.presentedViewController }
        XCTFail("Decimal form did not settle within 30 seconds\(where_(file, line)). On screen: \(Array(shown)); fields: \(typed); disabled: \(disabled); presented: \(presented); sent: \(sent)", file: file, line: line)
        throw NSError(domain: "DecimalFormHost.waitFor", code: 1)
    }

    func close() {
        guard !closed else { return }
        closed = true
        window.isHidden = true
        previousWindow?.makeKeyAndVisible()
    }
}

/// False for a view SwiftUI keeps hidden or transparent, or one no longer in a window: a recycled
/// or mid-transition copy of a field is not one a person could type into.
@MainActor func isShown(_ view: UIView) -> Bool {
    guard view.window != nil else { return false }
    var current: UIView? = view
    while let ancestor = current {
        if ancestor.isHidden || ancestor.alpha < 0.01 { return false }
        current = ancestor.superview
    }
    return true
}

/// " (File.swift:12)", so a failure from a shared helper names the test line that called it.
func where_(_ file: StaticString, _ line: UInt) -> String {
    " (\(("\(file)" as NSString).lastPathComponent):\(line))"
}
