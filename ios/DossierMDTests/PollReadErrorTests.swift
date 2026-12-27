import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twins: web feedback.test.tsx ↔ Android ScopedReadStateTest.
// Requires the iOS XCTest host; actual VoiceOver frequency remains a device check.
@MainActor final class PollReadErrorTests: XCTestCase {
    func testDesignedSentenceIsNotLayeredWithAGenericReasonAndKeepsItsReference() async throws {
        let reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        let message = "The record could not be read. Try again to see the doses recorded for this person."
        let host = UIHostingController(rootView: PollReadError(message: message, checking: false,
            retryLabel: "Try again", failure: ReadFailure(kind: .server, requestId: reference), onRetry: {}))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 640))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        try await waitForLabel(message, in: host.view)
        try await waitForLabel("Reference: \(reference)", in: host.view)
        XCTAssertFalse(labels(host.view).contains { $0.contains("DossierMD couldn't load this information.") })
        XCTAssertTrue(labels(host.view).contains("Try again"))
    }

    func testVisibleCopyChangesWithTheFailureAndStaysCurrentThroughUnchangedPolls() async throws {
        let box = PollReadErrorBox()
        let host = UIHostingController(rootView: PollReadErrorHarness(box: box))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 640))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        let server = "Couldn't refresh your readings. DossierMD couldn't load this information. Try again."
        try await waitForLabel(server, in: host.view)
        for checking in [true, false, true, false] {
            box.checking = checking
            box.reference = checking ? "c2959ed8-d071-45dd-970b-ad3570aeeae6" : "d2959ed8-d071-45dd-970b-ad3570aeeae6"
            try await waitForLabel("Reference: \(box.reference)", in: host.view)
            XCTAssertTrue(labels(host.view).contains(server))
        }
        box.message = "Couldn't load your readings."
        box.kind = .denied
        let denied = "Couldn't load your readings. You don't have access to this information."
        try await waitForLabel(denied, in: host.view)
        XCTAssertFalse(labels(host.view).contains(server))
        box.checking = true
        try await waitForLabel("Checking…", in: host.view)
        XCTAssertTrue(labels(host.view).contains(denied))
        box.checking = false
        box.kind = .removed
        try await waitForLabel("Couldn't load your readings. This information is no longer available.", in: host.view)
        XCTAssertFalse(labels(host.view).contains(denied))
    }

    private func waitForLabel(_ label: String, in view: UIView) async throws {
        for _ in 0..<1500 {
            view.layoutIfNeeded()
            if labels(view).contains(label) { return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("Read notice did not render current copy: \(label)")
    }

    private func labels(_ root: NSObject) -> [String] {
        var found: [String] = []
        var visited = Set<ObjectIdentifier>()
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            if let label = object.accessibilityLabel { found.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            if let elements = object.accessibilityElements {
                elements.compactMap { $0 as? NSObject }.forEach(collect)
            } else {
                let count = object.accessibilityElementCount()
                if count > 0 && count < 500 {
                    for index in 0..<count {
                        if let element = object.accessibilityElement(at: index) as? NSObject { collect(element) }
                    }
                }
            }
        }
        collect(root)
        return found
    }
}

@MainActor private final class PollReadErrorBox: ObservableObject {
    @Published var message = "Couldn't refresh your readings."
    @Published var kind = ReadFailureKind.server
    @Published var checking = false
    @Published var reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
}

private struct PollReadErrorHarness: View {
    @ObservedObject var box: PollReadErrorBox
    var body: some View {
        PollReadError(message: box.message, checking: box.checking,
            failure: ReadFailure(kind: box.kind, requestId: box.reference), includeReason: true, onRetry: { box.checking = true })
    }
}
