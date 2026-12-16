/**
 * The memory-only owner of one captured mailed capability.
 *
 * `bootstrapCapability()` runs from the module entry (`src/main.tsx`) BEFORE the app is
 * imported: it captures the link, replaces the history entry with the tokenless landing and
 * starts the single `POST /capabilities/open`. No session, `/me`, SSE, analytics or error
 * reporting code has run yet. Imports only the pure transport and retry helpers.
 *
 * The owner keeps the raw exchange input (VOLATILE, in memory only) for at most 600 seconds
 * from capture, so an explicit Retry can follow a 429/503, a timeout or a lost response; the
 * deadline never extends. Success, a terminal refusal, the deadline or `clear()` drop it.
 * Only CONCURRENT opens share one request; a settled failure never retries by itself (a
 * remount or StrictMode replay is not a Retry click). The handle never leaves memory.
 * Reset and sign-in keep the original token as same-inbox resend evidence only.
 *
 * Prepare mode has no reset handle: the open answers `reset_prepare_transport`,
 * the owner becomes "direct" and keeps the captured reset token (memory only, same 600 s
 * bound) for the existing `POST /auth/reset-password`, sent only by the explicit Save click
 * through `withResetToken` and dropped after success or a terminal refusal.
 */
import { authResponseRetry, parseAuthRetry, type AuthRetry } from "@dossiermd/shared/authRetry";
import { signalFetch } from "@/lib/clientUpgrade";
import { captureAndClear, captureRescue, isRetiredCapability, RESCUE_LANDING, type CapabilityPurpose, type Capture, type InviteProofHints } from "@/lib/capabilityTransport";

export const CAPTURE_RETENTION_MS = 600_000;
const OPEN_TIMEOUT_MS = 30_000;

/** A handle is only ever passed to the API layer; branded so a raw token can't be. */
export type CapabilityHandle = string & { readonly __capabilityHandle: true };

/** "retired": a former link format — cleared and never opened. */
export type CapabilityStatus = "captured" | "opening" | "ready" | "retryable" | "unavailable" | "direct" | "retired";

/** Scrubbed: status, server detail and receipt-anchored retry metadata only. */
export class CapabilityOpenError extends Error {
  constructor(
    public status: number | null,
    public detail: unknown,
    public retry: AuthRetry | undefined,
    public attempt: number,
  ) {
    super(status === null ? "Can't reach DossierMD. You may be offline." : "This link couldn't be opened.");
    this.name = "CapabilityOpenError";
  }
}

export interface CapabilitySnapshot {
  status: CapabilityStatus;
  purpose: CapabilityPurpose | null;
  /** A fresh random, nonsecret id for query keys and retry ownership. */
  generation: string;
  expiresAt: number | null;
  error: CapabilityOpenError | null;
  invite: InviteProofHints | null;
}

export type OpenPost = (
  path: "/capabilities/open",
  body: { purpose: CapabilityPurpose; token: string },
  signal: AbortSignal,
) => Promise<{ handle: string; expires_at: string }>;

export interface CapabilityMemory {
  readonly purpose: CapabilityPurpose | null;
  open(): Promise<void>;
  retryOpen(): Promise<void>;
  snapshot(): CapabilitySnapshot;
  subscribe(listener: () => void): () => void;
  withHandle<T>(work: (handle: CapabilityHandle) => Promise<T>): Promise<T>;
  /** Prepare-mode reset only ("direct"): the captured token for the existing reset route. */
  withResetToken<T>(work: (token: string) => Promise<T>): Promise<T>;
  /** Reset/sign-in only: the original token as resend evidence, never action authority. */
  resendProof(): string | null;
  /** Report/document/invite only: volatile client-side decryption or graduation key (`k`/`gk`). */
  clientKey(): string | null;
  clear(): void;
}

/** The handle is gone (expired, cleared or never opened): reopen the mail. */
export class CapabilityLostError extends Error {
  readonly status = 404;
  readonly detail = { code: "capability_unavailable" };
  constructor() {
    super("This link is no longer open.");
  }
}

function randomId(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** 429 and a security-store 503 carry their receipt-anchored wait; any other 503 waits for its
 *  header (five seconds if absent); other 5xx/transport failures may retry at once, by click. */
function retryable(status: number | null): boolean {
  return status === null || status === 429 || status >= 500;
}

export function createCapabilityMemory(
  capture: Capture,
  post: OpenPost,
  now: () => number = Date.now,
): CapabilityMemory {
  // A retired format carries no token at all, so there is nothing to open or resend.
  const retired = isRetiredCapability(capture);
  const captured = retired ? { purpose: capture.purpose, token: null, invite: undefined } : capture;
  const purpose = captured.purpose;
  const captureDeadline = now() + CAPTURE_RETENTION_MS;
  let input: string | null = purpose ? captured.token : null;
  let resend: string | null = purpose === "reset" || purpose === "signin" ? captured.token : null;
  let clientSecret: string | null =
    purpose && !retired && "clientKey" in captured && captured.clientKey ? captured.clientKey : null;
  let handle: CapabilityHandle | null = null;
  let fence = 0;
  let attempts = 0;
  let inFlight: Promise<void> | null = null;
  let controller: AbortController | null = null;
  const listeners = new Set<() => void>();
  // A prepare-mode query reset is never opened: its open could only answer the mode
  // signal, and in enforce the query form is retired, which the reset route itself answers.
  const queryReset = !retired && "queryReset" in captured && captured.queryReset === true;
  let snap: CapabilitySnapshot = {
    status: retired ? "retired" : input ? (queryReset ? "direct" : "captured") : "unavailable",
    purpose,
    generation: randomId(),
    expiresAt: null,
    error: null,
    invite: captured.invite ?? null,
  };

  const publish = (next: Partial<CapabilitySnapshot>) => {
    snap = { ...snap, ...next };
    for (const listener of [...listeners]) listener();
  };
  const timers = new Set<ReturnType<typeof setTimeout>>();
  const at = (deadline: number) => {
    const timer = setTimeout(() => { timers.delete(timer); lapse(); }, Math.max(0, deadline - now()));
    timers.add(timer);
  };

  /** Lapse the volatile input at the fixed capture deadline and a handle at its expiry. */
  const lapse = () => {
    const t = now();
    if (t >= captureDeadline) resend = null;
    if (input !== null && t >= captureDeadline && snap.status !== "opening") {
      input = null;
      if (snap.status !== "ready") publish({ status: "unavailable" });
    }
    // An expired handle is simply gone: the page keeps what the person typed, and its next
    // action fails as unavailable (CapabilityLostError) instead of the view vanishing.
    if (snap.status === "ready" && snap.expiresAt !== null && t >= snap.expiresAt) {
      handle = null;
      clientSecret = null;
    }
  };

  const attempt = (): Promise<void> => {
    const own = ++fence;
    const token = input!;
    attempts += 1;
    const number = attempts;
    controller = new AbortController();
    const abort = controller;
    const timer = setTimeout(() => abort.abort(), Math.max(0, Math.min(OPEN_TIMEOUT_MS, captureDeadline - now())));
    publish({ status: "opening", error: null });
    inFlight = post("/capabilities/open", { purpose: purpose!, token }, abort.signal)
      .then((out) => {
        if (own !== fence) return;
        const expiresAt = Date.parse(out.expires_at);
        if (typeof out.handle !== "string" || !out.handle || Number.isNaN(expiresAt)) throw new CapabilityOpenError(null, undefined, undefined, number);
        handle = out.handle as CapabilityHandle;
        input = null; // success discards the raw exchange input
        publish({ status: "ready", expiresAt, error: null });
      })
      .catch((err: unknown) => {
        if (own !== fence) return;
        const open = err instanceof CapabilityOpenError ? err : new CapabilityOpenError(null, undefined, undefined, number);
        open.attempt = number;
        if (purpose === "reset" && open.status === 409 &&
            (open.detail as { code?: unknown } | null)?.code === "reset_prepare_transport") {
          publish({ status: "direct", error: null }); // keeps the input for one explicit save
        } else if (retryable(open.status) && now() < captureDeadline) {
          publish({ status: "retryable", error: open });
        } else {
          input = null;
          clientSecret = null;
          publish({ status: "unavailable", error: open });
        }
      })
      .finally(() => {
        clearTimeout(timer);
        if (own === fence) {
          inFlight = null;
          controller = null;
        }
      });
    return inFlight;
  };

  if (input) at(captureDeadline);
  return {
    purpose,
    open() {
      lapse();
      if (inFlight) return inFlight;
      if (snap.status === "captured" && input) return attempt();
      return Promise.resolve();
    },
    retryOpen() {
      lapse();
      if (inFlight) return inFlight;
      if (snap.status !== "retryable" || !input) return Promise.resolve();
      const wait = snap.error?.retry;
      if (wait && wait.deadlineEpochSeconds > now() / 1000) return Promise.resolve();
      return attempt();
    },
    // A pure read for useSyncExternalStore; the deadline timers publish lapses.
    snapshot() {
      return snap;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    async withHandle(work) {
      lapse();
      if (!handle || snap.status !== "ready") throw new CapabilityLostError();
      return work(handle);
    },
    async withResetToken(work) {
      lapse();
      if (snap.status !== "direct" || input === null) throw new CapabilityLostError();
      const own = fence;
      try {
        const result = await work(input);
        if (own === fence) input = null; // a completed reset never reuses its link
        return result;
      } catch (error) {
        // The route's terminal refusal retires the link; a wait or a policy refusal keeps it.
        const status = (error as { status?: unknown } | null)?.status;
        if (own === fence && (status === 400 || status === 410)) {
          input = null;
          // An enforce deployment's 410 means the query link format itself is retired.
          publish({ status: status === 410 ? "retired" : "unavailable" });
        }
        throw error;
      }
    },
    resendProof() {
      lapse();
      return resend;
    },
    clientKey() {
      lapse();
      return clientSecret;
    },
    clear() {
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
      fence += 1;
      controller?.abort();
      controller = null;
      inFlight = null;
      input = null;
      resend = null;
      clientSecret = null;
      handle = null;
      publish({ status: retired ? "retired" : "unavailable", error: null, expiresAt: null, invite: null });
    },
  };
}

const API_BASE: string = import.meta.env.VITE_API_URL ?? "/api";

/** The real open: a fixed POST URL, no credentials, no referrer, no-store, scrubbed errors. */
export const openPost: OpenPost = async (path, body, signal) => {
  let response: Response;
  try {
    response = await signalFetch()(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
      credentials: "omit",
      referrerPolicy: "no-referrer",
      cache: "no-store",
      signal,
    });
  } catch {
    throw new CapabilityOpenError(null, undefined, undefined, 0);
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (response.ok) return payload as { handle: string; expires_at: string };
  const detail = (payload as { detail?: unknown } | null)?.detail;
  const receipt = Date.now() / 1000;
  const header = response.headers.get("Retry-After");
  const date = response.headers.get("Date");
  const retry = authResponseRetry(response.status, header, date, detail, receipt)
    ?? (response.status === 503 ? parseAuthRetry(header ?? "5", date, receipt) : undefined);
  throw new CapabilityOpenError(response.status, detail, retry, 0);
};

let owner: CapabilityMemory | null = null;
let rescue: string | null = null;

/** Capture and clear the current URL, then start the one open. Returns null when the URL
 *  carries no capability. A later capture replaces (and clears) any earlier owner. */
export function bootstrapCapability(
  location: { pathname: string; search: string; hash: string } = window.location,
  replace: (state: null, unused: string, url: string) => void = (state, unused, url) => history.replaceState(state, unused, url),
  post: OpenPost = openPost,
): CapabilityMemory | null {
  const rescued = captureRescue(location);
  if (rescued) {
    replace(null, "", RESCUE_LANDING);
    rescue = rescued.token;
    return null;
  }
  const captured = captureAndClear(location, replace);
  if (!captured) return null;
  owner?.clear();
  owner = createCapabilityMemory(captured, post);
  void owner.open();
  return owner;
}

/** The live owner for a landing of this purpose, if the page was opened from its link. */
export function currentCapability(purpose: CapabilityPurpose): CapabilityMemory | null {
  return owner && owner.purpose === purpose ? owner : null;
}

/** The mailed rescue token, memory only. Deliberately outside `dropCapability`: rescue exists for
 *  a person whose session may be gone or stolen, so a session ending must not eat the link. */
export function rescueToken(): string | null {
  return rescue;
}
export function clearRescueToken(): void {
  rescue = null;
}

/** Session boundary, sign-out, lock or dismissal: drop every captured authority. */
export function dropCapability(): void {
  owner?.clear();
  owner = null;
}
