import { policyDeniedMessage } from "./targetPolicy";
import type { Integration } from "@/lib/types";

// Twin: app/services/integration_registry.py FLAG_PREFIX and admin/src/lib/integrations.ts.
export const integrationFlagKey = (key: string) => `integration_${key}`;

// Twins: Android ui/IntegrationsScreen.kt ↔ iOS Screens/IntegrationsScreen.swift.
// Pinned against app/services/integration_registry.py by integrations.test.ts.
export const BETA_INTEGRATIONS = new Set<string>([
  "withings", "dexcom", "oura", "fitbit", "strava", "polar",
]);

export const betaNote = (label: string): string =>
  `Beta — this connection hasn't been checked against a real ${label} account yet. Compare your first sync with the ${label} app.`;

// Twins: Android ui/IntegrationsScreen.kt ↔ iOS Screens/IntegrationsScreen.swift (beside betaNote).
export const POLAR_HISTORY_NOTE = "Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable.";

// The offer card's note. Never for a retired offer (one with a retiredConnectNote: legacy Fitbit,
// whose Web API is retired on 2026-10-30, and Strava, switched off on the server) — those are
// never validated. The Google Health migration drops Fitbit's note on all three.
export const offerBetaNote = (key: string, label: string, offered: boolean): string | null =>
  BETA_INTEGRATIONS.has(key) && retiredConnectNote(key, offered) === null ? betaNote(label) : null;

export type IntegrationStatus = {
  label: string;
  canSync: boolean;
};

/**
 * Status the server sets when the vendor retired a connection (the legacy Fitbit Web API,
 * off on 2026-10-30). Not an error: the server's `last_error` line explains it and nothing
 * retries. Twins: Android `DISCONTINUED_STATUS` (ui/IntegrationsScreen.kt) ↔ iOS
 * `DISCONTINUED_STATUS` (Screens/IntegrationsScreen.swift); backend `STATUS_DISCONTINUED`.
 */
export const DISCONTINUED_STATUS = "discontinued";

/**
 * Shown in place of the connect action for a provider whose connection is retired. Fitbit's
 * legacy Web API is turned off on 2026-10-30 and the Google Health API connector isn't built,
 * so no client offers a Fitbit connect (the server answers 410 after the cutoff). Twins:
 * Android `FITBIT_RETIRED_NOTE`/`retiredConnectNote` (ui/IntegrationsScreen.kt) ↔ iOS
 * (Screens/IntegrationsScreen.swift). Keep the string byte-identical.
 */
export const FITBIT_RETIRED_NOTE =
  "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file.";

/** Strava is switched off on the server (app-wide API limits). Same twins, byte-identical. */
export const STRAVA_RETIRED_NOTE =
  "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout.";

/** `offered` is the server-resolved `integration_<key>` flag. Strava is retired only while the
 *  server does not offer it: an operator with their own Strava app can turn it back on
 *  (`DM_ENABLE_SWITCHED_OFF_CONNECTORS`), and the resolved flag then says so. */
export const retiredConnectNote = (provider: string, offered: boolean): string | null =>
  provider === "fitbit" ? FITBIT_RETIRED_NOTE
    : provider === "strava" && !offered ? STRAVA_RETIRED_NOTE
    : null;

// Twins: Android ui/IntegrationsScreen.kt and iOS Screens/IntegrationsScreen.swift.
export function integrationStatus(integration: Integration): IntegrationStatus {
  if (integration.status === DISCONTINUED_STATUS) {
    return { label: "Not syncing", canSync: false };
  }
  if (integration.last_error === "policy_denied") return { label: "Paused", canSync: true };
  return { label: integration.status, canSync: true };
}

export function integrationCallbackMessage(integration: Integration): string {
  return `Connected — pulled ${integration.reading_count} reading(s).`;
}

export function integrationSyncMessage(integration: Integration): string {
  if (integration.status === DISCONTINUED_STATUS) return integration.last_error ?? "Not syncing.";
  const denied = policyDeniedMessage(integration.last_error);
  if (denied) return denied;
  return integration.status === "error" ? "Sync failed." : "Synced";
}

export function connectActionLabel(
  integrations: Integration[], provider: string, memberId: string | undefined,
): string {
  // Oura workout upgrade: only while none of this person's Oura grants could read workouts on
  // its last complete pull (IntegrationOut.unavailable). TWIN: Android/iOS IntegrationsScreen.
  const own = integrations.filter((it) => it.provider === provider && it.member_id === memberId);
  if (provider === "oura" && memberId !== undefined && own.length > 0
    && own.every((it) => (it.unavailable ?? []).includes("workout"))) {
    return "Reconnect to add workouts";
  }

  return integrations.some((it) => it.provider === provider && it.member_id === memberId)
    ? "Reconnect" : "Connect";
}

// Cloud/device precedence copy. Twins: Android ui/IntegrationsScreen.kt, iOS
// Screens/IntegrationsScreen.swift (same names). Labels and kinds are pinned to the backend
// registry (IntegrationDef.device_origins / cloud_covers) by tests/test_device_precedence.py.
// Independent of the Beta lifecycle.
export const CLOUD_PRECEDENCE_LABELS: Record<string, string> = {
  withings: "Withings",
  dexcom: "Dexcom",
  oura: "Oura",
  fitbit: "Fitbit",
  strava: "Strava",
  polar: "Polar",
};
export const CLOUD_PRECEDENCE_KINDS: Record<string, string> = {
  withings: "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max",
  dexcom: "glucose readings",
  oura: "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts",
  fitbit: "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max",
  strava: "workouts",
  polar: "heart rate, SpO₂, temperature, sleep and workouts",
};
/** The phone store this client's users sync from. Deliberately per platform (Android "Health
 *  Connect", iOS "Apple Health"); web serves both. */
export const PRECEDENCE_STORE = "Health Connect / Apple Health";

function own(map: Record<string, string>, key: string): string | null {
  // hasOwnProperty, not a bare lookup: "constructor" must not resolve.
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : null;
}

/** The card note; `status` is the connected row's (none on an offered card). A disabled or discontinued
 *  row covers nothing (the server skips it), so it gets no note. */
export function cloudPrecedenceNote(provider: string, status?: string | null): string | null {
  const label = own(CLOUD_PRECEDENCE_LABELS, provider);
  const kinds = own(CLOUD_PRECEDENCE_KINDS, provider);
  if (!label || !kinds || status === "disabled" || status === DISCONTINUED_STATUS) return null;
  return `While ${label} is connected here, it can supply ${kinds}. In ${PRECEDENCE_STORE}, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs.`;
}

/** Only for a failing (`error`) row. Never says "reconnect": removing the connection is the way
 *  out on every provider, while a retired legacy Fitbit cannot be reconnected. */
export function cloudPrecedenceErrorNote(provider: string, status?: string | null): string | null {
  const label = own(CLOUD_PRECEDENCE_LABELS, provider);
  const kinds = own(CLOUD_PRECEDENCE_KINDS, provider);
  if (!label || !kinds || status !== "error") return null;
  return `This connection is failing, so its ${kinds} may be missing for now. For the same ${label} data in ${PRECEDENCE_STORE}, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use ${PRECEDENCE_STORE} instead, remove this connection. Readings skipped meanwhile can be restored with Re-import.`;
}

/** Shown when a connect answer's `authorize_url` is refused by `safeAuthorizeUrl`. */
export const AUTHORIZE_URL_REFUSED =
  "The server sent a connection link that isn't a secure web address, so it wasn't opened.";

/**
 * The provider sign-in address from a connect answer, or null when it must not be opened: only
 * an `https://` address with a host and no whitespace or control characters. Anything else
 * (`javascript:`, `intent:`, an app scheme) would run in this app or launch another one.
 * TWIN: Android ui/IntegrationsScreen.kt ↔ iOS Screens/IntegrationsScreen.swift `safeAuthorizeUrl`.
 */
export function safeAuthorizeUrl(raw: string): string | null {
  if (!/^https:\/\//i.test(raw) || /[\u0000- \u007f]/.test(raw)) return null;
  const host = raw.slice("https://".length).split(/[/?#]/, 1)[0];
  return host ? raw : null;
}
