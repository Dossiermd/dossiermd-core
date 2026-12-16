import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import {
  currentCapability,
  type CapabilityHandle,
  type CapabilityMemory,
  type CapabilitySnapshot,
} from "@/bootstrap/capability";
import { LINK_CHECKS_UNAVAILABLE, SECURITY_STORE_UNAVAILABLE } from "./authMessages";
import type { CapabilityPurpose } from "./capabilityTransport";
import { useAuthRetry } from "./useAuthRetry";

const OPEN = "capability-open";
const MISSING: CapabilitySnapshot = {
  status: "unavailable",
  purpose: null,
  generation: "none",
  expiresAt: null,
  error: null,
  invite: null,
};
const noSubscribe = () => () => undefined;

export interface Capability {
  purpose: CapabilityPurpose;
  /** "missing" when this page was not opened from a captured link (reload, new tab, typed URL). */
  status: CapabilitySnapshot["status"] | "missing";
  /** Nonsecret: query keys, retry ownership and remount fencing use this, never a secret. */
  generation: string;
  invite: CapabilitySnapshot["invite"];
  /** The open's wait/failure copy (canonical auth retry copy; store loss says "Link checks"). */
  message: string | null;
  retryLabel: string;
  canRetry: boolean;
  retry(): void;
  withHandle<T>(work: (handle: CapabilityHandle) => Promise<T>): Promise<T>;
  /** Prepare-mode reset ("direct"): the captured token for POST /auth/reset-password. */
  withResetToken<T>(work: (token: string) => Promise<T>): Promise<T>;
  resendProof(): string | null;
  /** Report/document only: a sealed copy's link key (`k`) from the fragment, memory-only. */
  clientKey(): string | null;
  clear(): void;
}

/** A landing page's view of its captured capability. It never starts an exchange by itself:
 *  the bootstrap's one open, or an explicit `retry()` once the canonical wait has passed. */
export function useCapability(purpose: CapabilityPurpose): Capability {
  const owner: CapabilityMemory | null = currentCapability(purpose);
  const snap = useSyncExternalStore(
    owner ? owner.subscribe : noSubscribe,
    owner ? owner.snapshot : () => MISSING,
  );
  const waits = useAuthRetry(snap.generation);
  const recorded = useRef<number | null>(null);
  useEffect(() => {
    // Each failed attempt's wait is recorded once; re-renders never re-parse a deadline.
    if (!snap.error || recorded.current === snap.error.attempt) return;
    recorded.current = snap.error.attempt;
    waits.record(OPEN, snap.error);
  });
  const wait = waits.message(OPEN);
  const message = snap.status === "retryable"
    ? wait === SECURITY_STORE_UNAVAILABLE ? LINK_CHECKS_UNAVAILABLE : wait ?? (snap.error?.message ?? null)
    : null;
  const canRetry = snap.status === "retryable" && waits.canRetry(OPEN);
  const retry = useCallback(() => {
    if (owner && canRetry) void owner.retryOpen();
  }, [owner, canRetry]);
  const withHandle = useCallback(
    <T,>(work: (handle: CapabilityHandle) => Promise<T>) =>
      owner ? owner.withHandle(work) : Promise.reject(new Error("This link is no longer open.")),
    [owner],
  );
  return {
    purpose,
    status: owner ? snap.status : "missing",
    generation: snap.generation,
    invite: snap.invite,
    message,
    retryLabel: waits.label(OPEN, "Try again"),
    canRetry,
    retry,
    withHandle,
    withResetToken: <T,>(work: (token: string) => Promise<T>) =>
      owner ? owner.withResetToken(work) : Promise.reject(new Error("This link is no longer open.")),
    resendProof: () => owner?.resendProof() ?? null,
    clientKey: () => owner?.clientKey() ?? null,
    clear: () => owner?.clear(),
  };
}

/** Query keys for capability-owned reads: never a token, handle or password. */
export function capabilityKey(cap: { generation: string; purpose: CapabilityPurpose | null }, action: string, unlock = 0): unknown[] {
  return ["capability", cap.generation, cap.purpose, action, unlock];
}
