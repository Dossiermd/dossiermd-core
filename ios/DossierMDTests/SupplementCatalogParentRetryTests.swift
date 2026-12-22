import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// A custom regimen's "Save to my medications"
/// catalogue item is the PARENT of the regimen create, under its own key. A parent failure reaches
/// the keyed runner, so a lost parent answer is Retry under the SAME parent key; a confirmed parent
/// is never posted again when the child is corrected; only a definitive parent refusal lets the
/// next Save mint a new parent key. Rendered through the real `AddSupplementDialog` over the real
/// ApiService. TWIN: Android ui/SupplementCatalogParentRetryTest.kt (same three cases).
@MainActor final class SupplementCatalogParentRetryTests: XCTestCase {
    private static let parentJson = #"{"id":"catalog-1","kind":"medication","name":"Fictional medicine","is_custom":true}"#
    private static let childJson = #"{"id":"supp-1","member_id":"m","kind":"medication","active":true,"name":"Fictional medicine","frequency":"daily","target_per_day":1,"started_on":"2026-10-16"}"#
    private var tokens: TokenStore!
    private var window: UIWindow!
    private var saved = 0

    override func setUp() async throws {
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); CreateSubmitStore.shared.clearAll()
        window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        saved = 0
    }

    override func tearDown() async throws {
        window.isHidden = true; window.rootViewController = nil
        tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); CreateSubmitStore.shared.clearAll()
    }

    private func requests(_ suffix: String) -> [String] {
        RepoStubURLProtocol.requests(pathSuffix: suffix, method: "POST").map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "" }
    }

    /// [parent] / [child] answer the n-th (0-based) POST to their endpoint.
    private func open(parent: @escaping (Int) -> RepoStubURLProtocol.Reply,
                      child: @escaping (Int) -> RepoStubURLProtocol.Reply) async throws {
        var parents = 0, children = 0
        let reads = CreateRetryFixtures.baseReads
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if request.httpMethod == "POST", path.hasSuffix("/supplement-catalog") { defer { parents += 1 }; return parent(parents) }
            if request.httpMethod == "POST", path.hasSuffix("/supplements") { defer { children += 1 }; return child(children) }
            if request.httpMethod == "GET", let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                return .init(status: 200, contentType: "application/json", body: body)
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: CreateRetryFixtures.Health())
        let host = UIHostingController(rootView: AddSupplementDialog(repo: repo, familyId: "family-1", memberId: "m",
            kind: "medication", onDismiss: {}, onSaved: { [weak self] in self?.saved += 1 }))
        window.rootViewController = host; window.makeKeyAndVisible()
        try await activate("Custom")
        try await waitFor { self.nameField() != nil }
        let name = try XCTUnwrap(nameField())
        name.becomeFirstResponder(); UIPasteboard.general.string = "Fictional medicine"; name.paste(nil); name.resignFirstResponder()
        try await activate("Save to my medications for next time")
    }
    // Built off the main actor: the stub answers on URLProtocol's own thread.
    private nonisolated static func json(_ status: Int, _ body: String) -> RepoStubURLProtocol.Reply {
        .init(status: status, contentType: "application/json", body: body)
    }
    private nonisolated static var lostAnswer: RepoStubURLProtocol.Reply {
        .init(status: 200, contentType: "application/json", body: "", error: URLError(.networkConnectionLost))
    }

    func testALostParentAnswerIsRetriedUnderTheSameParentKey() async throws {
        try await open(parent: { n in n == 0 ? Self.lostAnswer : Self.json(201, Self.parentJson) },
                       child: { _ in Self.json(201, Self.childJson) })
        try await activate("Add medication")
        try await waitFor { self.accessible(self.window).contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } }
        XCTAssertTrue(requests("/supplements").isEmpty, "the child never went out after a lost parent")
        try await activate("Retry")
        try await waitFor { self.saved == 1 }
        let parents = requests("/supplement-catalog")
        XCTAssertEqual(parents.count, 2)
        XCTAssertEqual(parents[0], parents[1], "one catalogue item: Retry keeps the parent key")
        XCTAssertEqual(requests("/supplements").count, 1)
    }

    func testAConfirmedParentIsNotRecreatedWhenTheChildIsCorrected() async throws {
        try await open(parent: { _ in Self.json(201, Self.parentJson) },
                       child: { n in n == 0 ? Self.json(422, #"{"detail":"Check the fictional dose"}"#) : Self.json(201, Self.childJson) })
        try await activate("Add medication")
        try await waitFor { self.requests("/supplements").count == 1 }
        try await activate("Add medication")
        try await waitFor { self.saved == 1 }
        XCTAssertEqual(requests("/supplement-catalog").count, 1, "the confirmed parent is never posted again")
        let children = requests("/supplements")
        XCTAssertEqual(children.count, 2)
        XCTAssertEqual(children[0], children[1], "a correction keeps the regimen attempt's key")
    }

    func testOnlyADefinitiveParentRefusalMintsANewParentKey() async throws {
        try await open(parent: { n in n == 0 ? Self.json(422, #"{"detail":"Check the fictional name"}"#) : Self.json(201, Self.parentJson) },
                       child: { _ in Self.json(201, Self.childJson) })
        try await activate("Add medication")
        try await waitFor { self.requests("/supplement-catalog").count == 1 }
        try await activate("Add medication")
        try await waitFor { self.saved == 1 }
        let parents = requests("/supplement-catalog")
        XCTAssertEqual(parents.count, 2)
        XCTAssertNotEqual(parents[0], parents[1], "nothing was filed, so the corrected parent is a new intent")
        XCTAssertEqual(requests("/supplements").count, 1)
    }

    // --- rendering helpers (as CreateFormWriteRetryTests) -----------------------------------

    private func nameField() -> UITextField? {
        textFields(window).first { $0.accessibilityLabel == "Name" || $0.placeholder == "Name" }
    }
    private func textFields(_ root: UIView) -> [UITextField] {
        ((root as? UITextField).map { [$0] } ?? []) + root.subviews.flatMap(textFields)
    }
    private func waitFor(_ condition: () -> Bool, line: UInt = #line) async throws {
        for _ in 0..<250 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
        throw NSError(domain: "SupplementCatalogParentRetryTests", code: 1,
            userInfo: [NSLocalizedDescriptionKey: "Timed out waiting for the real dialog (line \(line)). \(screenState())"])
    }
    /// What the dialog shows when a wait times out: its fields and every named element.
    private func screenState() -> String {
        let fields = textFields(window).map { "\($0.accessibilityLabel ?? $0.placeholder ?? "?")=\($0.text ?? "")" }
        let named = accessible(window).compactMap { o -> String? in
            guard let label = o.accessibilityLabel, !label.isEmpty else { return nil }
            return "\(label)[\(o.isAccessibilityElement ? "e" : "-")\(o.accessibilityTraits.contains(.button) ? "b" : "")\(o.accessibilityTraits.contains(.notEnabled) ? "x" : "")]"
        }
        return "Fields: \(fields). Named: \(named.prefix(60)). Posts: catalogue \(requests("/supplement-catalog").count), regimen \(requests("/supplements").count), saved \(saved)."
    }
    /// A toolbar button's text label and the button share the name; only the button activates, so
    /// buttons go first, then the nearest UIControl takes the tap (as CreateFormWriteRetryTests does).
    private func activate(_ label: String) async throws {
        func controls() -> [NSObject] {
            accessible(window).filter { $0.accessibilityLabel == label && $0.isAccessibilityElement && !$0.accessibilityTraits.contains(.notEnabled) }
        }
        try await waitFor { !controls().isEmpty }
        let matches = controls()
        let ordered = matches.filter { $0.accessibilityTraits.contains(.button) } + matches.filter { !$0.accessibilityTraits.contains(.button) }
        var activated = ordered.contains { $0.accessibilityActivate() }
        if !activated, let view = ordered.compactMap({ $0 as? UIView }).first {
            var ancestor: UIView? = view
            while let current = ancestor, !(current is UIControl) { ancestor = current.superview }
            if let control = ancestor as? UIControl { control.sendActions(for: .touchUpInside); activated = true }
        }
        XCTAssertTrue(activated, "\(label): \(screenState())")
    }
    private func accessible(_ root: NSObject) -> [NSObject] {
        var seen = Set<ObjectIdentifier>(), result: [NSObject] = []
        func collect(_ object: NSObject) {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return }
            result.append(object)
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count { if let child = object.accessibilityElement(at: i) as? NSObject { collect(child) } }
            }
        }
        collect(root); return result
    }

    /// A Retry resends the parent's first bytes: they are encoded once, with sorted keys.
    func testTheParentBodyIsEncodedOnceWithSortedKeys() throws {
        let body = SupplementCatalogCreate(kind: "medication", name: "Fictional medicine", default_dose: 1, default_unit: "tablet", form: "tablet", category: nil, unii: nil)
        let parent = SupplementCatalogParent(key: "k", body: body)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(parent.bodyJson.utf8)) as? [String: Any])
        XCTAssertEqual(object["name"] as? String, "Fictional medicine")
        let sorted = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        XCTAssertEqual(String(decoding: sorted, as: UTF8.self), parent.bodyJson)
    }
}
