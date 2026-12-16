/**
 * The ONE pure capture of a mailed capability from a landing URL.
 *
 * Mail carries its bearer token in the URL fragment (`/report#token=…`), which never
 * leaves the browser. Every former form is retired: the path links (`/report/<token>`,
 * `/s/<token>`, `/gift/<token>`, `/intake/<token>`), `?token=` query links, the two compound
 * invitation fragments (`#invite_token=…`, `#token=<offer>&…&proof_token=…`) and
 * `/signin-link#token=`. A retired form is still CLEARED from history before any other work,
 * but it yields a token-free {@link RetiredCapability}: nothing is opened, kept or shown from
 * it, and the landing says "This link format has expired. Ask for a new link." The one
 * exception is `/reset?token=`, which the password-reset prepare mode still mails (its open answers
 * `reset_prepare_transport`). Malformed modern input (duplicate keys, bad percent encoding,
 * over 4,096 UTF-8 bytes, unknown keys) still clears and lands, with no authority.
 *
 * Pure: no React, API, storage, TanStack or window side effects; `captureAndClear` calls the
 * injected `replace` only. Imported by the pre-app bootstrap (`src/bootstrap/capability.ts`),
 * never by the offline viewer.
 */
import type { Schemas } from "./schema";

export type CapabilityPurpose = Schemas["CapabilityOpenRequest"]["purpose"];

/** Canonical tokenless landing for each purpose. Sign-in lands on the /signin-link page. */
export const CAPABILITY_LANDINGS: Readonly<Record<CapabilityPurpose, string>> = {
  invite: "/accept-invite",
  verify_email: "/verify-email",
  reset: "/reset",
  signin: "/signin-link",
  intake: "/intake",
  report: "/report",
  document: "/share",
  support: "/contact/thread",
  gift: "/gift",
  sender_confirmation: "/confirm-sender",
};

/** Server bound on the open request's token (`CAPABILITY_TOKEN_MAX_BYTES`). */
export const CAPABILITY_TOKEN_MAX_BYTES = 4096;

/** Exact lost-memory copy: a reload or a new tab cannot recover volatile link authority. */
export const CAPABILITY_LOST_MEMORY = "Reopen the original email link, or enter the email code in DossierMD.";

export interface InviteProofHints {
  /** A navigation hint only: the server derives the challenge from the opened proof. */
  challengeId: string;
  mode: "create" | "existing" | null;
}

export interface CapturedCapability {
  /** null for a secret-bearing URL on a path no landing owns: cleared, never opened. */
  purpose: CapabilityPurpose | null;
  /** The exchange input; null when malformed. */
  token: string | null;
  cleanPath: string;
  invite?: InviteProofHints;
  /** Optional client-only decryption/graduation key (`#token=...&k=...` or `&gk=...`); never sent to `/capabilities/open`. */
  clientKey?: string;
  /** A prepare-mode `/reset?token=` link: never opened, its token goes straight to the
   *  prepare reset route on Save (enforce answers that route 410 legacy_link_retired). */
  queryReset?: true;
}

/** A retired link format: cleared, never opened, and carrying no part of it. */
export interface RetiredCapability {
  status: 410;
  code: "legacy_link_retired";
  purpose: CapabilityPurpose;
  cleanPath: string;
}

export type Capture = CapturedCapability | RetiredCapability;

export function isRetiredCapability(capture: Capture | null): capture is RetiredCapability {
  return capture !== null && "code" in capture && capture.code === "legacy_link_retired";
}

const BY_PATH: ReadonlyMap<string, CapabilityPurpose> = new Map([
  ...Object.entries(CAPABILITY_LANDINGS).map(([purpose, path]) => [path, purpose as CapabilityPurpose] as const),
  ["/login", "signin"],
]);
/** Retired path-token landings, recognised only to clear and refuse them. */
const RETIRED_PATHS: ReadonlyArray<readonly [RegExp, CapabilityPurpose]> = [
  [/^\/report\/([^/]+)\/?$/, "report"],
  [/^\/s\/([^/]+)\/?$/, "document"],
  [/^\/gift\/([^/]+)\/?$/, "gift"],
  [/^\/intake\/([^/]+)\/?$/, "intake"],
];
/** Retired compound invitation keys: their presence alone retires the fragment. */
const RETIRED_INVITE_KEYS = ["invite_token", "proof_token"];
/** Keys that mark a URL as carrying link authority; `pw` is the retired share-password query. */
const SECRET_KEYS = new Set(["token", "pw", "k", "gk", ...RETIRED_INVITE_KEYS]);
const INVITE_KEYS = new Set(["token", "challenge_id", "mode", "gk"]);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const B64U = /^[A-Za-z0-9_-]{16,512}$/;

type Params = Map<string, string> | "malformed";

/** Strict `a=b&c=d` parsing: any duplicate key or bad percent encoding is malformed. */
function parseParams(raw: string): Params {
  const out = new Map<string, string>();
  if (!raw) return out;
  for (const part of raw.split("&")) {
    if (!part) continue;
    const at = part.indexOf("=");
    let key: string, value: string;
    try {
      key = decodeURIComponent(at < 0 ? part : part.slice(0, at));
      value = at < 0 ? "" : decodeURIComponent(part.slice(at + 1));
    } catch {
      return "malformed";
    }
    if (out.has(key)) return "malformed";
    out.set(key, value);
  }
  return out;
}

function utf8Bytes(value: string): number {
  let bytes = 0;
  for (let i = 0; i < value.length; i++) {
    const code = value.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff) {
      const next = value.charCodeAt(i + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return Infinity; // lone surrogate: not UTF-8
      bytes += 4;
      i++;
    } else if (code >= 0xdc00 && code <= 0xdfff) return Infinity;
    else bytes += 3;
  }
  return bytes;
}

function bounded(token: string | null): string | null {
  return token && utf8Bytes(token) <= CAPABILITY_TOKEN_MAX_BYTES ? token : null;
}

function hasSecret(params: Params): boolean {
  return params === "malformed" || [...params.keys()].some((key) => SECRET_KEYS.has(key));
}

/** The invitation fragment: a plain offer, or the proof-only link with its hints (plus optional `&gk=`). */
function inviteFromFragment(fragment: Map<string, string>): Pick<CapturedCapability, "token" | "invite" | "clientKey"> | null {
  if ([...fragment.keys()].some((key) => !INVITE_KEYS.has(key))) return null;
  const token = fragment.get("token") ?? null;
  const challengeId = fragment.get("challenge_id") ?? null;
  const rawMode = fragment.get("mode") ?? null;
  const gk = fragment.get("gk") ?? null;
  if (rawMode !== null && rawMode !== "create" && rawMode !== "existing") return null;
  if (challengeId !== null && !UUID.test(challengeId)) return null;
  if (gk !== null && !B64U.test(gk)) return null;
  const mode = rawMode as InviteProofHints["mode"];
  if (!token) return null;
  const extra = gk !== null ? { clientKey: gk } : {};
  if (challengeId !== null) return { token, invite: { challengeId, mode }, ...extra };
  return mode === null ? { token, ...extra } : null;
}

/** Pure. Returns null when the URL carries no capability (nothing to clear). */
export function captureCapability(input: { pathname: string; search: string; hash: string }): Capture | null {
  const fragment = parseParams(input.hash.replace(/^#/, ""));
  const query = parseParams(input.search.replace(/^\?/, ""));
  let purpose: CapabilityPurpose | null = BY_PATH.get(input.pathname.replace(/(.)\/$/, "$1")) ?? null;
  let retiredPath = false;
  for (const [pattern, retiredPurpose] of RETIRED_PATHS) {
    if (!pattern.test(input.pathname)) continue;
    purpose = retiredPurpose;
    retiredPath = true;
  }
  const secretInFragment = hasSecret(fragment);
  const secretInQuery = hasSecret(query);
  if (purpose === null) {
    if (!secretInFragment && !secretInQuery) return null;
    // A secret on a path no landing owns: clear it and request nothing.
    return { purpose: null, token: null, cleanPath: input.pathname };
  }
  const cleanPath = CAPABILITY_LANDINGS[purpose];
  if (!retiredPath && !secretInFragment && !secretInQuery) return null;
  const retired: RetiredCapability = { status: 410, code: "legacy_link_retired", purpose, cleanPath };
  // Prepare mode still mails `/reset?token=`: that one query form stays readable.
  if (purpose === "reset" && secretInQuery && !secretInFragment && !retiredPath) {
    const token = query !== "malformed" && query.size === 1 ? query.get("token") : undefined;
    return { purpose, token: token === undefined ? null : bounded(token), cleanPath, queryReset: true };
  }
  if (retiredPath || secretInQuery) return retired;
  if (fragment === "malformed") return { purpose, token: null, cleanPath };
  if (input.pathname.replace(/(.)\/$/, "$1") === "/signin-link") return retired;
  if (purpose === "invite") {
    if (RETIRED_INVITE_KEYS.some((key) => fragment.has(key))) return retired;
    const invite = inviteFromFragment(fragment);
    if (!invite) return { purpose, token: null, cleanPath };
    return { purpose, cleanPath, ...invite, token: bounded(invite.token) };
  }
  if ((purpose === "report" || purpose === "document") && fragment.has("k")) {
    if (fragment.size !== 2 || !fragment.has("token")) return { purpose, token: null, cleanPath };
    const k = fragment.get("k")!;
    const tok = bounded(fragment.get("token")!);
    if (!tok || !B64U.test(k)) return { purpose, token: null, cleanPath };
    return { purpose, token: tok, cleanPath, clientKey: k };
  }
  if (fragment.size !== 1 || !fragment.has("token")) return { purpose, token: null, cleanPath };
  return { purpose, token: bounded(fragment.get("token")!), cleanPath };
}

/** The account-rescue landing. Not a capability: nothing is opened, the
 *  token waits in memory for the one explicit press. */
export const RESCUE_LANDING = "/secure-account";

/** Pure. Null when the URL holds no secret for this landing; a rejected form still clears, with
 *  no token, and only `#token=` is accepted: rescue never had a query or path form. */
export function captureRescue(input: { pathname: string; search: string; hash: string }): { token: string | null } | null {
  if (input.pathname.replace(/(.)\/$/, "$1") !== RESCUE_LANDING) return null;
  const fragment = parseParams(input.hash.replace(/^#/, ""));
  const query = parseParams(input.search.replace(/^\?/, ""));
  if (!hasSecret(fragment) && !hasSecret(query)) return null;
  const sole = fragment !== "malformed" && fragment.size === 1 && !hasSecret(query) ? fragment.get("token") : null;
  return { token: bounded(sole ?? null) };
}

/** Capture, then synchronously replace the history entry with the tokenless landing. The
 *  previous history state is never carried over: it might hold an old return URL. */
export function captureAndClear(
  location: { pathname: string; search: string; hash: string },
  replace: (state: null, unused: string, url: string) => void,
): Capture | null {
  const captured = captureCapability(location);
  if (captured) replace(null, "", captured.cleanPath);
  return captured;
}

/** A capability route's single refusal for unknown/expired/revoked/consumed authority. */
export function isCapabilityUnavailable(error: unknown): boolean {
  const e = error as { status?: unknown; detail?: unknown } | null;
  return e?.status === 404 && (e.detail as { code?: unknown } | null)?.code === "capability_unavailable";
}
