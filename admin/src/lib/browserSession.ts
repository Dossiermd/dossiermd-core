import { browserCredentials, createBrowserSession, type BrowserAccess, type BrowserSessionConfig } from "@dossiermd/shared/browserSession";
import type { components } from "./api.gen";
const contract = (value: components["schemas"]["BrowserSessionOut"]): BrowserAccess => value;
void contract;
export const BROWSER_BOUNDARY_EVENT = "dm-admin-browser-boundary";
export const BROWSER_STATE_EVENT = "dm-admin-browser-state";
export function createAdminBrowserSession(overrides: Partial<BrowserSessionConfig> = {}) {
  return createBrowserSession({ realm: "admin", authBase: `${import.meta.env.VITE_API_URL ?? "/api"}/admin/auth`,
    credentials: browserCredentials(import.meta.env.VITE_BROWSER_CREDENTIALS),
    channel: "dossiermd-admin-auth-v1", lock: "dossiermd-admin-auth-mutation", storagePrefix: "dm-admin-auth", boundaryKey: "dm-admin-session-boundary",
    onBoundary: (hadSession) => window.dispatchEvent(new CustomEvent(BROWSER_BOUNDARY_EVENT, { detail: hadSession })),
    onStateChange: () => window.dispatchEvent(new Event(BROWSER_STATE_EVENT)), ...overrides });
}
export const browserSession = createAdminBrowserSession();
