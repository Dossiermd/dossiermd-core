import SwiftUI
import UIKit

// TWIN: web/src/lib/useAuthRetry.ts ↔ Android ui/AuthRetryState.kt. A wait belongs to ONE
// action; editing fields never clears it, expiry never submits, and alternatives remain usable.
@MainActor final class AuthRetryState: ObservableObject {
    @Published private var waits: [String: AuthRetry] = [:]
    // A foreground admission 503 shares the action's deadline; its kind picks the copy.
    @Published private var kinds: [String: ForegroundRetry] = [:]
    // A 429 person_creation_limit keeps its fixed sentence before the same wait.
    @Published private var quotas: [String: String] = [:]
    // Keep the deadline until explicit settlement, but let a later ordinary error replace its
    // notice. Each action owns this flag so another action's countdown keeps running.
    @Published private var latestIsRetry: [String: Bool] = [:]
    @Published private var clock = Date().timeIntervalSince1970
    private var owner: String?
    private var ticker: Task<Void, Never>?

    deinit { ticker?.cancel() }

    /// Returns whether `error` carried a wait (an auth 429/503 or a foreground admission 503).
    @discardableResult
    func record(_ action: String, _ error: Error, now: Double = Date().timeIntervalSince1970) -> Bool {
        let foreground = foregroundRetryFromError(error, now)
        let retry = foreground?.wait ?? authRetry(error, now)
        latestIsRetry[action] = retry != nil
        guard let retry else { return false }
        // A protected attempt can refuse sooner than the ordinary lane. That must
        // not shorten a wait already published for this action and current owner.
        if let existing = waits[action], existing.deadlineEpochSeconds > retry.deadlineEpochSeconds {
            waits[action] = existing
        } else {
            waits[action] = retry
            kinds[action] = foreground
            quotas[action] = foreground == nil ? quotaRefusalOf(error) : nil
        }
        clock = now
        startTicker()
        return true
    }

    func retry(_ action: String) -> AuthRetry? { waits[action] }

    func showsRetry(_ action: String) -> Bool { latestIsRetry[action] == true }

    func canRetry(_ action: String, _ now: Double? = nil) -> Bool {
        guard let retry = waits[action] else { return true }
        return (now ?? max(clock, Date().timeIntervalSince1970)) >= retry.deadlineEpochSeconds
    }

    func message(_ action: String, now: Double? = nil) -> String? {
        guard showsRetry(action), let retry = waits[action] else { return nil }
        let receipt = now ?? max(clock, Date().timeIntervalSince1970)
        if receipt >= retry.deadlineEpochSeconds { return "You can try again now." }
        if let foreground = kinds[action] {
            return foregroundWaitMessage(remainingForegroundRetry(foreground, receipt),
                                         formatAuthDeadline(retry.deadlineEpochSeconds))
        }
        if let quota = quotas[action] {
            return "\(quota) \(retryWaitText(retry.remaining(at: receipt), formatAuthDeadline(retry.deadlineEpochSeconds)))"
        }
        return authWaitMessage(retry.remaining(at: receipt), formatAuthDeadline(retry.deadlineEpochSeconds))
    }

    func label(_ action: String, _ original: String, now: Double? = nil) -> String {
        waits[action] != nil && canRetry(action, now) ? "Retry" : original
    }

    func clear(_ action: String) {
        waits[action] = nil
        kinds[action] = nil
        quotas[action] = nil
        latestIsRetry[action] = nil
    }

    func clearAll() {
        waits = [:]
        kinds = [:]
        quotas = [:]
        latestIsRetry = [:]
        ticker?.cancel()
        ticker = nil
    }

    func changeOwner(_ next: String?) {
        guard owner != next else { return }
        owner = next
        clearAll()
    }

    private func startTicker() {
        guard ticker == nil else { return }
        ticker = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(nanoseconds: 1_000_000_000) } catch { return }
                guard let self else { return }
                self.clock = Date().timeIntervalSince1970
                if !self.waits.values.contains(where: { $0.deadlineEpochSeconds > self.clock }) {
                    self.ticker = nil
                    return
                }
            }
        }
    }
}

/// Canonical accessible wait line; only the action's button is disabled by its state.
struct AuthRetryNotice: View {
    @ObservedObject var state: AuthRetryState
    let action: String
    @Environment(\.overAppLock) private var overLock

    var body: some View {
        if let text = state.message(action) {
            Text(text)
                .font(.footnote)
                .foregroundStyle(Color.brandDestructive)
                .accessibilityAddTraits(.updatesFrequently)
                .onChange(of: text, initial: true) { _, text in
                    announce(text, overLock: overLock)
                }
        }
    }
}

/// Models such as MainViewModel already own their action state. Observe that state around their
/// controls so the final timer tick enables Retry even when the model itself did not change.
struct AuthRetryScope<Content: View>: View {
    @ObservedObject var state: AuthRetryState
    @ViewBuilder let content: () -> Content
    var body: some View { content() }
}
