// The recovery-code step after an initial enable or an explicit reissue (the recovery-code lifecycle with
// the factor change's replacement session). TWIN: Android ui/TwoFactorRecovery.kt ↔ iOS
// UI/TwoFactorRecovery.swift; vectors in tests/fixtures/auth_messages_v1.json twoFactorRecoveryCases.
//
// The codes and their generation live only in this disposable screen state: never in storage,
// the query cache, the session or a channel. Finish acknowledges exactly the generation that was
// shown, using the session published by the same change; nothing here retries a factor change.

export type RecoveryPhase = "show" | "sending" | "retry" | "replaced" | "not_shown" | "done";

export interface RecoveryStep {
  codes: string[];
  /** Null on an old server's answer: Finish can never be enabled and no UUID is invented. */
  generation: string | null;
  saved: boolean;
  phase: RecoveryPhase;
}

export function recoveryStepFrom(codes: string[], generation: string | null | undefined): RecoveryStep {
  return { codes: [...codes], generation: generation ?? null, saved: false, phase: "show" };
}

/** The codes were created, but the answer that carried them was lost: only new ones help. */
export function recoveryStepNotShown(): RecoveryStep {
  return { codes: [], generation: null, saved: false, phase: "not_shown" };
}

export function canFinish(step: RecoveryStep): boolean {
  return step.generation !== null && step.saved && (step.phase === "show" || step.phase === "retry");
}

/** The exact acknowledgement body, or null when Finish is not allowed. */
export function acknowledgeBody(step: RecoveryStep): { recovery_generation: string; saved: true } | null {
  return canFinish(step) ? { recovery_generation: step.generation!, saved: true } : null;
}

/** 204 finishes; 409 means the codes were replaced (discard them, offer new ones); anything
 *  else (429, 503, no answer) keeps the codes and the generation for an explicit retry. */
export function afterAcknowledge(step: RecoveryStep, status: number): RecoveryStep {
  if (status === 204) return { ...step, codes: [], phase: "done" };
  if (status === 409) return { ...step, codes: [], phase: "replaced" };
  return { ...step, phase: "retry" };
}
