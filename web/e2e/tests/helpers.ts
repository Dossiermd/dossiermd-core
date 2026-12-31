import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import {
  buildOpaqueRegistrationFinish,
  cacheVaultEpochFromHeader,
  finishOpaqueLoginClient,
  parseSignedEpoch,
  prepareOpaqueRegistration,
  prepareVaultRequestHeaders,
  setServerKeyConfirmHandler,
  startOpaqueLoginClient,
  storeVaultBundles,
} from "../../src/lib/vaultCustody";

/** The API the SPA under test talks to (its `VITE_API_URL`). */
export const API_URL = process.env.E2E_API_URL ?? "http://localhost:7400";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));

/**
 * CI only (`.github/scripts/web-browser-gate.sh`): the serial built-browser
 * suite registers more accounts than sign-up admits per IP per hour, and its browser
 * transport reads (`/auth/browser-context` before every sign-in and page load) pass the per-IP
 * browser admission of 60 per minute, which a run of 2-3 s journeys exceeds: the login page then says
 * "Too many attempts" and no disclaimer ever appears. Before each new fictional account, clear ONLY
 * the per-network sign-up bucket (`auth:v1:network:register:*`, `network_guess_admit` in
 * app/services/ratelimit.py), the key-read bucket (`auth:v1:network:vault_epoch:*`: 120 an hour,
 * and every journey reads the key at sign-up and again at sign-in) and the patient browser-admission bucket (`rl:browser:user:network:*`,
 * `browser_network_key`) in THIS run's disposable Compose Redis.
 * Every other limiter, application data, sessions and write receipts stay; limits are unchanged.
 * The sharing-portability gate does the same in its Redis service container
 * (`E2E_PORTABILITY_REDIS_CONTAINER`, the job's own `job.services.redis.id`): the same command.
 * Without any of them nothing happens; a malformed value or a failed reset aborts setup.
 */
const admissionReset = (cli: string) =>
  `for p in "auth:v1:network:register:*" "auth:v1:network:vault_epoch:*" "rl:browser:user:network:*"; do ${cli} --scan --pattern "$p" | xargs -r ${cli} del >/dev/null; done`;
export const ADMISSION_RESET = admissionReset("redis-cli");
/** The sharing-portability gate's stack (`.github/workflows/sharing-portability-browser-gate.yml`)
 *  is no Compose project: its Redis is the job's service container, and the app uses db 15. */
export const PORTABILITY_ADMISSION_RESET = admissionReset("redis-cli -n 15");

function resetDisposableAdmission(): void {
  const container = process.env.E2E_PORTABILITY_REDIS_CONTAINER;
  if (container !== undefined) {
    if (!/^[0-9a-f]{12,64}$/.test(container)) throw new Error("Invalid disposable Redis container");
    execFileSync("docker", ["exec", container, "sh", "-ec", PORTABILITY_ADMISSION_RESET], { stdio: "ignore" });
    return;
  }
  const project = process.env.E2E_BROWSER_PROJECT;
  if (project === undefined) return;
  if (!/^browser-gate-[0-9]+-[0-9]+$/.test(project)) throw new Error("Invalid disposable E2E project");
  const files = ["docker-compose.yml", "web/e2e/docker-compose.e2e.yml", "web/e2e/docker-compose.ci.yml"]
    .flatMap(file => ["-f", `${REPO_ROOT}${file}`]);
  execFileSync("docker", ["compose", "-p", project, ...files, "exec", "-T", "redis", "sh", "-ec",
    ADMISSION_RESET], { stdio: "ignore" });
}

export interface FreshUser {
  email: string;
  password: string;
  /** Also the display name of the account's own person. */
  displayName: string;
  token: string;
  familyId: string;
  selfMemberId: string;
}

type FetchOptions = NonNullable<Parameters<APIRequestContext["fetch"]>[1]>;
type CallOptions = Omit<FetchOptions, "method">;

/** The 428 codes the web client answers by sealing a fresh grant and sending again
 *  (`grantRetryCode` in src/lib/api.ts; `vault_locked` never applies here, the keys are held). */
const GRANT_RETRY_CODES = new Set(["vault_private_key_required", "vault_pending_batches", "vault_grant_stale"]);

/**
 * Direct API calls as `user`, the way the web client's `request` (src/lib/api.ts) makes them:
 * the bearer token plus, on a family route, the `X-Vault-Grant` sealed by the app's own
 * `prepareVaultRequestHeaders` from the keys this process made at sign-up (without it a Tier-1
 * read or write answers 428). The grant starts minimal and widens only as the server's 428 asks,
 * once per code (`escalatedGrantScope`); a newer grant epoch from `X-Vault-Epoch` is cached as
 * the client caches it. Same signatures as Playwright's `APIRequestContext`; a path starting with
 * "/" is resolved against `API_URL`.
 */
export function asUser(request: APIRequestContext, user: Pick<FreshUser, "token">) {
  const send = async (method: string, url: string, options: CallOptions = {}) => {
    const full = new URL(url, API_URL).toString();
    const path = new URL(full).pathname;
    let includePrivate = false;
    let includeBlindSeeds = false;
    const answered = new Set<string>();
    for (;;) {
      const grant = await prepareVaultRequestHeaders({
        path, method, bearerToken: user.token, includePrivate, includeBlindSeeds,
      });
      const response = await request.fetch(full, {
        ...options,
        method,
        headers: { ...options.headers, authorization: `Bearer ${user.token}`, ...grant },
      });
      await cacheVaultEpochFromHeader(response.headers()["x-vault-epoch"], response.headers()["date"]);
      if (response.status() !== 428) return response;
      const code: unknown = (await response.json().catch(() => null))?.detail?.code;
      if (typeof code !== "string" || answered.has(code) || !GRANT_RETRY_CODES.has(code)) return response;
      answered.add(code);
      includePrivate ||= code === "vault_private_key_required";
      includeBlindSeeds ||= code === "vault_pending_batches";
    }
  };
  return {
    get: (url: string, options?: CallOptions) => send("GET", url, options),
    post: (url: string, options?: CallOptions) => send("POST", url, options),
    put: (url: string, options?: CallOptions) => send("PUT", url, options),
    patch: (url: string, options?: CallOptions) => send("PATCH", url, options),
    delete: (url: string, options?: CallOptions) => send("DELETE", url, options),
  };
}

/**
 * The bearer token and one vault grant for a single request to `url`, for a caller that cannot
 * go through `asUser` (a browser navigation via `extraHTTPHeaders`). The grant is bound to that
 * method and path and goes stale like any other, so use it at once and for that request only.
 */
export async function grantHeaders(user: Pick<FreshUser, "token">, method: string, url: string) {
  const path = new URL(url, API_URL).pathname;
  const grant = await prepareVaultRequestHeaders({ path, method, bearerToken: user.token });
  return { authorization: `Bearer ${user.token}`, ...grant };
}

/**
 * The body fields that confirm `user`'s current password on one sensitive request without
 * sending it, as `passwordProofFields` (src/lib/opaqueAccount.ts) builds them for this kind of
 * account: `POST /auth/opaque/reauth/start {ke1}`, then the ceremony id and KE3, with the
 * password field sent empty (`omit: true` leaves it out, for the schemas that refuse ""). One
 * proof per request, good for five minutes.
 */
export async function passwordProof<K extends "password" | "current_password">(
  request: APIRequestContext,
  user: Pick<FreshUser, "email" | "password" | "token">,
  field: K,
  { omit = false }: { omit?: boolean } = {},
): Promise<Partial<Record<K, string>> & { opaque_ceremony_id: string; opaque_ke3: string }> {
  const { state, ke1B64 } = await startOpaqueLoginClient({ email: user.email, password: user.password });
  const started = await asUser(request, user).post("/auth/opaque/reauth/start", { data: { ke1: ke1B64 } });
  expect(started.status(), await started.text()).toBe(200);
  const { ceremony_id, ke2 } = await started.json();
  const { ke3B64, muk } = await finishOpaqueLoginClient(state, ke2);
  muk.fill(0);
  const proof = { opaque_ceremony_id: ceremony_id as string, opaque_ke3: ke3B64 };
  return (omit ? proof : { [field]: "", ...proof }) as Partial<Record<K, string>> & typeof proof;
}

// The server key check (`ensureServerKeysPinned`) asks before it trusts a server it has not seen.
// This Node process is the person signing up on the disposable stack the run just started: it
// trusts that stack's keys, as a person answering "Trust this server" would. The browser keeps
// its own first-use prompt, which `signIn` answers through the UI.
setServerKeyConfirmHandler(() => true);

/**
 * A brand-new account with nothing in it, via the API: register (a unique email per call)
 * through the password-never-sent sign-up the web client runs (`api.opaqueRegister`: the
 * OPAQUE ceremony and the device-held key bundle, built here with the app's own
 * src/lib/vaultCustody.ts), then finish the welcome wizard the way the app itself persists it
 * (`PATCH /me` `onboarding.welcome`), so the journeys start on the page they test. The keys stay
 * in this process for `asUser`; the browser gets its own through `signIn`. The "Before you
 * start" disclaimer is left for `signIn`, which accepts it through its own UI.
 *
 * Needs sign-up email verification off (the e2e stacks set `DM_EMAIL_VERIFICATION=false`): with
 * it on the code goes to an inbox this process cannot read.
 */
export async function registerFreshUser(
  request: APIRequestContext,
  displayName = "E2E Pat",
  completeWelcome = true,
): Promise<FreshUser> {
  resetDisposableAdmission();
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const email = `e2e-${stamp}@example.com`;
  const password = `E2e-${stamp}-Horse!9`;
  const policyResponse = await request.get(`${API_URL}/auth/account-policy`);
  expect(policyResponse.status(), await policyResponse.text()).toBe(200);
  const policy = await policyResponse.json();
  const { blindScalar, blindedElementB64 } = await prepareOpaqueRegistration(password);
  const start = await request.post(`${API_URL}/auth/opaque/register/start`, {
    data: {
      email,
      blinded_element: blindedElementB64,
      display_name: displayName,
      family_name: "E2E family",
      country: "GB",
      acceptance: {
        age_confirmed: true,
        terms_accepted: true,
        health_data_consent: true,
        terms_version: policy.terms_version,
        privacy_version: policy.privacy_version,
        health_consent_version: policy.health_consent_version,
      },
    },
  });
  if (start.status() === 429) {
    throw new Error(
      "POST /auth/opaque/register/start was rate-limited (sign-ups per IP per hour): see web/e2e/README.md",
    );
  }
  expect(start.status(), await start.text()).toBe(200);
  const startOut = await start.json();
  if (startOut.verification_required) {
    throw new Error("Sign-up email verification is on: the e2e stack must set DM_EMAIL_VERIFICATION=false");
  }
  // As `api.opaqueRegister`: nothing is sealed until this server's keys are checked.
  const epochResponse = await request.get(`${API_URL}/auth/vault-epoch`);
  expect(epochResponse.status(), await epochResponse.text()).toBe(200);
  const epoch = parseSignedEpoch((await epochResponse.json()).epoch);
  if (!epoch) throw new Error("GET /auth/vault-epoch returned no usable grant epoch");
  const { finishIn, bundle, vkJournal } = await buildOpaqueRegistrationFinish({
    password,
    email,
    blindScalar,
    startOut,
  });
  vkJournal.fill(0);
  const reg = await request.post(`${API_URL}/auth/opaque/register/finish`, { data: finishIn });
  expect(reg.status(), await reg.text()).toBe(201);
  const token: string = (await reg.json()).access_token;
  await storeVaultBundles([bundle], epoch);

  const api = asUser(request, { token });
  const settled = await api.patch("/me", {
    data: completeWelcome ? { onboarding: { welcome: "done" } } : {},
  });
  expect(settled.status(), await settled.text()).toBe(200);
  const me = await settled.json();
  const familyId: string = me.units[0].id;

  const members = await api.get(`/families/${familyId}/members`);
  expect(members.status(), await members.text()).toBe(200);
  const self = (await members.json()).find((m: { user_id: string | null }) => m.user_id === me.id);
  expect(self, "the account's own person in GET /families/{id}/members").toBeDefined();
  return { email, password, displayName, token, familyId, selfMemberId: self.id };
}

/** Another person in the account's family (no login of their own). Returns their id. */
export async function addPerson(
  request: APIRequestContext,
  user: FreshUser,
  displayName: string,
): Promise<string> {
  const res = await asUser(request, user).post(`/families/${user.familyId}/members`, {
    data: { display_name: displayName },
  });
  expect(res.status(), await res.text()).toBe(201);
  return (await res.json()).id;
}

/**
 * After a sign-in is submitted: a browser that has never seen this disposable stack's server keys
 * asks before the sign-in sends anything ("Verify server security keys", AuthProvider). Trust them
 * as a person would; the buttons arm after a short pause, which the click waits for. Resolves once
 * `next` (what the sign-in shows when it is through) or the prompt is up, and the prompt is gone.
 */
export async function trustServerKeys(page: Page, next: Locator): Promise<void> {
  const serverKeys = page.getByRole("dialog", { name: "Verify server security keys" });
  await expect(serverKeys.or(next).first()).toBeVisible();
  if (await serverKeys.isVisible()) {
    await serverKeys.getByRole("button", { name: "Trust this server" }).click();
    await expect(serverKeys).toBeHidden();
  }
}

/**
 * Sign a fresh account in through the login page, accept the "Before you start" disclaimer
 * it meets on first load, and wait for app chrome or the unfinished first-run setup.
 */
export async function signIn(
  page: Page,
  user: FreshUser,
  { onboarding = false }: { onboarding?: boolean } = {},
): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(user.email);
  await page.getByLabel("Password", { exact: true }).fill(user.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();

  const disclaimer = page.getByRole("dialog", { name: "Before you start" });
  await trustServerKeys(page, disclaimer);
  await disclaimer.getByRole("checkbox", { name: /does not provide medical advice/ }).check();
  await disclaimer.getByRole("button", { name: "I understand — continue" }).click();
  await expect(disclaimer).toBeHidden();
  // First-run setup is a page that stands in for the app, so its chrome is hidden meanwhile.
  await expect(onboarding
    ? page.getByRole("heading", { name: /^Welcome/ })
    : page.getByRole("button", { name: "Quick add" })).toBeVisible();
}

/** Open the header's Quick add menu and pick one of its items. */
export async function quickAdd(page: Page, item: string): Promise<void> {
  await page.getByRole("button", { name: "Quick add" }).click();
  await page.getByRole("menuitem", { name: item }).click();
}

/**
 * A 24-hour "HH:MM" as the app renders it for this browser — the same `toLocaleTimeString`
 * options as `formatClock` in web/src/lib/utils.ts, with no time-style preference set — so an
 * assertion reads the clock the account shows ("08:00 AM" under the config's en-US locale).
 */
export async function clock(page: Page, hhmm: string): Promise<string> {
  return page.evaluate((t) => {
    const [h, m] = t.split(":").map(Number);
    return new Date(2000, 0, 1, h, m).toLocaleTimeString(undefined, {
      hour: "2-digit",
      minute: "2-digit",
    });
  }, hhmm);
}

/** The sharing step-up: a live `sharing` receipt is asked for once per TTL. */
export async function confirmIfAsked(page: Page, user: Pick<FreshUser, "password">, settled: Locator): Promise<void> {
  const prompt = page.getByRole("dialog", { name: "Confirm it's you" });
  await expect(prompt.or(settled)).toBeVisible();
  if (await prompt.isVisible()) {
    await prompt.getByLabel("Current password", { exact: true }).fill(user.password);
    await prompt.getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(prompt).toBeHidden();
  }
  await expect(settled).toBeVisible();
}

/** Chooses a measurement in the "Record a measurement" form, from the list behind "All". */
export async function pickMeasurement(dialog: Locator, name: string) {
  await dialog.getByRole("button", { name: "All measurements", exact: true }).click();
  await dialog.getByRole("combobox", { name: "Search measurements", exact: true }).fill(name);
  await dialog.getByRole("option", { name }).first().click();
}
