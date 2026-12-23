import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twin: web DecimalInput.test.tsx ↔ Android DecimalFieldTest.kt. Requires a Mac XCTest host.
@MainActor final class DecimalFieldTests: XCTestCase {
    private struct Harness: View {
        @State private var text = ""
        var compact = false
        let onChange: (String, Double?) -> Void
        var body: some View { DecimalField("Value", text: $text, compact: compact, onChange: onChange) }
    }

    private func descendant<T: UIView>(_ view: UIView, _ type: T.Type) -> T? {
        if let match = view as? T { return match }
        return view.subviews.lazy.compactMap { self.descendant($0, type) }.first
    }

    private func waitFor(_ condition: () -> Bool) async throws {
        // Ten seconds, as in DecimalFormHost.waitFor.
        for _ in 0..<500 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Decimal field did not settle")
        throw NSError(domain: "DecimalFieldTests", code: 1)
    }

    func testHintAndErrorAreAnnouncedOnceOnTheField() async throws {
        let host = DecimalFormHost(DecimalField("Amount", text: .constant("1e3"), error: DECIMAL_HINT,
            onChange: { _, _ in }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Amount" } }
        let field = try host.field("Amount")
        XCTAssertEqual(field.accessibilityHint, DECIMAL_HINT)
        XCTAssertEqual(field.text, "1e3")
        XCTAssertEqual(field.keyboardType, .decimalPad)
        XCTAssertEqual(host.accessibleObjects.filter { $0.accessibilityLabel == DECIMAL_HINT }.count, 0)
    }

    func testHintIsDrawnOnlyUnderAnEntryThatCannotBeRead() {
        func height(_ raw: String) -> CGFloat {
            UIHostingController(rootView: DecimalField("Amount", text: .constant(raw), onChange: { _, _ in }))
                .sizeThatFits(in: CGSize(width: 320, height: 1000)).height
        }
        let calm = height("")
        XCTAssertEqual(height("6,"), calm, accuracy: 0.5)
        XCTAssertGreaterThan(height("1,200.5"), calm + 10)
        XCTAssertEqual(height("1200.5"), calm, accuracy: 0.5)
    }

    func testGroupedFieldsRetainTheHintAndTheirOwnError() async throws {
        for compact in [false, true] {
            for error in [nil, "Enter a number.", DECIMAL_HINT] as [String?] {
                let host = DecimalFormHost(DecimalField("Amount", text: .constant("6,"), error: error,
                    showHint: false, compact: compact, onChange: { _, _ in }))
                defer { host.close() }
                try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Amount" } }
                let field = try host.field("Amount")
                XCTAssertEqual(field.accessibilityHint, error == "Enter a number." ? "Enter a number. \(DECIMAL_HINT)" : DECIMAL_HINT)
                XCTAssertEqual(field.text, "6,")
                XCTAssertEqual(host.accessibleObjects.filter { $0.accessibilityLabel == DECIMAL_HINT }.count, 0)
            }
        }
    }

    func testClipboardPasteKeepsDecimalAndInvalidTextOnScreen() async throws {
        var raw: String?
        var parsed: Double?
        let host = UIHostingController(rootView: Harness(onChange: { raw = $0; parsed = $1 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host
        window.makeKeyAndVisible()
        let oldClipboard = UIPasteboard.general.items
        defer {
            UIPasteboard.general.items = oldClipboard
            window.isHidden = true
        }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        XCTAssertEqual(field.keyboardType, .decimalPad)
        for (pasted, expected) in [("6,2", Optional(6.2)), ("-0,5", Optional(-0.5)), ("5,", Optional(5.0)), ("6,,2", nil)] {
            XCTAssertTrue(field.becomeFirstResponder())
            field.selectedTextRange = field.textRange(from: field.beginningOfDocument, to: field.endOfDocument)
            UIPasteboard.general.string = pasted
            field.paste(nil)
            try await waitFor { raw == pasted }
            XCTAssertEqual(field.text, pasted)
            XCTAssertEqual(parsed, expected)
            field.resignFirstResponder()
            XCTAssertEqual(field.text, pasted)
        }
    }

    func testCompactFieldKeepsRawPastesAndTheDecimalKeyboard() async throws {
        var parsed: Double?
        let host = DecimalFormHost(Harness(compact: true, onChange: { _, value in parsed = value }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value" } }
        let field = try host.field("Value")
        XCTAssertEqual(field.keyboardType, .decimalPad)
        for (raw, expected) in [("6,", Optional(6.0)), ("6,2", Optional(6.2)), ("1e3", nil)] {
            try await host.paste(raw, into: field)
            XCTAssertEqual(parsed, expected); XCTAssertEqual(field.text, raw)
        }
    }

    func testDisabledFieldKeepsItsControlledText() async throws {
        let host = UIHostingController(rootView: DecimalField("Value", text: .constant("6,2"), enabled: false,
            onChange: { _, _ in XCTFail("A disabled field cannot change") }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        XCTAssertFalse(field.isEnabled)
        XCTAssertEqual(field.text, "6,2")
    }

    func testCallerPlaceholderDoesNotBecomeTheDraft() async throws {
        let host = UIHostingController(rootView: DecimalField("Value", text: .constant(""),
            placeholder: "Tap to enter", onChange: { _, _ in }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await waitFor { self.descendant(host.view, UITextField.self) != nil }
        let field = try XCTUnwrap(descendant(host.view, UITextField.self))
        XCTAssertEqual(field.placeholder, "Tap to enter")
        XCTAssertEqual(field.text, "")
    }

    /// Lets SwiftUI render the typed text before the field is left, as DecimalFormHost.settle does.
    private func settle(_ window: UIWindow) async throws {
        for _ in 0..<2 {
            window.layoutIfNeeded()
            try await Task.sleep(nanoseconds: 20_000_000)
        }
    }

    func testMeasurementFormRejectsNegativeTypingAndKeepsItsBlankHint() async throws {
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "m", onDismiss: {},
            onSave: { _ in XCTFail("Opening or typing must not save") }, lockedMetric: "blood_pressure"))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Systolic" } }
        let field = try host.field("Systolic")
        XCTAssertEqual(field.placeholder, "Tap to enter")
        // Text the form refuses is put back only when real editing ends, so the field needs focus.
        // An empty input view keeps the system keyboard, which can hang on a shared CI simulator, away.
        field.resignFirstResponder()
        field.inputView = UIView()
        for (typed, expected) in [("-5", ""), ("120,5", "120,5"), ("−5", "120,5"), ("", "")] {
            XCTAssertTrue(field.becomeFirstResponder())
            field.selectAll(nil)
            if typed.isEmpty { field.deleteBackward() } else { field.insertText(typed) }
            try await host.settle()
            field.resignFirstResponder()
            try await host.waitFor { field.text == expected }
            XCTAssertEqual(field.placeholder, "Tap to enter")
        }
    }
}
