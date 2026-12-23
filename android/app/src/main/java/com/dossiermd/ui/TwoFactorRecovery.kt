package com.dossiermd.ui

// The recovery-code step after an initial enable or an explicit reissue (the recovery-code lifecycle with
// the enforce replacement session). TWIN: web lib/twoFactorRecovery.ts ↔ iOS UI/TwoFactorRecovery.swift;
// vectors in tests/fixtures/auth_messages_v1.json twoFactorRecoveryCases.
//
// The codes and their generation live only in this disposable screen state: never in storage, the
// vault, the queue or the session. Finish acknowledges exactly the generation that was shown, with
// the session the same change published; nothing here retries a factor change.

enum class RecoveryPhase { SHOW, SENDING, RETRY, REPLACED, NOT_SHOWN, DONE }

data class RecoveryStep(
    val codes: List<String>,
    /** Null on an old server's answer: Finish can never be enabled and no UUID is invented. */
    val generation: String?,
    val saved: Boolean = false,
    val phase: RecoveryPhase = RecoveryPhase.SHOW,
) {
    override fun toString() = "RecoveryStep([redacted])"
}

fun recoveryStepFrom(codes: List<String>, generation: String?): RecoveryStep =
    RecoveryStep(codes.toList(), generation)

/** The server saved the change, but the answer with the codes was lost: only a reissue shows any. */
fun recoveryStepNotShown(): RecoveryStep = RecoveryStep(emptyList(), null, phase = RecoveryPhase.NOT_SHOWN)

fun canFinish(step: RecoveryStep): Boolean =
    step.generation != null && step.saved &&
        (step.phase == RecoveryPhase.SHOW || step.phase == RecoveryPhase.RETRY)

/** The exact acknowledgement body, or null when Finish is not allowed. */
fun acknowledgeBody(step: RecoveryStep): com.dossiermd.data.TwoFARecoveryAcknowledgeRequest? =
    if (canFinish(step)) com.dossiermd.data.TwoFARecoveryAcknowledgeRequest(step.generation!!, true) else null

/** 204 finishes; 409 means the codes were replaced (discard them, offer new ones); anything else
 *  (429, 503, no answer = 0) keeps the codes and the generation for an explicit retry. */
fun afterAcknowledge(step: RecoveryStep, status: Int): RecoveryStep = when (status) {
    204 -> step.copy(codes = emptyList(), phase = RecoveryPhase.DONE)
    409 -> step.copy(codes = emptyList(), phase = RecoveryPhase.REPLACED)
    else -> step.copy(phase = RecoveryPhase.RETRY)
}
