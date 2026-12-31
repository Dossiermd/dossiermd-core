import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// TWIN: Android SearchablePickerTest.kt. Requires the iOS XCTest host; not runnable on Linux.
@MainActor final class SearchablePickerTests: XCTestCase {
    private let options = (0...80).map { (String($0), "Option \($0)") }

    private func descendant<T: UIView>(_ view: UIView, _ type: T.Type) -> T? {
        if let match = view as? T { return match }
        return view.subviews.lazy.compactMap { self.descendant($0, type) }.first
    }

    private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<1500 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Picker did not settle after layout")
    }

    private func present() -> (UIWindow, UIHostingController<SearchPickerSheet>) {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        let presenter = UIViewController()
        window.rootViewController = presenter
        window.makeKeyAndVisible()
        let sheet = UIHostingController(rootView: SearchPickerSheet(
            title: "Country", sections: [PickerSection(title: nil, options: options)], value: "60", keywords: [:], onPick: { _ in }))
        sheet.modalPresentationStyle = .pageSheet
        presenter.present(sheet, animated: false)
        return (window, sheet)
    }

    func testFirstPresentationDefersScrollingUntilCommittedRowIsLaidOut() async throws {
        let (window, sheet) = present()
        defer { window.isHidden = true }
        try await waitFor { self.descendant(sheet.view, UIScrollView.self)?.contentOffset.y ?? 0 > 500 }
        let scroll = try XCTUnwrap(descendant(sheet.view, UIScrollView.self))
        XCTAssertGreaterThan(scroll.contentOffset.y, 500)
    }

    func testClearAndPunctuationReturnToCommittedRowAfterSearching() async throws {
        let (window, sheet) = present()
        defer { window.isHidden = true }
        try await waitFor { self.descendant(sheet.view, UIScrollView.self)?.contentOffset.y ?? 0 > 500 }
        let field = try XCTUnwrap(descendant(sheet.view, UITextField.self))
        let scroll = try XCTUnwrap(descendant(sheet.view, UIScrollView.self))
        for query in ["", "---"] {
            field.text = "Option 1"
            field.sendActions(for: .editingChanged)
            try await waitFor { scroll.contentOffset.y < 1 }
            field.text = query
            field.sendActions(for: .editingChanged)
            try await waitFor { scroll.contentOffset.y > 500 }
            XCTAssertGreaterThan(scroll.contentOffset.y, 500)
        }
    }
}
