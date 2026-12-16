import SwiftUI

// Where focus goes when a presentation closes or a route changes.
// Twin: Android ui/FocusHandoff.kt (FocusReturnTarget / FocusHandoff / FocusHandoffHost); web
// shared/src/ui/focus.tsx + dialog.tsx and web/src/components/RouteFocus.tsx.
//
// A presentation (a `.sheet` or `.fullScreenCover`) carries ONE flow. Its launcher is captured
// before it opens; an intermediate handoff (Add → quick add → Dose, Dose → "Add a new …", quick
// add → a page's form) keeps that launcher; only the final, ACTUAL dismissal — the host's
// `onDismiss`, never a Save tap or a generic onDisappear — returns focus: to the launcher when it
// is still mounted and enabled on this route, else to the current route heading. Only a launcher
// begun without a route (the shell's Add) outlives a route change. Nothing here stores patient
// data; the host lives exactly as long as one shell session.

/// A place focus can return to. `requestFocus` reports whether a request was made.
@MainActor
final class FocusReturnTarget {
    let isAvailable: () -> Bool
    let requestFocus: () -> Bool
    /// The mounted control behind a registered launcher; nil for a plain callback target.
    weak var anchor: FocusAnchor?

    init(isAvailable: @escaping () -> Bool, requestFocus: @escaping () -> Bool) {
        self.isAvailable = isAvailable
        self.requestFocus = requestFocus
    }

    func focus() -> Bool { isAvailable() && requestFocus() }
}

/// The final-close policy of one flow (Android `FocusHandoff`).
@MainActor
final class FocusHandoff {
    private var active = false
    private var launcher: FocusReturnTarget?
    // The route the launcher was begun on. A page's launcher departs with its page; only a launcher
    // begun without a route (the shell's Add) outlives a route change.
    private var launchRoute: String?

    init() {}

    var isActive: Bool { active }

    func begin(_ target: FocusReturnTarget?, route: String? = nil) {
        launcher = target
        launchRoute = route
        active = true
    }

    /// The same flow continues to the next presentation; it keeps its original launcher.
    func handoff() {}

    /// Final close on the launch route. Returns false only when a return was owed and nothing took it.
    @discardableResult
    func finish(fallback: FocusReturnTarget) -> Bool { finish(fallback: fallback, route: launchRoute) }

    /// `route` is the CURRENT route: a launcher begun on another route is skipped for the fallback.
    @discardableResult
    func finish(fallback: FocusReturnTarget, route: String?) -> Bool {
        guard active else { return true }
        let target = launchesOn(route) ? launcher : nil
        clear() // Consume before calling out: a callback cannot restore twice.
        if target?.focus() == true { return true }
        return fallback.focus()
    }

    func clear() {
        active = false
        launcher = nil
        launchRoute = nil
    }

    private func launchesOn(_ route: String?) -> Bool { launchRoute == nil || launchRoute == route }

    /// Owed to a registered, enabled launcher that is detached for now (the bottom bar's Add under a
    /// pushed route); it may re-attach. Plain callback targets never wait.
    func awaitsLauncher(route: String?) -> Bool {
        guard active, launchesOn(route), let anchor = launcher?.anchor else { return false }
        return anchor.enabled && !anchor.attached
    }
}

/// The mounted control behind a launcher or heading (Android `FocusAttachment`). The view modifier
/// attaches it while the control is on screen; its request moves keyboard and VoiceOver focus there.
@MainActor
final class FocusAnchor: ObservableObject {
    private(set) var attached = false
    var enabled = true
    private var request: (() -> Void)?
    private var made: FocusReturnTarget?

    init() {}

    var target: FocusReturnTarget {
        if let made { return made }
        let target = FocusReturnTarget(
            isAvailable: { [weak self] in
                guard let self else { return false }
                return self.attached && self.enabled && self.request != nil
            },
            requestFocus: { [weak self] in
                guard let request = self?.request else { return false }
                request()
                return true
            }
        )
        target.anchor = self
        made = target
        return target
    }

    /// The control is on screen; `request` moves focus to it.
    func attach(_ request: @escaping () -> Void) {
        self.request = request
        attached = true
    }

    func detach() {
        attached = false
        request = nil
    }
}

/// One stable anchor per key, for launchers in a list (a meal's "Add to …", a workout row).
@MainActor
final class FocusAnchorSet: ObservableObject {
    private var anchors: [String: FocusAnchor] = [:]

    init() {}

    func callAsFunction(_ key: String) -> FocusAnchor {
        if let existing = anchors[key] { return existing }
        let anchor = FocusAnchor()
        anchors[key] = anchor
        return anchor
    }
}

/// One presentation host and the flow it carries (Android `FocusPresentationState`). Own it with
/// `@StateObject` beside the `.sheet` / `.fullScreenCover` it describes.
@MainActor
final class FocusPresentation: ObservableObject {
    fileprivate(set) var flow = FocusHandoff()
    fileprivate(set) var parent: FocusPresentation?
    fileprivate(set) var route: String?
    fileprivate(set) var mounted = false
    fileprivate var transferring = false
    fileprivate var navigating = false
    /// Its content actually appeared (`focusPresented`); an open that never shows is released.
    fileprivate(set) var shown = false
    /// It claimed a routed quick add (a launch handed through a navigation) rather than its own.
    fileprivate var claimedRouted = false
    /// Bumped on every open, so a stale "never appeared" check cannot release a later open.
    fileprivate var openToken = 0
    /// This presentation's own title: the local fallback when a child presentation closes. Only
    /// that title sets or clears it (`presentationHeading`).
    var heading: FocusReturnTarget?

    init() {}

    /// The presented content appeared (the `focusPresented` modifier, or a self-presenting
    /// dialog's sheet content).
    func markShown() { shown = true }

    /// Only the presentation's own title owns its fallback: the first title to register keeps it,
    /// so a nested sheet that inherits this presentation (no `focusPresented` of its own) can
    /// neither overwrite nor clear the parent's heading.
    func claimHeading(_ target: FocusReturnTarget) {
        if heading == nil { heading = target }
    }

    func releaseHeading(_ target: FocusReturnTarget) {
        if heading === target { heading = nil }
    }

    fileprivate var fallback: FocusReturnTarget {
        FocusReturnTarget(
            isAvailable: { [weak self] in self?.mounted == true },
            requestFocus: { [weak self] in self?.heading?.focus() == true }
        )
    }

    fileprivate func attach(flow: FocusHandoff, route: String?, parent: FocusPresentation?) {
        self.flow = flow
        self.route = route
        self.parent = parent
        mounted = true
        transferring = false
        navigating = false
        shown = false
        openToken &+= 1
    }
}

/// The host never keeps a page alive: a presentation whose owner went away (its page popped, so
/// SwiftUI dropped the sheet without calling onDismiss) is gone, and blocks nothing.
private struct WeakPresentation {
    weak var value: FocusPresentation?
}

/// Seconds an open waits for its content to appear before it is released (SwiftUI declined to
/// present it: a second sheet on the same view, an empty `if let` body). iOS-only — Android's
/// presentation state exists only while composed, so it cannot be opened and never shown.
let FOCUS_PRESENT_DEADLINE: TimeInterval = 2

/// Runloop turns a final close waits for a registered launcher to re-attach before the heading
/// fallback. Twin: Android `LAUNCHER_REATTACH_FRAMES`.
let FOCUS_LAUNCHER_REATTACH_TURNS = 10

/// One shell session owns the pending flows and route headings (Android `FocusHandoffHost`).
/// `schedule` runs work on a later main-actor turn; tests inject a manual queue.
@MainActor
final class FocusHandoffHost: ObservableObject {
    private let schedule: (@escaping @MainActor () -> Void) -> Void
    private let after: (TimeInterval, @escaping @MainActor () -> Void) -> Void
    private(set) var route: String?
    private var headings: [(key: AnyHashable, route: String?, target: FocusReturnTarget)] = []
    private var tracked: [WeakPresentation] = []
    /// The live presentations this host tracks, oldest first.
    private var presentations: [FocusPresentation] { tracked.compactMap(\.value) }
    private var pending: FocusHandoff?
    private var pendingParent: FocusPresentation?
    private var pendingAtRoot = true
    private var pendingRouted = false
    private var destination: String?
    private var destinationReached = false
    private var headingRequest: String?
    // Final closes whose return is still running: arrival-heading focus must not race them. When the
    // count reaches zero, a heading request still owed (one such return placed nothing) is issued.
    private var finishing = 0
    private var alive = true

    /// `schedule` runs work on a later main-actor turn; `after` runs it after a delay in seconds.
    /// Tests inject manual queues for both.
    init(
        schedule: @escaping (@escaping @MainActor () -> Void) -> Void = { work in _ = Task { @MainActor in work() } },
        after: @escaping (TimeInterval, @escaping @MainActor () -> Void) -> Void = { seconds, work in
            _ = Task { @MainActor in
                try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                work()
            }
        }
    ) {
        self.schedule = schedule
        self.after = after
    }

    /// False once `clear()` ended this host's session (a new login or family installs a fresh one).
    var isAlive: Bool { alive }

    // MARK: launches

    /// A root launch (the shell's Add): with no route, its launcher outlives the route it began on.
    func begin(_ target: FocusReturnTarget?, route: String? = nil) {
        pending?.clear()
        let flow = FocusHandoff()
        flow.begin(target, route: route)
        pending = flow
        pendingParent = nil
        destination = self.route
        pendingAtRoot = route == nil
        pendingRouted = false
        destinationReached = true
    }

    /// The presenter calls this as it presents (a quick-add consumer as it opens its form): it claims
    /// the pending launch meant for it, else starts a fresh flow from `launcher` on `route`. A nested
    /// child passes its `parent`; it then returns inside the parent, never to the page.
    func open(_ presentation: FocusPresentation, from launcher: FocusReturnTarget?, route: String?,
              parent: FocusPresentation? = nil) {
        guard alive, !presentation.mounted else { return }
        let ownsPending = pendingAtRoot ? route == nil : route == self.route
        let flow: FocusHandoff
        var claimedRouted = false
        if let transfer = pending, ownsPending, matchesDestination, parent === pendingParent {
            flow = transfer
            claimedRouted = pendingRouted
            clearPending()
        } else {
            flow = FocusHandoff()
            flow.begin(launcher, route: route)
        }
        headingRequest = nil
        presentation.attach(flow: flow, route: route, parent: parent)
        presentation.claimedRouted = claimedRouted
        tracked.removeAll { $0.value == nil || $0.value === presentation }
        tracked.append(WeakPresentation(value: presentation))
        // Bounded: content that never appears (SwiftUI declined the sheet) must not stay "open"
        // and hold every later heading and close.
        let token = presentation.openToken
        after(FOCUS_PRESENT_DEADLINE) { [weak self, weak presentation] in
            guard let self, let presentation, presentation.openToken == token else { return }
            self.releaseIfNeverShown(presentation)
        }
    }

    /// An open whose content never appeared ends silently: focus never left its launcher. A routed
    /// quick add that claimed the launch ends like an inline one instead — focus went through a
    /// navigation, so the current route's heading takes it, once nothing else is open.
    private func releaseIfNeverShown(_ presentation: FocusPresentation) {
        guard alive, presentation.mounted, !presentation.shown else { return }
        presentation.mounted = false
        presentation.flow.clear()
        tracked.removeAll { $0.value == nil || $0.value === presentation }
        guard presentation.claimedRouted, let id = route,
              !presentations.contains(where: { $0.mounted && !$0.transferring }) else { return }
        headingRequest = id
        requestHeading(id)
    }

    /// The presenter decided not to continue a handed-off flow (a dirty Settings draft kept the
    /// user on this page: "Keep editing"). The presentation's own dismissal is then the final close
    /// and returns to its launcher, as Android does by checking the guard before `handoff`.
    func withdrawHandoff(from presentation: FocusPresentation) {
        guard presentation.mounted, presentation.transferring, pending === presentation.flow else { return }
        presentation.transferring = false
        clearPending()
    }

    /// An intermediate step: the same flow continues to the next presentation. With `path` the next
    /// presentation lives on that route (a routed quick add) and claims the flow there.
    func handoff(from presentation: FocusPresentation, path: String? = nil) {
        guard presentation.mounted else { return }
        presentation.transferring = true
        presentation.flow.handoff()
        pending = presentation.flow
        pendingParent = presentation.parent
        destination = path ?? route
        pendingAtRoot = path == nil && presentation.route == nil
        pendingRouted = path != nil
        destinationReached = destination == route
        headingRequest = nil
    }

    /// The presentation closes because its choice navigates (Menu → a page, Intimacy → its
    /// history): the destination's heading takes focus, never the launcher left behind.
    func closeForNavigation(_ presentation: FocusPresentation) {
        presentation.navigating = true
    }

    /// The host's `onDismiss`: the presentation has actually gone. A final close returns focus.
    func dismissed(_ presentation: FocusPresentation) {
        guard presentation.mounted else { return }
        presentation.mounted = false
        let navigating = presentation.navigating
        // A final close counts from now: the shell may see its route change in this same update.
        var counted = !presentation.transferring && !navigating
        if counted { finishing += 1 }
        schedule { [weak self] in
            guard let self else { return }
            self.tracked.removeAll { $0.value == nil || $0.value === presentation }
            guard self.alive else {
                if counted { self.finalDone() }
                return
            }
            if navigating {
                presentation.flow.clear()
                if let id = self.route {
                    self.headingRequest = id
                    self.requestHeading(id)
                }
                return
            }
            if presentation.transferring {
                // Claimed, or still on its way to a routed destination: that presentation returns.
                if self.pending !== presentation.flow || self.pendingRouted { return }
                // Nothing claimed the transfer, so this is the final close after all.
                self.clearPending()
                self.finishing += 1
                counted = true
            }
            self.finish(presentation.flow, parent: presentation.parent) { [weak self] in
                if counted { self?.finalDone() }
            }
        }
    }

    // MARK: routed destinations

    /// A quick-add consumer took the intent. If its trigger claimed nothing — an `inline` form (Cycle's
    /// day editor) or a declined open — the routed launch ends next turn: an inline form hands focus to
    /// the arrival heading, a declined one returns to the launcher. Twin: Android `destinationConsumed`
    /// / `destinationInline`.
    func destinationConsumed(route id: String?, inline: Bool = false) {
        guard let flow = pending, pendingRouted, id == route, matchesDestination else { return }
        let parent = pendingParent
        schedule { [weak self] in
            guard let self, self.alive, self.pending === flow, id == self.route, self.matchesDestination else { return }
            if inline {
                self.expireRouted(id)
                return
            }
            self.clearPending()
            self.finishing += 1
            self.finish(flow, parent: parent) { [weak self] in self?.finalDone() }
        }
    }

    /// A gate (page availability unknown, the user hid the feature) composes no consumer: the launch
    /// expires rather than donating its launcher to the next dialog here. Twin: Android `destinationResumed(gated:)`.
    func destinationGated(route id: String?) { expireRouted(id) }

    private func expireRouted(_ id: String?) {
        guard let flow = pending, pendingRouted, id == route, matchesDestination else { return }
        flow.clear()
        clearPending()
        guard let id, !presentations.contains(where: { $0.mounted && !$0.transferring }) else { return }
        // Deferred while a final close is returning; finalDone re-issues it unless that close placed focus.
        headingRequest = id
        requestHeading(id)
    }

    private var matchesDestination: Bool { destination == nil || destination == route }

    private func clearPending() {
        pending = nil
        pendingParent = nil
        destination = nil
        pendingRouted = false
    }

    // MARK: final close

    private func finish(_ flow: FocusHandoff, parent: FocusPresentation?, waited: Int = 0,
                        done: @escaping @MainActor () -> Void) {
        guard finishable(flow, parent: parent) else { done(); return }
        // The launcher may be re-attaching (the bottom bar returns with the root route); wait for it,
        // bounded, then the fallback (the current heading) takes focus.
        if flow.awaitsLauncher(route: route) && waited < FOCUS_LAUNCHER_REATTACH_TURNS {
            schedule { [weak self] in
                guard let self else { return }
                guard self.alive else { flow.clear(); done(); return }
                self.finish(flow, parent: parent, waited: waited + 1, done: done)
            }
            return
        }
        let placed = flow.finish(fallback: parent?.fallback ?? currentHeading, route: route)
        // That heading may not be on screen yet: owe it, issued when the last return is done
        // (finalDone) or when it registers. A close that placed focus supersedes an arrival request.
        if parent == nil { headingRequest = placed ? nil : route }
        done()
    }

    private func finalDone() {
        finishing -= 1
        if finishing == 0, alive, let owed = headingRequest { requestHeading(owed) }
    }

    /// A departed parent or a newer presentation on top owns focus instead: retire the flow.
    private func finishable(_ flow: FocusHandoff, parent: FocusPresentation?) -> Bool {
        if let parent, !parent.mounted {
            flow.clear()
            return false
        }
        if presentations.last(where: { $0.mounted }) !== parent {
            flow.clear()
            return false
        }
        return true
    }

    // MARK: route headings

    private var currentHeading: FocusReturnTarget {
        FocusReturnTarget(
            isAvailable: { [weak self] in self?.alive == true },
            requestFocus: { [weak self] in
                guard let self else { return false }
                let current = self.headings.last { $0.route == self.route && $0.target.isAvailable() }
                return current?.target.focus() == true
            }
        )
    }

    func registerHeading(_ key: AnyHashable, route id: String?, target: FocusReturnTarget) {
        headings.removeAll { $0.key == key }
        headings.append((key: key, route: id, target: target))
        if let id, headingRequest == id { requestHeading(id) }
    }

    func removeHeading(_ key: AnyHashable) {
        headings.removeAll { $0.key == key }
    }

    /// The visible route changed. An `arrival` (a real navigation, not the first appearance) focuses
    /// the destination's heading unless a presentation or a final close owns focus.
    func routeChanged(_ id: String?, arrival: Bool = true) {
        let changed = route != id
        route = id
        guard changed else { return }
        if pending != nil {
            if matchesDestination { destinationReached = true }
            else if destinationReached { pending?.clear(); clearPending() }
        }
        headingRequest = nil
        // A final close owns its return; route focus must not race it on the next turn.
        guard arrival, let id, !pendingRouted, finishing == 0,
              !presentations.contains(where: { $0.mounted && !$0.transferring }) else { return }
        headingRequest = id
        requestHeading(id)
    }

    private func requestHeading(_ id: String) {
        schedule { [weak self] in
            guard let self, self.alive, self.route == id, self.headingRequest == id, !self.pendingRouted,
                  self.finishing == 0, !self.presentations.contains(where: { $0.mounted }) else { return }
            if self.currentHeading.focus() { self.headingRequest = nil }
        }
    }

    /// Session teardown: cancel every pending return. The shell then installs a fresh host.
    func clear() {
        alive = false
        headingRequest = nil
        pending?.clear()
        clearPending()
        // Presentations outlive the host (pages own them): release them so the next host can track
        // them again, and so a late onDismiss is a no-op.
        presentations.forEach {
            $0.flow.clear()
            $0.mounted = false
        }
        tracked.removeAll()
        headings.removeAll()
    }
}

// MARK: - SwiftUI seams

private struct FocusHandoffKey: EnvironmentKey {
    static let defaultValue: FocusHandoffHost? = nil
}

private struct FocusRouteKey: EnvironmentKey {
    static let defaultValue: String? = nil
}

private struct FocusPresentationKey: EnvironmentKey {
    static let defaultValue: FocusPresentation? = nil
}

private struct FormSheetOnDismissKey: EnvironmentKey {
    static let defaultValue: (() -> Void)? = nil
}

extension EnvironmentValues {
    /// The shell session's focus host (MainShell installs it).
    var focusHandoff: FocusHandoffHost? {
        get { self[FocusHandoffKey.self] }
        set { self[FocusHandoffKey.self] = newValue }
    }

    /// The route this view renders for (MainShell sets it on each RouteView); nil in shell chrome.
    var focusRoute: String? {
        get { self[FocusRouteKey.self] }
        set { self[FocusRouteKey.self] = newValue }
    }

    /// The presentation this content belongs to: titles register as its local fallback.
    var focusPresentation: FocusPresentation? {
        get { self[FocusPresentationKey.self] }
        set { self[FocusPresentationKey.self] = newValue }
    }

    /// The host's onDismiss for a dialog that presents itself (`formPresentation(isPresented:)`).
    var formSheetOnDismiss: (() -> Void)? {
        get { self[FormSheetOnDismissKey.self] }
        set { self[FormSheetOnDismissKey.self] = newValue }
    }
}

/// Binds a launcher's keyboard and VoiceOver focus to its anchor while it is on screen. Apply to the
/// existing control; it adds no traversal stop of its own.
private struct FocusReturnTargetModifier: ViewModifier {
    let anchor: FocusAnchor
    let enabled: Bool
    @FocusState private var keyboardFocused: Bool
    @AccessibilityFocusState private var voiceOverFocused: Bool

    func body(content: Content) -> some View {
        content
            .focused($keyboardFocused)
            .accessibilityFocused($voiceOverFocused)
            .onAppear {
                anchor.enabled = enabled
                anchor.attach {
                    keyboardFocused = true
                    voiceOverFocused = true
                }
            }
            .onChange(of: enabled) { _, now in anchor.enabled = now }
            .onDisappear { anchor.detach() }
    }
}

/// A heading that takes programmatic VoiceOver focus only (web tabIndex -1): inside a presentation it
/// is that presentation's local fallback; on a page it is the route heading. `autoFocusKey` keeps
/// ScreenHeader's existing focus-on-appear behaviour.
private struct HeadingFocusModifier: ViewModifier {
    let routeHeading: Bool
    let autoFocusKey: String?
    @Environment(\.focusHandoff) private var host
    @Environment(\.focusRoute) private var route
    @Environment(\.focusPresentation) private var presentation
    @StateObject private var anchor = FocusAnchor()
    @AccessibilityFocusState private var voiceOverFocused: Bool

    func body(content: Content) -> some View {
        content
            .accessibilityAddTraits(.isHeader)
            .accessibilityFocused($voiceOverFocused)
            .onAppear {
                anchor.attach { voiceOverFocused = true }
                register()
            }
            // Re-register when the route OR the host changes: a family switch on the same route
            // installs a fresh host (MainShell `replaceFocusHost`), which must learn this heading.
            .onChange(of: HeadingRegistration(host: host.map { ObjectIdentifier($0) }, route: route)) { _, _ in register() }
            .onDisappear {
                anchor.detach()
                presentation?.releaseHeading(anchor.target)
                host?.removeHeading(ObjectIdentifier(anchor))
            }
            .task(id: autoFocusKey) { if autoFocusKey != nil { voiceOverFocused = true } }
    }

    private func register() {
        if let presentation {
            presentation.claimHeading(anchor.target)
        } else if routeHeading {
            host?.registerHeading(ObjectIdentifier(anchor), route: route, target: anchor.target)
        }
    }
}

/// When a route heading must (re-)register with the host: its route, or the host itself, changed.
struct HeadingRegistration: Equatable {
    let host: ObjectIdentifier?
    let route: String?
}

/// Presented content: its environment names the presentation, and its appearance marks it shown.
/// A self-presenting dialog (`formPresentation`, given a `formSheetOnDismiss`) is on screen before
/// it presents, so its sheet content marks it instead (`FormPresentationHost`).
private struct FocusPresentedModifier: ViewModifier {
    let presentation: FocusPresentation
    @Environment(\.formSheetOnDismiss) private var selfPresenting

    func body(content: Content) -> some View {
        content
            .environment(\.focusPresentation, presentation)
            .onAppear { if selfPresenting == nil { presentation.markShown() } }
    }
}

/// A route gate composes no quick-add consumer: a routed launch waiting for this route expires and
/// the arrival heading takes focus. Twin: Android MainShell's resume backstop for gated routes.
private struct FocusDestinationGateModifier: ViewModifier {
    @Environment(\.focusHandoff) private var host
    @Environment(\.focusRoute) private var route

    func body(content: Content) -> some View {
        content.onAppear { host?.destinationGated(route: route) }
    }
}

extension View {
    /// Mark a gate (availability unknown or failed, a feature the user hid) shown in place of a page.
    func focusDestinationGate() -> some View {
        modifier(FocusDestinationGateModifier())
    }

    /// Register this control as a launcher focus can return to (`anchor` from `@StateObject`, or a
    /// `FocusAnchorSet` row). A nil anchor (a caller with no presentation) registers nothing.
    @ViewBuilder
    func focusReturnTarget(_ anchor: FocusAnchor?, enabled: Bool = true) -> some View {
        if let anchor {
            modifier(FocusReturnTargetModifier(anchor: anchor, enabled: enabled))
        } else {
            self
        }
    }

    /// The route's heading (ScreenHeader): navigation lands here, and a final close whose launcher is
    /// gone falls back to it. Twin: Android `Modifier.routeFocusFallback()`.
    func routeFocusFallback(autoFocusKey: String? = nil) -> some View {
        modifier(HeadingFocusModifier(routeHeading: true, autoFocusKey: autoFocusKey))
    }

    /// A presentation's own title (DialogSheet chrome): where a nested child's close lands when its
    /// launcher is gone. Outside a presentation it registers nothing.
    func presentationHeading() -> some View {
        modifier(HeadingFocusModifier(routeHeading: false, autoFocusKey: nil))
    }

    /// Mark presented content as belonging to `presentation` (titles and nested children read it),
    /// and record that it actually appeared (an open whose content never appears is released).
    func focusPresented(_ presentation: FocusPresentation) -> some View {
        modifier(FocusPresentedModifier(presentation: presentation))
    }
}
