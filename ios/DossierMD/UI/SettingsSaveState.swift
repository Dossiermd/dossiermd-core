import SwiftUI
import UIKit

// Twins: web/src/lib/settingsSave.ts ↔ Android ui/SettingsSaveState.kt ↔ iOS UI/SettingsSaveState.swift.
enum SavePhase { case idle, saving, saved, failed }
@MainActor final class SettingsSaveState<T> {
    private(set) var confirmed: T
    private(set) var attempted: T?
    private(set) var phase = SavePhase.idle
    private(set) var revision = 0
    private var accepted = 0
    private var live = true
    init(confirmed: T) { self.confirmed = confirmed }
    func begin(_ value: T) -> Int {
        precondition(live, "Settings owner retired")
        attempted = value
        phase = .saving
        revision += 1
        return revision
    }
    func succeed(_ revision: Int, confirmed: T) {
        guard live, revision <= self.revision, revision > accepted else { return }
        accepted = revision
        self.confirmed = confirmed
        if revision == self.revision { attempted = nil; phase = .saved }
    }
    func fail(_ revision: Int) {
        if live && revision == self.revision && accepted < revision { phase = .failed }
    }
    func reconcile(_ confirmed: T) {
        guard live else { return }
        self.confirmed = confirmed
        if phase == .saved { phase = .idle }
    }
    func retire() {
        live = false
        revision += 1
        attempted = nil
        phase = .idle
    }
}

func withFeatureVisibility(_ hidden: [String], key: String, visible: Bool) -> [String] {
    if visible { return hidden.filter { $0 != key } }
    return hidden.contains(key) ? hidden : hidden + [key]
}
enum SettingsQueueError: Error { case retired, unavailable, unconfirmed }
// Cancellation retires the intent, never the transport already carrying its PATCH.
final class FeatureVisibilityIntent: @unchecked Sendable {
    private let lock = NSLock()
    private var cancelled = false
    private let checkOwner: @MainActor () throws -> Void
    init(checkOwner: @escaping @MainActor () throws -> Void) { self.checkOwner = checkOwner }
    func cancel() { lock.lock(); cancelled = true; lock.unlock() }
    @MainActor func check() throws {
        lock.lock(); let wasCancelled = cancelled; lock.unlock()
        if wasCancelled { throw CancellationError() }
        try checkOwner()
    }
}
@MainActor final class FeatureVisibilityQueue {
    private let queue: SettingsSaveQueue
    private var live = true
    private let current: () -> Bool
    private let allowed: (String, Bool) -> Bool
    private let read: () async throws -> [String]
    private let patch: ([String], FeatureVisibilityIntent) async throws -> [String]
    init(current: @escaping () -> Bool, allowed: @escaping (String, Bool) -> Bool, queue: SettingsSaveQueue? = nil,
         read: @escaping () async throws -> [String],
         patch: @escaping ([String], FeatureVisibilityIntent) async throws -> [String]) {
        self.current = current; self.allowed = allowed; self.read = read; self.patch = patch
        self.queue = queue ?? SettingsSaveQueue()
    }
    func retire() { live = false }
    func set(_ key: String, visible: Bool) async throws -> Bool {
        let previous = queue.tail
        let intent = FeatureVisibilityIntent {
            guard self.live && self.current() else { throw SettingsQueueError.retired }
            guard self.allowed(key, visible) else { throw SettingsQueueError.unavailable }
        }
        let job = Task { @MainActor () async throws -> Bool in
            await previous?.value
            try intent.check()
            let hidden = try await self.read()
            try intent.check()
            let next = withFeatureVisibility(hidden, key: key, visible: visible)
            let confirmed: [String]
            if next == hidden { confirmed = hidden } else { confirmed = try await self.patch(next, intent) }
            try intent.check()
            let actual = !confirmed.contains(key)
            guard actual == visible else { throw SettingsQueueError.unconfirmed }
            return actual
        }
        queue.tail = Task { _ = try? await job.value }
        return try await withTaskCancellationHandler(operation: { try await job.value }, onCancel: { intent.cancel() })
    }
}

// Twins: web useSettingsSave.queue ↔ Android SettingsSaveControl's shared Mutex.
@MainActor final class SettingsSaveQueue {
    fileprivate var tail: Task<Void, Never>?
}

@MainActor final class SettingsSaveControl<T: Equatable & Sendable>: ObservableObject {
    private var state: SettingsSaveState<T>
    private var authority: T
    private var live = true
    private var mount = 0
    private let queue: SettingsSaveQueue
    private var pending: [UUID: Task<Void, Never>] = [:]
    private let current: () -> Bool
    private let write: @MainActor @Sendable (T) async throws -> T
    @Published private var revision = 0
    init(confirmed: T, current: @escaping () -> Bool, queue: SettingsSaveQueue? = nil,
         write: @escaping @MainActor @Sendable (T) async throws -> T) {
        state = SettingsSaveState(confirmed: confirmed); authority = confirmed
        self.current = current; self.queue = queue ?? SettingsSaveQueue(); self.write = write
    }
    var value: T { state.phase == .saving ? state.attempted! : state.confirmed }
    var phase: SavePhase { state.phase }
    var attempted: T? { state.attempted }
    func reconcile(_ value: T) {
        if authority != value {
            authority = value
            if state.confirmed != value { state.reconcile(value) }
            revision += 1
        }
    }
    func retire() {
        live = false; mount += 1; state.retire(); revision += 1
        // Twins: Android mounted CoroutineScope cancellation ↔ web mounted dispatch predicate.
        pending.values.forEach { $0.cancel() }; pending.removeAll()
    }
    func activate(confirmed: T) {
        guard !live, current() else { return }
        state = SettingsSaveState(confirmed: confirmed); authority = confirmed; live = true; revision += 1
    }
    func retry() { if let attempted { select(attempted) } }
    func select(_ value: T) {
        guard live, current() else { return }
        let mine = state.begin(value), previous = queue.tail, mounted = mount
        let jobId = UUID()
        revision += 1
        let job = Task { @MainActor in
            defer { self.pending.removeValue(forKey: jobId) }
            await previous?.value
            guard !Task.isCancelled, self.live, self.mount == mounted, self.current() else { return }
            do {
                let write = self.write
                let confirmed = try await boundedFormWrite { try await write(value) }
                guard self.live, self.mount == mounted, self.current() else { return }
                self.state.succeed(mine, confirmed: confirmed)
            } catch {
                guard self.live, self.mount == mounted, self.current() else { return }
                self.state.fail(mine)
            }
            self.revision += 1
        }
        pending[jobId] = job
        queue.tail = job
    }
}

@MainActor struct SaveReceipt<T: Equatable & Sendable>: View {
    @ObservedObject var control: SettingsSaveControl<T>
    let label: String
    var device = false
    let choice: (T) -> String
    var body: some View {
        let text = control.phase == .saving ? "Saving…" : control.phase == .saved
            ? (device ? "Saved on this device" : "Saved") : control.phase == .failed ? "Couldn't save. Try again." : ""
        VStack(alignment: .leading, spacing: 4) {
            if !text.isEmpty { Text(text).accessibilityAddTraits(.updatesFrequently) }
            if control.phase == .failed, let attempt = control.attempted {
                Text("Retry: " + choice(attempt))
                Button("Try again") { control.retry() }.accessibilityLabel("Retry \(label): \(choice(attempt))")
            }
        }
        .onChange(of: text) { value in if !value.isEmpty { UIAccessibility.post(notification: .announcement, argument: value) } }
    }
}

/// A mounted field is keyed by the existing session/family generation; it never owns the feature FIFO.
@MainActor struct SettingsSaveField<T: Equatable & Sendable, Content: View>: View {
    @ObservedObject var vm: MainViewModel
    let confirmed: T
    var family = false
    var device = false
    let label: String
    let choice: (T) -> String
    let write: @MainActor @Sendable (T) async throws -> T
    @ViewBuilder let content: (T, @escaping (T) -> Void) -> Content
    var body: some View {
        let owner = vm.settingsOwnerKey(family: family)
        SettingsSaveFieldBody(confirmed: confirmed, label: label, device: device, choice: choice,
            current: { vm.settingsOwnerKey(family: family) == owner }, write: write, content: content).id(owner)
    }
}
@MainActor private struct SettingsSaveFieldBody<T: Equatable & Sendable, Content: View>: View {
    let confirmed: T
    let label: String
    let device: Bool
    let choice: (T) -> String
    let content: (T, @escaping (T) -> Void) -> Content
    @StateObject private var control: SettingsSaveControl<T>
    init(confirmed: T, label: String, device: Bool, choice: @escaping (T) -> String,
         current: @escaping () -> Bool, write: @escaping @MainActor @Sendable (T) async throws -> T,
         @ViewBuilder content: @escaping (T, @escaping (T) -> Void) -> Content) {
        self.confirmed = confirmed; self.label = label; self.device = device; self.choice = choice; self.content = content
        _control = StateObject(wrappedValue: SettingsSaveControl(confirmed: confirmed, current: current, write: write))
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            content(control.value, control.select)
            SaveReceipt(control: control, label: label, device: device, choice: choice)
        }
        .onChange(of: confirmed) { control.reconcile($0) }
        .onAppear { control.activate(confirmed: confirmed) }
        .onDisappear { control.retire() }
    }
}

@MainActor struct SettingsChips: View {
    @ObservedObject var vm: MainViewModel
    let label: String
    let confirmed: String
    let options: [(String, String)]
    var family = false
    var enabled = true
    let write: @MainActor @Sendable (String) async throws -> String
    var body: some View {
        MutedText(label)
        SettingsSaveField(vm: vm, confirmed: confirmed, family: family, label: label,
            choice: { value in options.first { $0.0 == value }?.1 ?? value }, write: write) { value, select in
            ChipRow(options: options, selected: value, onSelect: select).disabled(!enabled)
        }
    }
}

@MainActor struct SettingsToggle: View {
    @ObservedObject var vm: MainViewModel
    let label: String
    let confirmed: Bool
    var family = false
    var enabled = true
    let write: @MainActor @Sendable (Bool) async throws -> Bool
    var body: some View {
        SettingsSaveField(vm: vm, confirmed: confirmed, family: family, label: label,
            choice: { $0 ? "On" : "Off" }, write: write) { value, select in
            ToggleRow(label: label, checked: value, enabled: enabled, onChange: select)
        }
    }
}
