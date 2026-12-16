import { browserCredentials, createBrowserSession, type BrowserAccess, type BrowserSessionConfig } from "@dossiermd/shared/browserSession";
import type { Schemas } from "./schema";
import { signalFetch } from "./clientUpgrade";
// Compile-time contract check; shared stays independent of either app's generated DTOs.
const contract = (value: Schemas["BrowserSessionOut"]): BrowserAccess => value;
void contract;
export const BROWSER_BOUNDARY_EVENT = "dm-browser-boundary";
export const BROWSER_STATE_EVENT = "dm-browser-state";
export function createPatientBrowserSession(overrides: Partial<BrowserSessionConfig> = {}) {
  return createBrowserSession({ realm: "user", authBase: `${import.meta.env.VITE_API_URL ?? "/api"}/auth`,
    credentials: browserCredentials(import.meta.env.VITE_BROWSER_CREDENTIALS),
    channel: "dossiermd-auth-v1", lock: "dossiermd-auth-mutation", storagePrefix: "dm-auth", boundaryKey: "dm-session-boundary",
    onBoundary: (hadSession) => window.dispatchEvent(new CustomEvent(BROWSER_BOUNDARY_EVENT, { detail: hadSession })),
    onStateChange: () => window.dispatchEvent(new Event(BROWSER_STATE_EVENT)), ...overrides,
    // Refresh, sign-out and the context probes carry the client signal too (ADR-0062). A 426 there
    // is not a 401/403, so the coordinator defers it like an unreachable server: the session stays.
    fetch: signalFetch(overrides.fetch) });
}
export const browserSession = createPatientBrowserSession();
