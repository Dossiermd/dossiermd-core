import { useEffect, useRef, useState } from "react";
import { sessionEpoch } from "./api";
import { authRetryFromError, authWaitMessage, remainingAuthRetry, retryWaitText, type AuthRetry } from "./authMessages";
import { quotaRefusalOf } from "./quotaMessages";
import { foregroundRetryFromError, foregroundWaitMessage, remainingForegroundRetry, type ForegroundRetry } from "./foregroundAdmission";
import { formatDateTime } from "./utils";

/** Per-action waits. Twins: Android ui/AuthRetryState.kt ↔ iOS UI/AuthRetryState.swift.
 * A foreground admission 503 (kdf/zip/parser busy, parser unavailable, restore gate)
 * shares the same per-action deadline state and timer; its kind picks the sentence.
 * A 429 person_creation_limit keeps its fixed sentence before the same wait.
 * Editing form values never clears admission; expiry enables an explicit retry only.
 * Mutations capture `record` in onMutate so later observer options cannot change its owner. */
export function useAuthRetry(flowOwner?: string | number) {
  const generation = sessionEpoch();
  const owner = flowOwner ?? generation;
  const ownerRef = useRef(owner);
  ownerRef.current = owner;
  const [state, setState] = useState<{ owner: string | number; generation: number; waits: ReadonlyMap<string, AuthRetry>; kinds?: ReadonlyMap<string, ForegroundRetry>; quotas?: ReadonlyMap<string, string> }>({ owner, generation, waits: new Map() });
  const [, tick] = useState(0);
  const current = state.owner === owner && state.generation === generation;
  const waits = current ? state.waits : new Map<string, AuthRetry>();
  const kinds = (current ? state.kinds : undefined) ?? new Map<string, ForegroundRetry>();
  const quotas = (current ? state.quotas : undefined) ?? new Map<string, string>();

  useEffect(() => {
    if (state.owner !== owner || state.generation !== generation) setState({ owner, generation, waits: new Map() });
  }, [owner, generation, state.owner, state.generation]);

  // The clock this render drew from. A wait still pending here must wake a later render even when
  // its deadline passes before the effect runs, or the button stays disabled with nothing to redraw.
  const renderedAt = Date.now() / 1000;
  useEffect(() => {
    const active = [...waits.values()].filter((retry) => retry.deadlineEpochSeconds > renderedAt);
    if (!active.length) return;
    const now = Date.now() / 1000;
    const delay = Math.max(0, Math.min(1000, ...active.map((retry) => (retry.deadlineEpochSeconds - now) * 1000)));
    const timer = setTimeout(() => tick((n) => n + 1), delay);
    return () => clearTimeout(timer);
  });

  return {
    record(action: string, error: unknown): boolean {
      const foreground = foregroundRetryFromError(error);
      const retry = foreground?.wait ?? authRetryFromError(error);
      if (!retry) return false;
      const quota = foreground ? undefined : quotaRefusalOf(error);
      const currentGeneration = sessionEpoch();
      const ownSignin = (error as { authAttemptEpoch?: number } | null)?.authAttemptEpoch === currentGeneration;
      const targetGeneration = ownSignin ? currentGeneration : generation;
      const targetOwner = ownSignin ? flowOwner ?? currentGeneration : owner;
      if ((ownerRef.current !== owner && ownerRef.current !== targetOwner) || currentGeneration !== targetGeneration) return true;
      setState((prev) => {
        const same = prev.owner === targetOwner && prev.generation === targetGeneration;
        const next = new Map(same ? prev.waits : []);
        const nextKinds = new Map(same ? prev.kinds ?? [] : []);
        const nextQuotas = new Map(same ? prev.quotas ?? [] : []);
        // An owner-lane refusal must not shorten an outstanding ordinary wait. Native twins agree.
        if ((next.get(action)?.deadlineEpochSeconds ?? 0) <= retry.deadlineEpochSeconds) {
          next.set(action, retry);
          if (foreground) nextKinds.set(action, foreground);
          else nextKinds.delete(action);
          if (quota) nextQuotas.set(action, quota);
          else nextQuotas.delete(action);
        }
        return { owner: targetOwner, generation: targetGeneration, waits: next, kinds: nextKinds, quotas: nextQuotas };
      });
      return true;
    },
    canRetry: (action: string, now = Date.now() / 1000) => !waits.has(action) || waits.get(action)!.deadlineEpochSeconds <= now,
    clear(action?: string) {
      if (ownerRef.current !== owner || sessionEpoch() !== generation) return;
      setState((prev) => {
        const same = prev.owner === owner && prev.generation === generation;
        const next = new Map(same ? prev.waits : []);
        const nextKinds = new Map(same ? prev.kinds ?? [] : []);
        const nextQuotas = new Map(same ? prev.quotas ?? [] : []);
        if (action === undefined) {
          next.clear();
          nextKinds.clear();
          nextQuotas.clear();
        } else {
          next.delete(action);
          nextKinds.delete(action);
          nextQuotas.delete(action);
        }
        return { owner, generation, waits: next, kinds: nextKinds, quotas: nextQuotas };
      });
    },
    label(action: string, defaultLabel: string) {
      const retry = waits.get(action);
      return retry && retry.deadlineEpochSeconds <= Date.now() / 1000 ? "Retry" : defaultLabel;
    },
    message(action: string): string | null {
      const retry = waits.get(action);
      if (!retry || retry.deadlineEpochSeconds <= Date.now() / 1000) return null;
      const deadline = formatDateTime(retry.deadlineEpochSeconds * 1000);
      const foreground = kinds.get(action);
      if (foreground) return foregroundWaitMessage(remainingForegroundRetry(foreground, Date.now() / 1000), deadline);
      const quota = quotas.get(action);
      if (quota) return `${quota} ${retryWaitText(remainingAuthRetry(retry, Date.now() / 1000), deadline)}`;
      return authWaitMessage(remainingAuthRetry(retry, Date.now() / 1000), deadline);
    },
  };
}
