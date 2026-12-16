vi.unmock("./browserSession");
import { vi } from "vitest";
import { browserPrimitives } from "./browserSession.primitives";
import { createPatientBrowserSession } from "./browserSession";
import { createAdminBrowserSession } from "../../../admin/src/lib/browserSession";
import type { BrowserSessionConfig } from "@dossiermd/shared/browserSession";

import { access, json, refusal, CONTEXT } from "./browserSession.fixtures";
export { access, json, refusal, CONTEXT, SID, deferred } from "./browserSession.fixtures";
export function sessionHarness(realm: "user" | "admin" = "user", browser = browserPrimitives()) {
  const { storage, locks, channel, lockEvents, messages } = browser;
  const firstTab = browser.tab();
  const lock = realm === "user" ? "dossiermd-auth-mutation" : "dossiermd-admin-auth-mutation";
  const sent: { path: string; body: Record<string, unknown>; init: RequestInit; locked: boolean }[] = [];
  let epoch = 2;
  let cookie = true;
  let generation = 1;
  const replies: ((path: string, body: Record<string, unknown>) => Promise<Response>)[] = [];
  const fetcher = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    const path = String(url);
    const body = JSON.parse(String(init?.body ?? "{}"));
    sent.push({ path, body, init: init ?? {}, locked: browser.isLocked(lock) });
    if (replies.length) return replies.shift()!(path, body);
    if (path.endsWith("browser-context")) {
      if (body.action === "begin_signin") epoch++;
      return json({ context_id: CONTEXT, epoch });
    }
    if (path.endsWith("logout")) { cookie = false; epoch++; return new Response(null, { status: 204 }); }
    if (path.endsWith("legacy-exchange")) { cookie = true; return json(access(0)); }
    return cookie ? json(access(generation)) : refusal();
  });
  const events = firstTab.events;
  let boundaryCount = 0;
  const config: Partial<BrowserSessionConfig> = { storage: firstTab.storage, locks, createChannel: channel, events,
    fetch: fetcher, onBoundary: () => { boundaryCount++; } };
  const factory = realm === "user" ? createPatientBrowserSession : createAdminBrowserSession;
  const make = (overrides: Partial<BrowserSessionConfig> = {}) => factory({ ...config, ...browser.tab(), ...overrides });
  const session = factory(config);
  const prefix = realm === "user" ? "dm-auth" : "dm-admin-auth";
  return { session, make, storage, browser,
    delayBroadcasts: browser.delayBroadcasts, deliverBroadcasts: browser.deliverBroadcasts, config, sent, fetcher, lockEvents, messages, events,
    get boundaryCount() { return boundaryCount; },
    noCookie: () => { cookie = false; }, setGeneration: (n: number) => { generation = n; },
    queue: (res: Response | (() => Promise<Response>)) => { replies.push(async () => typeof res === "function" ? res() : res); },
    pending: (kind: string) => JSON.parse(storage.getItem(`${prefix}-${kind}-pending`) ?? "null"),
    establishSession: () => session.bootstrap(),
    count: (suffix: string) => sent.filter((r) => r.path.endsWith(suffix)).length,
  };
}
