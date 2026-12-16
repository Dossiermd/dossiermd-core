import {
  CLIENT_KIND,
  CLIENT_POLICY_PATH,
  CLIENT_VERSION,
  UPGRADE_STATUS,
  clientBelowFloor,
  clientSignalHeaders,
  isClientUpgradeRequired,
} from "./clientSignal";

/**
 * Global "update required" state (ADR-0062): raised when the server's minimum-version floor is
 * above this build, by any DossierMD JSON 426 `client_upgrade_required`, or by a server mode this
 * build does not know. Rendered by the canonical `components/UpdateRequiredScreen.tsx`.
 *
 * Memory only, on purpose: it ends no session, clears no storage and is never stored, so the
 * most a hostile or broken server can do with it is show that screen until the page reloads.
 * A module-level store (like `offlineState.ts`) because the API layer raises it outside React;
 * the hook is `useUpgradeRequired.ts`.
 */
let required = false;
const listeners = new Set<() => void>();

function set(next: boolean) {
  if (required === next) return;
  required = next;
  for (const l of listeners) l();
}

export const markUpgradeRequired = () => set(true);
export const clearUpgradeRequired = () => set(false);

/** For `useUpgradeRequired` (its own file: this one stays free of React, because the
 *  capability bootstrap loads it before any application code). */
export function subscribeUpgradeRequired(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export const upgradeRequired = () => required;

const isJson = (res: Response) => (res.headers?.get?.("content-type") ?? "").toLowerCase().includes("json");

/** A `fetch` that stamps the client signal and raises the state on DossierMD's own 426, for the
 *  API calls that do not go through `api.ts` `request` (the browser-session coordinator and the
 *  capability open). The response is returned untouched: what it means for the session is the
 *  caller's rule, and a 426 is neither a 401 nor a 403. */
export function signalFetch(send?: typeof fetch): typeof fetch {
  return async (input, init) => {
    // Every HeadersInit shape is kept: a `Headers` or pair list would spread to nothing.
    const given = init?.headers;
    const own = given instanceof Headers || Array.isArray(given) ? Object.fromEntries(given) : given;
    const res = await (send ?? fetch)(input, { ...init, headers: { ...own, ...clientSignalHeaders() } });
    if (res.status === UPGRADE_STATUS && isJson(res)) {
      try {
        if (isClientUpgradeRequired(res.status, await res.clone().json())) markUpgradeRequired();
      } catch { /* not JSON after all: an ordinary error */ }
    }
    return res;
  };
}

const POLICY_TIMEOUT_MS = 10_000;

/** Read the public `GET /client-policy`: true when this build is under the floor, false when
 *  it is not, null when the answer could not be read (offline, non-200, not JSON, or an older
 *  server without the endpoint). Sends no cookie and no Authorization. */
export async function readBelowFloor(): Promise<boolean | null> {
  const ctrl = new AbortController();
  const deadline = setTimeout(() => ctrl.abort(), POLICY_TIMEOUT_MS);
  try {
    const res = await fetch(`${import.meta.env.VITE_API_URL ?? "/api"}${CLIENT_POLICY_PATH}`, {
      headers: { Accept: "application/json", ...clientSignalHeaders() },
      credentials: "omit",
      cache: "no-store",
      signal: ctrl.signal,
    });
    if (res.status !== 200 || !isJson(res)) return null;
    const body: unknown = await res.json();
    if (!body || typeof body !== "object") return null;
    return clientBelowFloor(CLIENT_KIND, CLIENT_VERSION, (body as { minimum_versions?: unknown }).minimum_versions);
  } catch {
    return null;
  } finally {
    clearTimeout(deadline);
  }
}

/** The start check: once, in the background. A failed read changes nothing. */
export async function checkClientPolicy(): Promise<void> {
  if (await readBelowFloor()) markUpgradeRequired();
}
