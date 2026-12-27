import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

struct LiveSettingsShell: View {
    @ObservedObject var vm: MainViewModel
    var body: some View {
        if case .LoggedIn(let session) = vm.auth {
            MainShell(session: session).environmentObject(vm)
        } else { Text("No signed-in fixture") }
    }
}
@MainActor final class SettingsShellHarness {
    let fixture: VMFixture
    let vm: MainViewModel
    let window: UIWindow
    private var closed = false
    init(fixture: VMFixture, vm: MainViewModel, window: UIWindow) {
        self.fixture = fixture; self.vm = vm; self.window = window
    }
    static func open(usageCase: String, hidden: [String], width: CGFloat = 390, largeText: Bool = false, role: String = "owner", operatorFlags: [String: Bool] = ["email_in": true, "support": true, "public_api": true]) async throws -> SettingsShellHarness {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        ActivePerson.shared.clear()
        PendingNav.shared.route = nil; PendingNav.shared.inAppRoute = nil
        let url = try XCTUnwrap(Bundle(for: SettingsSectionsTests.self)
            .url(forResource: "settings_navigation_v1", withExtension: "json"))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let cases = try XCTUnwrap(json["usage_cases"] as? [[String: Any]])
        var usage = cases.first { $0["id"] as? String == usageCase } ?? [:]
        if usageCase != "loading" { XCTAssertFalse(usage.isEmpty, "Unknown usage case") }
        usage["preferred_taxonomy"] = "icd10"; usage["nutrition_units"] = "metric"
        usage["digest_email_enabled"] = false; usage["hide_past_reminders"] = true
        let usageBody = String(decoding: try JSONSerialization.data(withJSONObject: usage), as: UTF8.self)
        var me = try XCTUnwrap(JSONSerialization.jsonObject(with:
            Data(RecoveryURLProtocol.me("Sam Rivera").utf8)) as? [String: Any])
        if var units = me["units"] as? [[String: Any]] {
            for index in units.indices { units[index]["role"] = role }
            me["units"] = units
        }
        me["hidden_features"] = hidden; me["onboarding"] = ["welcome": "done"]
        me["country"] = "GB"; me["timezone"] = "Europe/London"
        me["disclaimer_acknowledged_at"] = "2026-10-19T12:00:00Z"
        RecoveryURLProtocol.route("/me", .init(body:
            String(decoding: try JSONSerialization.data(withJSONObject: me), as: UTF8.self)))
        RecoveryURLProtocol.route("/usage", .init(status: usageCase == "loading" ? 503 : 200, body: usageBody))
        let members = usage["soloMembers"] as? Bool == true ?
            #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"user_id":"user-1","journal_visibility":"private"}]"# :
            #"[{"id":"member-1","display_name":"Sam Rivera","is_self":true,"user_id":"user-1","journal_visibility":"private"},{"id":"member-2","display_name":"Alex Rivera","is_self":false,"user_id":"user-2","journal_visibility":"private"}]"#
        RecoveryURLProtocol.route("/members", .init(body: members))
        // The live API supplies explicit values; production never treats missing keys as enabled.
        let flagKeys = Set(HIDEABLE_FEATURES.map(\.key) + Array(flagByRoute.values) + ["intimacy_log", "hub_builder", "integration_file_import"])
        let flags = Dictionary(uniqueKeysWithValues: flagKeys.map { ($0, true) })
            .merging(operatorFlags) { _, override in override }
        RecoveryURLProtocol.route("/feature-flags", .init(body: String(decoding: try JSONEncoder().encode(flags), as: UTF8.self)))
        for path in ["/notifications", "/events", "/support/tickets", "/trusted-senders", "/memberships", "/invitations"] {
            RecoveryURLProtocol.route(path, .init(body: "[]"))
        }
        // Literal empty domain replies keep inventory journeys on real loaded screens.
        for path in ["/records", "/relationships", "/measurements", "/measurements/summary", "/metric-ranges", "/annotations", "/sleep-entries", "/journal-entries", "/food-entries", "/supplements", "/supplement-intakes", "/workouts", "/exercise-catalog", "/assessments", "/episodes", "/treatment-cycles", "/cycle-logs", "/pregnancies", "/newborn-logs", "/documents", "/collections", "/inbox", "/lab-panels", "/immunizations", "/insurance-policies", "/insurance-claims", "/medical-expenses", "/genetic-variants", "/care-providers", "/hereditary-risk", "/connections", "/report-templates", "/report-schedules", "/integrations", "/health-sources", "/import-runs", "/audit", "/devices", "/passkeys", "/api-tokens", "/hubs", "/hub-templates", "/routines", "/plans", "/assistant/threads"] {
            RecoveryURLProtocol.route(path, .init(body: "[]"))
        }
        RecoveryURLProtocol.route("/tree", .init(body: #"{"root_member_id":"member-1","nodes":[],"edges":[]}"#))
        RecoveryURLProtocol.route("/tree/connected", .init(body: #"{"root_logical_id":"member-1","nodes":[],"edges":[],"units":[]}"#))
        RecoveryURLProtocol.route("/family-history", .init(body: #"{"entries":[]}"#))
        RecoveryURLProtocol.route("/shares/overview", .init(body: #"{"items":[],"report_schedules":[]}"#))
        RecoveryURLProtocol.route("/sharing-policy", .init(body: #"{"enabled":false,"max_degree":2,"only_hereditary":true,"receive_history_alerts":false}"#))
        RecoveryURLProtocol.route("/assistant/status", .init(body: #"{"configured":false,"reachable":false,"chat_provider":"none"}"#))
        RecoveryURLProtocol.route("/questionnaire-catalog", .init(body: #"{"questionnaires":[]}"#))
        RecoveryURLProtocol.route("/lab-catalog", .init(body: #"{"panels":[],"analytes":[]}"#))
        RecoveryURLProtocol.route("/travel-catalog", .init(body: #"{"destinations":[],"disclaimer":"Fictional test catalog"}"#))
        RecoveryURLProtocol.route("/data-quality", .init(body: #"{"members":[],"documents_failed":0,"documents_pending":0,"documents_skipped":0,"overdue_events":0}"#))
        for path in ["/weight-goal", "/nutrition-goal", "/workout-goal"] {
            RecoveryURLProtocol.route(path, .init(body: "null"))
        }
        let receiving = flags["email_in"] == true
        RecoveryURLProtocol.route("/inbound-address", .init(body: #"{"enabled":false,"address":null,"address_id":null,"setup_available":\#(receiving),"consent_required":true,"consent_current":false,"processor_policy":{"version":"2026-10-19-postmark-us-r7-v1","fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","processor":"postmark","processing_region":"us","retention_days":7,"disclosure":"Synthetic Email-in policy: processing in the United States.","privacy_url":"https://example.test/privacy#email-in-processor"}}"#))
        RecoveryURLProtocol.route("/inbox/counts", .init(body: #"{"ready":0,"held":0,"failed":0,"processing":0}"#))
        RecoveryURLProtocol.route("/close-account/preview", .init(body: #"{"erase":[],"shared":[]}"#))
        RecoveryURLProtocol.route("/2fa/status", .init(body: #"{"enabled":false}"#))
        let fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        do {
            try await openSession(vm)
            guard case .LoggedIn(let session) = vm.auth else { throw SettingsQueueError.retired }
            // The sign-in names the vault's scope in the background. Landing after a test has mounted
            // its screen, that withdraws any explanation the screen shows.
            for _ in 0..<500 where fixture.vault.activeScope() == nil { try await Task.sleep(nanoseconds: 20_000_000) }
            XCTAssertNotNil(fixture.vault.activeScope(), "The sign-in never named the vault's scope")
            ActivePerson.shared.bindScope(PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId))
            ActivePerson.shared.memberId = "member-1"
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: width, height: 844))
            window.rootViewController = UIHostingController(rootView:
                LiveSettingsShell(vm: vm).environment(\.scenePhase, .inactive)
                    .environment(\.dynamicTypeSize, largeText ? .accessibility3 : .large))
            window.makeKeyAndVisible(); window.layoutIfNeeded()
            return SettingsShellHarness(fixture: fixture, vm: vm, window: window)
        } catch { vm.onAppBackgrounded(); fixture.tearDown(); throw error }
    }
    /// A cold start gives its session read 4 s, then waits for Retry. A busy simulator can miss that,
    /// so press Retry. Counts turns, not seconds: a stalled simulator must not use up the wait.
    private static func openSession(_ vm: MainViewModel) async throws {
        for _ in 0..<1500 {
            if case .LoggedIn = vm.auth { return }
            if vm.restoreError != nil { vm.retryRestore() }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("The saved session never opened: \(vm.restoreError ?? "no error shown")")
    }
    var requests: [URLRequest] { RecoveryURLProtocol.requests() }
    /// Opens `route` as the shell's own navigation does. A notification deep link goes through
    /// `PendingNav.route` instead, whose allowlist admits only the routes notifications emit.
    func go(_ route: String) { PendingNav.shared.inAppRoute = route }
    var recordedMethods: [String] { requests.map { $0.httpMethod ?? "GET" } }
    var confirmedHidden: [String] {
        if case .LoggedIn(let session) = vm.auth { return session.me.hidden_features }
        return []
    }
    private func labelMatches(_ node: NSObject, _ label: String) -> Bool {
        let actual = node.accessibilityLabel ?? ""
        return actual == label || actual.hasPrefix(label + ", ") || actual.hasPrefix(label + "\n")
    }
    private func inBar(_ node: NSObject) -> Bool {
        var current: Any? = node
        for _ in 0..<40 {
            if current is UINavigationBar || current is UIToolbar || current is UITabBar { return true }
            if let view = current as? UIView { current = view.superview; continue }
            // A SwiftUI element is no view; its container is (UIAccessibilityElement's getter).
            let getter = NSSelectorFromString("accessibilityContainer")
            guard let object = current as? NSObject, object.responds(to: getter) else { return false }
            current = object.perform(getter)?.takeUnretainedValue()
            if current == nil { return false }
        }
        return false
    }
    private func transitioning() -> Bool {
        var controller = window.rootViewController
        while let next = controller?.presentedViewController {
            if next.isBeingPresented || next.isBeingDismissed { return true }
            controller = next
        }
        return false
    }
    private func nodes() -> [NSObject] {
        window.layoutIfNeeded()
        var seen = Set<ObjectIdentifier>(); var result: [NSObject] = []
        func walk(_ node: NSObject) {
            guard seen.insert(ObjectIdentifier(node)).inserted else { return }
            if node.isAccessibilityElement { result.append(node) }
            if let view = node as? UIView { view.subviews.forEach { walk($0) } }
            let count = node.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count { if let child = node.accessibilityElement(at: index) as? NSObject { walk(child) } }
            }
            for child in node.accessibilityElements ?? [] {
                if let object = child as? NSObject { walk(object) }
            }
        }
        // VoiceOver reads only the topmost presented sheet, not the screen under it.
        var top: UIViewController? = window.rootViewController
        while let next = top?.presentedViewController, !next.isBeingDismissed { top = next }
        if let top, top !== window.rootViewController, let view = top.viewIfLoaded { walk(view) } else { walk(window) }
        return result.filter { !$0.accessibilityElementsHidden &&
            !$0.accessibilityFrame.isEmpty && $0.accessibilityFrame.intersects(window.frame) }
    }
    /// The labels VoiceOver would read now (top sheet only), for failure messages.
    func visibleLabels() -> [String] { nodes().compactMap(\.accessibilityLabel) }
    func containsText(_ label: String) -> Bool {
        nodes().contains { labelMatches($0, label) }
    }
    private func find(_ label: String, actionable: Bool = false, heading: Bool = false, file: StaticString = #filePath, line: UInt = #line) async throws -> NSObject {
        var matches: [NSObject] = []
        var everSeen: [String] = []
        let deadline = Date().addingTimeInterval(8)
        var attempt = -1
        // Until a deadline, not a try count: a busy simulator can take seconds over a transition.
        while attempt < 100 || Date() < deadline {
            attempt += 1
            // Leave a sheet or alert alone while it is coming or going: reading and scrolling the
            // screen mid-transition is not what a person can do, and only slows it down.
            if transitioning() { try await Task.sleep(nanoseconds: 50_000_000); continue }
            let visible = nodes()
            for node in visible { if let text = node.accessibilityLabel, !everSeen.contains(text) { everSeen.append(text) } }
            let named = visible.filter { labelMatches($0, label) && (!heading || $0.accessibilityTraits.contains(.header)) }
            // An actionable lookup prefers a control; a list disclosure row (a menu hub) is exposed
            // as a header and is still activated by VoiceOver.
            let controls = named.filter { !$0.accessibilityTraits.contains(.header) }
            matches = actionable && !controls.isEmpty ? controls : named
            // The top bar's bell and a page's own "Notifications" row lead to the same page;
            // a journey names the one on the page.
            if matches.count > 1 {
                let onPage = matches.filter { !inBar($0) }
                if onPage.count == 1 { return onPage[0] }
                // An alert's action is a button; its title or a text echo is not.
                let buttons = matches.filter { $0.accessibilityTraits.contains(.button) }
                if actionable && buttons.count == 1 { return buttons[0] }
                // The menu lists a favourite again under its own group: the same destination twice.
                // VoiceOver reaches the first one first.
                if actionable && buttons.count == matches.count { return matches[0] }
                // When no test before it opened an alert, UIKit exposes a button and its labels as three
                // elements. They are one choice when the alert has one action of that name.
                if actionable, AlertActions.presentedAlert()?.actions.filter({ $0.title == label }).count == 1 { return matches[0] }
                // A page titled like one of its own sections: a text check reads the title.
                let headers = matches.filter { $0.accessibilityTraits.contains(.header) }
                if !actionable && headers.count == 1 { return headers[0] }
            }
            if matches.count == 1 { return matches[0] }
            if matches.count > 1 { break }
            func scroll(_ view: UIView) {
                if let s = view as? UIScrollView, s.contentSize.height + s.adjustedContentInset.top + s.adjustedContentInset.bottom > s.bounds.height {
                    let end = max(0, s.contentSize.height - s.bounds.height + s.adjustedContentInset.bottom)
                    // Down half a page at a time, and back to the top once the end is reached: a page
                    // still settling may have grown since, and a long list (the sidebar at large
                    // text) needs more than a few half pages to reach its last rows.
                    let atEnd = s.contentOffset.y >= end - 1
                    s.setContentOffset(CGPoint(x: 0, y: atEnd ? -s.adjustedContentInset.top : min(end, s.contentOffset.y + s.bounds.height / 2)), animated: false)
                }
                view.subviews.forEach(scroll)
            }
            scroll(window)
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        func chain(_ root: UIViewController?) -> String {
            var names: [String] = []; var next = root
            while let controller = next { names.append(String(describing: type(of: controller))); next = controller.presentedViewController }
            return names.joined(separator: " > ")
        }
        let windows = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.flatMap(\.windows)
            .map { "\($0 === window ? "test" : "other")\($0.isKeyWindow ? " key" : ""): \(chain($0.rootViewController))" }
        let seen = nodes().compactMap { node in node.accessibilityLabel.map { "\($0) \(node.accessibilityTraits.contains(.header) ? "[h]" : "")" } }
        XCTFail("Expected one accessible \(label), found \(matches.count)\(where_(file, line)). On screen: \(seen.prefix(80)). Seen while scrolling: \(everSeen.prefix(120)). Windows: \(windows). Requests: \(requests.suffix(40).compactMap { $0.url?.path })", file: file, line: line)
        throw NSError(domain: "SettingsShellHarness", code: 1)
    }
    func activate(_ label: String, file: StaticString = #filePath, line: UInt = #line) async throws {
        let element = try await find(label, actionable: true, file: file, line: line)
        // An alert or confirmation dialog's action is chosen as UIKit chooses it.
        guard element.accessibilityActivate() || selectCollectionRow(element) || AlertActions.choose(label) else {
            XCTFail("Element did not activate: \(label)\(where_(file, line))", file: file, line: line)
            throw NSError(domain: "SettingsShellHarness", code: 2)
        }
        await Task.yield()
        // The menu's sheet starts to open a little later. Until then the page underneath is still
        // read, and the next step could press a control of the same name there.
        if label == "Menu" {
            try await waitUntil { self.window.rootViewController?.presentedViewController?.isBeingDismissed == false }
        }
    }
    /// Retain a real SwiftUI accessibility action across a route/lifetime transition.
    func retainedAction(_ label: String) async throws -> () -> Bool {
        let element = try await find(label, actionable: true)
        return { element.accessibilityActivate() }
    }
    private func fields(_ view: UIView) -> [UITextField] {
        (view as? UITextField).map { [$0] } ?? view.subviews.flatMap(fields)
    }
    func assertFieldValue(_ label: String, _ value: String) async throws {
        try await waitUntil { self.fields(self.window).contains { ($0.accessibilityLabel == label || $0.placeholder == label) && $0.text == value } }
    }
    func edit(_ label: String, value: String) async throws {
        try await waitUntil { self.fields(self.window).contains { $0.accessibilityLabel == label || $0.placeholder == label } }
        let field = try XCTUnwrap(fields(window).first { $0.accessibilityLabel == label || $0.placeholder == label })
        field.text = value
        field.sendActions(for: .editingChanged)
        await Task.yield()
    }
    func assertDisabled(_ label: String) async throws {
        let element = try await find(label)
        XCTAssertTrue(element.accessibilityTraits.contains(.notEnabled))
    }
    func assertEnabled(_ label: String) async throws {
        // A control enabled by the edit just made is re-rendered on the next pass, not at once.
        var element = try await find(label)
        let deadline = Date().addingTimeInterval(5)
        while element.accessibilityTraits.contains(.notEnabled), Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
            element = try await find(label)
        }
        XCTAssertFalse(element.accessibilityTraits.contains(.notEnabled), "\(label) stayed disabled")
    }
    func assertText(_ label: String) async throws { _ = try await find(label) }
    func assertAbsent(_ label: String) async throws {
        try await waitUntil { !self.containsText(label) }
    }
    func assertHeading(_ label: String) async throws {
        let element = try await find(label, heading: true)
        XCTAssertTrue(element.accessibilityTraits.contains(.header), "Heading trait: \(label)")
    }
    func assertSelectedPerson(_ id: String) { XCTAssertEqual(ActivePerson.shared.memberId, id) }
    func body(_ request: URLRequest) -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open(); defer { stream.close() }
        var data = Data(); var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buffer, maxLength: buffer.count)
            if n <= 0 { break }; data.append(contentsOf: buffer.prefix(n))
        }
        return data
    }
    func close() {
        guard !closed else { return }; closed = true
        // A sheet or alert left up must not outlive its test.
        window.rootViewController?.dismiss(animated: false)
        window.isHidden = true; window.rootViewController = nil
        vm.onAppBackgrounded(); fixture.tearDown()
        ActivePerson.shared.clear(); PendingNav.shared.route = nil
        OfflineState.shared.markOnline(); RecoveryURLProtocol.reset()
    }
}

/// A menu action (SwiftUI Menu → UIContextMenu) or a selection list's row (the regular-width
/// sidebar) is a row of a collection view and does not answer accessibilityActivate on a simulator
/// without VoiceOver: select its row through the collection view's delegate, as a tap does.
/// The collection-view cell that holds [control], an accessibility element or a view.
@MainActor private func collectionCell(of control: NSObject) -> UICollectionViewCell? {
    // An accessibility element names its container through the informal protocol only.
    func parent(_ object: NSObject) -> NSObject? {
        if let element = object as? UIAccessibilityElement { return element.accessibilityContainer as? NSObject }
        guard object.responds(to: NSSelectorFromString("accessibilityContainer")) else { return nil }
        return object.value(forKey: "accessibilityContainer") as? NSObject
    }
    var view: UIView? = control as? UIView
    var container: NSObject? = control
    while view == nil, let current = container, let next = parent(current) {
        view = next as? UIView; container = next
    }
    while let current = view, !(current is UICollectionViewCell) { view = current.superview }
    return view as? UICollectionViewCell
}
/// The context menu's own controller while one is presented in any window.
@MainActor func presentedContextMenu() -> UIViewController? {
    for window in UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).flatMap(\.windows) {
        var controller = window.rootViewController
        while let next = controller?.presentedViewController {
            if NSStringFromClass(type(of: next)).contains("ContextMenu") { return next }
            controller = next
        }
    }
    return nil
}
/// The UIAction titled [title] in the menu a context menu on screen is showing (built when it
/// opened, so it holds the rows the page has now); with none on screen, in a menu a button carries.
@MainActor func buttonMenuAction(_ title: String, in root: UIView) -> UIAction? {
    func find(_ elements: [UIMenuElement]) -> UIAction? {
        for element in elements {
            if let action = element as? UIAction, action.title == title, !action.attributes.contains(.disabled) { return action }
            if let menu = element as? UIMenu, let found = find(menu.children) { return found }
        }
        return nil
    }
    let shown = shownMenus()
    if !shown.isEmpty { return shown.lazy.compactMap { find($0.children) }.first }
    func walk(_ view: UIView) -> UIAction? {
        // Only a menu a person could open: its button enabled and shown.
        if let button = view as? UIButton, button.isEnabled, isShown(button),
           let menu = button.menu, let found = find(menu.children) { return found }
        for child in view.subviews { if let found = walk(child) { return found } }
        return nil
    }
    return walk(root)
}
/// The menus the context-menu views on screen are showing: any UIMenu held by such a view, or by
/// an object one of them holds (its list or presentation), found through their instance variables.
@MainActor func shownMenus() -> [UIMenu] {
    func objects(_ object: AnyObject) -> [AnyObject] {
        var found: [AnyObject] = []
        var cls: AnyClass? = object_getClass(object)
        while let current = cls, current != NSObject.self, current != UIView.self, current != UIResponder.self {
            var count: UInt32 = 0
            if let ivars = class_copyIvarList(current, &count) {
                defer { free(ivars) }
                for index in 0..<Int(count) {
                    guard let encoding = ivar_getTypeEncoding(ivars[index]), encoding.pointee == UInt8(ascii: "@") else { continue }
                    if let value = object_getIvar(object, ivars[index]) as AnyObject? { found.append(value) }
                }
            }
            cls = class_getSuperclass(current)
        }
        return found
    }
    var menus: [UIMenu] = []
    var seen = Set<ObjectIdentifier>()
    func visit(_ object: AnyObject, depth: Int) {
        guard seen.insert(ObjectIdentifier(object)).inserted else { return }
        if let menu = object as? UIMenu { menus.append(menu); return }
        guard depth < 2, NSStringFromClass(type(of: object)).contains("ContextMenu") else { return }
        objects(object).forEach { visit($0, depth: depth + 1) }
    }
    func walk(_ view: UIView) {
        visit(view, depth: 0)
        view.subviews.forEach(walk)
    }
    for scene in UIApplication.shared.connectedScenes {
        for window in (scene as? UIWindowScene)?.windows ?? [] { walk(window) }
    }
    return menus
}
/// What menus the page's buttons and interactions carry, for a failure text.
@MainActor func menuInventory(in root: UIView) -> String {
    var notes: [String] = []
    func titles(_ elements: [UIMenuElement]) -> [String] {
        elements.flatMap { element -> [String] in
            if let menu = element as? UIMenu { return titles(menu.children) }
            return ["\((element as? UIAction)?.title ?? String(describing: type(of: element)))"]
        }
    }
    func walk(_ view: UIView) {
        if let button = view as? UIButton, let menu = button.menu { notes.append("\(type(of: button)) menu \(titles(menu.children))") }
        view.subviews.forEach(walk)
    }
    walk(root)
    for menu in shownMenus() { notes.append("shown menu \(titles(menu.children))") }
    return notes.prefix(12).joined(separator: "; ")
}
/// Runs [action] as its menu row would: after any menu on screen has gone.
@MainActor func performMenuAction(_ action: UIAction) async {
    if let shown = presentedContextMenu() {
        await withCheckedContinuation { done in shown.presentingViewController?.dismiss(animated: false) { done.resume() } ?? done.resume() }
        try? await Task.sleep(nanoseconds: 300_000_000)
    }
    action.perform(NSSelectorFromString("performWithSender:target:"), with: nil, with: nil)
}
/// True when [control] is a row of a presented context menu, where accessibilityActivate reports
/// success without running the row.
@MainActor func inContextMenu(_ control: NSObject) -> Bool {
    collectionCell(of: control).map { NSStringFromClass(type(of: $0)).contains("ContextMenu") } ?? false
}
/// Runs a context-menu row's UIAction once the menu has gone; false when [control] is not one.
@MainActor func performMenuRow(_ control: NSObject) -> Bool {
    guard let cell = collectionCell(of: control) else { return false }
    // A context-menu row carries its UIAction. UIKit closes the menu and runs the action once the
    // menu has gone: an action that presents a sheet while the menu is still on screen is dropped.
    // Callers wait for the action's result.
    // The row's UIAction sits in a private ivar of the cell or one of its views (its name moves
    // between iOS releases), so read every object ivar up the class chain.
    func actionIn(_ object: NSObject) -> UIAction? {
        var cls: AnyClass? = object_getClass(object)
        while let current = cls, current != NSObject.self {
            var count: UInt32 = 0
            if let ivars = class_copyIvarList(current, &count) {
                defer { free(ivars) }
                for index in 0..<Int(count) {
                    guard let encoding = ivar_getTypeEncoding(ivars[index]), encoding.pointee == UInt8(ascii: "@") else { continue }
                    if let action = object_getIvar(object, ivars[index]) as? UIAction { return action }
                }
            }
            cls = class_getSuperclass(current)
        }
        return nil
    }
    func views(_ view: UIView) -> [UIView] { [view] + view.subviews.flatMap(views) }
    for candidate in views(cell) {
        guard let action = actionIn(candidate) else { continue }
        let perform = NSSelectorFromString("performWithSender:target:")
        guard action.responds(to: perform) else { break }
        func close(_ view: UIView) {
            for interaction in view.interactions { (interaction as? UIContextMenuInteraction)?.dismissMenu() }
            view.subviews.forEach(close)
        }
        UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.flatMap(\.windows).forEach(close)
        Task { @MainActor in
            // Wait for the menu's own controller to go (a slow simulator takes longer than usual).
            @MainActor func menu() -> UIViewController? { presentedContextMenu() }
            try? await Task.sleep(nanoseconds: 600_000_000)
            for _ in 0..<20 where menu() != nil { try? await Task.sleep(nanoseconds: 50_000_000) }
            // A menu that dismissMenu left on screen (an off-screen host window) goes directly.
            if let shown = menu() {
                await withCheckedContinuation { done in shown.presentingViewController?.dismiss(animated: false) { done.resume() } ?? done.resume() }
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            action.perform(perform, with: nil, with: nil)
        }
        return true
    }
    return false
}

@MainActor func selectCollectionRow(_ control: NSObject) -> Bool {
    if performMenuRow(control) { return true }
    guard let cell = collectionCell(of: control) else { return false }
    var ancestor = cell.superview
    while let current = ancestor, !(current is UICollectionView) { ancestor = current.superview }
    guard let collection = ancestor as? UICollectionView, let path = collection.indexPath(for: cell),
          let delegate = collection.delegate else { return false }
    if delegate.collectionView?(collection, shouldSelectItemAt: path) == false { return false }
    collection.selectItem(at: path, animated: false, scrollPosition: [])
    delegate.collectionView?(collection, didSelectItemAt: path)
    return true
}
