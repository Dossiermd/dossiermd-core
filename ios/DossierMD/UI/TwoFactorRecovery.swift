import Foundation

// The recovery-code step after an initial enable or an explicit reissue (the recovery-code lifecycle with
// the replacement session). TWIN: web lib/twoFactorRecovery.ts ↔ Android
// ui/TwoFactorRecovery.kt; vectors in tests/fixtures/auth_messages_v1.json twoFactorRecoveryCases.
//
// The codes and their generation live only in this disposable screen state: never in the
// Keychain, the vault, the queue or the session. Finish acknowledges exactly the generation that
// was shown, with the session the same change published; nothing here retries a factor change.

enum RecoveryPhase: String, Equatable, Sendable {
    case show, sending, retry, replaced, notShown = "not_shown", done
}

struct RecoveryStep: Equatable, Sendable, CustomStringConvertible {
    var codes: [String]
    /// Nil on an old server's answer: Finish can never be enabled and no UUID is invented.
    var generation: String?
    var saved = false
    var phase: RecoveryPhase = .show

    var description: String { "RecoveryStep([redacted])" }
}

func recoveryStepFrom(_ codes: [String], _ generation: String?) -> RecoveryStep {
    RecoveryStep(codes: codes, generation: generation)
}

/// The server saved the change, but the answer with the codes was lost: only a reissue shows any.
func recoveryStepNotShown() -> RecoveryStep { RecoveryStep(codes: [], generation: nil, phase: .notShown) }

func canFinish(_ step: RecoveryStep) -> Bool {
    step.generation != nil && step.saved && (step.phase == .show || step.phase == .retry)
}

/// The exact acknowledgement body, or nil when Finish is not allowed.
func acknowledgeBody(_ step: RecoveryStep) -> TwoFARecoveryAcknowledgeRequest? {
    guard canFinish(step), let generation = step.generation else { return nil }
    return TwoFARecoveryAcknowledgeRequest(recovery_generation: generation, saved: true)
}

/// 204 finishes; 409 means the codes were replaced (discard them, offer new ones); anything else
/// (429, 503, no answer = 0) keeps the codes and the generation for an explicit retry.
func afterAcknowledge(_ step: RecoveryStep, status: Int) -> RecoveryStep {
    var next = step
    switch status {
    case 204: next.codes = []; next.phase = .done
    case 409: next.codes = []; next.phase = .replaced
    default: next.phase = .retry
    }
    return next
}
