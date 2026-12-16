import { useSyncExternalStore } from "react";

/**
 * Global "not connected" state — raised by the API layer when a request fails for TRANSPORT
 * reasons (no network, DNS, timeout), cleared on the next successful call.
 *
 * Twin of Android `ui/OfflineState.kt` / iOS `UI/OfflineState.swift`, with one deliberate
 * difference: those clients back the banner with an encrypted offline vault and can keep
 * serving data; web has no vault by design (no Keystore-grade key
 * custody in a browser), so here the banner means "what's on screen is what was already
 * loaded, and it may be out of date" rather than "served from a snapshot".
 *
 * A module-level store rather than a context: the API layer must be able to raise it from
 * anywhere, including calls made outside the React tree.
 */
let offline = false;
const listeners = new Set<() => void>();

function emit() {
  for (const l of listeners) l();
}

export function markOffline() {
  if (offline) return;
  offline = true;
  emit();
}

export function markOnline() {
  if (!offline) return;
  offline = false;
  emit();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot() {
  return offline;
}

/** True while the last request failed to reach the server. */
export function useOffline(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** Test/story helper — reset the module state between cases. */
export function resetOfflineState() {
  offline = false;
  emit();
}
