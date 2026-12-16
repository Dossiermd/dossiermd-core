/** A resolved `useFeatureReadGate` result for tests that mock `@/lib/featureFlags` wholesale and are
 *  not about gating: every read and write is admitted for `familyId`. Tests of the gate itself use
 *  the real provider (`ResolvedFlagFixture`, `renderFlagHarness`). */
export function openReadGate(familyId: string, userId = "u1") {
  const signal = new AbortController().signal;
  return {
    allowed: true,
    canWrite: true,
    assertCurrent: () => {},
    assertAvailable: () => {},
    guard: <A extends unknown[], R>(write: (...args: A) => Promise<R>) => write,
    guardRead: <A extends unknown[], R>(read: (...args: A) => Promise<R>) => read,
    readQuery: <R>(_signal: AbortSignal, read: (signal: AbortSignal) => R | Promise<R>) => read(new AbortController().signal),
    signal,
    scopeKey: ["feature-flags", userId, 0, familyId] as const,
  };
}
