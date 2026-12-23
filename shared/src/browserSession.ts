import { authResponseRetry, parseAuthRetry, type AuthRetry } from "./authRetry";
/** DOM-only cookie-session coordination, shared by the patient and operator wrappers.
 * Durable records contain operation/fence metadata only; cookie authority stays HttpOnly. */
export type Realm = "user" | "admin";
export function browserCredentials(setting: unknown): "same-origin" | "include" {
  if (setting === undefined || setting === "same-origin") return "same-origin";
  if (setting === "include") return "include";
  throw new Error("VITE_BROWSER_CREDENTIALS must be same-origin or include");
}
export type BrowserState = "checking" | "signed_out" | "unverified" | "active" | "recovery_pending" | "capability_blocked" | "logout_pending" | "migration_unavailable" | "cookies_blocked";
export interface BrowserAccess {
  transport: "browser"; token_type: "bearer"; access_token: string; session_id: string;
  refresh_generation: number; session_expires_at: string; idle_expires_at: string;
}
export interface BrowserOwner extends BrowserAccess {
  context_id: string; epoch: number; boundary_nonce: string | null; identity: number;
}
export interface SigninReservation { context_id: string; epoch: number; operation_id: string; boundary_nonce: string | null }
/** An operator ceremony that ended without a session (password accepted but no passkey
 * yet, or a passkey just enrolled). Admin realm only; the console adapter maps its wire results
 * to this shape explicitly. Exactly these two keys and values. */
export type SigninNoSession = { kind: "no_session"; reason: "enrollment_required" | "enrolled" };
export function isSigninNoSession(value: unknown): value is SigninNoSession {
  return record(value) && Object.keys(value).length === 2 && value.kind === "no_session" &&
    (value.reason === "enrollment_required" || value.reason === "enrolled");
}
interface Context { context_id: string; epoch: number }
interface SigninPending {
  realm: Realm; context_id: string; expected_epoch: number; operation_id: string;
  reason: "signin" | "migration"; reserved_epoch: number | null; boundary_nonce: string | null;
}
interface RefreshPending extends Context { realm: Realm; session_id: string | null; generation: number | null; request_id: string }
interface RefreshCompleted extends Context { realm: Realm; session_id: string; generation: number; request_id: string }
/** A password change that was sent and has no known outcome yet. The ID is useless without the
 *  HttpOnly cookie of the session that sent it. */
interface ChangePending extends Context { realm: Realm; change_id: string }
interface LogoutPending { realm: Realm; context_id: string | null; target_epoch: number | null; operation_id: string }
export interface BrowserSessionConfig {
  realm: Realm; authBase: string; channel: string; lock: string; storagePrefix: string; boundaryKey: string;
  credentials?: "same-origin" | "include";
  fetch?: typeof fetch; storage?: Storage; locks?: LockManager; createChannel?: (name: string) => BroadcastChannel;
  events?: EventTarget; onBoundary?: (hadSession: boolean) => void; onStateChange?: () => void;
}
export interface BrowserSessionCoordinator {
  identity(): number; snapshot(): BrowserOwner | null; state(): BrowserState;
  bootstrap(): Promise<void>; beginSignin(): Promise<SigninReservation>;
  completeSignin(send: (reservation: SigninReservation, signal: AbortSignal) => Promise<unknown>, options?: { onlyWhenSignedOut: boolean }): Promise<unknown>;
  refresh(owner: BrowserOwner | null): Promise<"ok" | "unreachable" | "superseded" | "rejected">;
  refreshFailure(owner: BrowserOwner | null): BrowserSessionError | undefined;
  logout(): Promise<void>;
  /** One credential change under the coordinator lock. ``session`` extracts the replacement from
   *  the answer (a factor change nests it as ``.session``; a password change is the session). The
   *  original answer is returned only after that session published. */
  credentialChange<T>(send: (owner: BrowserOwner, signal: AbortSignal) => Promise<T>, session?: (result: T) => unknown): Promise<T>;
  /** A credential change that survives a lost answer. Its ID is stored before ``send`` runs, so the
   *  next refresh asks what became of it: the server hands this tab the session the change issued
   *  (`undefined`: saved, but its answer is gone), or rules the change out (`ChangeNotSavedError`
   *  with ``notSaved``). Still unreachable: the original error. */
  recoverableChange<T>(send: (owner: BrowserOwner, signal: AbortSignal, changeId: string) => Promise<T>, notSaved: string, session?: (result: T) => unknown): Promise<T | undefined>;
  /** Such a change of this session has no known outcome yet. */
  changePending(): boolean;
  reconcile(): Promise<void>; dispose(): void;
  acknowledgeRecovery(): void;
  /** Synchronous local owner fence, also used by explicit server session refusals. */
  end(): void;
}
export const BROWSER_RECOVERY_COPY = {
  capability_blocked: "Update your browser or allow site storage to sign in securely.",
  cookies_blocked: "Allow cookies for this site to stay signed in.",
  logout_pending: "Signed out on this browser. We couldn't reach DossierMD to end the server session. We'll retry when you're connected.",
  migration_unavailable: "Sign in again when you're connected. Your saved records are safe.",
} as const;
export function browserRecoveryMessage(state: BrowserState): string | null {
  return state in BROWSER_RECOVERY_COPY ? BROWSER_RECOVERY_COPY[state as keyof typeof BROWSER_RECOVERY_COPY] : null;
}
const uuid = (v: unknown): v is string => typeof v === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(v);
const integer = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const operation = (v: unknown): v is string => typeof v === "string" && /^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/.test(v);
const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const nonce = (v: unknown): v is string | null => v === null || uuid(v);
function access(v: unknown): v is BrowserAccess {
  if (!record(v) || "refresh_token" in v || v.transport !== "browser" || v.token_type !== "bearer" ||
    typeof v.access_token !== "string" || !v.access_token || !uuid(v.session_id) || !integer(v.refresh_generation)) return false;
  return typeof v.session_expires_at === "string" && typeof v.idle_expires_at === "string" &&
    Number.isFinite(Date.parse(v.session_expires_at)) && Number.isFinite(Date.parse(v.idle_expires_at)) &&
    Date.parse(v.idle_expires_at) > Date.now() && Date.parse(v.session_expires_at) >= Date.parse(v.idle_expires_at);
}
export function newBrowserOperationId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
export function takeLegacyTokens(storage: Storage, realm: Realm): { refresh_token: string } | null {
  if (realm === "admin") { storage.removeItem("mm_admin_access"); storage.removeItem("mm_admin_refresh"); return null; }
  let raw: string | null = null;
  try { raw = storage.getItem("mm-tokens"); } finally { storage.removeItem("mm-tokens"); }
  try {
    const value: unknown = raw === null ? null : JSON.parse(raw);
    if (record(value) && typeof value.refresh_token === "string" && value.refresh_token.length > 0) return { refresh_token: value.refresh_token };
  } catch { /* No rejected value is retained or logged. */ }
  return null;
}
export type AuthMessage = { version: 1; realm: Realm; event_id: string; boundary_nonce: string | null } &
  ({ kind: "boundary" } | { kind: "sync"; context_id: string; epoch: number; session_id: string; generation: number } | { kind: "refresh"; context_id: string; epoch: number; session: BrowserAccess });
export function parseAuthMessage(v: unknown): AuthMessage | null {
  if (!record(v) || v.version !== 1 || (v.realm !== "user" && v.realm !== "admin") || !operation(v.event_id) || !nonce(v.boundary_nonce)) return null;
  const allowed = ["version", "realm", "event_id", "boundary_nonce", "kind", ...(v.kind === "refresh" ? ["context_id", "epoch", "session"] : v.kind === "sync" ? ["context_id", "epoch", "session_id", "generation"] : [])];
  if (Object.keys(v).some((k) => !allowed.includes(k))) return null;
  if (v.kind === "boundary") return v as AuthMessage;
  if (v.kind === "sync" && uuid(v.context_id) && integer(v.epoch) && uuid(v.session_id) && integer(v.generation)) return v as AuthMessage;
  if (v.kind !== "refresh" || !uuid(v.context_id) || !integer(v.epoch) || !access(v.session)) return null;
  const fields = ["transport", "token_type", "access_token", "session_id", "refresh_generation", "session_expires_at", "idle_expires_at"];
  if (Object.keys(v.session).some((k) => !fields.includes(k))) return null;
  return v as AuthMessage;
}
export function mayPublish(owner: BrowserOwner, candidate: BrowserOwner): boolean {
  return owner.identity === candidate.identity && owner.boundary_nonce === candidate.boundary_nonce &&
    owner.context_id === candidate.context_id && owner.epoch === candidate.epoch &&
    owner.session_id === candidate.session_id && candidate.refresh_generation >= owner.refresh_generation;
}
export class BrowserSessionError extends Error {
  constructor(public status: number, public detail: unknown, public isApiResponse: boolean,
    public retry?: AuthRetry, public requestId?: string) {
    super(record(detail) && typeof detail.message === "string" ? detail.message : "Couldn't verify your session.");
  }
}
/** TWIN: Android `ui/Screens.kt` `PASSWORD_NOT_CHANGED` ↔ iOS `Screens/AccountDialogs.swift`. */
export const PASSWORD_NOT_CHANGED = "Your password wasn't changed. Check your connection and try again.";
/** The server never saved the change, and now never will. */
export class ChangeNotSavedError extends Error {
  readonly nothingSent = true;
}
/** DossierMD's own refusal of a change: nothing was saved. A 401 is none, because the session a
 *  committed change replaced answers 401 too. */
const refusedChange = (e: unknown) => {
  const { status, isApiResponse, nothingSent } = (e ?? {}) as { status?: unknown; isApiResponse?: unknown; nothingSent?: unknown };
  return nothingSent === true || isApiResponse === true && typeof status === "number" && status >= 400 && status < 500 && status !== 401;
};
const terminal = (e: unknown) => e instanceof BrowserSessionError && e.isApiResponse && (e.status === 401 || e.status === 403);

export function createBrowserSession(config: BrowserSessionConfig): BrowserSessionCoordinator {
  let storage: Storage;
  let locks: LockManager;
  let channel: BroadcastChannel;
  const events = config.events ?? window;
  let owner: BrowserOwner | null = null;
  let context: Context | null = null;
  let identity = 0;
  let boundary: string | null = null;
  let capturedBoundary: string | null = null;
  let legacy: { refresh_token: string } | null = null;
  let status: BrowserState = "checking";
  let recoveryPending = false;
  let disposed = false;
  let bootFlight: Promise<void> | null = null;
  let refreshFlight: Promise<"ok" | "unreachable" | "superseded" | "rejected"> | null = null;
  let reservation: SigninReservation | null = null;
  let retryFailure: { path: string; identity: number; epoch: number | null; owner: BrowserOwner | null; error: BrowserSessionError } | null = null;
  const controllers = new Set<AbortController>();
  /** This tab's sign-out while it holds the lock, so its request may be on the wire. */
  let signingOut: AbortSignal | undefined;
  const seen = new Set<string>();
  const publicationWaiters = new Set<() => void>();
  const setState = (s: BrowserState) => { status = s === "active" && recoveryPending ? "recovery_pending" : s; config.onStateChange?.(); };
  const abort = (preserve?: AbortSignal) => { for (const c of controllers) if (c.signal !== preserve) c.abort(); };
  const clear = (preserve?: AbortSignal) => { const hadSession = owner !== null; retryFailure = null; owner = null; reservation = null; recoveryPending = false; identity++; abort(preserve); config.onBoundary?.(hadSession); for (const notify of publicationWaiters) notify(); };
  const key = (kind: string) => `${config.storagePrefix}-${kind}${kind === "refresh-completed" ? "" : "-pending"}`;
  const blocked = () => {
    if (status !== "capability_blocked") {
      const captured = context;
      status = "capability_blocked";
      clear(); config.onStateChange?.();
      if (captured && locks?.request) {
        const operation_id = newBrowserOperationId();
        void bounded(4_000, (signal) => locks.request(config.lock, { signal }, () => post("/logout", {
          context_id: captured.context_id, target_epoch: captured.epoch, operation_id,
        }, captured.epoch, signal))).catch(() => {});
      }
    }
  };
  function stored<T>(run: () => T): T {
    try { return run(); } catch (e) { blocked(); throw e; }
  }
  function get<T>(kind: string, valid: (v: Record<string, unknown>) => boolean): T | null {
    const raw = stored(() => storage.getItem(key(kind)));
    if (!raw) return null;
    const v: unknown = JSON.parse(raw);
    if (!record(v) || v.realm !== config.realm || !valid(v)) throw new Error("Invalid session coordination state");
    return v as T;
  }
  const signinPending = () => get<SigninPending>("signin", (v) => uuid(v.context_id) && integer(v.expected_epoch) && operation(v.operation_id) &&
    (v.reason === "signin" || v.reason === "migration") && (v.reserved_epoch === null || integer(v.reserved_epoch)) && nonce(v.boundary_nonce));
  const refreshPending = () => get<RefreshPending>("refresh", (v) => uuid(v.context_id) && integer(v.epoch) && operation(v.request_id) &&
    (v.session_id === null || uuid(v.session_id)) && (v.generation === null || integer(v.generation)));
  function refreshCompleted(): RefreshCompleted | null {
    const raw = stored(() => storage.getItem(key("refresh-completed")));
    if (!raw) return null;
    let v: unknown;
    try { v = JSON.parse(raw); } catch { /* A receipt is only a hint. */ }
    if (record(v) && v.realm === config.realm && uuid(v.context_id) && integer(v.epoch) && operation(v.request_id) && uuid(v.session_id) && integer(v.generation)) return v as unknown as RefreshCompleted;
    stored(() => storage.removeItem(key("refresh-completed"))); return null;
  }
  const logoutPending = () => get<LogoutPending>("logout", (v) => operation(v.operation_id) &&
    ((v.context_id === null && v.target_epoch === null) || (uuid(v.context_id) && integer(v.target_epoch))));
  /** The unsettled change of this context; one of an earlier sign-in is dropped. */
  function changePendingFor(ctx: Context | null): ChangePending | null {
    const v = get<ChangePending>("change", (c) => uuid(c.context_id) && integer(c.epoch) && operation(c.change_id));
    if (v && ctx && (v.context_id !== ctx.context_id || v.epoch !== ctx.epoch)) { stored(() => storage.removeItem(key("change"))); return null; }
    return v;
  }
  function put(kind: string, value: unknown) { stored(() => storage.setItem(key(kind), JSON.stringify(value))); }
  function remove(kind: "refresh" | "refresh-completed" | "signin" | "logout", id: string) {
    const raw = stored(() => storage.getItem(key(kind)));
    if (!raw) return;
    const value = JSON.parse(raw);
    if ((kind === "refresh" || kind === "refresh-completed" ? value.request_id : value.operation_id) === id) stored(() => storage.removeItem(key(kind)));
  }
  function retireCompleted(ctx?: Context, session?: BrowserAccess) {
    const completed = refreshCompleted();
    if (completed && (!ctx || completed.context_id !== ctx.context_id || completed.epoch !== ctx.epoch ||
      session && (completed.session_id !== session.session_id || completed.generation < session.refresh_generation))) remove("refresh-completed", completed.request_id);
  }
  function syncBoundary(): boolean {
    if (disposed || status === "capability_blocked") return false;
    try {
      const durable = storage.getItem(config.boundaryKey);
      if (!nonce(durable)) throw new Error("Invalid boundary");
      if (durable !== boundary) {
        // A sibling signing out too would repeat a request aborted here. Let this one finish, but
        // briefly: a stalled request must leave the sibling time for its own attempt.
        for (const c of controllers) if (c.signal === signingOut) setTimeout(() => c.abort(), 1_000);
        boundary = durable; legacy = null; clear(signingOut); retireCompleted(); setState("signed_out");
      }
      return true;
    } catch { blocked(); return false; }
  }
  function broadcast(message: { kind: "boundary" } | { kind: "sync"; context_id: string; epoch: number; session_id: string; generation: number } | { kind: "refresh"; context_id: string; epoch: number; session: BrowserAccess }) {
    try { channel.postMessage({ ...message, version: 1, realm: config.realm, event_id: newBrowserOperationId(), boundary_nonce: boundary }); }
    catch { blocked(); }
  }
  function end(preserve?: AbortSignal) {
    clear(preserve);
    boundary = crypto.randomUUID(); legacy = null;
    try { retireCompleted(); storage.setItem(config.boundaryKey, boundary); broadcast({ kind: "boundary" }); }
    catch { blocked(); }
    if (status !== "capability_blocked") setState("signed_out");
  }
  function check(mine: string | null, localIdentity: number) {
    if (!syncBoundary() || disposed || boundary !== mine || localIdentity !== identity || logoutPending()) throw new Error("Session changed");
  }
  async function bounded<T>(ms: number, run: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const c = new AbortController(); controllers.add(c);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const cancelled = new Promise<never>((_resolve, reject) => {
      c.signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
      timer = setTimeout(() => c.abort(), ms);
    });
    try { return await Promise.race([run(c.signal), cancelled]); }
    finally { clearTimeout(timer); controllers.delete(c); }
  }
  async function locked<T>(run: (signal: AbortSignal, waited: boolean) => Promise<T>, ms = 30_000, detectContention = false): Promise<T> {
    if (typeof locks?.request !== "function") blocked();
    if (!syncBoundary() || disposed) throw new Error("Session unavailable");
    try { return await bounded(ms, async (signal) => {
      const enter = (waited: boolean) => {
        if (signal.aborted || !syncBoundary()) throw new Error("Session unavailable");
        return run(signal, waited);
      };
      if (detectContention) {
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        const result = await locks.request(config.lock, { ifAvailable: true }, async (lock) =>
          lock === null ? { acquired: false as const } : { acquired: true as const, value: await enter(false) });
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        if (result.acquired) return result.value;
      }
      return locks.request(config.lock, { signal }, () => enter(detectContention));
    }); } catch (e) {
      if (e instanceof DOMException && e.name === "SecurityError") blocked();
      // Storage failure is a capability boundary; HTTP/network refusal is not.
      try { storage.getItem(config.boundaryKey); } catch { blocked(); }
      throw e;
    }
  }
  async function post(path: string, body: unknown, epoch: number | null, signal: AbortSignal): Promise<unknown> {
    if (retryFailure?.path === path && retryFailure.identity === identity && retryFailure.epoch === epoch && retryFailure.owner === owner) {
      if (retryFailure.error.retry!.deadlineEpochSeconds > Date.now() / 1000) throw retryFailure.error;
      retryFailure = null;
    }
    const capturedIdentity = identity, capturedOwner = owner;
    const res = await (config.fetch ?? fetch)(`${config.authBase}${path}`, {
      method: "POST", credentials: config.credentials ?? "same-origin", signal,
      headers: { "content-type": "application/json", "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1",
        ...(epoch === null ? {} : { "X-Auth-Context-Epoch": String(epoch) }) }, body: JSON.stringify(body),
    });
    const receivedAt = Date.now() / 1000;
    if (path === "/logout" && res.status === 204) return undefined;
    const isJson = (res.headers.get("content-type") ?? "").toLowerCase().includes("json");
    if (!isJson) throw new Error("Session response unavailable");
    const data: unknown = await res.json();
    if (!res.ok) {
      const detail = record(data) ? data.detail : null;
      const retry = authResponseRetry(res.status, res.headers.get("Retry-After"), res.headers.get("Date"), detail, receivedAt) ??
        (res.status === 503 ? parseAuthRetry(res.headers.get("Retry-After") ?? "5", res.headers.get("Date"), receivedAt) : undefined);
      const error = new BrowserSessionError(res.status, detail, isJson, retry, res.headers.get("X-Request-ID") ?? undefined);
      if (retry && capturedIdentity === identity && capturedOwner === owner) {
        retryFailure = { path, identity: capturedIdentity, epoch, owner: capturedOwner, error };
      }
      throw error;
    }
    return data;
  }
  async function readContext(signal: AbortSignal): Promise<Context> {
    const result = await post("/browser-context", { action: "read" }, null, signal);
    if (!record(result) || !uuid(result.context_id) || !integer(result.epoch)) throw new Error("Invalid context response");
    return { context_id: result.context_id, epoch: result.epoch };
  }
  function publish(result: unknown, ctx: Context, mine: string | null, localIdentity: number, replacement = false) {
    check(mine, localIdentity);
    if (!access(result)) throw new Error("Invalid browser session response");
    const { transport, token_type, access_token, session_id, refresh_generation, session_expires_at, idle_expires_at } = result;
    const session = { transport, token_type, access_token, session_id, refresh_generation, session_expires_at, idle_expires_at };
    const next: BrowserOwner = { ...session, context_id: ctx.context_id, epoch: ctx.epoch, boundary_nonce: mine, identity: localIdentity };
    if (owner && !mayPublish(owner, next) && !(replacement && owner.context_id === next.context_id && owner.epoch === next.epoch && owner.session_id !== next.session_id)) throw new Error("Session superseded");
    retireCompleted(ctx, next);
    retryFailure = null; owner = next; context = ctx; legacy = null; setState("active");
    // Explicitly allowlist: recovery material from a registration never leaves its tab.
    broadcast({ kind: "refresh", context_id: ctx.context_id, epoch: ctx.epoch, session });
    return next;
  }
  async function refreshLocked(ctx: Context, signal: AbortSignal, mine: string | null, localIdentity: number, recovery?: RefreshCompleted) {
    check(mine, localIdentity);
    retireCompleted(ctx, owner ?? undefined);
    let pending = refreshPending();
    if (pending && (pending.context_id !== ctx.context_id || pending.epoch !== ctx.epoch)) throw new Error("Refresh context superseded");
    if (!pending) {
      pending = { realm: config.realm, context_id: ctx.context_id, epoch: ctx.epoch, session_id: owner?.session_id ?? null, generation: owner?.refresh_generation ?? null, request_id: recovery?.request_id ?? newBrowserOperationId() };
      put("refresh", pending);
    }
    // Sent only under the lock a change holds, so never while that change is still on the wire.
    const change = changePendingFor(ctx);
    const result = await post("/refresh", { request_id: pending.request_id, ...(change ? { change_id: change.change_id } : {}) }, ctx.epoch, signal);
    check(mine, localIdentity);
    const replaced = change !== null && access(result) && result.session_id !== pending.session_id;
    if (!replaced && pending.session_id !== null && (!access(result) || result.session_id !== pending.session_id || result.refresh_generation < pending.generation!)) throw new Error("Refresh superseded");
    const published = publish(result, ctx, mine, localIdentity, replaced);
    check(mine, localIdentity);
    if (change) stored(() => storage.removeItem(key("change")));
    // Only a completion receipt is durable; access/recovery material stays in memory.
    put("refresh-completed", { realm: config.realm, context_id: ctx.context_id, epoch: ctx.epoch,
      session_id: published.session_id, generation: published.refresh_generation, request_id: pending.request_id } satisfies RefreshCompleted);
    remove("refresh", pending.request_id);
    const signin = signinPending();
    if (signin?.reason === "migration" && signin.context_id === ctx.context_id && (signin.reserved_epoch ?? signin.expected_epoch + 1) === ctx.epoch && signin.boundary_nonce === mine) remove("signin", signin.operation_id);
  }
  async function reserve(pending: SigninPending, signal: AbortSignal, mine: string | null, localIdentity: number): Promise<SigninReservation> {
    const result = await post("/browser-context", { action: "begin_signin", expected_epoch: pending.expected_epoch, operation_id: pending.operation_id }, pending.expected_epoch, signal);
    check(mine, localIdentity);
    if (!record(result) || result.context_id !== pending.context_id || !integer(result.epoch) || result.epoch !== pending.expected_epoch + 1) throw new Error("Invalid reservation");
    pending.reserved_epoch = result.epoch as number; put("signin", pending);
    context = { context_id: pending.context_id, epoch: pending.reserved_epoch };
    return { ...context, operation_id: pending.operation_id, boundary_nonce: mine };
  }
  async function drainLogout(signal: AbortSignal): Promise<void> {
    const pending = logoutPending();
    if (!pending) { if (status === "logout_pending") setState("signed_out"); return; }
    if (pending.context_id === null) {
      const ctx = await readContext(signal);
      pending.context_id = ctx.context_id; pending.target_epoch = ctx.epoch; put("logout", pending);
    }
    await post("/logout", { context_id: pending.context_id, target_epoch: pending.target_epoch, operation_id: pending.operation_id }, pending.target_epoch, signal);
    // A sibling signing out at the same moment may have replaced the record; this answer covers it too.
    const latest = logoutPending();
    if (latest && (latest.operation_id === pending.operation_id ||
      latest.context_id === pending.context_id && latest.target_epoch! <= pending.target_epoch!)) remove("logout", latest.operation_id);
    // Only retire operations captured at/before the acknowledged logout epoch.
    const refresh = refreshPending(); const signin = signinPending();
    const completed = refreshCompleted();
    if (refresh?.context_id === pending.context_id && refresh.epoch <= pending.target_epoch!) remove("refresh", refresh.request_id);
    if (completed?.context_id === pending.context_id && completed.epoch <= pending.target_epoch!) remove("refresh-completed", completed.request_id);
    if (signin?.context_id === pending.context_id && (signin.reserved_epoch ?? signin.expected_epoch) <= pending.target_epoch!) remove("signin", signin.operation_id);
    setState("signed_out");
  }
  const dropSignin = (id: string) => { remove("signin", id); if (reservation?.operation_id === id) reservation = null; };
  /** `cookieOnly` asks only whether the cookie is signed in: a sign-in left half done is ignored, not removed. */
  async function resumeMigrationLocked(signal: AbortSignal, mine: string | null, localIdentity: number, cookieOnly = false): Promise<void> {
    await drainLogout(signal); check(mine, localIdentity);
    const ctx = await readContext(signal); check(mine, localIdentity); context = ctx;
    let intent = signinPending();
    // The server replaces a context it no longer knows (a reset or restored database). Work
    // reserved against the old one can never complete, so it must not hold up this one.
    if (intent && intent.context_id !== ctx.context_id) { dropSignin(intent.operation_id); intent = null; }
    if (cookieOnly && intent?.reason === "signin") intent = null;
    const orphan = refreshPending();
    if (orphan && orphan.context_id !== ctx.context_id) remove("refresh", orphan.request_id);
    if (intent && (intent.boundary_nonce !== mine || intent.reason !== "migration" ||
      (intent.reserved_epoch !== null ? intent.reserved_epoch !== ctx.epoch : ctx.epoch !== intent.expected_epoch && ctx.epoch !== intent.expected_epoch + 1))) {
      legacy = null; setState("unverified"); return;
    }
    const savedRefresh = refreshPending();
    try {
      await refreshLocked(ctx, signal, mine, localIdentity);
      return; // A verified cookie always wins; it cannot reserve a new epoch.
    } catch (e) {
      check(mine, localIdentity);
      if (!terminal(e)) {
        if (e instanceof BrowserSessionError && e.status === 409 && record(e.detail) && e.detail.code === "auth_context_superseded") {
          const verified = await readContext(signal); check(mine, localIdentity);
          if (verified.context_id !== ctx.context_id) { setState("cookies_blocked"); return; }
        }
        setState(legacy ? "migration_unavailable" : "unverified"); return;
      }
      if (owner) { end(); return; }
      // A rejected ownerless cookie probe is not a PHI boundary.
      const pending = refreshPending();
      if ((!intent || !savedRefresh) && pending?.context_id === ctx.context_id) remove("refresh", pending.request_id);
    }
    if (!legacy || mine !== capturedBoundary || config.realm !== "user") {
      setState(intent ? "migration_unavailable" : "signed_out"); return;
    }
    if (!intent) {
      // Confirm that the freshly written context cookie is readable before issuance.
      const verified = await readContext(signal); check(mine, localIdentity);
      if (verified.context_id !== ctx.context_id || verified.epoch !== ctx.epoch) { setState("cookies_blocked"); return; }
      intent = { realm: config.realm, context_id: ctx.context_id, expected_epoch: ctx.epoch, operation_id: newBrowserOperationId(),
        reason: "migration", reserved_epoch: null, boundary_nonce: mine };
      put("signin", intent);
    }
    try {
      const reserved = intent.reserved_epoch === null ? await reserve(intent, signal, mine, localIdentity) :
        { context_id: intent.context_id, epoch: intent.reserved_epoch, operation_id: intent.operation_id, boundary_nonce: mine };
      check(mine, localIdentity);
      let pending = refreshPending();
      if (pending && (pending.context_id !== reserved.context_id || pending.epoch !== reserved.epoch)) throw new Error("Migration superseded");
      if (!pending) { pending = { realm: config.realm, context_id: reserved.context_id, epoch: reserved.epoch, session_id: null, generation: null, request_id: newBrowserOperationId() }; put("refresh", pending); }
      const result = await post("/legacy-exchange", { legacy_refresh_token: legacy.refresh_token, request_id: pending.request_id }, reserved.epoch, signal);
      publish(result, reserved, mine, localIdentity); remove("refresh", pending.request_id); remove("signin", intent.operation_id);
    } catch (e) {
      if (terminal(e)) { legacy = null; remove("signin", intent.operation_id); }
      if (identity === localIdentity) setState("migration_unavailable");
    }
  }
  function bootstrap(): Promise<void> {
    if (bootFlight) return bootFlight;
    if (!syncBoundary()) return Promise.resolve();
    if (owner) return Promise.resolve();
    const mine = boundary; const localIdentity = identity;
    const flight = locked(async (signal) => {
      checkWithoutLogout();
      await resumeMigrationLocked(signal, mine, localIdentity);
    }).catch(() => { if (identity === localIdentity && status !== "capability_blocked") setState(logoutPending() ? "logout_pending" : legacy ? "migration_unavailable" : "unverified"); }).finally(() => { if (bootFlight === flight) bootFlight = null; });
    function checkWithoutLogout() { if (disposed || !syncBoundary() || mine !== boundary || identity !== localIdentity) throw new Error("Session changed"); }
    bootFlight = flight; return flight;
  }
  async function beginSignin(onlyWhenSignedOut = false): Promise<SigninReservation> {
    // Demo intent verifies the current cookie under the same lock as its reservation.
    if (!onlyWhenSignedOut) end();
    let mine = boundary; let localIdentity = identity;
    return locked(async (signal) => {
      if (onlyWhenSignedOut) {
        if (!syncBoundary()) throw new Error(BROWSER_RECOVERY_COPY.capability_blocked);
        mine = boundary; localIdentity = identity;
        if (!owner) await resumeMigrationLocked(signal, mine, localIdentity, true);
        if (owner) {
          // The cookie proved signed in, so a sign-in left half done had landed: nothing is left to finish.
          const landed = signinPending(); if (landed) dropSignin(landed.operation_id);
          throw new Error("You're signed in to your record. Open the demo in a separate browser profile.");
        }
        if (status !== "signed_out") throw new Error(browserRecoveryMessage(status) ?? "We couldn't check whether you're signed in. Try again.");
        end(signal); mine = boundary; localIdentity = identity;
      }
      await drainLogout(signal); check(mine, localIdentity);
      // The demo's own check has just read it, under this same lock.
      const ctx = onlyWhenSignedOut && context ? context : await readContext(signal); check(mine, localIdentity);
      const verified = await readContext(signal); check(mine, localIdentity);
      if (ctx.context_id !== verified.context_id || ctx.epoch !== verified.epoch) { setState("cookies_blocked"); throw new Error(BROWSER_RECOVERY_COPY.cookies_blocked); }
      const previous = refreshPending(); if (previous) remove("refresh", previous.request_id);
      const intent: SigninPending = { realm: config.realm, context_id: ctx.context_id, expected_epoch: ctx.epoch,
        operation_id: newBrowserOperationId(), reason: "signin", reserved_epoch: null, boundary_nonce: mine };
      put("signin", intent); reservation = await reserve(intent, signal, mine, localIdentity); return reservation;
    });
  }
  async function completeSignin(send: (r: SigninReservation, signal: AbortSignal) => Promise<unknown>, options?: { onlyWhenSignedOut: boolean }) {
    if (options?.onlyWhenSignedOut || !reservation) await beginSignin(options?.onlyWhenSignedOut);
    const reserved = reservation!; const localIdentity = identity;
    return locked(async (signal) => {
      check(reserved.boundary_nonce, localIdentity);
      const pending = signinPending();
      if (!pending || pending.operation_id !== reserved.operation_id || pending.reserved_epoch !== reserved.epoch) throw new Error("Sign-in superseded");
      const result = await send(reserved, signal); check(reserved.boundary_nonce, localIdentity);
      if (record(result) && result.kind === "no_session") {
        // Before any access/challenge parsing: patient data never reaches a permissive branch.
        if (config.realm !== "admin" || !isSigninNoSession(result)) throw new Error("Invalid sign-in response");
        const current = signinPending();
        if (owner || !current || current.operation_id !== reserved.operation_id || current.context_id !== reserved.context_id ||
          current.reserved_epoch !== reserved.epoch || current.boundary_nonce !== reserved.boundary_nonce) throw new Error("Sign-in superseded");
        // Retire only this reservation; the acknowledged context/epoch stays. No publish,
        // refresh, sync broadcast or new boundary: the operator signs in afresh next.
        remove("signin", reserved.operation_id);
        if (reservation?.operation_id === reserved.operation_id) reservation = null;
        setState("signed_out");
        return { kind: result.kind, reason: result.reason } satisfies SigninNoSession;
      }
      if (record(result) && "access_token" in result && result.access_token !== null) {
        recoveryPending = typeof result.recovery_code === "string" && result.recovery_code.length > 0;
        publish(result, reserved, reserved.boundary_nonce, localIdentity); remove("signin", reserved.operation_id); reservation = null;
      } else if (!record(result) || !((result.totp_required === true || result.passkey_required === true) && typeof result.challenge === "string") && !("handle" in result && "options" in result) && !("email" in result) && !("challenge_id" in result) && result.verification_required !== true &&
        // Verify-first signup (POST /auth/register): a code was mailed, no session yet. The
        // reservation stays pending for the /auth/register/verify step that follows.
        result.status !== "verification_sent") {
        throw new Error("Invalid sign-in response");
      }
      return result;
    });
  }
  /** A sibling's publication answers a rejected call only when it carries a DIFFERENT access token than
   * the one that was rejected. A newer generation with the same token (rotations minted in the same
   * second are byte-identical) renews nothing: retrying with it re-sends the rejected token, and that
   * second 401 ends a session another tab's refresh was about to renew. */
  const renewedPast = (captured: BrowserOwner) => owner !== null && owner.access_token !== captured.access_token;
  function refresh(captured: BrowserOwner | null) {
    if (!syncBoundary() || !captured || !owner || captured.identity !== identity || captured.session_id !== owner.session_id) return Promise.resolve("superseded" as const);
    if (refreshFlight) return refreshFlight;
    let rejected = false;
    const flight = locked(async (signal, waited) => {
      check(captured.boundary_nonce, captured.identity);
      if (!owner || owner.session_id !== captured.session_id) return "superseded" as const;
      if (renewedPast(captured)) return "ok" as const;
      const completed = refreshCompleted();
      const sameSession = completed?.context_id === captured.context_id && completed.epoch === captured.epoch && completed.session_id === captured.session_id;
      const unpublished = sameSession && completed.generation > captured.refresh_generation;
      if (completed && !sameSession) remove("refresh-completed", completed.request_id);
      if ((waited || unpublished) && !refreshPending()) {
        // Give a sibling's publication a short head start. Storage cannot prove a refresh
        // happened: if no publication arrives, recover its ID through authenticated HTTP.
        await new Promise<void>((resolve, reject) => {
          const finish = () => { cleanup(); resolve(); };
          const done = () => {
            if (!owner || owner.identity !== captured.identity || renewedPast(captured)) finish();
          };
          const cancelled = () => { cleanup(); reject(new Error("Refresh publication unavailable")); };
          const timer = setTimeout(finish, 1_000);
          const cleanup = () => { clearTimeout(timer); publicationWaiters.delete(done); signal.removeEventListener("abort", cancelled); };
          publicationWaiters.add(done); signal.addEventListener("abort", cancelled, { once: true });
          broadcast({ kind: "sync", context_id: captured.context_id, epoch: captured.epoch, session_id: captured.session_id, generation: captured.refresh_generation });
          done();
        });
        check(captured.boundary_nonce, captured.identity);
        if (!owner || owner.session_id !== captured.session_id) return "superseded" as const;
        if (renewedPast(captured)) {
          retireCompleted(owner, owner); return "ok" as const;
        }
      }
      try { await refreshLocked(captured, signal, captured.boundary_nonce, captured.identity, unpublished ? completed! : undefined); return "ok" as const; }
      catch (e) {
        if (!syncBoundary() || identity !== captured.identity) return "superseded" as const;
        if (terminal(e)) { rejected = true; end(); return "rejected" as const; }
        return "unreachable" as const;
      }
    }, 30_000, true).catch(() => rejected ? "rejected" as const : identity !== captured.identity ? "superseded" as const : "unreachable" as const).finally(() => { if (refreshFlight === flight) refreshFlight = null; });
    refreshFlight = flight; return flight;
  }
  function refreshFailure(captured: BrowserOwner | null) {
    if (!syncBoundary() || !captured || !owner || retryFailure?.path !== "/refresh" ||
      retryFailure.identity !== identity || retryFailure.owner !== owner || captured.identity !== identity ||
      captured.session_id !== owner.session_id || captured.refresh_generation !== owner.refresh_generation) return undefined;
    return retryFailure.error;
  }
  async function logout() {
    if (!syncBoundary()) return;
    try {
      const existing = logoutPending();
      // A boundary already acknowledged by another caller needs no second POST.
      if (!existing && !owner && status === "signed_out") return;
      if (!existing) put("logout", { realm: config.realm, context_id: context?.context_id ?? null, target_epoch: context?.epoch ?? null, operation_id: newBrowserOperationId() } satisfies LogoutPending);
      if (!existing || owner) end();
      setState("logout_pending");
      await locked(async (signal) => {
        signingOut = signal;
        try { await drainLogout(signal); } finally { signingOut = undefined; }
      }, 4_000);
    } catch { if (status !== "capability_blocked") setState("logout_pending"); }
  }
  async function credentialChange<T>(send: (o: BrowserOwner, signal: AbortSignal) => Promise<T>, session: (result: T) => unknown = (r) => r) {
    const captured = coordinator.snapshot(); if (!captured) throw new Error("No session");
    return locked(async (signal) => {
      check(captured.boundary_nonce, captured.identity);
      const result = await send(captured, signal); check(captured.boundary_nonce, captured.identity);
      const next = session(result);
      if (!access(next) || next.session_id !== captured.session_id && next.refresh_generation !== 0) throw new Error("Couldn't confirm the change. Sign in again to continue.");
      const pending = refreshPending();
      publish(next, captured, captured.boundary_nonce, captured.identity, true);
      if (pending?.context_id === captured.context_id && pending.epoch === captured.epoch && pending.session_id === captured.session_id &&
        pending.generation !== null && pending.generation <= captured.refresh_generation) remove("refresh", pending.request_id);
      return result;
    });
  }
  async function recoverableChange<T>(send: (o: BrowserOwner, signal: AbortSignal, changeId: string) => Promise<T>, notSaved: string, session?: (result: T) => unknown) {
    // An earlier change with no known outcome is settled first: this one replaces its ID.
    if (changePendingFor(coordinator.snapshot())) await refresh(owner);
    const captured = coordinator.snapshot(); if (!captured) throw new Error("No session");
    if (changePendingFor(captured)) throw new Error("Couldn't verify your session.");
    const change_id = newBrowserOperationId();
    try {
      const result = await credentialChange((o, signal) => {
        put("change", { realm: config.realm, context_id: o.context_id, epoch: o.epoch, change_id } satisfies ChangePending);
        return send(o, signal, change_id);
      }, session);
      stored(() => storage.removeItem(key("change")));
      return result;
    } catch (e) {
      if (identity !== captured.identity) throw e;
      if (refusedChange(e)) { stored(() => storage.removeItem(key("change"))); throw e; }
      const outcome = await refresh(owner);
      if (identity !== captured.identity || changePendingFor(captured)) {
        // Unsettled, a 401 must not read as a refusal of what the person typed.
        throw (e as { status?: unknown } | null)?.status === 401 ? new Error("Couldn't verify your session.") : e;
      }
      // Settled, by this tab or by another. The same session still running means no change.
      // An answer that names its own wait (a busy security store) keeps its copy.
      const waits = (e as { retryDeadlineEpochSeconds?: unknown } | null)?.retryDeadlineEpochSeconds !== undefined;
      if (owner?.session_id === captured.session_id) throw outcome === "ok" && !waits ? new ChangeNotSavedError(notSaved) : e;
      return undefined;
    }
  }
  const reconcile = async () => { if (syncBoundary() && !owner && !disposed) await bootstrap(); };
  const onStorage = () => { syncBoundary(); };
  const onWake = () => { if (syncBoundary() && (owner || status === "unverified" || status === "checking" || status === "migration_unavailable" || status === "logout_pending")) void reconcile(); };
  const onVisible = () => { if (document.visibilityState === "visible") onWake(); };
  const coordinator: BrowserSessionCoordinator = { identity: () => { syncBoundary(); return identity; }, snapshot: () => { syncBoundary(); return owner; }, state: () => status,
    bootstrap, beginSignin, completeSignin, refresh, refreshFailure, logout, credentialChange, recoverableChange, changePending: () => changePendingFor(owner) !== null, reconcile, end,
    acknowledgeRecovery: () => { if (syncBoundary() && owner && recoveryPending) { recoveryPending = false; setState("active"); } },
    dispose: () => { disposed = true; abort(); channel?.close(); events.removeEventListener("storage", onStorage); events.removeEventListener("focus", onWake); events.removeEventListener("pageshow", onWake); events.removeEventListener("online", onWake); document.removeEventListener("visibilitychange", onVisible); } };
  try {
    storage = config.storage ?? localStorage;
    boundary = storage.getItem(config.boundaryKey); capturedBoundary = boundary;
    legacy = takeLegacyTokens(storage, config.realm); // synchronous deletion, before all async work
    const probe = `${config.storagePrefix}-probe`; const value = newBrowserOperationId();
    storage.setItem(probe, value); if (storage.getItem(probe) !== value) throw new Error("Storage unavailable"); storage.removeItem(probe);
    locks = config.locks ?? navigator.locks;
    if (typeof locks?.request !== "function") throw new Error("Web Locks unavailable");
    channel = (config.createChannel ?? ((name) => new BroadcastChannel(name)))(config.channel);
    if (typeof channel.postMessage !== "function" || typeof channel.close !== "function") throw new Error("Channel unavailable");
    channel.onmessage = (e) => {
      const message = parseAuthMessage(e.data);
      if (!message || message.realm !== config.realm || seen.has(message.event_id) || !syncBoundary() || message.boundary_nonce !== boundary) return;
      seen.add(message.event_id); if (seen.size > 128) seen.delete(seen.values().next().value!);
      if (message.kind === "boundary") return; // durable boundary is authority for local teardown
      if (message.kind === "sync") {
        if (owner && owner.context_id === message.context_id && owner.epoch === message.epoch && owner.session_id === message.session_id && owner.refresh_generation >= message.generation) {
          const { transport, token_type, access_token, session_id, refresh_generation, session_expires_at, idle_expires_at } = owner;
          broadcast({ kind: "refresh", context_id: owner.context_id, epoch: owner.epoch,
            session: { transport, token_type, access_token, session_id, refresh_generation, session_expires_at, idle_expires_at } });
        }
        return;
      }
      if (owner) {
        const next: BrowserOwner = { ...message.session, context_id: message.context_id, epoch: message.epoch, boundary_nonce: boundary, identity };
        if (mayPublish(owner, next)) {
          // A later tab may still need this receipt even after this tab adopts.
          retireCompleted(next, next);
          owner = next; setState("active"); for (const notify of publicationWaiters) notify();
        }
        else if (owner.context_id === next.context_id && owner.epoch === next.epoch && owner.session_id !== next.session_id) {
          // Replacement hints cannot directly publish another sid. Verify the cookie under
          // the lock; this drops access only and preserves same-account drafts/identity.
          owner = null; setState("unverified"); void bootstrap();
        }
      } else if (!logoutPending()) { void bootstrap(); }
    };
    events.addEventListener("storage", onStorage); events.addEventListener("focus", onWake); events.addEventListener("pageshow", onWake); events.addEventListener("online", onWake);
    document.addEventListener("visibilitychange", onVisible);
  } catch { blocked(); }
  return coordinator;
}
