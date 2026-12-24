import SwiftUI
import UIKit

/// Whether the app lock covers signed-in screens that are still in memory (App/AppLockCover.swift),
/// for work that has no view to ask: a read, a share sheet, a spoken announcement. Never true on a
/// cold start behind the lock. TWIN: Android ui/HiddenShell.kt.
@MainActor enum HiddenShell {
    private static let covers = NSHashTable<AppLockCoverAnchor>.weakObjects()

    static var hidden: Bool { covers.allObjects.contains { $0.covering } }

    static func track(_ cover: AppLockCoverAnchor) { covers.add(cover) }

    /// Returns at the unlock. When the screens are removed instead (a duress PIN, a sign-out), the
    /// task of the view that waits is cancelled, and this throws.
    static func awaitShown() async throws {
        while hidden { try await Task.sleep(nanoseconds: 100_000_000) }
        try Task.checkCancellation()
    }

    /// Before the system opens something over the app (a passkey prompt, a browser), or a code that
    /// works once is spent: waits until the app is in front and unlocked, and throws when `login`
    /// (`tokens.formEpoch()`) has ended. A button's task is not cancelled when its screen goes.
    static func awaitUnlocked(_ tokens: TokenStore, login: Int) async throws {
        while !AppFront.lockDecided || hidden || tokens.lockedInPlace {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        try Task.checkCancellation()
        guard tokens.formEpoch() == login else { throw CancellationError() }
    }

    /// Between a request the lock refused and the next attempt. False when the caller has left.
    static func pauseForLock() async -> Bool {
        (try? await Task.sleep(nanoseconds: 100_000_000)) != nil
    }
}

/// State for a typed password or code: it empties when the app locks, at the unlock and when the login
/// ends. Everything else waits for the unlock, also a result that is shown once: it may be the only
/// copy of a new recovery phrase. A task must read one ONCE, before it suspends: the lock empties it
/// mid-send. TWIN: Android `rememberUntilLock`.
@MainActor @propertyWrapper struct UntilLock<Value>: DynamicProperty {
    @MainActor private final class Box: ObservableObject {
        @Published var value: Value
        private var boundary: NSObjectProtocol?

        init(_ initial: Value) {
            value = initial
            boundary = TokenStore.onSessionBoundary { [weak self] in self?.value = initial }
        }

        deinit { if let boundary { NotificationCenter.default.removeObserver(boundary) } }
    }

    @StateObject private var box: Box

    init(wrappedValue: Value) { _box = StateObject(wrappedValue: Box(wrappedValue)) }

    var wrappedValue: Value {
        get { box.value }
        nonmutating set { box.value = newValue }
    }

    var projectedValue: Binding<Value> {
        let box = box
        return Binding(get: { box.value }, set: { box.value = $0 })
    }
}

extension View {
    /// Sets `behindLock` from the app lock to the unlock, for a camera, which never runs behind it.
    func tracksAppLock(_ behindLock: Binding<Bool>) -> some View {
        onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged)
            .receive(on: DispatchQueue.main)) { _ in
            behindLock.wrappedValue = true
            Task {
                try? await HiddenShell.awaitShown()
                behindLock.wrappedValue = false
            }
        }
    }
}

private struct OverAppLockKey: EnvironmentKey { static let defaultValue = false }
extension EnvironmentValues {
    /// True for what the lock window itself shows (App/AppLockCover.swift).
    var overAppLock: Bool {
        get { self[OverAppLockKey.self] }
        set { self[OverAppLockKey.self] = newValue }
    }
}

/// The ONE way a screen makes VoiceOver say something: a screen behind the lock says nothing.
/// `overLock` is `\.overAppLock`, for a component the lock window shows too.
/// TWIN: Android `showUnlessLocked`.
@MainActor func announce(_ message: String, overLock: Bool = false) {
    guard overLock || !HiddenShell.hidden else { return }
    UIAccessibility.post(notification: .announcement, argument: message)
}
