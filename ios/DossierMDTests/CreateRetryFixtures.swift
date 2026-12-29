import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// Screen fixtures only: every mutation is initiated by a production accessible control.
/// Forwarding edges share a journey, while each alternate launcher supplies its own journey.
@MainActor
enum CreateRetryFixtures {
    /// Device IO only. Cycle import still runs through the rendered screen, view model,
    /// repository merge and real HTTP encoder; no write or editor callback is replaced.
    struct Health: HealthSyncing {
        func hasAllPermissions() async -> Bool { true }
        func hasCyclePermissions() async -> Bool { true }
        func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool { true }
        func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] { [] }
        func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] {
            [HcCycleDay(date: "2026-10-20", flow: "light", bbt: 36.5)]
        }
    }
    /// Every document picker a spec dismissed (see the `.file` action).
    @MainActor static var retainedPickers: [UIDocumentPickerViewController] = []

    enum Action {
        case tap(String, Int = 0)
        /// Wait for this text before going on: a wizard step's heading.
        case see(String)
        case text(String, String)
        /// Typed into a search field that a pick then replaces: not part of the sent form.
        case search(String, String)
        case toggle(String)
        case date(String)
        case file(String, Data)
        /// A folder where the workout draft file goes, so this device cannot keep the capture
        /// (true); removed again once the editor shows its "Retry captured workout" alert (false).
        case blockWorkoutDraft(Bool)
    }

    struct Spec {
        let ids: [String]
        let group: String
        let endpoint: String
        var method = "POST"
        let response: String
        var responseStatus = 201
        var reads: [String: String] = [:]
        var precedingWrites: [String: String] = [:]
        var followingPatches: [String: String] = [:]
        var followingDeletes: [String] = []
        // A definite refusal exposes a production recovery launcher before the lost-response attempt.
        var initialRejections = 0
        var prepare: [Action] = []
        var fill: [Action] = []
        let submit: String
        var submitActions: [Action]? = nil
        var successLabel: String? = nil
        /// A line shown only while the attempt is unresolved: its going away is the success.
        var successWhenGone: String? = nil
        var view: (Context) -> AnyView
    }

    @MainActor final class Context: ObservableObject {
        let repo: DossierMDRepository
        let vm: MainViewModel
        @Published var session: Session
        @Published var day = "2026-10-20"
        private(set) var completions = 0
        func saved() { completions += 1 }
        init(repo: DossierMDRepository) {
            self.repo = repo
            vm = MainViewModel(repo: repo, startBackgroundWork: false)
            let me = try! JSONDecoder().decode(Me.self, from: Data(Self.me.utf8))
            session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "m",
                featureFlags: Dictionary(uniqueKeysWithValues: [
                    "measurements", "labs", "episodes", "condition_hubs", "hub_builder", "assessments",
                    "nutrition", "nutrition_photo", "supplements", "medications", "sleep", "journal",
                    "cycle", "intimacy_log", "pregnancy", "immunizations", "newborn", "genetics",
                    "treatments", "exercise", "exercise_classes", "documents", "lab_extraction",
                    "voice", "family_history", "screening",
                ].map { ($0, true) }), role: "owner", flagResolution: .resolved)
        }
        // Nutrition's first-run setup is done: with an empty diary it would take over the page
        // once the food read lands, and the water field the spec types into would go with it.
        static let me = #"{"id":"user-1","email":"fixture@example.test","display_name":"Fixture","country":"GB","timezone":"UTC","unit_system":"metric","disclaimer_acknowledged_at":"2026-10-20T12:00:00Z","units":[],"onboarding":{"nutrition":"done"}}"#
    }

    private struct Host: View {
        @ObservedObject var context: Context
        let build: (Context) -> AnyView
        // The shell's route builder supplies the live owner; read at call time, like the shell.
        var body: some View { build(context).environment(\.currentFeatureSession, { [context] in context.session }) }
    }

    /// This is the server-side receipt store. The first response is lost only after commit.
    /// A missing or changed key therefore produces two resources and fails the shared assertion.
    private final class Rows: @unchecked Sendable {
        private let lock = NSLock()
        private var keys = Set<String>()
        private var armed = false
        private var seen = 0
        private var refusal: Int?
        func refuse(_ status: Int) { lock.lock(); defer { lock.unlock() }; refusal = status }
        func takeRefusal() -> Int? { lock.lock(); defer { lock.unlock() }; let value = refusal; refusal = nil; return value }
        private var unexpected: [String] = []
        func arm() { lock.lock(); defer { lock.unlock() }; armed = true }
        func rejectFirst(_ count: Int) -> Bool {
            lock.lock(); defer { lock.unlock() }
            seen += 1
            return seen <= count
        }
        func commit(_ key: String?) -> Bool {
            lock.lock(); defer { lock.unlock() }
            keys.insert(key ?? UUID().uuidString)
            let lost = armed; armed = false
            return lost
        }
        var count: Int { lock.lock(); defer { lock.unlock() }; return keys.count }
        /// Every create that reached the stub, a resend under the same key included.
        var sends: Int { lock.lock(); defer { lock.unlock() }; return seen }
        func unmatched(_ request: URLRequest) {
            lock.lock(); defer { lock.unlock() }
            unexpected.append("\(request.httpMethod ?? "?") \(request.url?.path ?? "?")")
        }
        var unmatchedRequests: [String] { lock.lock(); defer { lock.unlock() }; return unexpected }
    }

    @MainActor private final class Driver {
        let window: UIWindow
        let id: String
        var inputs: [(String, String)] = []
        var pickedDates: [(String, String)] = []
        var pickedFiles: [URL] = []
        /// A menu row whose menu stayed up after it was chosen (see `tap`).
        var menuNote = ""
        /// The control tapped last: the opener of a menu on screen.
        var lastTapped: String?
        /// What was on screen just before the last tap, to tell a dropped tap from one that worked.
        var beforeLastTap: [String]?
        func shownLabels() -> [String] {
            elements().compactMap { $0.isAccessibilityElement ? $0.accessibilityLabel : nil }
        }
        init(_ window: UIWindow, _ id: String) { self.window = window; self.id = id }
        deinit { for url in pickedFiles { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) } }
        enum Failure: Error { case missingControl(String), activation(String) }

        func wait(_ description: String, _ condition: () -> Bool) async throws {
            // Up to 30 s: a slow hosted runner can take several seconds to render a sheet.
            for attempt in 0..<1500 {
                if condition() { return }
                // A lazy list or stack builds only the rows near its visible part, as on a phone:
                // walk every scroll view down a half page at a time, from the top every 40 tries.
                if attempt % 10 == 9 {
                    let step = (attempt / 10) % 4
                    func scroll(_ view: UIView) {
                        if let s = view as? UIScrollView, s.contentSize.height > s.bounds.height {
                            let top = -s.adjustedContentInset.top
                            let end = max(top, s.contentSize.height - s.bounds.height + s.adjustedContentInset.bottom)
                            s.setContentOffset(CGPoint(x: s.contentOffset.x, y: step == 0 ? top : min(end, s.contentOffset.y + s.bounds.height / 2)), animated: false)
                        }
                        view.subviews.forEach(scroll)
                    }
                    scroll(window)
                }
                try await Task.sleep(nanoseconds: 20_000_000)
            }
            let shown = elements().compactMap { object -> String? in
                guard object.isAccessibilityElement, let text = object.accessibilityLabel, !text.isEmpty else { return nil }
                return text
            }
            // What each visible field holds, so a form that stays invalid says which value is missing.
            let held = elements().compactMap { object -> String? in
                guard let view = object as? UIView, isShown(view) else { return nil }
                let name = view.accessibilityLabel ?? (view as? UITextField)?.placeholder ?? "?"
                if let field = view as? UITextField { return "\(name)=\(field.text ?? "")" }
                if let field = view as? UITextView { return "\(name)=\(field.text ?? "")" }
                return nil
            }
            // Which controllers are presented, so a sheet that never came (or a menu that never went) shows.
            var chain: [String] = []
            var controller = window.rootViewController
            while let next = controller?.presentedViewController { chain.append(String(describing: type(of: next))); controller = next }
            throw Failure.missingControl("\(id): \(description). Presented: \(chain). \(menuNote) Menus: \(menuInventory(in: window)). Reads: \(RepoStubURLProtocol.requests(pathSuffix: "", method: "GET").suffix(12).compactMap { $0.request.url?.path }). Writes: \(RepoStubURLProtocol.requests.filter { $0.request.httpMethod != "GET" }.suffix(8).compactMap { "\($0.request.httpMethod ?? "") \($0.request.url?.path ?? "")" }). Offline: \(OfflineState.shared.shortCircuit). Fields: \(held). On screen: \(shown.prefix(60))")
        }

        /// Whether a button named [name] on screen carries a menu (a SwiftUI Menu's opener).
        func carriesMenu(_ name: String) -> Bool {
            func named(_ object: NSObject) -> Bool {
                if object.accessibilityLabel == name { return true }
                if let view = object as? UIView, view.subviews.contains(where: named) { return true }
                let count = object.accessibilityElementCount()
                guard count > 0 && count != NSNotFound else { return false }
                return (0..<count).contains { (object.accessibilityElement(at: $0) as? NSObject).map(named) ?? false }
            }
            func walk(_ view: UIView) -> Bool {
                if let button = view as? UIButton, button.menu != nil, named(button) { return true }
                return view.subviews.contains(where: walk)
            }
            return walk(window)
        }

        /// The presented controller that shows the attempt's Retry: the editor whose dismissal
        /// would mean it finished. A picker sheet still going away is never it.
        func editorController() -> UIViewController? {
            func shows(_ object: NSObject) -> Bool {
                if object.accessibilityLabel == "Retry" && object.accessibilityTraits.contains(.button) { return true }
                if let view = object as? UIView, view.subviews.contains(where: shows) { return true }
                let count = object.accessibilityElementCount()
                guard count > 0 && count != NSNotFound else { return false }
                return (0..<count).contains { (object.accessibilityElement(at: $0) as? NSObject).map(shows) ?? false }
            }
            var chain: [UIViewController] = []
            var controller = window.rootViewController
            while let next = controller?.presentedViewController {
                if !next.isBeingDismissed { chain.append(next) }
                controller = next
            }
            return chain.last { $0.viewIfLoaded.map(shows) ?? false }
        }

        func elements() -> [NSObject] {
            var visited = Set<ObjectIdentifier>(), result: [NSObject] = []
            func collect(_ object: NSObject) {
                guard visited.insert(ObjectIdentifier(object)).inserted else { return }
                // A row a Form removed waits in its list's reuse pool, hidden, with its old text.
                if let cell = object as? UICollectionViewCell, cell.isHidden || cell.alpha < 0.01 { return }
                result.append(object)
                // A time wheel lists thousands of rows, which takes minutes to walk; no case reads them.
                if object is UIPickerView { return }
                if let view = object as? UIView { view.subviews.forEach(collect) }
                let count = object.accessibilityElementCount()
                if count > 0 && count != NSNotFound {
                    for index in 0..<count {
                        if let child = object.accessibilityElement(at: index) as? NSObject { collect(child) }
                    }
                }
            }
            // VoiceOver reaches only the topmost sheet, never the page under it, where a button
            // of the same name ("Add claim") would otherwise be tapped instead.
            var top: UIViewController? = window.rootViewController
            while let next = top?.presentedViewController, !next.isBeingDismissed { top = next }
            if let top, top !== window.rootViewController, let view = top.viewIfLoaded { collect(view) } else { collect(window) }
            // A menu (SwiftUI Menu → UIContextMenu) presents a controller whose own view is empty:
            // its actions are drawn in the window's transition container above the page.
            if !result.contains(where: { $0.isAccessibilityElement && !($0.accessibilityLabel ?? "").isEmpty }) { collect(window) }
            return result
        }

        /// A tap made while a sheet was still coming up can be dropped by SwiftUI. When the
        /// screen is exactly as it was before the last tap, that tap did nothing: tap it again.
        private func repeatDroppedTap(unless found: () -> Bool) async throws {
            if !found(), let opener = lastTapped, let before = beforeLastTap {
                for _ in 0..<150 where !found() { try await Task.sleep(nanoseconds: 20_000_000) }
                if !found(), shownLabels() == before { lastTapped = nil; try await tap(opener) }
            }
        }

        /// Whether a sheet is still sliding in or out. SwiftUI drops a dismissal asked for then, and a
        /// person cannot tap one that is moving.
        private var transitioning: Bool {
            var controller = window.rootViewController
            while let next = controller?.presentedViewController {
                if next.isBeingPresented || next.isBeingDismissed { return true }
                controller = next
            }
            return false
        }

        func tap(_ label: String, _ index: Int = 0) async throws {
            func controls() -> [NSObject] {
                elements().filter { ($0.accessibilityLabel == label || $0.accessibilityLabel?.hasPrefix(label + ", ") == true) &&
                    ($0.accessibilityTraits.contains(.button) || $0 is UISwitch) && !$0.accessibilityTraits.contains(.notEnabled) }
            }
            // A row of a SwiftUI Menu runs from the menu on screen: its rows do not run when
            // activated in place, and a button's own menu can still hold the rows of a first render.
            func menuAction() -> UIAction? { index == 0 ? buttonMenuAction(label, in: window) : nil }
            func found() -> Bool { controls().count > index || menuAction() != nil }
            // A menu opened before the screen's reads landed lists the rows of that moment ("Give
            // login access" needs the person read): close it and open it again, as a person would.
            // The button's own menu can be just as stale when no menu is on screen, so this also
            // runs when the last control tapped carries a menu.
            if !found(), let opener = lastTapped, presentedContextMenu() != nil || carriesMenu(opener) {
                for _ in 0..<3 where !found() {
                    for _ in 0..<50 where !found() { try await Task.sleep(nanoseconds: 20_000_000) }
                    if found() { break }
                    if let menu = presentedContextMenu() {
                        await withCheckedContinuation { done in menu.presentingViewController?.dismiss(animated: false) { done.resume() } ?? done.resume() }
                    }
                    try await Task.sleep(nanoseconds: 300_000_000)
                    try await tap(opener)
                }
            }
            try await repeatDroppedTap(unless: found)
            try await wait("enabled button \(label) [\(index)]") { found() }
            for _ in 0..<150 where transitioning { try await Task.sleep(nanoseconds: 20_000_000) }
            try await wait("enabled button \(label) [\(index)]") { found() }
            beforeLastTap = shownLabels()
            lastTapped = label
            // A plain control on the page wins over a menu row of the same name.
            let plain = controls().count > index && !inContextMenu(controls()[index])
            if !plain, let action = menuAction() {
                await performMenuAction(action)
            } else if let control = controls()[index] as? UISwitch {
                control.setOn(!control.isOn, animated: false); control.sendActions(for: .valueChanged)
            } else {
                let control = controls()[index]
                let fromMenu = presentedContextMenu() != nil
                // A menu row runs its action once the menu has gone; activating it in place drops a sheet.
                guard performMenuRow(control) || (!inContextMenu(control) && control.accessibilityActivate()) || selectCollectionRow(control) || (index == 0 && AlertActions.choose(label)) else { throw Failure.activation("\(id): \(label)") }
                if fromMenu {
                    // A row chosen from a menu that stays up (an activation UIKit runs only once the
                    // menu closes): close it, so the chosen action runs.
                    for _ in 0..<75 where presentedContextMenu() != nil { try await Task.sleep(nanoseconds: 20_000_000) }
                    if let menu = presentedContextMenu() {
                        // What was activated, for the failure text if the chosen action never runs.
                        var chain: [String] = []
                        var view: UIView? = (control as? UIView) ?? ((control as? UIAccessibilityElement)?.accessibilityContainer as? UIView)
                        while let current = view, chain.count < 8 { chain.append(String(describing: type(of: current))); view = current.superview }
                        menuNote = "\(label): \(type(of: control)) in \(chain)"
                        await withCheckedContinuation { done in menu.presentingViewController?.dismiss(animated: false) { done.resume() } ?? done.resume() }
                    }
                }
            }
            await Task.yield()
        }


        /// The field named [label]. Several rows can share a name ("Value" in each lab analyte):
        /// a field that [holding] its typed text is the one typed into; otherwise the topmost empty
        /// one is the next to fill, else the topmost.
        private func input(_ label: String, holding value: String? = nil) -> UIView? {
            let all = elements()
            func text(_ view: UIView) -> String { (view as? UITextField)?.text ?? (view as? UITextView)?.text ?? "" }
            let named = all.compactMap({ object -> UIView? in
                if let field = object as? UITextField,
                   field.placeholder == label || field.accessibilityLabel == label { return field }
                if let field = object as? UITextView, field.accessibilityLabel == label { return field }
                return nil
            }).filter(isShown).sorted { $0.accessibilityFrame.minY < $1.accessibilityFrame.minY }
            if !named.isEmpty {
                if let value, let typed = named.first(where: { text($0) == value }) { return typed }
                return named.first { text($0).isEmpty } ?? named[0]
            }
            // A multi-line field (MultilineField) is a UITextView with no label of its own, and a
            // captioned single-line field carries only its example as placeholder: the FieldChrome
            // caption sits just above either. Take the nearest shown field below that caption.
            guard let caption = all.first(where: { $0.accessibilityLabel == label && !($0 is UIView) }) else { return nil }
            let top = caption.accessibilityFrame.maxY
            return all.compactMap { ($0 as? UITextView) ?? ($0 as? UITextField) }
                .filter { isShown($0) && $0.accessibilityFrame.minY >= top - 2 }
                .min { $0.accessibilityFrame.minY < $1.accessibilityFrame.minY }
        }

        func enter(_ label: String, _ value: String) async throws {
            // A form re-enables its fields after a definite refusal; typing into one still disabled
            // is silently dropped, so wait for an editable field.
            func editable(_ view: UIView?) -> Bool {
                if let field = view as? UITextField { return field.isEnabled }
                if let field = view as? UITextView { return field.isEditable }
                return false
            }
            try await wait("editable text field \(label)") { editable(input(label)) }
            // Some forms focus a field as they open. Put that keyboard away before typing.
            window.endEditing(true)
            try await Task.sleep(nanoseconds: 100_000_000)
            try await wait("editable text field \(label)") { editable(input(label)) }
            let field = try XCTUnwrap(input(label), id)
            func current() -> String? { (field as? UITextField)?.text ?? (field as? UITextView)?.text }
            let previous = current() ?? ""
            if let field = field as? UITextField {
                DecimalFormHost<AnyView>.enterText(value, into: field)
                XCTAssertEqual(field.text, value, "\(id): \(label) must take what was typed")
                // The form must redraw first, or the field falls back to its old text.
                for _ in 0..<5 {
                    window.layoutIfNeeded()
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                window.layoutIfNeeded()
                DecimalFormHost<AnyView>.endTyping(in: field)
            } else if let field = field as? UITextView {
                // No system keyboard: it can hang on a shared CI simulator.
                field.inputView = UIView()
                // Text typed into a field that is not editing reaches the view but never the form's
                // state, and the next render puts the old value back.
                for _ in 0..<1500 where !field.isFirstResponder {
                    if field.becomeFirstResponder() { break }
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                XCTAssertTrue(field.isFirstResponder, "\(id): \(label) must take focus before typing")
                if value.isEmpty {
                    field.selectedTextRange = field.textRange(from: field.beginningOfDocument, to: field.endOfDocument)
                    field.deleteBackward()
                } else {
                    UIPasteboard.general.string = value
                    field.selectAll(nil); field.paste(nil)
                }
                field.resignFirstResponder()
                // The paste lands on a later turn of the run loop, after focus has moved on.
                for _ in 0..<1500 where current() != value { try await Task.sleep(nanoseconds: 20_000_000) }
                XCTAssertEqual(current(), value, "\(id): \(label) must hold what was typed")
            }
            // The form kept it: after a render, a field still holds the typed value.
            try await Task.sleep(nanoseconds: 300_000_000)
            if !value.isEmpty {
                func kept() -> String? {
                    input(label, holding: value).flatMap { ($0 as? UITextField)?.text ?? ($0 as? UITextView)?.text }
                }
                let t0 = Date(); var rounds = 0; var last: String?; var walk = 0.0
                for _ in 0..<1500 {
                    let w = Date(); let k = kept(); walk += Date().timeIntervalSince(w)
                    if k == value { break }
                    if k != last || rounds == 0 { NSLog("SCRATCH round %d label=%@ want=%@ kept=%@ typed=%@ window=%d shown=%d frame=%@ first=%d", rounds, label, value, k ?? "nil", current() ?? "nil", field.window == nil ? 0 : 1, isShown(field) ? 1 : 0, NSCoder.string(for: field.accessibilityFrame), field.isFirstResponder ? 1 : 0) }
                    last = k; rounds += 1
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                NSLog("SCRATCH done label=%@ rounds=%d seconds=%.2f walk=%.2f elements=%d typed=%@", label, rounds, Date().timeIntervalSince(t0), walk, elements().count, current() ?? "nil")
                XCTAssertEqual(kept(), value,
                    "\(id): the form did not keep \(label) (the typed field is \(field.window == nil ? "gone" : "still shown"))")
            }
            // A correction replaces what this field was typed with before; another row is new.
            if !previous.isEmpty, let i = inputs.firstIndex(where: { $0.0 == label && $0.1 == previous }) { inputs[i].1 = value }
            else { inputs.append((label, value)) }
            await Task.yield()
        }

        func perform(_ actions: [Action]) async throws {
            for action in actions {
                switch action {
                case let .tap(label, index):
                    try await tap(label, index)
                case let .see(label):
                    func shown() -> Bool { elements().contains { $0.accessibilityLabel == label } }
                    try await repeatDroppedTap(unless: shown)
                    try await wait("text \(label)", shown)
                case let .text(label, value): try await enter(label, value)
                case let .search(label, value):
                    try await enter(label, value)
                    inputs.removeAll { $0.0 == label && $0.1 == value }
                case let .date(label):
                    try await tap(label)
                    try await tap("OK")
                    // The picker sheet takes a moment to go; the field is under it until then.
                    try await wait("date field \(label) after OK") {
                        self.elements().contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
                    }
                    let picker = try XCTUnwrap(elements().first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) })
                    pickedDates.append((label, try XCTUnwrap(picker.accessibilityValue, "\(id): selected date must be visible")))
                case let .toggle(label):
                    try await wait("toggle \(label)") {
                        self.elements().contains { $0.accessibilityLabel == label && ($0 is UISwitch || $0.accessibilityTraits.contains(.button)) }
                    }
                    let control = try XCTUnwrap(elements().first { $0.accessibilityLabel == label && ($0 is UISwitch || $0.accessibilityTraits.contains(.button)) })
                    if let control = control as? UISwitch {
                        control.setOn(!control.isOn, animated: false); control.sendActions(for: .valueChanged)
                    } else if !control.accessibilityActivate() { throw Failure.activation(label) }
                case let .blockWorkoutDraft(block):
                    let draft = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                        .appendingPathComponent("workout-draft.json")
                    if block {
                        try? FileManager.default.removeItem(at: draft)
                        try FileManager.default.createDirectory(at: draft, withIntermediateDirectories: true)
                    } else {
                        try await wait("the captured-workout alert") { AlertActions.presentedAlert() != nil }
                        try FileManager.default.removeItem(at: draft)
                    }
                case let .file(name, bytes):
                    // Deliver the native picker delegate event to the ACTUAL mounted coordinator.
                    // This crosses only the OS file-provider boundary; Save remains a UI action.
                    func picker(_ controller: UIViewController?) -> UIDocumentPickerViewController? {
                        guard let controller else { return nil }
                        if let result = controller as? UIDocumentPickerViewController { return result }
                        if let result = picker(controller.presentedViewController) { return result }
                        for child in controller.children { if let result = picker(child) { return result } }
                        return nil
                    }
                    try await wait("system document picker") { picker(self.window.rootViewController) != nil }
                    let controller = try XCTUnwrap(picker(window.rootViewController), id)
                    // The picker's remote host connects after it appears; dismissing it sooner
                    // raises "a deallocated host proxy" in the DocumentManager service.
                    try await wait("document picker on screen") { controller.viewIfLoaded?.window != nil && !controller.isBeingPresented }
                    try await Task.sleep(nanoseconds: 500_000_000)
                    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
                    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                    let url = directory.appendingPathComponent(name)
                    try bytes.write(to: url); pickedFiles.append(url)
                    // The picker's service can still message its host after the dismissal; a picker
                    // freed by then raises "a deallocated host proxy", so each stays alive for the run.
                    CreateRetryFixtures.retainedPickers.append(controller)
                    controller.delegate?.documentPicker?(controller, didPickDocumentsAt: [url])
                    // Let the dismissal finish, and the picker's service hear it, before going on.
                    if controller.presentingViewController != nil {
                        await withCheckedContinuation { done in controller.dismiss(animated: false) { done.resume() } }
                    }
                    try await Task.sleep(nanoseconds: 500_000_000)
                }
            }
        }

        /// A disabled multi-line SwiftUI field can keep `isEditable` and refuse touches instead.
        private func frozen(_ field: UITextView) -> Bool {
            var view: UIView? = field
            while let current = view {
                if !current.isUserInteractionEnabled { return true }
                view = current.superview
            }
            return !field.isEditable
        }

        func assertLocked() {
            for (label, expected) in inputs {
                let current = input(label, holding: expected)
                XCTAssertNotNil(current?.window, "\(id): \(label) must be present in the current editor")
                guard let view = current else { continue }
                if let field = view as? UITextField {
                    XCTAssertEqual(field.text, expected, id)
                    XCTAssertFalse(field.isEnabled, "\(id): \(field.placeholder ?? "field") must freeze")
                } else if let field = view as? UITextView {
                    XCTAssertEqual(field.text, expected, id)
                    XCTAssertTrue(frozen(field), "\(id): \(label) must freeze")
                }
            }
            for (label, expected) in pickedDates {
                let picker = elements().first { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.button) }
                XCTAssertNotNil(picker, "\(id): \(label) must survive reopening")
                XCTAssertEqual(picker?.accessibilityValue, expected, id)
                XCTAssertTrue(picker?.accessibilityTraits.contains(.notEnabled) == true, id)
            }
        }

        func assertRecovery() {
            let all = elements()
            XCTAssertEqual(all.filter { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN }.count, 1, id)
            let retries = all.filter { $0.accessibilityLabel == "Retry" && $0.accessibilityTraits.contains(.button) }
            XCTAssertEqual(retries.count, 1, id)
            XCTAssertFalse(retries.first?.accessibilityTraits.contains(.notEnabled) ?? true, id)
        }

        /// A real completion transition, never just the error disappearing at begin().
        func finished(_ spec: Spec, context: Context, editor: UIViewController?) -> Bool {
            completion(spec, context: context, editor: editor) != nil
        }

        /// What says the editor finished, or nil while it has not.
        func completion(_ spec: Spec, context: Context, editor: UIViewController?) -> String? {
            let all = elements()
            guard !all.contains(where: { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN ||
                ($0.accessibilityLabel == "Retry" && $0.accessibilityTraits.contains(.button)) }) else { return nil }
            if context.completions > 0 { return "the screen's completion callback ran" }
            if let editor, editor !== window.rootViewController, editor.presentingViewController == nil { return "the editor was dismissed" }
            if let gone = spec.successWhenGone {
                return all.contains { $0.accessibilityLabel == gone } ? nil : "\(gone) went away"
            }
            // A field a lazy stack has not built (scrolled away) says nothing either way: judge
            // by the fields on screen, else by the submit control below.
            let fields = inputs.compactMap { label, value -> (String, UIView, String)? in
                guard let view = input(label, holding: value), view.window != nil else { return nil }
                return (label, view, value)
            }
            // A field emptied of what was typed means the editor reset or moved on to its next step.
            if let emptied = fields.first(where: { _, view, value in
                !value.isEmpty && ((view as? UITextField)?.text ?? (view as? UITextView)?.text ?? "").isEmpty
            }) { return "\(emptied.0) was emptied" }
            if !fields.isEmpty {
                let editable = fields.allSatisfy { _, view, _ in
                    if let field = view as? UITextField { return field.isEnabled }
                    if let field = view as? UITextView { return !frozen(field) }
                    return false
                }
                return editable ? "the fields are editable again: \(fields.map(\.0))" : nil
            }
            // The first control of that name is the one tapped (tap's index 0): a list with a row
            // button per item ("Record … as given") keeps the other rows enabled throughout.
            let label = spec.successLabel ?? spec.submit
            // A control, not a text of the same name beside it ("Remind me to check in daily"
            // labels both its row text and its switch).
            // The first SHOWN one: SwiftUI can keep a hidden copy of a control, while a label that
            // repeats per row ("Record … as given") must be judged by the row that was sent.
            if let control = all.first(where: { $0.accessibilityLabel == label &&
                ($0.accessibilityTraits.contains(.button) || $0 is UISwitch) &&
                (($0 as? UIView).map(isShown) ?? true) }) {
                return control.accessibilityTraits.contains(.notEnabled) ? nil : "\(label) is enabled"
            }
            // A success label that is no control (the next step's heading, a "Recorded" note)
            // succeeds by being shown.
            guard spec.successLabel != nil, all.contains(where: { $0.accessibilityLabel == label }) else { return nil }
            return "\(label) is shown"
        }
    }

    static func make(_ spec: Spec, id: String, window: UIWindow, repo: DossierMDRepository) -> CreateFormWriteRetryTests.CreateRetryCase {
        let context = Context(repo: repo), rows = Rows(), driver = Driver(window, id)
        let acknowledgement = RecoveryResponseGate()
        let host = UIHostingController(rootView: Host(context: context, build: spec.view))
        let reads = baseReads.merging(spec.reads) { _, custom in custom }
        return .init(id: id, group: spec.group,
            mount: {
                RepoStubURLProtocol.respond { request in
                    let path = request.url?.path ?? ""
                    if request.httpMethod == spec.method && path.hasSuffix(spec.endpoint) {
                        if let status = rows.takeRefusal() {
                            return .init(status: status, contentType: "application/json", body: #"{"detail":"Fixture definite refusal"}"#)
                        }
                        if rows.rejectFirst(spec.initialRejections) {
                            return .init(status: 422, contentType: "application/json", body: #"{"detail":"Fixture definite refusal"}"#)
                        }
                        let lost = rows.commit(request.value(forHTTPHeaderField: "Idempotency-Key"))
                        return .init(status: spec.responseStatus, contentType: "application/json",
                            body: spec.response, error: lost ? URLError(.networkConnectionLost) : nil,
                            gate: lost ? nil : acknowledgement)
                    }
                    if request.httpMethod == "GET", let body = reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] {
                        return .init(status: 200, contentType: "application/json", body: body)
                    }
                    if request.httpMethod == "GET", notComputed.contains(path.replacingOccurrences(of: "/api/v1", with: "")) {
                        return .init(status: 404, contentType: "application/json", body: #"{"detail":"Not available"}"#)
                    }
                    if request.httpMethod == "POST", let response = spec.precedingWrites.first(where: { path.hasSuffix($0.key) }) {
                        return .init(status: 201, contentType: "application/json", body: response.value)
                    }
                    if request.httpMethod == "PATCH", let response = spec.followingPatches.first(where: { path.hasSuffix($0.key) }) {
                        return .init(status: 200, contentType: "application/json", body: response.value)
                    }
                    if request.httpMethod == "DELETE", spec.followingDeletes.contains(where: { path.hasSuffix($0) }) {
                        return .init(status: 204, contentType: nil, body: "")
                    }
                    rows.unmatched(request)
                    return .init(status: 404, contentType: "application/json", body: #"{"detail":"No fixture for this request"}"#)
                }
                window.rootViewController = host; window.makeKeyAndVisible()
                await Task.yield()
                do { try await driver.perform(spec.prepare) }
                catch {
                    XCTAssertEqual(rows.unmatchedRequests, [], "\(id): setup has an unhandled request")
                    throw error
                }
                driver.inputs = []; driver.pickedDates = []
            },
            fill: { try await driver.perform(spec.fill) },
            submit: {
                try await driver.perform(spec.submitActions ?? [.tap(spec.submit)])
                try await driver.wait("committed create at \(spec.endpoint)") { rows.count == 1 }
                XCTAssertEqual(rows.unmatchedRequests, [], "\(id): fixture must answer every setup read/write")
                do {
                    // Its Retry can come a render later, still disabled while the attempt settles.
                    try await driver.wait("canonical unknown-outcome message with its Retry") {
                        let all = driver.elements()
                        return all.contains { $0.accessibilityLabel == KEYED_WRITE_UNKNOWN } && all.contains {
                            $0.accessibilityLabel == "Retry" && $0.accessibilityTraits.contains(.button) && !$0.accessibilityTraits.contains(.notEnabled)
                        }
                    }
                } catch {
                    // A second send of the lost create waits at the held acknowledgement: say so.
                    XCTFail("\(id): keys \(rows.count), sends \(rows.sends), held for acknowledgement \(acknowledgement.isPending)")
                    throw error
                }
            },
            retry: {
                // The sheet the editor lives in, if it has one: a picker or dialog over it comes
                // and goes on its own.
                let editor = driver.editorController()
                try await driver.tap("Retry")
                defer { acknowledgement.release() }
                try await driver.wait("second response held at the transport boundary") { acknowledgement.isPending }
                driver.assertLocked()
                // Bounded by the clock, not by a count: reading a large screen is slow, and an answer
                // held past the quick-log deadline (6 s) is rightly "not confirmed" once more.
                let held = Date()
                // A button can take a moment to show the attempt's disabled state on a busy runner.
                while driver.completion(spec, context: context, editor: editor) != nil, Date().timeIntervalSince(held) < 2 {
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                var early = driver.completion(spec, context: context, editor: editor)
                // Once settled it must STAY unfinished while the answer is held: a control that
                // comes back mid-flight is the double-submit window this check exists for.
                let settled = Date()
                while early == nil, Date().timeIntervalSince(settled) < 0.5 {
                    try await Task.sleep(nanoseconds: 20_000_000)
                    early = driver.completion(spec, context: context, editor: editor)
                }
                XCTAssertNil(early, "\(id): cannot finish before ACK")
                acknowledgement.release()
                let hold = String(format: "%.1f", Date().timeIntervalSince(held))
                try await driver.wait("actual editor completion after ACK (held \(hold) s)") { driver.finished(spec, context: context, editor: editor) }
                for endpoint in spec.precedingWrites.keys {
                    XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: endpoint, method: "POST").count, 1,
                        "\(id): the acknowledged parent/child must not be created again")
                }
                XCTAssertEqual(rows.unmatchedRequests, [], "\(id): unexpected request during recovery")
            },
            wire: {
                RepoStubURLProtocol.requests(pathSuffix: spec.endpoint, method: spec.method).dropFirst(spec.initialRejections).map {
                    .init(key: $0.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "",
                        path: $0.request.url?.path ?? "", body: normalizedBody($0))
                }
            }, savedCount: { rows.count }, lossAfterCommit: { rows.arm() },
            assertFieldsLocked: { driver.assertLocked() },
            changeLiveContext: {
                // A parent/provider update under the SAME owner; mounted editors must retain their draft.
                context.day = "2026-10-21"
                var me = context.session.me
                me.display_name = "Changed parent display"
                context.session = Session(me: me, activeFamilyId: context.session.activeFamilyId,
                    selfMemberId: context.session.selfMemberId, featureFlags: context.session.featureFlags,
                    role: context.session.role, usage: context.session.usage,
                    flagResolution: context.session.flagResolution)
                MembersRefresh.shared.bump()
            }, assertRecoveryVisible: { driver.assertRecovery() },
            submitRaw: { try await driver.perform(spec.submitActions ?? [.tap(spec.submit)]) },
            failNext: { rows.refuse($0) }, releaseResponse: { acknowledgement.release() })
    }

    static func perform(_ actions: [Action], in window: UIWindow) async throws {
        try await Driver(window, "fix-round-1").perform(actions)
    }

    private static func normalizedBody(_ seen: RepoStubURLProtocol.Seen) -> Data {
        let body = seen.body ?? Data()
        guard let type = seen.request.value(forHTTPHeaderField: "Content-Type"),
              type.contains("multipart/form-data"), let boundary = type.components(separatedBy: "boundary=").last,
              boundary != type else { return body }
        let token = boundary.trimmingCharacters(in: CharacterSet(charactersIn: "\""))
        guard !token.isEmpty else { return body }
        let delimiter = Data("--\(token)".utf8), newline = Data("\r\n".utf8)
        let middle = newline + delimiter
        var result = Data(), cursor = body.startIndex
        if body.starts(with: delimiter + newline) {
            result.append(Data("--FIXTURE-BOUNDARY".utf8)); cursor = delimiter.count
        }
        while let range = body.range(of: middle, in: cursor..<body.endIndex) {
            // A token inside a file is payload. Only delimiter lines are framing.
            let suffix = body[range.upperBound...]
            if suffix.starts(with: newline) || suffix.starts(with: Data("--\r\n".utf8)) {
                result.append(body[cursor..<range.lowerBound]); result.append(Data("\r\n--FIXTURE-BOUNDARY".utf8))
            } else {
                result.append(body[cursor..<range.upperBound])
            }
            cursor = range.upperBound
        }
        result.append(body[cursor..<body.endIndex])
        return result
    }

    static let member = #"{"id":"m","display_name":"Fixture Person","is_self":true,"user_id":"user-1","sex":"female","birth_year":1990,"birth_date":"1990-01-01","journal_visibility":"private"}"#
    static let marker = #"{"id":"saved-1","idempotent_replay":true}"#
    static let record = #"{"id":"saved-1","member_id":"m","record_type":"condition","title":"Fixture record","exclude_from_processing":false,"is_hereditary":false}"#
    static let event = #"{"id":"event-1","member_id":"m","event_type":"appointment","title":"Fixture appointment","scheduled_for":"2026-10-21","status":"scheduled","reminder_days_before":0,"created_at":"2026-10-20T12:00:00Z"}"#
    static let lab = #"{"id":"saved-1","member_id":"m","panel_type":"custom","panel_name":"Fixture panel","collected_on":"2026-10-20","fasting":false,"source":"manual","results":[],"created_at":"2026-10-20T12:00:00Z"}"#
    static let routine = #"{"id":"routine-1","name":"Fixture routine","activity_type":"running","exercises":[],"shared":true}"#

    /// Only known read endpoints are supplied. An unexpected request gets 404 above.
    /// Reads the server answers 404 for a fixture person, as it does for a real one with too little data.
    static let notComputed: Set<String> = ["/families/family-1/members/m/biological-age"]

    static let baseReads: [String: String] = {
        var reads = Dictionary(uniqueKeysWithValues: [
            "records", "events", "care-providers", "genetic-variants", "treatment-cycles", "lab-panels",
            "measurements", "measurement-annotations", "episodes", "sleep-entries", "newborn-logs",
            "journal-entries", "doses", "stand-tests", "daily-checkins", "intimacy-log", "cycle-logs",
            "pregnancies", "pregnancy-logs", "immunizations", "insurance-policies", "insurance-claims",
            "medical-expenses", "food-entries", "food-catalog", "meal-presets", "supplement-catalog",
            "supplements", "workout-sessions", "workout-routines", "workout-plans", "exercise-catalog",
            "connections", "assessments", "report-templates", "report-schedules", "documents", "collections",
            "metric-ranges", "supplement-intakes", "memberships", "intake-submissions",
        ].map { ("/families/family-1/\($0)", "[]") })
        reads["/families/family-1/members"] = "[\(member)]"
        reads["/families/family-1/members/m"] = member
        reads["/families/family-1/usage"] = #"{"members_used":1,"member_seats":10,"storage_used_bytes":0,"storage_quota_bytes":1000000,"preferred_taxonomy":"none"}"#
        reads["/families/family-1/lab-catalog"] = #"{"analytes":[],"panels":[]}"#
        // The record editors' condition picker reads the curated set when it opens.
        reads["/families/family-1/condition-catalog"] = #"{"concepts":[]}"#
        // Family history and notifications read themselves again after a save, which can land in the next case.
        reads["/families/family-1/notifications"] = "[]"
        reads["/families/family-1/family-history"] = #"{"entries":[]}"#
        reads["/families/family-1/orthostatic-summary"] = #"{"count":0,"threshold":30,"trend":[]}"#
        reads["/families/family-1/members/m/orthostatic-summary"] = #"{"count":0,"threshold":30,"trend":[]}"#
        reads["/families/family-1/hub-templates"] = "[]"
        reads["/families/family-1/tree"] = #"{"root_member_id":"m","nodes":[],"edges":[]}"#
        reads["/families/family-1/tree/connected"] = #"{"root_logical_id":"m","units":[],"nodes":[],"edges":[]}"#
        reads["/families/family-1/members/m/hubs"] = "[]"
        reads["/families/family-1/members/m/hereditary-risk"] = "[]"
        reads["/families/family-1/members/m/report-links"] = "[]"
        reads["/families/family-1/members/m/intake-links"] = "[]"
        reads["/units/family-1/connections"] = "[]"
        reads["/families/family-1/measurements/index"] = #"{"complete":true,"readings":[]}"#
        reads["/families/family-1/measurements/summary"] = "[]"
        reads["/families/family-1/measurements/daily"] = #"{"coverage":{"version":1,"complete":true,"rebuilding":false,"truncated":false},"days":[]}"#
        reads["/families/family-1/members/m/trigger-analysis"] = #"{"pack":"migraine","status":"insufficient_data","attacks_logged":0,"attacks_needed":5,"window_days":90,"findings":[]}"#
        reads["/families/family-1/members/m/report"] = #"{"member_name":"Fixture Person","generated_at":"2026-10-20T12:00:00Z","expires_at":"2026-10-27T12:00:00Z","sections":["records"],"profile":{"name":"Fixture Person"}}"#
        reads["/families/family-1/questionnaire-catalog"] = #"{"questionnaires":[],"crisis_resources":{"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Fixture help"}}"#
        reads["/measurement-reference"] = measurementReference
        reads["/families/family-1/members/m/metric-ranges"] = "[]"
        reads["/families/family-1/relationships"] = "[]"
        reads["/families/family-1/nutrition-goal"] = #"{"member_id":"m","calorie_target":2000,"water_target_ml":2000}"#
        reads["/families/family-1/workout-goal"] = #"{"member_id":"m","weekly_sessions_target":3,"weekly_active_minutes_target":150}"#
        reads["/families/family-1/cycle-preference"] = #"{"member_id":"m","suppresses_ovulation":false}"#
        // The person page's lifestyle cards read these; a member with none recorded.
        reads["/families/family-1/members/m/weight-goal"] = "null"
        reads["/families/family-1/members/m/social-history"] = #"{"member_id":"m"}"#
        reads["/families/family-1/food-estimate/status"] = #"{"text":true,"photo":false,"external":false}"#
        reads["/me"] = Context.me
        return reads
    }()

    static let measurementReference = #"{"registry_version":1,"metrics":{"weight":{"canonical_unit":"kg","dimension":"mass","allowed_units":["kg","lb","st"],"aliases":{},"scale_offset":{"kg":{"scale":1,"offset":0},"lb":{"scale":0.45359237,"offset":0},"st":{"scale":6.35029318,"offset":0}},"bounds":{"hard_min":0.1,"hard_max":1000,"soft_min":1,"soft_max":500}},"height":{"canonical_unit":"cm","dimension":"length","allowed_units":["cm","m","in","ft"],"aliases":{},"scale_offset":{"cm":{"scale":1,"offset":0},"m":{"scale":100,"offset":0},"in":{"scale":2.54,"offset":0},"ft":{"scale":30.48,"offset":0}}}},"urgent_resources":{"version":1,"country":"GB","emergency_action":"Call 999","fallback_emergency_action":"Contact emergency services"}}"#
}
