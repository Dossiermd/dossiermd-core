import { expect, type Browser, type Page } from "../session-playwright";
import type { BrowserCoordinationCase } from "./session-coordination.cases";

export const origins = process.env.DM_SESSION_E2E_LOOPBACK === "1" ? { user: "http://localhost:7444", admin: "http://localhost:7445" } : { user: "https://app.eu.dossiermd.test:7441", admin: "https://admin.eu.dossiermd.test:7442" };
const FIXED = Date.parse("2026-10-18T12:00:00Z");
const DRAFT_KEY = "dm-assessment-draft:fictional:phq9";
const DRAFT = JSON.stringify({ answers: { q1: 1 }, countRaw: {}, takenOn: "2026-10-18", notes: "fictional draft" });
export async function privateControl<T = Record<string, never>>(message: object): Promise<T> {
  const response = await fetch("http://127.0.0.1:7443/", { method: "POST", headers: {
    authorization: `Bearer ${process.env.DM_SESSION_CONTROL_CAPABILITY}`, "content-type": "application/json",
  }, body: JSON.stringify(message) });
  if (!response.ok) throw new Error(`Private session control failed (${response.status}): ${await response.text()}`);
  return response.json() as Promise<T>;
}
type SafeState = Awaited<ReturnType<BrowserCoordinationCase["control"]["readSafeState"]>> & {
  generation: number; oldSessionRevoked: boolean; sseOpenCount: number; resourceReadCount: number; distinctExchangeOperationCount: number; refreshOperations: string[]; demoIssueCount: number;
  instanceInfoReadCount: number; resourceReadsByRoute: Record<string, number>;
};
export async function sessionCase(browser: Browser, options: { realm: "user" | "admin"; profile: "adapter" | "release" }) {
  if (options.profile === "release" && process.env.DM_SESSION_E2E_PROFILE !== "release") throw new Error("Release journeys require explicit selection");
  const { realm } = options; const origin = origins[realm];
  const prefix = realm === "admin" ? "/admin/auth" : "/auth";
  const lockName = realm === "admin" ? "dossiermd-admin-auth-mutation" : "dossiermd-auth-mutation";
  const context = await browser.newContext({ ignoreHTTPSErrors: true, locale: "en-GB", timezoneId: "UTC", serviceWorkers: "block" });
  await context.addInitScript(() => {
    const w = window as unknown as { invalidSessionBroadcasts: number };
    w.invalidSessionBroadcasts = 0;
    // Mirrors shared/src/browserSession.ts parseAuthMessage. Init scripts must be
    // self-contained; permit only its exact envelope and BrowserAccess fields.
    const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
    const uuid = (v: unknown) => typeof v === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(v);
    const integer = (v: unknown) => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
    function permitted(v: unknown) {
      if (!record(v) || v.version !== 1 || !["user", "admin"].includes(v.realm as string) ||
        typeof v.event_id !== "string" || !/^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/.test(v.event_id) ||
        !(v.boundary_nonce === null || uuid(v.boundary_nonce))) return false;
      const fields = ["version", "realm", "event_id", "boundary_nonce", "kind", ...(v.kind === "refresh" ? ["context_id", "epoch", "session"] : v.kind === "sync" ? ["context_id", "epoch", "session_id", "generation"] : [])];
      if (Object.keys(v).some(key => !fields.includes(key))) return false;
      if (v.kind === "boundary") return true;
      if (!uuid(v.context_id) || !integer(v.epoch)) return false;
      if (v.kind === "sync") return uuid(v.session_id) && integer(v.generation);
      if (v.kind !== "refresh" || !record(v.session)) return false;
      const s = v.session;
      return Object.keys(s).every(key => ["transport", "token_type", "access_token", "session_id", "refresh_generation", "session_expires_at", "idle_expires_at"].includes(key)) &&
        s.transport === "browser" && s.token_type === "bearer" && typeof s.access_token === "string" && !!s.access_token &&
        uuid(s.session_id) && integer(s.refresh_generation) && typeof s.session_expires_at === "string" && typeof s.idle_expires_at === "string" &&
        Number.isFinite(Date.parse(s.session_expires_at)) && Number.isFinite(Date.parse(s.idle_expires_at)) &&
        Date.parse(s.idle_expires_at) > Date.now() && Date.parse(s.session_expires_at) >= Date.parse(s.idle_expires_at);
    }
    if (typeof BroadcastChannel === "undefined") return;
    const post = BroadcastChannel.prototype.postMessage;
    BroadcastChannel.prototype.postMessage = function(message) {
      if (this.name === "dossiermd-auth-v1" || this.name === "dossiermd-admin-auth-v1") {
        const expectedRealm = this.name === "dossiermd-admin-auth-v1" ? "admin" : "user";
        if (!permitted(message) || message.realm !== expectedRealm) w.invalidSessionBroadcasts++;
      } else if (/access_token|refresh_token|recovery_code|display_name|email|PHI-browser-sentinel|dmr1\.|eyJ[A-Za-z0-9_-]*\./.test(JSON.stringify(message) ?? "")) w.invalidSessionBroadcasts++;
      return post.call(this, message);
    };
  });
  // Network confinement lives in Chromium's resolver rules. Fetch interception disables
  // browser caching and interferes with the history/BFCache journey this suite must prove.
  const pages: Page[] = [];
  const diagnostics = new WeakMap<Page, { pageErrors: number; authResponses: { route: string; status: number }[] }>();
  // API calls a page has sent and not yet finished (the live-update stream stays open by design).
  const inFlight = new WeakMap<Page, Set<object>>();
  const lastActivity = new WeakMap<Page, number>();
  let { elapsedMs } = await privateControl<{ elapsedMs: number }>({ action: "advance", ms: 0 });
  let seeded = false, controller: Page | undefined;
  let recordPath: string | undefined;
  let mutationPath: string | undefined;
  let operatorPasskey: { credentialId: string; privateKey: string; rpId: string; userHandle: string } | undefined;
  let legacyFixture: { legacy: string; legacyAccess: string; recordPath: string } | undefined;
  async function legacySeed() {
    if (!legacyFixture) legacyFixture = await privateControl<{ legacy: string; legacyAccess: string; recordPath: string }>({ action: "seed", realm, legacy: true });
    return legacyFixture;
  }
  async function newPage() {
    const page = await context.newPage(); await page.clock.setFixedTime(FIXED + elapsedMs);
    const safe = { pageErrors: 0, authResponses: [] as { route: string; status: number }[] };
    diagnostics.set(page, safe);
    page.on("pageerror", () => { safe.pageErrors++; });
    const open = new Set<object>(); inFlight.set(page, open); lastActivity.set(page, Date.now());
    const tracked = (request: { url(): string }) => { const path = new URL(request.url()).pathname; return path.startsWith("/api/") && path !== "/api/events"; };
    page.on("request", request => { if (tracked(request)) { open.add(request); lastActivity.set(page, Date.now()); } });
    for (const done of ["requestfinished", "requestfailed"] as const) page.on(done, request => { if (open.delete(request)) lastActivity.set(page, Date.now()); });
    page.on("response", response => {
      const path = new URL(response.url()).pathname;
      if (/^\/api\/(?:admin\/)?auth\/(?:browser-context|refresh|legacy-exchange)$/.test(path)) {
        safe.authResponses.push({ route: path, status: response.status() });
        if (safe.authResponses.length > 24) safe.authResponses.shift();
      }
    });
    return page;
  }
  async function settle(targets: Page[], message: string) {
    await expect.poll(() => targets.every(page => page.isClosed() || ((inFlight.get(page)?.size ?? 0) === 0 && Date.now() - (lastActivity.get(page) ?? 0) >= 1000)),
      { message, timeout: 20_000, intervals: [100] }).toBe(true);
  }
  async function blank() { const page = await newPage(); await page.goto(origin + "/__session_fixture"); return page; }
  async function seedCommittedCookieSession() {
    if (options.profile !== "adapter") throw new Error("Release profile forbids core session seeding");
    const fixture = await privateControl<{ cookies: Parameters<typeof context.addCookies>[0]; recordPath: string; mutationPath: string; passkey: typeof operatorPasskey | null }>({ action: "seed", realm });
    recordPath = fixture.recordPath; mutationPath = fixture.mutationPath; operatorPasskey = fixture.passkey ?? undefined;
    await context.addCookies(fixture.cookies); seeded = true;
  }
  let heldCount = 0; // holds armed and not yet released: a case that arms one before opening tabs keeps its own timing
  async function hold(path: string, before = false) {
    const { id } = await privateControl<{ id: number }>({ action: "hold", path, before }); heldCount++;
    let released = false; const release = () => { if (!released) { released = true; heldCount--; } };
    const outcome = () => privateControl<{ committed: boolean; received: boolean; status: number; setCookieCount: number }>({ action: "held", id });
    return { waitCommitted: () => expect.poll(async () => (await outcome()).committed).toBe(true),
      waitReceived: () => expect.poll(async () => (await outcome()).received).toBe(true),
      dispatchRequest: async () => { await privateControl({ action: "dispatch", id }); },
      readOutcome: outcome,
      discardResponse: async () => { release(); await privateControl({ action: "release", id, dropResponse: true }); },
      releaseHeaders: async (dropBody = false) => { release(); await privateControl({ action: "release", id, dropBody }); } };
  }
  const control = {
    holdNextHeaders: (path: string) => hold(path),
    holdNextRequest: (path: string) => hold(path, true),
    async holdNextMutationHeaders() {
      if (!mutationPath) throw new Error("Seed the fictional mutation target first");
      return hold(mutationPath);
    },
    async holdNextRecordHeaders() {
      if (!recordPath) throw new Error("Seed the fictional record first");
      return hold(recordPath);
    },
    async enableDemoEntrance() { await privateControl({ action: "enableDemoEntrance" }); },
    async failNextRequest(path: string) { await privateControl({ action: "failNext", path }); },
    readSafeState: () => privateControl<SafeState>({ action: "state" }),
    async advanceClock(ms: number) {
      const state = await privateControl<{ elapsedMs: number }>({ action: "advance", ms }); elapsedMs = state.elapsedMs;
      for (const page of [...pages, ...(controller ? [controller] : [])]) if (!page.isClosed()) await page.clock.setFixedTime(FIXED + elapsedMs);
    },
    seedCommittedCookieSession,
    /** Load the seeded operator's REAL credential (its COSE public key is what the server's
     *  step-up validates) into a UV-capable Chromium virtual authenticator for this page. */
    async installOperatorPasskey(page: Page) {
      if (!operatorPasskey) throw new Error("Seed the committed operator session first");
      const cdp = await context.newCDPSession(page);
      await cdp.send("WebAuthn.enable");
      const { authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", { options: {
        protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
        isUserVerified: true, automaticPresenceSimulation: true,
      } });
      await cdp.send("WebAuthn.addCredential", { authenticatorId, credential: {
        credentialId: operatorPasskey.credentialId, isResidentCredential: true, rpId: operatorPasskey.rpId,
        privateKey: operatorPasskey.privateKey, userHandle: operatorPasskey.userHandle, signCount: 0,
      } });
    },
    async blockCookies() { await privateControl({ action: "cookies", realm, blocked: true }); },
  };
  const c = {
    pages, context, control, origin, prefix, realm,
    now: () => FIXED + elapsedMs,
    async newPage() { const page = await newPage(); pages.push(page); return page; },
    seedCommittedCookieSession,
    async safeDiagnostics(page: Page) {
      const ui = await page.evaluate(() => ({
        ready: document.readyState, mounted: !!document.getElementById("root")?.childElementCount,
        emailInputs: document.querySelectorAll('input[type="email"]').length,
        checking: document.body.textContent?.includes("Checking your session") === true,
        migrationGuidance: document.body.textContent?.includes("Your saved records are safe.") === true,
        cookieGuidance: document.body.textContent?.includes("Allow cookies for this site") === true,
        demoRecordGuidance: document.body.textContent?.includes("Open the demo in a separate browser profile.") === true,
      }));
      return JSON.stringify({ ...diagnostics.get(page), ui, counters: await control.readSafeState() });
    },
    async expectSessionMessage(page: Page, message: string) {
      try { await expect(page.getByText(message, { exact: true })).toBeVisible(); }
      catch (error) { throw new Error(`Expected session guidance "${message}" was not visible; ${await c.safeDiagnostics(page)}\n${reason(error)}`); }
    },
    async refusalStatus(path: string, options: { method?: string; headers?: Record<string, string>; data?: unknown } = {}) {
      // APIRequestContext does not use Chromium's host-resolver-rules. Connect locally
      // with the reviewed virtual Host and the real jar.
      const target = new URL(origin); target.hostname = "127.0.0.1";
      const cookies = await context.cookies(origin);
      try {
        const response = await context.request.fetch(target.origin + "/api" + path, { ...options,
          ignoreHTTPSErrors: true, headers: { ...options.headers, Host: new URL(origin).host,
            Cookie: cookies.map(cookie => `${cookie.name}=${cookie.value}`).join("; ") } });
        return response.status();
      } catch (error) { throw new Error(`Session refusal probe could not reach the local proxy: ${reason(error)}`); }
    },
    async openTabs(count: number) {
      if (!seeded && options.profile === "adapter") await seedCommittedCookieSession();
      for (let i = 0; i < count; i++) { const page = await newPage(); pages.push(page); await page.goto(origin + "/"); }
      for (const page of pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      // The cases act on a SETTLED app: a request the dashboard sends late (its onboarding write, a queued
      // read) would otherwise meet the clock jump as an unplanned 401 and start a refresh of its own, which
      // is not the refresh the case holds, counts or breaks. Wait for a quiet second with nothing in flight.
      if (heldCount === 0) await settle(pages, "the opened tabs never settled");
    },
    /** Waits for a quiet second with no API call in flight on `page`. Use this, never Playwright's
     *  "networkidle": the vault SharedWorker's script request is reported on the page that started
     *  it and, in Chromium, can stay pending forever there, so "networkidle" may never arrive. */
    async settled(page: Page) { await settle([page], "the page never settled"); },
    async holdMutationLock() {
      controller ??= await blank();
      await controller.evaluate((name) => {
        const w = window as unknown as { releaseMutation: () => void; mutationAcquired: Promise<void> };
        w.mutationAcquired = new Promise<void>(resolve => {
          void navigator.locks.request(name, async () => { resolve(); await new Promise<void>(release => { w.releaseMutation = release; }); });
        }); return w.mutationAcquired;
      }, lockName);
      let released = false;
      return { async release() { if (released) return; released = true;
        await controller!.evaluate(() => (window as unknown as { releaseMutation: () => void }).releaseMutation());
      } };
    },
    async openLegacyTabs(count: number, candidateTabs = Array.from({ length: count }, (_, i) => i)) {
      if (realm !== "user" || options.profile !== "adapter") throw new Error("Only patient adapter migration may seed legacy");
      const fixture = await legacySeed();
      seeded = true;
      for (let i = 0; i < count; i++) {
        const page = await blank(); pages.push(page);
        // Values are seeded once on the blank page; reload never reinstalls credentials.
        await page.evaluate(({ token, key, draft }) => {
          if (token) localStorage.setItem("mm-tokens", JSON.stringify({ access_token: "historical-access-sentinel", refresh_token: token, recovery_code: "historical-recovery-sentinel" }));
          sessionStorage.setItem(key, draft); localStorage.setItem(key, draft);
        }, { token: candidateTabs.includes(i) ? fixture.legacy : null, key: DRAFT_KEY, draft: DRAFT });
        await page.addInitScript(() => {
          const original = Storage.prototype.getItem;
          const w = window as unknown as { legacyReads: number };
          w.legacyReads = 0;
          Storage.prototype.getItem = function(key) { if (key === "mm-tokens") w.legacyReads++; return original.call(this, key); };
        });
        await page.goto(origin + "/", { waitUntil: "domcontentloaded" });
        await expect.poll(() => page.evaluate(() => (window as unknown as { legacyReads: number }).legacyReads)).toBe(1);
      }
    },
    async expireAccessAndRead(page: Page) {
      const path = realm === "user" ? "/people" : "/users";
      // The patient shell can still be rendering its navigation here; wait for the real link
      // before the clock moves, so the read below is never skipped for want of it.
      await page.locator(`a[href="${path}"]`).first().waitFor({ state: "attached" });
      await control.advanceClock(realm === "user" ? 901000 : 301000);
      // Trigger a real route read in the built application; return before its response.
      await page.evaluate((path) => {
        const link = document.querySelector<HTMLAnchorElement>(`a[href="${path}"]`);
        if (!link) throw new Error("Real app navigation unavailable");
        link.click();
      }, path);
    },
    async signOut(page: Page, expectedBoundary?: string | null) {
      const key = realm === "user" ? "dm-session-boundary" : "dm-admin-session-boundary";
      const before = expectedBoundary === undefined ? await page.evaluate(k => localStorage.getItem(k), key) : expectedBoundary;
      const signout = page.getByRole("button", { name: "Sign out", exact: true });
      try {
        const menuItem = page.getByRole("menuitem", { name: "Sign out" });
        if (!await signout.isVisible() && realm === "user") {
          await page.getByRole("button", { name: "Switch person and account menu", exact: true }).click();
          // isVisible() does not wait, and the menu opens asynchronously: wait (bounded) for its item.
          await menuItem.waitFor({ state: "visible", timeout: 10_000 });
          await menuItem.click();
        } else if (await menuItem.isVisible()) await menuItem.click(); else await signout.click();
      } catch (error) {
        // Concurrent UI attempts may lose their button to the sibling's boundary.
        // Require the durable fence to have advanced, as well as PHI removal below.
        const changed = await page.evaluate(({ key, before }) => {
          const after = localStorage.getItem(key); return after !== null && after !== before;
        }, { key, before });
        if (!changed) throw new Error(`Sign-out control failed without a sibling boundary (${reason(error)}); ${await c.safeDiagnostics(page)}`);
      }
      await expect(page.getByText("PHI-browser-sentinel")).toHaveCount(0);
    },
    async legacyCaptureCount() {
      return (await Promise.all(pages.map(page => page.evaluate(() => (window as unknown as { legacyReads?: number }).legacyReads ?? 0)))).reduce((a, b) => a + b, 0);
    },
    async draftCopies() {
      return (await Promise.all(pages.map(page => page.evaluate(({ key, expected }) =>
        [localStorage, sessionStorage].filter(store => store.getItem(key) === expected).length,
      { key: DRAFT_KEY, expected: DRAFT })))).reduce((a, b) => a + b, 0);
    },
    async assertOldBundleRefused() {
      const fixture = await legacySeed();
      expect(await c.refusalStatus("/me", { headers: { Authorization: `Bearer ${fixture.legacyAccess}` } })).toBe(401);
      expect(await c.refusalStatus("/auth/refresh", { method: "POST", headers: { Origin: origin }, data: { refresh_token: fixture.legacy } })).toBe(426);
    },
    async persistentCredentialCount() {
      const counts = await Promise.all(pages.filter(page => !page.isClosed()).map(async page => {
        const invalid = await page.evaluate(() => (window as unknown as { invalidSessionBroadcasts?: number }).invalidSessionBroadcasts ?? 0);
        expect(invalid).toBe(0);
        return page.evaluate(async () => {
          const secret = /mm-tokens|mm_admin_access|mm_admin_refresh|access_token|refresh_token|recovery_code|dossier(?:-dev)?-(?:admin-)?refresh|dmr1\.|eyJ[A-Za-z0-9_-]*\./;
          const retained = (value: unknown) => secret.test(typeof value === "string" ? value : JSON.stringify(value) ?? "");
          let count = 0;
          for (const store of [localStorage, sessionStorage]) for (let i = 0; i < store.length; i++) {
            const key = store.key(i)!; const value = store.getItem(key) ?? "";
            if (retained(key) || retained(value)) count++;
          }
          for (const cookie of document.cookie.split(";").filter(Boolean)) {
            let decoded = cookie;
            try { decoded = decodeURIComponent(cookie); } catch { /* Scan malformed cookie text as-is. */ }
            if (retained(decoded)) count++;
          }
          for (const entry of await indexedDB.databases()) {
            if (!entry.name) continue;
            const db = await new Promise<IDBDatabase>((resolve, reject) => {
              const request = indexedDB.open(entry.name!);
              request.onsuccess = () => resolve(request.result);
              request.onerror = request.onblocked = () => reject(new Error("Cannot inspect persistent storage"));
            });
            try {
              for (const name of Array.from(db.objectStoreNames)) await new Promise<void>((resolve, reject) => {
                const transaction = db.transaction(name, "readonly");
                transaction.onabort = transaction.onerror = () => reject(new Error("Cannot inspect persistent storage"));
                const request = transaction.objectStore(name).openCursor();
                request.onerror = () => reject(new Error("Cannot inspect persistent storage"));
                request.onsuccess = () => {
                  const cursor = request.result;
                  if (!cursor) { resolve(); return; }
                  if (retained(cursor.key) || retained(cursor.value)) count++;
                  cursor.continue();
                };
              });
            } finally { db.close(); }
          }
          return count;
        });
      }));
      return counts.reduce((a, b) => a + b, 0);
    },
    async assertPrivateCookies() {
      const cookies = await context.cookies(origin);
      const selected = cookies.filter(cookie => cookie.name.startsWith(process.env.DM_SESSION_E2E_LOOPBACK === "1" ? "dossier-dev" : "__Host-dossier"));
      // Assert a boolean to keep failed cookie values out of Playwright's reporter.
      expect(selected.length >= 2 && selected.every(cookie => cookie.secure === (process.env.DM_SESSION_E2E_LOOPBACK !== "1") && cookie.httpOnly && cookie.sameSite === "Strict" && cookie.path === "/")).toBe(true);
    },
    async dispose() { await context.close(); await privateControl({ action: "dispose" }); },
  };
  return c;
}
const reason = (error: unknown) => (error as { message?: string } | null)?.message ?? String(error);
/** Runs `body`, then every cleanup. A failing cleanup never masks the body's error: it is logged and the body's error is rethrown. */
export async function withCleanup(body: () => Promise<unknown>, ...cleanups: Array<() => unknown>) {
  let failure: { error: unknown } | undefined;
  try { await body(); } catch (error) { failure = { error }; }
  for (const cleanup of cleanups) {
    try { await cleanup(); } catch (error) {
      if (failure) console.error("Cleanup failed after the test body already failed:", error); else failure = { error };
    }
  }
  if (failure) throw failure.error;
}
export type SessionCase = Awaited<ReturnType<typeof sessionCase>>;
