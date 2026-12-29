import { browserSession } from "./browserSession";
import { browserCredentials, BrowserSessionError, type SigninNoSession } from "@dossiermd/shared/browserSession";
import { OperatorFactorError, serializeOperatorCredential, toCreationOptions, toRequestOptions } from "./operatorFactors";
import type { Schemas } from "./schema";
import type {
  AdminAccount,
  AdminStats,
  AuditEntry,
  CodeSourceStatus,
  FeatureFlag,
  FeatureFlagRules,
  FoodSourceStatus,
  IntegrationAdmin,
  PatientUser,
  SupplementSourceStatus,
} from "./types";

const API_URL = import.meta.env.VITE_API_URL ?? "/api";
/** Where the API is served, as a path or an absolute URL. */
export const API_BASE = API_URL;
export const getAccess = () => browserSession.snapshot()?.access_token ?? null;
export const clearTokens = () => browserSession.end();
export const bootstrapSession = () => browserSession.bootstrap();
export const sessionIdentity = () => browserSession.identity();
export const hasSession = () => browserSession.snapshot() !== null || ["checking", "unverified"].includes(browserSession.state());
export class NetworkError extends Error {
  constructor(message = "Can't reach DossierMD. You may be offline.") { super(message); }
}
export class ApiError extends Error {
  /** `code` is a dict detail's `detail.code`; `message` stays what it was, so existing checks hold.
   * `detailMessage` is that dict detail's own `message` sentence, when it carries one. */
  constructor(public status: number, message: string, public isApiResponse = false, public code?: string, public detailMessage?: string) { super(message); }
}
export const isSessionRejected = (e: unknown) => e instanceof ApiError && e.isApiResponse && (e.status === 401 || e.status === 403);

async function parseError(resp: Response): Promise<{ message: string; code?: string; detailMessage?: string }> {
  const fallback = `Request failed (${resp.status})`;
  try {
    const body = await resp.json();
    const detail = body?.detail;
    if (typeof detail === "string") return { message: detail };
    if (Array.isArray(detail) && detail[0]?.msg) return { message: detail[0].msg };
    if (typeof detail?.code === "string") {
      const said = typeof detail.message === "string" ? detail.message : undefined;
      return { message: fallback, code: detail.code, detailMessage: said };
    }
  } catch {
    /* fall through */
  }
  return { message: fallback };
}

/** Refusal for a request path that would resolve to a different endpoint. */
export const UNSAFE_API_PATH = "Refused to send a request to an unsafe API path.";

/** Run by `request` before anything is sent: a path may hold no dot segment (`.`, `..`, or their
 *  `%2e` spellings) and no backslash, which the URL parser would resolve to another endpoint.
 *  TWIN: web `assertSafeApiPath` (web/src/lib/api.ts). */
export function assertSafeApiPath(path: string): void {
  const end = path.search(/[?#]/);
  const pathname = end < 0 ? path : path.slice(0, end);
  if (pathname.includes("\\") || pathname.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part))) {
    throw new Error(UNSAFE_API_PATH);
  }
}

type Options = { method?: string; body?: unknown; auth?: boolean; signal?: AbortSignal; headers?: Record<string, string> };
async function request<T>(path: string, opts: Options = {}, retry = true): Promise<T> {
  assertSafeApiPath(path);
  const { method = "GET", body, auth = true } = opts;
  const owner = browserSession.snapshot();
  const headers: Record<string, string> = { ...opts.headers };
  if (body !== undefined) headers["content-type"] = "application/json";
  if (auth && owner) headers.authorization = `Bearer ${owner.access_token}`;
  let resp: Response;
  const controller = new AbortController();
  const stop = () => controller.abort();
  opts.signal?.addEventListener("abort", stop, { once: true });
  const timer = setTimeout(stop, 30_000);
  let expectedIdentity = owner?.identity;
  const checkOwner = () => {
    if (auth && owner && expectedIdentity !== browserSession.identity()) throw new NetworkError("Your session changed. Try again.");
  };
  try {
    if (opts.signal?.aborted) controller.abort();
    resp = await fetch(`${API_URL}${path}`, { method, headers,
      credentials: headers["X-Session-Transport"] === "browser" ? browserCredentials(import.meta.env.VITE_BROWSER_CREDENTIALS) : "same-origin", signal: controller.signal,
      body: body === undefined ? undefined : JSON.stringify(body) });
    checkOwner();
    const isJson = (resp.headers.get("content-type") ?? "").toLowerCase().includes("json");
    if (!isJson && (resp.status >= 500 || resp.status === 401 || resp.status === 403)) throw new NetworkError();
    if (resp.status === 401 && auth && retry && owner) {
      const outcome = await browserSession.refresh(owner);
      // A terminal refusal advances identity once and clears the owner intentionally.
      // Keep fencing the error body against any subsequent sign-in or boundary.
      if (outcome === "rejected" && browserSession.snapshot() === null && browserSession.identity() === owner.identity + 1) expectedIdentity = browserSession.identity();
      checkOwner();
      if (outcome === "ok") return request<T>(path, opts, false);
      if (outcome !== "rejected") throw new NetworkError();
    }
    if (!resp.ok) {
      const { message, code, detailMessage } = await parseError(resp); checkOwner();
      if (auth && resp.status === 401 && isJson && owner?.identity === browserSession.identity()) clearTokens();
      throw new ApiError(resp.status, message, isJson, code, detailMessage);
    }
    if (resp.status === 204) return undefined as T;
    const data = await resp.json(); checkOwner(); return data as T;
  } catch (e) {
    if (e instanceof ApiError || e instanceof NetworkError) throw e;
    throw new NetworkError();
  } finally { clearTimeout(timer); opts.signal?.removeEventListener("abort", stop); }
}

export const apiRequest = request;

// --- operator sign-in: password -> UV passkey; the server's only issuer is the factor step ---

/** A UV challenge the server minted for this browser context (sign-in or enrollment). */
export interface OperatorChallenge { challenge_id: string; options: unknown }
export type OperatorPasswordStep = OperatorChallenge | SigninNoSession;
export const PASSKEY_CANCELLED = "The passkey request was cancelled or timed out. Try again.";
export const PASSKEY_ALREADY_HERE =
  "This device or security key already holds a passkey for your account. Use a different one.";
export type StepUpPurpose =
  | "operator_manage"
  | "operator_factor_reset"
  | "retention_change"
  | "audit_prune"
  | "destructive"
  | "security_response"
  | "patient_erase"
  | "own_password"
  | "own_passkey_add"
  | "own_passkey_remove"
  | "own_phone_add";
/** The server's fixed refusal for a missing, wrong, spent or expired step-up receipt. It is
 * never a session rejection: the session stays and a NEW assertion is required. */
export const STEP_UP_REQUIRED = "operator_step_up_required";
export const isStepUpRequired = (e: unknown) =>
  e instanceof ApiError && e.status === 403 && e.message === STEP_UP_REQUIRED;
const stepUp = (receipt: string): Record<string, string> => ({ "X-Operator-Step-Up": receipt });
export const stepUpHeaders = stepUp;
/** Step-up runs on this console's own browser context (cookie + epoch + CSRF). */
const browserProof = (): Record<string, string> => ({
  "X-Session-Transport": "browser",
  "X-DossierMD-CSRF": "1",
  "X-Auth-Context-Epoch": String(browserSession.snapshot()?.epoch ?? ""),
});

const isObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
function challengeOf(value: unknown): OperatorChallenge {
  if (!isObject(value) || typeof value.challenge_id !== "string" || !isObject(value.options)) throw new OperatorFactorError();
  return { challenge_id: value.challenge_id, options: value.options };
}

/** One ceremony step on the shared coordinator's reserved context. A step that ends without a
 * session maps its wire result to the coordinator's exact no-session shape. */
async function ceremony(path: string, body: unknown, map: (result: unknown) => unknown): Promise<unknown> {
  try {
    return await browserSession.completeSignin(async (reservation, signal) => map(await request<unknown>(path, {
      method: "POST", body, auth: false, signal,
      headers: { "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1", "X-Auth-Context-Epoch": String(reservation.epoch) },
    })));
  } catch (e) {
    if (e instanceof BrowserSessionError) throw new ApiError(e.status, e.message, e.isApiResponse);
    throw e;
  }
}

function passkeyRefused(e: unknown): never {
  // `excludeCredentials` matched: only a registration can end this way.
  if (e instanceof DOMException && e.name === "InvalidStateError") throw new OperatorFactorError(PASSKEY_ALREADY_HERE);
  throw e instanceof OperatorFactorError ? e : new OperatorFactorError(PASSKEY_CANCELLED);
}
function passkeyCredential(credential: Credential | null): Record<string, unknown> {
  if (!credential) throw new OperatorFactorError(PASSKEY_CANCELLED);
  return serializeOperatorCredential(credential as PublicKeyCredential);
}

/** Call ONLY from a user gesture (the OperatorFactorPrompt's accept): the authenticator starts
 * synchronously, before any await. Options are validated first; nothing else is contacted. */
export function assertOperatorPasskey(challenge: OperatorChallenge): Promise<Record<string, unknown>> {
  try {
    const publicKey = toRequestOptions(challenge.options);
    return navigator.credentials.get({ publicKey }).then(passkeyCredential, passkeyRefused);
  } catch (e) {
    return Promise.reject(e instanceof OperatorFactorError ? e : new OperatorFactorError());
  }
}

/** The enrollment twin of `assertOperatorPasskey`: creates a UV passkey on a user gesture. */
export function createOperatorPasskey(challenge: OperatorChallenge): Promise<Record<string, unknown>> {
  try {
    const publicKey = toCreationOptions(challenge.options);
    return navigator.credentials.create({ publicKey }).then(passkeyCredential, passkeyRefused);
  } catch (e) {
    return Promise.reject(e instanceof OperatorFactorError ? e : new OperatorFactorError());
  }
}

export const api = {
  // --- auth ---
  /** Password step: never a session. A UV challenge, or `enrollment_required`. */
  operatorPassword: (email: string, password: string) =>
    ceremony("/admin/auth/login", { email, password }, (result) =>
      isObject(result) && result.next === "enrollment"
        ? ({ kind: "no_session", reason: "enrollment_required" } satisfies SigninNoSession)
        : challengeOf(result)) as Promise<OperatorPasswordStep>,
  /** The one issuer: a verified UV assertion publishes the browser session. */
  async operatorFactor(challenge: OperatorChallenge, credential: Record<string, unknown>): Promise<void> {
    await ceremony("/admin/auth/factor/complete", { challenge_id: challenge.challenge_id, credential }, (result) => result);
  },
  operatorEnrollmentOptions: (email: string, password: string, enrollment_capability: string) =>
    ceremony("/admin/auth/enrollment/options", { email, password, enrollment_capability }, challengeOf) as Promise<OperatorChallenge>,
  /** Stores the passkey; never a session (the operator signs in afresh). */
  operatorEnrollmentComplete: (challenge: OperatorChallenge, credential: Record<string, unknown>) =>
    ceremony("/admin/auth/enrollment/complete", { challenge_id: challenge.challenge_id, credential },
      () => ({ kind: "no_session", reason: "enrolled" } satisfies SigninNoSession)) as Promise<SigninNoSession>,
  logout: () => browserSession.logout(),
  me: () => request<AdminAccount>("/admin/auth/me"),
  /** The signed-in operator's own security notices (newest first, at most 20). */
  securityNotices: () =>
    request<Schemas["AdminSecurityNoticeOut"][]>("/admin/auth/security-notices?limit=20"),

  // --- your account: the signed-in operator's own password and passkeys ---
  /** Signs out every session, this one included. */
  changePassword: (body: Schemas["AdminPasswordChangeRequest"], receipt: string) =>
    request<void>("/admin/auth/password", { method: "POST", body, headers: stepUp(receipt) }),
  passkeys: () => request<Schemas["AdminPasskeyOut"][]>("/admin/auth/passkeys"),
  /** Spends the receipt for one registration challenge on this console's own context. */
  passkeyAddOptions: (receipt: string) =>
    request<unknown>("/admin/auth/passkeys/options", {
      method: "POST",
      headers: { ...browserProof(), ...stepUp(receipt) },
    }).then(challengeOf),
  passkeyAddComplete: (challenge: OperatorChallenge, credential: Record<string, unknown>, label: string) =>
    request<Schemas["AdminPasskeyOut"]>("/admin/auth/passkeys/complete", {
      method: "POST",
      body: { challenge_id: challenge.challenge_id, credential, label },
      headers: browserProof(),
    }),
  /** One pairing code for the operator app. A new one replaces the last. */
  phoneCode: (receipt: string) =>
    request<Schemas["AdminPhoneCodeOut"]>("/admin/auth/phone/code", { method: "POST", headers: stepUp(receipt) }),
  /** A passkey or a phone. Confirmed with a passkey that stays. Signs out every session, this one included. */
  removePasskey: (id: string, receipt: string) =>
    request<void>(`/admin/auth/passkeys/${id}`, { method: "DELETE", headers: stepUp(receipt) }),

  // --- dashboard ---
  stats: () => request<AdminStats>("/admin/stats"),

  // --- patient users ---
  listPatientUsers: (q?: string) =>
    request<PatientUser[]>(`/admin/users${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  setPatientActive: (id: string, is_active: boolean, receipt: string) =>
    request<PatientUser>(`/admin/users/${id}`, { method: "PATCH", body: { is_active }, headers: stepUp(receipt) }),
  erasePatient: (id: string, body: Schemas["AdminEraseRequest"], receipt: string) =>
    request<Schemas["AdminEraseOut"]>(`/admin/users/${id}/erase`, { method: "POST", body, headers: stepUp(receipt) }),
  /** Families whose logins have no owner among them (super admins only). */
  ownerlessFamilies: (limit: number, offset: number) =>
    request<Schemas["AdminOwnerlessFamilyOut"][]>(`/admin/ownerless-families?limit=${limit}&offset=${offset}`),
  assignFamilyOwner: (familyId: string, membershipId: string, receipt: string) =>
    request<Schemas["AdminOwnerAssignedOut"]>(
      `/admin/families/${familyId}/memberships/${membershipId}/owner`,
      { method: "POST", headers: stepUp(receipt) },
    ),

  // --- erasure work ---
  stuckErasures: () => request<Schemas["AdminErasureOut"][]>("/admin/erasure-requests?status=stuck"),
  retryErasure: (id: string, receipt: string) =>
    request<Schemas["AdminErasureOut"]>(`/admin/erasure-requests/${id}/retry`, { method: "POST", headers: stepUp(receipt) }),

  // --- admin accounts ---
  listAdmins: () => request<AdminAccount[]>("/admin/admins"),
  createAdmin: (
    body: { email: string; password: string; display_name: string; role: string },
    receipt: string,
  ) => request<AdminAccount>("/admin/admins", { method: "POST", body, headers: stepUp(receipt) }),
  updateAdmin: (
    id: string,
    body: { display_name?: string; role?: string; is_active?: boolean; password?: string },
    receipt: string,
  ) => request<AdminAccount>(`/admin/admins/${id}`, { method: "PATCH", body, headers: stepUp(receipt) }),
  deleteAdmin: (id: string, receipt: string) =>
    request<void>(`/admin/admins/${id}`, { method: "DELETE", headers: stepUp(receipt) }),
  /** Another super_admin's passkey reset: the target is signed out and re-enrolls via the CLI. */
  resetAdminFactor: (id: string, receipt: string) =>
    request<void>(`/admin/admins/${id}/factor-reset`, { method: "POST", headers: stepUp(receipt) }),

  // --- feature flags ---
  listFlags: () => request<FeatureFlag[]>("/admin/feature-flags"),
  /** Creating a flag switches a feature for everyone, so it takes a fresh step-up. */
  createFlag: (
    body: { key: string; description: string; default_enabled: boolean; rules: FeatureFlagRules },
    receipt: string,
  ) => request<FeatureFlag>("/admin/feature-flags", { method: "POST", body, headers: stepUp(receipt) }),
  /** A receipt is needed only when `default_enabled` or `rules` is sent. */
  updateFlag: (
    id: string,
    body: { description?: string; default_enabled?: boolean; rules?: FeatureFlagRules },
    receipt?: string,
  ) =>
    request<FeatureFlag>(`/admin/feature-flags/${id}`, {
      method: "PATCH",
      body,
      headers: receipt ? stepUp(receipt) : undefined,
    }),
  deleteFlag: (id: string, receipt: string) =>
    request<void>(`/admin/feature-flags/${id}`, { method: "DELETE", headers: stepUp(receipt) }),

  // --- integrations (feature-flag-backed enable/disable + targeting) ---
  listIntegrations: () => request<IntegrationAdmin[]>("/admin/integrations"),
  /** Changing who gets a connector takes a fresh step-up. */
  updateIntegration: (
    key: string,
    body: { default_enabled?: boolean; rules?: FeatureFlagRules },
    receipt: string,
  ) =>
    request<IntegrationAdmin>(`/admin/integrations/${key}`, {
      method: "PUT",
      body,
      headers: stepUp(receipt),
    }),

  // --- audit log ---
  listAudit: (limit = 100, offset = 0, action = "") =>
    request<AuditEntry[]>(
      `/admin/audit?limit=${limit}&offset=${offset}${action ? `&action=${encodeURIComponent(action)}` : ""}`,
    ),

  // --- data sources ---
  foodSources: () => request<FoodSourceStatus[]>("/admin/food-sources"),
  importFood: (source: string, body: { ref?: string; max_items?: number }, receipt: string) =>
    request<{ status: string }>(`/admin/food-sources/${source}/import`, {
      method: "POST",
      body,
      headers: stepUp(receipt),
    }),
  syncFood: (source: string) =>
    request<{ status: string }>(`/admin/food-sources/${source}/sync`, { method: "POST" }),
  codeSources: () => request<CodeSourceStatus[]>("/admin/code-sources"),
  importCode: (source: string, body: { ref?: string; max_items?: number }, receipt: string) =>
    request<{ status: string }>(`/admin/code-sources/${source}/import`, {
      method: "POST",
      body,
      headers: stepUp(receipt),
    }),
  supplementSources: () =>
    request<SupplementSourceStatus[]>("/admin/supplement-sources"),
  importSupplement: (source: string, body: { ref?: string; max_items?: number }, receipt: string) =>
    request<{ status: string }>(`/admin/supplement-sources/${source}/import`, {
      method: "POST",
      body,
      headers: stepUp(receipt),
    }),

  // --- AI assistant settings ---
  aiSettings: () => request<AISettings>("/admin/ai-settings"),
  setAiSettings: (body: { provider: string; base_url: string; model: string }, receipt: string) =>
    request<AISettings>("/admin/ai-settings", { method: "PUT", body, headers: stepUp(receipt) }),
  testAiSettings: (body: { provider: string; base_url: string; model: string }, receipt: string) =>
    request<AITestResult>("/admin/ai-settings/test", { method: "POST", body, headers: stepUp(receipt) }),

  // --- audit retention ---
  auditRetention: () => request<AuditRetention>("/admin/audit-retention"),
  setAuditRetention: (body: Schemas["AuditRetentionUpdate"], receipt: string) =>
    request<AuditRetention>("/admin/audit-retention", { method: "PUT", body, headers: stepUp(receipt) }),
  pruneAuditNow: (receipt: string) =>
    request<{ deleted: number }>("/admin/audit-retention/prune", { method: "POST", headers: stepUp(receipt) }),

  // --- fresh operator step-up: one receipt per privileged action ---
  /** A UV challenge on this console's own session/context for ONE purpose and target. */
  stepUpOptions: (purpose: StepUpPurpose, target: string) =>
    request<unknown>("/admin/auth/step-up/options", {
      method: "POST",
      body: { purpose, target },
      headers: browserProof(),
    }).then(challengeOf),
  /** The verified assertion -> one receipt, kept only in memory for its one mutation. */
  async stepUpComplete(challenge: OperatorChallenge, credential: Record<string, unknown>): Promise<string> {
    const out = await request<unknown>("/admin/auth/step-up/complete", {
      method: "POST",
      body: { challenge_id: challenge.challenge_id, credential },
      headers: browserProof(),
    });
    if (!isObject(out) || typeof out.receipt !== "string") throw new OperatorFactorError();
    return out.receipt;
  },

  // --- observability ---
  observability: () => request<LiveObservability>("/admin/observability"),
  observabilityHistory: (hours = 24) =>
    request<HistoryPoint[]>(`/admin/observability/history?hours=${hours}`),
  observabilityGrowth: (days = 30) =>
    request<GrowthOut>(`/admin/observability/growth?days=${days}`),
  emailInHealth: () => request<EmailInHealth>("/admin/observability/email-in"),

  // --- public developer API ---
  apiUsage: (days = 30) => request<AdminApiUsage>(`/admin/api-usage?days=${days}`),
};

export interface PoolStat {
  size: number;
  in_use: number;
  checkedin: number;
  overflow: number;
  capacity: number;
}

export interface RouteStat {
  route: string;
  count: number;
  p95_ms: number;
  avg_ms: number;
  max_ms: number;
}

export interface HttpMetrics {
  requests_total: number;
  err_5xx: number;
  by_class: Record<string, number>;
  by_method: Record<string, number>;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  avg_ms: number;
  max_ms: number;
  top_routes: RouteStat[];
}

export interface AssistantMetrics {
  chat_total: number;
  fallback_total: number;
  fallback_rate: number;
  p95_ms: number;
  avg_ms: number;
}

export interface JobMetrics {
  total: number;
  failed: number;
  by_name: Record<string, number>;
  durations_ms: Record<string, number>;
  failed_by_name: Record<string, number>;
  locked_by_kind: Record<string, number>;
}

export interface RedisHealth {
  used_memory_bytes: number;
  used_memory_peak_bytes: number;
  connected_clients: number;
  queue_depth: number; // pending background jobs
  reachable: boolean;
}

export interface DbHealth {
  connections?: number;
  idle_in_transaction?: number;
  waiting_locks?: number;
  longest_xact_s?: number;
  db_size_bytes?: number;
  connections_by_state?: Record<string, number>;
  cache_hit_ratio?: number;
  xid_age?: number;
  mxid_age?: number;
  top_tables?: { name: string; bytes: number; rows: number }[];
}

export type RecentError = Schemas["RecentError"];

export interface LiveObservability {
  role: string;
  version: string;
  uptime_s: number;
  http: HttpMetrics;
  assistant: AssistantMetrics;
  jobs: JobMetrics;
  redis: RedisHealth;
  api_pool: PoolStat;
  worker_pool: PoolStat | null;
  worker_age_s: number | null;
  db: DbHealth;
  recent_errors: RecentError[] | null; // null: they could not be read
}

export interface HistoryPoint {
  captured_at: string;
  role: string;
  requests_total: number;
  errors_total: number;
  req_p95_ms: number;
  req_avg_ms: number;
  ai_fallback_total: number;
  ai_chat_total: number;
  pool_in_use: number;
  pool_capacity: number;
  connections: number;
  db_size_bytes: number;
  queue_depth: number;
}

export interface GrowthOut {
  days: number;
  series: Record<string, { date: string; count: number }[]>;
}

/** Instance-wide public developer-API usage (GET /admin/api-usage). */
export interface AdminApiUsage {
  active_tokens: number;
  points: { day: string; requests: number; errors: number }[];
}

export type EmailInHealth = Schemas["InboundHealthOut"];
export type AuditRetention = Schemas["AuditRetentionOut"];

export interface AITestResult {
  ok: boolean;
  answer: string;
  code?: "not_configured" | "timeout" | "http_error" | "unreachable" | null;
  error: string;
  latency_ms: number;
}

export interface AISettings {
  provider: string;
  base_url: string;
  model: string;
  configured: boolean;
  reachable: boolean;
  embed_model: string | null;
}
