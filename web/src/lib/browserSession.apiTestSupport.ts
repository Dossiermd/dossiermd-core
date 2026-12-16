import { vi } from "vitest";
// Test-only owner setup. Uses the real coordinator's reservation/publication paths;
// production exposes no token injection or persistent save funnel.
import { createBrowserSession, type BrowserSessionConfig, type BrowserSessionCoordinator } from "@dossiermd/shared/browserSession";
import { access, json, CONTEXT, SID } from "./browserSession.fixtures";
import { browserPrimitives } from "./browserSession.primitives";
let epoch = 0;
let sequence = 0;
const browser = browserPrimitives(localStorage);
const config: BrowserSessionConfig = { realm: "user", authBase: "/api/auth", channel: "dossiermd-auth-v1", lock: "dossiermd-auth-mutation", storagePrefix: "dm-auth", boundaryKey: "dm-session-boundary",
  ...browser.tab(), locks: browser.locks, createChannel: browser.channel,
  onBoundary: (hadSession) => window.dispatchEvent(new CustomEvent("dm-browser-boundary", { detail: hadSession })),
  onStateChange: () => window.dispatchEvent(new Event("dm-browser-state")),
  fetch: async (url, init) => {
    if (String(url).endsWith("browser-context")) {
      if (JSON.parse(String(init?.body)).action === "begin_signin") epoch++;
      return json({ context_id: CONTEXT, epoch });
    }
    if (String(url).endsWith("logout")) {
      if (vi.isMockFunction(fetch)) await fetch(url, init);
      return new Response(null, { status: 204 });
    }
    if (String(url).endsWith("refresh") && !testBrowserSession.snapshot()) return json({ detail: { code: "invalid", message: "No session" } }, 401);
    return new Promise<Response>((resolve, reject) => {
      const abort = () => reject(new DOMException("Aborted", "AbortError"));
      init?.signal?.addEventListener("abort", abort, { once: true });
      fetch(url, init).then(resolve, reject).finally(() => init?.signal?.removeEventListener("abort", abort));
    });
  },
};
export const testBrowserSession = createBrowserSession(config);
export function createSiblingSession() {
  const sibling: BrowserSessionCoordinator = createBrowserSession({ ...config, ...browser.tab(), onBoundary: undefined, onStateChange: undefined,
    fetch: async (url, init) => {
      if (String(url).endsWith("refresh") && !sibling.snapshot()) {
        const owner = testBrowserSession.snapshot();
        if (owner) return json(access(owner.refresh_generation, owner.access_token, owner.session_id));
      }
      return config.fetch!(url, init);
    } });
  return sibling;
}
export function browserReply(value: unknown): unknown {
  if (value && typeof value === "object" && "access_token" in value && "refresh_token" in value && typeof value.access_token === "string") {
    const { refresh_token: _discard, ...rest } = value;
    const current = testBrowserSession.snapshot();
    return { ...access((current?.refresh_generation ?? 0) + 1, value.access_token, current?.session_id ?? SID), ...rest };
  }
  return value;
}
export async function establishSession(value: { access_token: string; token_type?: string; refresh_token?: string }, options: { continuesSession?: boolean } = {}, session: BrowserSessionCoordinator = testBrowserSession) {
  if (options.continuesSession && session.snapshot()) {
    const current = session.snapshot()!;
    await session.credentialChange(async () => ({ ...access(current.refresh_generation + 1, value.access_token, current.session_id) }));
  } else {
    await session.beginSignin();
    sequence++;
    const sid = `${SID.slice(0, -6)}${String(sequence).padStart(6, "0")}`;
    const { refresh_token: _discard, ...rest } = value;
    await session.completeSignin(async () => ({ ...access(1, value.access_token, sid), ...rest, session_id: sid }));
  }
}
export const storedSession = () => testBrowserSession.snapshot();

window.addEventListener("storage", () => { testBrowserSession.identity(); });
export async function publishedSession<const T extends { access_token: string }>(value: T): Promise<T> {
  await establishSession(value); return value;
}
