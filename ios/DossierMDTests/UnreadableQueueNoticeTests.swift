import CryptoKit
import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// The shell's line for entries that cannot be read, and the one way to discard them.
/// TWIN: Android ui/OfflineBannerTest.kt (the "unreadable" and "discard" cases).
@MainActor final class UnreadableQueueNoticeTests: XCTestCase {
    private var tmp: URL!
    private var window: UIWindow?
    private let key = SymmetricKey(data: Data(repeating: 3, count: 32))
    private var file: URL { tmp.appendingPathComponent("user-1/queue.bin") }
    private let capturedAt: Int64 = 1_790_000_000_000

    override func setUp() async throws {
        tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    }

    override func tearDown() async throws {
        window?.rootViewController?.dismiss(animated: false)
        window?.isHidden = true
        window?.rootViewController = nil
        window = nil
        try? FileManager.default.removeItem(at: tmp)
    }

    /// Byte-identical with Android ui/UnreadableQueueNotice.kt.
    func testTheDiscardCopy() {
        XCTAssertEqual(DISCARD_UNREADABLE, "Discard unreadable entries")
        XCTAssertEqual(DISCARD_UNREADABLE_TITLE, "Discard unreadable entries?")
        XCTAssertEqual(DISCARD_UNREADABLE_FAILED, "Couldn't discard the unreadable entries. Try again.")
        XCTAssertEqual(unreadableEntriesLine(1), "1 entry waiting to be sent can't be read by this app. It is kept.")
        XCTAssertEqual(unreadableEntriesLine(2), "2 entries waiting to be sent can't be read by this app. They are kept.")
        XCTAssertEqual(discardUnreadableBody(.entries), "These entries were waiting to be sent, and DossierMD may never have received them. Discarding deletes them from this device, and they can't be recovered. Entries that can be read stay. Check your saved history before you enter any of them again.")
        XCTAssertEqual(discardUnreadableBody(.file), "The entries on this device were waiting to be sent, and DossierMD may never have received them. Discarding deletes all of them from this device, and they can't be recovered. Check your saved history before you enter any of them again.")
        XCTAssertEqual(unreadableEntryLabel(UnreadableEntry(kind: nil, capturedAtEpochMs: nil)), "Entry")
        XCTAssertEqual(unreadableEntryLabel(UnreadableEntry(kind: "dose_log", capturedAtEpochMs: capturedAt)), "Dose log · \(fmtInstant(capturedAt))")
    }

    func testEntriesAreListedAndDiscardedOnlyAfterAConfirmation() async throws {
        let good = #"{"idempotencyKey":"key-1-aaaaaaaa","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}","capturedAtEpochMs":7}"#
        try seal(#"{"schema_version":1,"entries":[\#(good),{"kind":"dose_log","capturedAtEpochMs":\#(capturedAt)},42]}"#)
        let bytes = try Data(contentsOf: file)
        let queue = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "user-1")
        let host = await show(queue)
        let line = unreadableEntriesLine(2)
        try await until("the line") { self.labels(host).contains(line) }

        try activate(DISCARD_UNREADABLE, host)
        try await until("the confirmation") { self.labels(host).contains(discardUnreadableBody(.entries)) }
        XCTAssertTrue(labels(host).contains("Dose log · \(fmtInstant(capturedAt))"))
        XCTAssertTrue(labels(host).contains("Entry"))
        try activate("Cancel", host)
        try await until("the confirmation to close") { host.presentedViewController == nil }
        XCTAssertEqual(try Data(contentsOf: file), bytes, "cancelling changes nothing")
        XCTAssertTrue(labels(host).contains(line))

        try activate(DISCARD_UNREADABLE, host)
        try await until("the confirmation again") { self.labels(host).contains("Discard") }
        try activate("Discard", host)
        try await until("the line to go") { !self.labels(host).contains(line) }
        let left = await OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "user-1").snapshot()
        XCTAssertEqual(left.map(\.idempotencyKey), ["key-1-aaaaaaaa"])
        XCTAssertEqual(queue.unreadableNow(), UnreadableQueue())
    }

    /// A phone that is still locked is not damage: the line, and no way to delete.
    func testAQueueThatMayOpenLaterOffersNoDiscard() async throws {
        try seal("not json")
        let host = await show(OfflineQueue(baseDir: tmp, key: { nil }, userId: "user-1"))
        try await until("the line") { self.labels(host).contains(QUEUE_CANNOT_OPEN_MESSAGE) }
        XCTAssertFalse(labels(host).contains(DISCARD_UNREADABLE))
    }

    func testAnUnreadableFileOffersTheDiscard() async throws {
        try seal("not json")
        let host = await show(OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "user-1"))
        try await until("the line") { self.labels(host).contains(QUEUE_CANNOT_OPEN_MESSAGE) }
        XCTAssertTrue(labels(host).contains(DISCARD_UNREADABLE))
    }

    // MARK: - Harness

    /// The shell's part: read the queue again whenever it says it changed.
    private struct Shell: View {
        let queue: OfflineQueue
        @State private var state: UnreadableQueue
        init(queue: OfflineQueue) { self.queue = queue; _state = State(initialValue: queue.unreadableNow()) }
        var body: some View {
            VStack { UnreadableQueueNotice(queue: queue, state: state) }
                .onReceive(NotificationCenter.default.publisher(for: OfflineQueue.didChange)) { _ in state = queue.unreadableNow() }
        }
    }

    private func seal(_ plaintext: String) throws {
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try VaultCodec.seal(key, Data(plaintext.utf8), VaultCodec.aad("user-1", "", "queue")).write(to: file)
    }

    private func show(_ queue: OfflineQueue) async -> UIViewController {
        _ = await queue.open()
        let host = UIHostingController(rootView: Shell(queue: queue))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host
        window.makeKeyAndVisible()
        self.window = window
        return host
    }

    private func until(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0 ..< 500 {
            window?.layoutIfNeeded()
            if condition() { return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("timed out waiting for \(what)")
    }

    private func activate(_ label: String, _ host: UIViewController) throws {
        let element = try XCTUnwrap(elements(host).last { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }, label)
        XCTAssertTrue(element.accessibilityActivate(), label)
    }

    private func labels(_ host: UIViewController) -> [String] { elements(host).compactMap(\.accessibilityLabel) }

    private func elements(_ host: UIViewController) -> [NSObject] {
        var found: [NSObject] = []
        var visited = Set<ObjectIdentifier>()
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            found.append(object)
            if let view = object as? UIView { view.subviews.forEach(collect) }
            if let children = object.accessibilityElements {
                children.compactMap { $0 as? NSObject }.forEach(collect)
            } else {
                let count = object.accessibilityElementCount()
                if count > 0 && count < 500 {
                    for index in 0 ..< count { if let child = object.accessibilityElement(at: index) as? NSObject { collect(child) } }
                }
            }
        }
        collect(host.view)
        if let presented = host.presentedViewController { collect(presented.view) }
        return found
    }
}
