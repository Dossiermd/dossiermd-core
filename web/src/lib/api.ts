import { measurementRequestBounds } from "@/lib/timeRange";
import { effectiveTimeZone, formatDateTime, setUserMeasurementPrefs } from "@/lib/utils";
import { archivePassphraseHeader } from "@/lib/archivePassphrase";
import { browserSession, BROWSER_BOUNDARY_EVENT } from "./browserSession";
import { ASSESSMENT_DRAFT_PREFIX } from "./assessmentDraft";
import { browserCredentials, BrowserSessionError, PASSWORD_NOT_CHANGED, type BrowserOwner, type SigninReservation } from "@dossiermd/shared/browserSession";
import { authResponseRetry, CHANGE_NOT_SAVED, DEVICE_CLOCK_WRONG, epochOutsideDeviceClock, REFRESH_SUPERSEDED, SECURITY_STORE_UNAVAILABLE, type AuthRetry } from "@/lib/authMessages";
import { markOffline, markOnline } from "@/lib/offlineState";
import { clearPrivateOmitted, notePrivateOmitted, privateKeyArrivals, PRIVATE_OMITTED_HEADER } from "@/lib/privateOmitted";
import { clientSignalHeaders, isClientUpgradeRequired, isVaultKeyEpochMismatch, SERVER_NEEDS_NEWER_APP, tnoModeOf, VAULT_KEY_EPOCH_CODE, VAULT_KEYS_CHANGED } from "@/lib/clientSignal";
import { markUpgradeRequired } from "@/lib/clientUpgrade";
import { FORM_WRITE_TIMEOUT_MS, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { isVerificationSent, normalizeCode } from "@/lib/emailVerification";
import { scanErrorMessage } from "@/lib/fileScan";
import { policyDeniedMessage } from "@/lib/targetPolicy";
import { reportRetryDelaySeconds, retryAfterHeaderSeconds } from "@/lib/reportAvailability";
import { foregroundRetry, type ForegroundRetry } from "@/lib/foregroundAdmission";
import { quotaRefusalText } from "@/lib/quotaMessages";
import { clear as clearPendingUploads } from "@/lib/pendingUploads";
import { sanitizeRequestId } from "@/lib/readFailure";
import { dropCapability, type CapabilityHandle } from "@/bootstrap/capability";
import { clinicalTextError } from "@/lib/clinicalText";
import type { OwnerProof } from "@/lib/ownerAdmission";
import {
  OPAQUE_SESSION_KEY,
  SERVER_KEYS_UNVERIFIED_MESSAGE,
  SERVER_KEY_MISMATCH_MESSAGE,
  SERVER_KEY_NOT_CONFIRMED_MESSAGE,
  VAULT_LOCKED_EVENT,
  VAULT_RELOAD_SESSION_KEY,
  VAULT_UNLOCK_FAILED_MESSAGE,
  buildOpaqueRegistrationFinish,
  cacheVaultEpoch,
  cacheVaultEpochFromHeader,
  canSealVaultGrantSync,
  decryptClientJournalText,
  ensureServerKeysPinned,
  familyIdFromApiPath,
  finishOpaqueLoginClient,
  hasVaultBundle,
  holdForVaultOpening,
  heldKeyEpoch,
  holdsPasswordNeverSentEvidence,
  journalKeyLockedError,
  markOpaqueSession,
  mustSealOwnJournal,
  parseSignedEpoch,
  prepareOpaqueRegistration,
  prepareVaultRequestHeaders,
  requireClientJournalCiphertext,
  resealStaleRecoveryCopies,
  restoreVaultCustodyFromReloadShare,
  startOpaqueLoginClient,
  stashPendingTwofaMuk,
  storeJournalKey,
  storeVaultBundles,
  unlockFromVaultKeys,
  markDemoSession,
  updateVaultClockSkew,
  sealNewFamilyKeys,
  vaultClockSkewSec,
  wipeVaultBundle,
  withPendingTwofaMuk,
} from "./vaultCustody";
import type { SignedGrantEpochWire, VaultKeyBundle } from "./tnoCrypto";
import type { EpisodeItem } from "@/lib/episodes";
import { HISTORY_PAGE_LIMIT, type HistoryPage, type HistoryPageRequest } from "@/lib/historyPage";
import type { CatalogueAnswer } from "@/lib/useCatalogueSearch";
import type { NewbornLogItem } from "@/lib/newborn";
import type { TreatmentCycleItem } from "@/lib/treatment";
import type {
  ConditionPackCatalog,
  DailyCheckin,
  DailyCheckinCreate,
  OrthostaticSummary,
  StandTest,
  StandTestCreate,
  TriggerAnalysis,
} from "@/lib/triggers";
import type { Schemas } from "@/lib/schema";
import type { RecordCreateBody } from "@/lib/records";
import type {
  Hub,
  HubCreate,
  HubData,
  HubDataRequest,
  HubSeries,
  HubSharePreview,
  HubSummary,
  HubTemplate,
  HubUpdate,
} from "@/lib/hubTypes";

import { JOURNAL_UNREADABLE_COPY, type JournalVisibility } from "@/lib/journal";
import type { DoseSchedule } from "@/lib/doseSchedule";
import type {
  AssistantCitation,
  AssistantThreadDetail,
  AssistantThreadSummary,
  AuditEntry,
  CalendarEvent,
  Connection,
  ConnectedTree,
  DocumentCollection,
  DocumentCollectionDetail,
  DocumentExtract,
  LabExtract,
  DocumentMeta,
  DocumentType,
  ExportJob,
  FamilyHistoryEntry,
  HereditaryRiskItem,
  FoodCatalogItem,
  FoodEntry,
  HealthSource,
  ImportPreview,
  ImportRun,
  ImportRunList,
  Integration,
  Invitation,
  JournalEntry,
  InvitationLookup,
  ConditionCatalogOut,
  MeasurementImportResult,
  LabCatalog,
  LabPanel,
  LabTrendPoint,
  TravelCatalog,
  LinkCandidate,
  Me,
  UnitUsage,
  Measurement,
  MeasurementIndex,
  MeasurementDailyResponse,
  MeasurementOutlier,
  MetricBounds,
  SeriesSummary,
  MetricRange,
  MetricRangeFavorite,
  MetricRangeUpsert,
  DoseLog,
  DoseLogCreate,
  Assessment,
  AssessmentCreate,
  QuestionnaireCatalog,
  MeasurementAnnotation,
  MeasurementAnnotationCreate,
  Member,
  MedicalRecord,
  MemberLink,
  Membership,
  MealPreset,
  NutritionGoal,
  ExerciseCatalogItem,
  RoutePoint,
  WeightGoal,
  WorkoutSession,
  WorkoutGoal,
  WorkoutRoutine,
  WorkoutPlan,
  WorkoutPlanCreate,
  SleepEntry,
  SocialHistory,
  CycleLog,
  CyclePreference,
  Immunization,
  Pregnancy,
  PregnancyLog,
  RegisterResponse,
  Relationship,
  SearchResults,
  ShareLink,
  ShareLinkMeta,
  CaregiverOverview,
  ReminderNotification,
  Report,
  ReportCadence,
  ReportSchedule,
  ReportSection,
  ReportShareLink,
  ReportPreview,
  ReportPreviewRequest,
  ReportShareMeta,
  ReportTemplate,
  SharingPolicy,
  Supplement,
  SupplementFrequency,
  SupplementIntake,
  SupplementCatalogItem,
  TokenPair,
  TreeResponse,
  Unit,
  UnitCreated,
  FoodEstimate,
  FoodEstimateStatus,
  MealPhoto,
} from "./types";

export const MALWARE_DETECTED_MESSAGE = "This file failed a malware scan and was not saved.";
export const MALWARE_SCANNER_UNAVAILABLE_MESSAGE = "Couldn't scan the file for malware — please try again shortly.";

const BASE = import.meta.env.VITE_API_URL ?? "/api";
// Exported for pages that link to API-served pages (e.g. the Developer page's
// development-only API reference, via apiReferenceUrl).
export const API_BASE = BASE;

/** Refusal for a request path that would resolve to a different endpoint. */
export const UNSAFE_API_PATH = "Refused to send a request to an unsafe API path.";

/**
 * One API path segment, from an id. Every id interpolated into a request path in this file goes
 * through it. React Router hands a page `%2F` in a route param back as
 * `/`, so a crafted `/documents/..%2Fmembers%2F<id>` link turned the document page's Delete into
 * `DELETE /families/{fid}/members/<id>`. Encoding keeps `/`, `?`, `#` and `\` inside the one
 * segment. An id that IS `.` or `..` passes through unchanged (encoding cannot help: the URL
 * parser resolves `%2e` too) and `request` refuses it through `assertSafeApiPath`.
 */
export function seg(id: string | number): string {
  return encodeURIComponent(String(id));
}

/** The one refusal behind `seg`, run by `request` before anything is sent: a request path may
 *  hold no dot segment (`.`, `..`, or their `%2e` spellings) and no backslash, which the URL
 *  parser would resolve to another endpoint. */
export function assertSafeApiPath(path: string): void {
  const end = path.search(/[?#]/);
  const pathname = end < 0 ? path : path.slice(0, end);
  if (pathname.includes("\\") || pathname.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part))) {
    throw new Error(UNSAFE_API_PATH);
  }
}

// The per-install device id (backend app/models/device.py): random, minted once, and
// stored under its OWN key — deliberately NOT among [LOCAL_PHI_KEYS], because a session end
// clears those, and a reset id would make every re-login look like a new
// device (alert fatigue). Sent as X-Device-Id on every call; the backend reads it only
// at token issuance to recognise this install and power the devices list.
const DEVICE_KEY = "mm-device-id";

/** The in-progress live-workout draft (written/read by `components/LiveWorkoutShell`). The key
 *  lives HERE because ending a session has to know about it — see
 *  [LOCAL_PHI_KEYS]. */
export const WORKOUT_DRAFT_KEY = "dm.workout.draft";

/** Broadcast on `window` whenever [clearLocalPHI] runs, so an editor that is still MOUNTED drops
 *  its in-memory copy too. A sign-out unmounts the editors, but a request-level 401 does not —
 *  nothing nulls `user` there — and the next keystroke would write the draft straight back to
 *  disk. The name lives here, next to the keys, so the seam has ONE definition. */
export const LOCAL_PHI_CLEARED_EVENT = "dm-local-phi-cleared";

/** Broadcast on `window` when [clearTokens] ends a session that existed — separate from
 *  [LOCAL_PHI_CLEARED_EVENT], which fires on every PHI clear including a sign-IN. A request-level
 *  rejection clears the tokens but nothing else, so without this the app kept `user` set and
 *  looked signed in while every save failed with "missing bearer token", losing what was typed.
 *  `detail` is true when a workout in progress was among the data just cleared. */
export const SESSION_ENDED_EVENT = "dm-session-ended";

/** Non-sensitive, process-local identity for the browser session. It advances only when a
 * session starts or ends, including a token change observed from another tab. Routine access
 * token refreshes deliberately keep the same epoch. */
export function sessionIdentity(): number {
  return browserSession.identity();
}

/** Device-local keys holding DECRYPTED user content — medical data, free text, family/member
 *  ids — as opposed to display preferences. Every one of them is dropped when a session ends —
 *  and when one begins (see [clearLocalPHI]): a sign-out that leaves an unfinished workout in
 *  plaintext
 *  `localStorage` hands it to the next person on a shared browser, and any XSS on the origin
 *  reads it without needing a token. Preference keys (`mm-theme`, `mm-accent`,
 *  `mm-high-contrast`, `mm-device-id`, …) deliberately survive — they carry no user content,
 *  and a reset device id would make every re-login look like a new device (alert fatigue).
 *
 *  ADD A KEY HERE whenever a feature persists user content locally — that is the whole point of
 *  keeping one list instead of a `removeItem` per feature. */
// `mm_share_recipients` (lib/shareRecipients.ts): the addresses this account last shared with.
// `mm-active-unit` (providers/UnitProvider.tsx): the family id last selected on this browser.
const LOCAL_PHI_KEYS: string[] = [WORKOUT_DRAFT_KEY, "mm_share_recipients", VAULT_RELOAD_SESSION_KEY, OPAQUE_SESSION_KEY, "mm-active-unit"];

/** The same rule for keys whose SUFFIX varies, matched by prefix: the journal editor's
 *  unsaved-draft rescue writes one `journal-draft:<userId>:<memberId>:<date>` per login, person and day
 *  (`lib/journal.ts` `draftKey`), each holding the diary prose, the mood score, the factor tags
 *  and the linked condition record ids. */
// `mm-regimen-overlay:` (lib/prefs.ts REGIMEN_OVERLAY_PREFIX) keys carry a person id and a charted
// lab or custom series name.
// `dm:outward:approval-seq:` (lib/outwardFlows.ts APPROVAL_SEQ_PREFIX) keys carry a user id and an
// emergency grant id; `dm:outward:key-epoch:` (KEY_EPOCH_PREFIX) the same pair.
// `mm-active-member:` (providers/ActiveMemberProvider.tsx) keys pair a family id with a person id.
const LOCAL_PHI_PREFIXES = [
  "journal-draft:",
  `${ASSESSMENT_DRAFT_PREFIX}:`,
  "mm-regimen-overlay:",
  "dm:outward:approval-seq:",
  "dm:outward:key-epoch:",
  "mm-active-member:",
];

export function deviceId(): string {
  try {
    let id = localStorage.getItem(DEVICE_KEY);
    if (!id || !/^[A-Za-z0-9_-]{8,64}$/.test(id)) {
      id = crypto.randomUUID();
      localStorage.setItem(DEVICE_KEY, id);
    }
    return id;
  } catch {
    return ""; // no storage (rare) — the backend treats absence as an unrecognised device
  }
}

export class ApiError extends Error {
  /** A sign-in reservation may advance the owner before a valid admission refusal. */
  authAttemptEpoch?: number;
  /** Set only for an exact JSON foreground admission 503 (busy/unavailable lane). */
  foregroundRetry?: ForegroundRetry;
  /** When DossierMD answered, by the server's own clock (its `Date` header). */
  serverTimeMs?: number;
  constructor(
    public status: number,
    message: string,
    /** The raw `detail` when the server sent a structured one — machine fields the caller
     *  can act on (e.g. the entry_id a duplicate-night 409 points at). */
    public detail?: unknown,
    /** True when the response that produced this error carried a JSON content type:
     *  DossierMD's own answer, rather than a proxy or portal page. False by default for
     *  errors built without a response, so callers fail closed. */
    public isApiResponse = false,
    public requestId?: string,
    public retryAfterSeconds?: number,
    public retryDeadlineEpochSeconds?: number,
  ) {
    super(message);
  }
}

/** The server was never reached — no network, DNS failure, or the request timed out. Distinct
 *  from [ApiError] on purpose: an answer we didn't like is not the same as no answer, and only
 *  the former may end a session (see [isSessionRejected]). */
export class NetworkError extends Error {
  readonly networkFailure = true;
  constructor(message = "Can't reach DossierMD. You may be offline.") {
    super(message);
  }
}

/** The person declined the sharing proof. Nothing was sent, so it is a definite refusal (a 428
 *  that stays an `ApiError`, never `isApiResponse`): every form shows its message and keeps what
 *  was typed. */
export class SharingProofDeclined extends ApiError {
  constructor(message: string) { super(428, message); }
}

/** A refresh admission refusal is unreachable, never a verdict on the stored session. */
export class RefreshDeferredError extends NetworkError {
  constructor(public retry: AuthRetry) { super(); }
}

/** How long a normal API call may run before we give up and call it unreachable. Without this
 *  a network that accepts connections and never answers holds the UI open indefinitely — the
 *  browser's own fetch has no timeout at all, so nothing would ever raise the offline banner.
 *  Sized with headroom for the server-side decryption a big unit's read can involve. */
export const REQUEST_TIMEOUT_MS = 30_000;

/** Uploads, binary downloads, and the calls that do real work server-side (LLM answers, document
 *  re-parses, the report feed, trigger analysis). Applied automatically to FormData bodies and
 *  raw responses; anything else that legitimately runs long passes `timeoutMs` explicitly. */
export const LONG_REQUEST_TIMEOUT_MS = 5 * 60_000;

/**
 * True only when the SERVER said this session is no longer valid (HTTP 401/403).
 *
 * Everything else — no network, a timeout, a 5xx, a captive portal answering HTML — means "we
 * couldn't reach DossierMD right now" and must NEVER clear the session. Twin of Android
 * `OfflinePolicy.isSessionRejected` / iOS `OfflinePolicy.isSessionRejected`.
 */
export function isSessionRejected(e: unknown): boolean {
  return e instanceof ApiError && e.isApiResponse && (e.status === 401 || e.status === 403);
}

/** True when this failure means "we could not ask DossierMD". On web every such failure is a
 *  [NetworkError] by construction ([isUnreachableResponse] is applied before an [ApiError] is
 *  ever built). Twin of Android/iOS `OfflinePolicy.isUnreachable`, with one deliberate
 *  difference: a JSON 5xx stays an [ApiError] here, because the backend's deliberate JSON 503s
 *  ("transcription not configured", "malware scanner unavailable", …) are answers this client
 *  branches on, not outages. */
export function isUnreachable(e: unknown): boolean {
  return e instanceof NetworkError;
}

/** Whether a response came from DossierMD itself. Our API (FastAPI) answers everything — errors
 *  included — as JSON; a captive portal's sign-in page, a CDN/WAF block page, a reverse-proxy auth
 *  gate and a load balancer's bare 502 do not. Read defensively: a stand-in `Response` may carry
 *  no headers at all. Twin of Android `OfflinePolicy.isApiRejection`'s content-type check. */
function isApiResponse(res: Response): boolean {
  return (res.headers?.get?.("content-type") ?? "").toLowerCase().includes("json");
}

/** A 5xx or 401/403 that did NOT come from DossierMD: "we couldn't ask", never "the answer was
 *  no". A hotel portal's HTML 403 used to clear the session (and the drafts with it) exactly as a
 *  real rejection would, and a proxy's 502 during a server restart surfaced as a server error with
 *  no offline banner. */
function isUnreachableResponse(res: Response): boolean {
  return !isApiResponse(res) && (res.status >= 500 || res.status === 401 || res.status === 403);
}

/** Raise the banner and fail the call as unreachable, for a response [isUnreachableResponse]
 *  matched. A 5xx says the server behind the proxy is down or restarting, so say that. */
function unreachable(res: Response): NetworkError {
  markOffline();
  return res.status >= 500 ? new NetworkError("DossierMD isn't responding right now") : new NetworkError();
}

/** Identity fences live in the coordinator, so drafts and requests share one owner. */
export const sessionEpoch = () => browserSession.identity();
type SessionOwner = BrowserOwner | null;
const currentOwner = () => browserSession.snapshot();

function clearLocalPHIForSessionBoundary(event: Event) {
  clearPendingUploads();
  clearPrivateOmitted();
  // The previous account's measurement display units go too, before the next /me installs its own.
  setUserMeasurementPrefs(null, null);
  let workoutCleared = false;
  for (const name of ["localStorage", "sessionStorage"] as const) {
    try {
      const storage = window[name];
      const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i)).filter(
        (k): k is string => k !== null && (LOCAL_PHI_KEYS.includes(k) || LOCAL_PHI_PREFIXES.some((p) => k.startsWith(p))),
      );
      workoutCleared ||= keys.includes(WORKOUT_DRAFT_KEY);
      for (const key of keys) { try { storage.removeItem(key); } catch { /* mounted cleanup still runs */ } }
    } catch { /* blocked storage must not bypass mounted cleanup */ }
  }
  window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT));
  if ((event as CustomEvent<boolean>).detail) {
    // A sign-in in place keeps an opened link (gift, invite); ending the session drops it.
    dropCapability();
    window.dispatchEvent(new CustomEvent(SESSION_ENDED_EVENT, { detail: workoutCleared }));
  }
}
window.addEventListener(BROWSER_BOUNDARY_EVENT, clearLocalPHIForSessionBoundary);
if (browserSession.state() === "capability_blocked") clearLocalPHIForSessionBoundary(new Event(BROWSER_BOUNDARY_EVENT));
export function clearLocalPHI() { browserSession.end(); }
export function clearTokens() { browserSession.end(); }
function clearTokensIfCurrent(access: string | undefined) {
  // While a password change has no known outcome, a 401 may only mean that it went through: the
  // refresh that asks about it decides whether the session ends.
  if (access !== undefined && browserSession.snapshot()?.access_token === access && !browserSession.changePending()) browserSession.end();
}
export function hasSession(): boolean {
  return browserSession.snapshot() !== null || ["checking", "unverified"].includes(browserSession.state());
}
export const bootstrapSession = () => browserSession.bootstrap();

/**
 * URL for the SSE event stream. EventSource can't set headers, so the credential rides the
 * query string (and may land in proxy logs) — so we do NOT put the full access token there.
 * Instead we mint a one-use opaque ticket via `POST /events/ticket` (bearer header) and pass it
 * as `?ticket=`. The server keeps only its hash and admits it once within 60 s, so
 * every connection — every reconnect — mints a new one; nothing here stores it.
 * Twins: Android `data/RealtimeClient.kt`, iOS `Data/RealtimeClient.swift`.
 *
 * Returns null ONLY when there is no session to stream for — signed out, or the server rejected
 * it. Anything else throws (a [NetworkError] when DossierMD can't be reached) so the caller
 * retries: this used to be a bare `fetch` with no deadline, and a proxy's 502 during a restart
 * came back as null, which the caller reads as "stop" — the stream never reconnected.
 * The caller's [signal] (the bridge leaving the page) rejects with the abort as-is.
 */
export async function mintEventStreamUrl(signal?: AbortSignal): Promise<string | null> {
  if (!hasSession()) return null;
  try {
    const { ticket } = await request<Schemas["SSETicket"]>("/events/ticket", {
      method: "POST",
      read: true,
      signal,
    });
    return `${BASE}/events?ticket=${encodeURIComponent(ticket)}`;
  } catch (e) {
    if (isSessionRejected(e)) return null;
    throw e;
  }
}

// TWIN: Android AssistantScreen.kt / iOS AssistantScreen.swift. A conversation refusal is local;
// only its machine code distinguishes a mid-stream refusal from a transient provider error.
export const ASSISTANT_UNAVAILABLE_MESSAGE = "This conversation is no longer available. Start a new conversation.";
export function assistantConversationUnavailable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  const code = (error.detail as { code?: string } | undefined)?.code;
  return error.status === 404 ||
    (error.status === 409 && code === "conversation_history_unavailable") ||
    code === "conversation_unavailable";
}

export interface AssistantStreamBody {
  question: string;
  thread_id?: string;
  member_id?: string | null;
  history?: { role: string; content: string }[];
}
export interface AssistantStreamResult {
  thread_id: string;
  citations: { source: string; kind: string; source_id: string }[];
}

/**
 * Stream an assistant answer over `POST /assistant/chat/stream`. EventSource can't POST, so
 * this uses `fetch` + a ReadableStream reader and parses the SSE `data:` frames itself.
 * `onToken` fires per delta; the promise resolves with the persisted thread id + citations.
 * Refreshes the token once on a 401, mirroring `request`, and follows the same rules: only a
 * rejection from DossierMD itself ends the session, and everything that means "couldn't ask" is a
 * [NetworkError]. The caller's `signal` (its Stop) rejects with the abort as-is, never as an outage.
 */
export async function assistantChatStream(
  familyId: string,
  body: AssistantStreamBody,
  onToken: (text: string) => void,
  signal?: AbortSignal,
): Promise<AssistantStreamResult> {
  // One controller for our deadlines AND the caller's Stop (a plain AbortController, not
  // `AbortSignal.any`, which is newer than the ES2021 target). The headers must arrive within the
  // ordinary deadline and the whole answer within the long one: this stream had no deadline at
  // all, so a connection that went quiet mid-answer held "thinking…" open forever.
  const ctrl = new AbortController();
  const stop = () => ctrl.abort();
  if (signal?.aborted) ctrl.abort();
  else signal?.addEventListener("abort", stop, { once: true });
  const bodyDeadline = setTimeout(stop, LONG_REQUEST_TIMEOUT_MS);
  // A rejection that is not the caller's own Stop is a transport failure or our deadline.
  const lostConnection = (e: unknown): unknown => {
    if (signal?.aborted) return e;
    markOffline();
    return new NetworkError();
  };

  // The session the latest send carried: a 401 may only refresh or end that one.
  let sent: SessionOwner = null;
  const send = async (
    familyIdOverride?: string,
    grantOpts?: { includePrivate?: boolean; includeBlindSeeds?: boolean },
  ): Promise<Response> => {
    const tokens = browserSession.snapshot();
    sent = tokens;
    const headersDeadline = setTimeout(stop, REQUEST_TIMEOUT_MS);
    let res: Response;
    try {
      const streamPath = `/families/${seg(familyId)}/assistant/chat/stream`;
      assertSafeApiPath(streamPath);
      const vaultHeaders =
        tokens?.access_token && canSealVaultGrantSync(streamPath, familyIdOverride)
          ? await prepareVaultRequestHeaders({
              path: streamPath,
              method: "POST",
              bearerToken: tokens.access_token,
              familyIdOverride,
              includePrivate: grantOpts?.includePrivate,
              includeBlindSeeds: grantOpts?.includeBlindSeeds,
            })
          : {};
      res = await fetch(`${BASE}${streamPath}`, {
        method: "POST",
        headers: {
          ...clientSignalHeaders(),
          "content-type": "application/json",
          ...(tokens ? { authorization: `Bearer ${tokens.access_token}` } : {}),
          ...vaultHeaders,
        },
        body: JSON.stringify(body),
        signal: ctrl.signal,
      });
    } catch (e) {
      throw lostConnection(e);
    } finally {
      clearTimeout(headersDeadline);
    }
    if (isUnreachableResponse(res)) throw unreachable(res);
    if (isApiResponse(res)) updateVaultClockSkew(res.headers?.get?.("Date"));
    const epochHdr = res.headers?.get?.("X-Vault-Epoch");
    if (epochHdr) await cacheVaultEpochFromHeader(epochHdr, res.headers?.get?.("Date"));
    if (sent && (sent as BrowserOwner).identity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
    markOnline();
    return res;
  };

  try {
    let res = await send();
    if (res.status === 401) {
      const outcome = await refresh(sent);
      if (outcome === "ok") res = await send();
      // "offline" is the refresh never reaching DossierMD: the session is untouched. Clearing it
      // here (as this did) also wiped the workout and journal drafts.
      else if (outcome === "offline") throw new NetworkError();
      else if (outcome === "superseded") throw new NetworkError(SESSION_CHANGED);
    }
    // Same bounded, server-directed escalation as `request` (see `escalatedGrantScope`).
    const answered: string[] = [];
    let scope: ReturnType<typeof escalatedGrantScope> = { _grantIncludePrivate: false, _grantIncludeBlindSeeds: false };
    while (res.status === 428 && isApiResponse(res)) {
      const errorIdentity = sessionIdentity();
      const err428 = await responseError(res);
      if (errorIdentity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
      const dObj =
        err428.detail && typeof err428.detail === "object"
          ? (err428.detail as Record<string, unknown>)
          : null;
      const nextEpoch = parseSignedEpoch(dObj?.vault_epoch);
      if (nextEpoch) await cacheVaultEpoch(nextEpoch, res.headers?.get?.("Date"));
      const detailFamilyId =
        typeof dObj?.family_id === "string" && dObj.family_id.trim()
          ? dObj.family_id.trim().toLowerCase()
          : null;
      if (detailFamilyId && detailFamilyId !== familyId.toLowerCase()) {
        throw new ApiError(
          428,
          "Server requested vault keys for a different family than the one addressed by this request.",
          dObj,
          true,
        );
      }
      const code = typeof dObj?.code === "string" ? dObj.code : null;
      if (!code || answered.includes(code) || !(await grantRetryCode(code, familyId, dObj))) {
        if ((code === "vault_locked" || code === VAULT_KEY_EPOCH_CODE) && typeof window !== "undefined") {
          window.dispatchEvent(new CustomEvent(VAULT_LOCKED_EVENT, { detail: dObj }));
        }
        throw err428;
      }
      answered.push(code);
      scope = escalatedGrantScope(scope._grantIncludePrivate, scope._grantIncludeBlindSeeds, code);
      res = await send(undefined, {
        includePrivate: scope._grantIncludePrivate,
        includeBlindSeeds: scope._grantIncludeBlindSeeds,
      });
    }
    if (!res.ok || !res.body) {
      if (res.status === 401) clearTokensIfCurrent((sent as SessionOwner)?.access_token);
      const errorIdentity = sessionIdentity();
      const error = await responseError(res);
      if (errorIdentity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
      throw error;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let result: AssistantStreamResult | null = null;

    const handleEvent = (block: string) => {
      if (sent && (sent as BrowserOwner).identity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
      const line = block.split("\n").find((l) => l.startsWith("data:"));
      if (!line) return;
      let ev: { type?: string; text?: string; message?: string; code?: string } & Partial<AssistantStreamResult>;
      try {
        ev = JSON.parse(line.slice(5).trim());
      } catch {
        return;
      }
      if (ev.type === "token" && ev.text) onToken(ev.text);
      else if (ev.type === "done") result = { thread_id: ev.thread_id!, citations: ev.citations ?? [] };
      else if (ev.type === "error") throw new ApiError(500, ev.message ?? "stream error", ev.code ? { code: ev.code } : undefined);
    };

    for (;;) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch (e) {
        throw lostConnection(e);
      }
      if (sent && (sent as BrowserOwner).identity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let idx: number;
      while ((idx = buffer.indexOf("\n\n")) !== -1) {
        handleEvent(buffer.slice(0, idx));
        buffer = buffer.slice(idx + 2);
      }
    }
    if (buffer.trim()) handleEvent(buffer);
    if (!result) throw new ApiError(500, "stream ended without a result");
    return result;
  } finally {
    clearTimeout(bodyDeadline);
    signal?.removeEventListener("abort", stop);
  }
}

/** What a refresh attempt means for the session — the same tri-state the mobile clients use
 *  (`DossierMDRepository.RefreshOutcome`), because "we couldn't ask" and "the answer was no"
 *  must not collapse into one branch. Plus "superseded": the session the refresh was for was
 *  replaced by a new sign-in while it was on the wire, so its answer is about nobody. */
type RefreshOutcome = "ok" | "offline" | "rejected" | "superseded";

/** The message for a call whose session was replaced mid-flight ([RefreshOutcome] "superseded"). */
const SESSION_CHANGED = "Your session changed. Try again.";

const refreshErrors = new WeakMap<BrowserSessionError, RefreshDeferredError>();
async function refresh(owner: SessionOwner = currentOwner()): Promise<RefreshOutcome> {
  const result = await browserSession.refresh(owner);
  if (result === "unreachable") {
    markOffline();
    const failure = browserSession.refreshFailure(owner);
    if (failure?.retry) {
      let error = refreshErrors.get(failure);
      if (!error) { error = new RefreshDeferredError(failure.retry); refreshErrors.set(failure, error); }
      throw error;
    }
    return "offline";
  }
  if (result === "ok") markOnline();
  return result;
}

/** The client signal (kind, version, capabilities: build constants, ADR-0062) plus the install
 *  identity header, on every call (the backend reads the install id only at token issuance —
 *  login/refresh/register — to recognise this install). */
function clientHeaders(): Record<string, string> {
  const headers = clientSignalHeaders();
  const did = deviceId();
  if (did) headers["x-device-id"] = did;
  return headers;
}

/** Refresh the access token on demand. No production caller since the event stream re-mints
 *  through request()'s single-flight refresh; kept for offline.test.ts. */
export const refreshSession = async (): Promise<boolean> => (await refresh()) === "ok";

interface RequestOptions {
  method?: string;
  body?: unknown;
  browserReservation?: SigninReservation;
  browserSignal?: AbortSignal;
  /** A sign-up whose recovery phrase this browser made: the session it issues waits for the
   *  phrase to be acknowledged, as one whose phrase the server sent does. */
  recoveryCode?: string;
  auth?: boolean;
  retry?: boolean;
  raw?: boolean; // return the raw Response (for binary downloads)
  headers?: Record<string, string>; // extra headers (e.g. a share-link password)
  /** Override the fetch deadline (defaults to REQUEST_TIMEOUT_MS, or the long budget for
   *  uploads/downloads). */
  timeoutMs?: number;
  /** The caller's cancellation (e.g. a TanStack Query `signal`), combined with the deadline. A
   *  cancelled call rejects with its abort as-is — it is not an outage and raises no banner. */
  signal?: AbortSignal;
  /** A non-GET that leaves nothing to check when it times out: a sign-in (no tokens are stored
   *  until it answers) or a POST that only reads. Its deadline says "can't reach", not the
   *  unconfirmed-write copy. */
  read?: boolean;
  /** Called with the response headers of a successful JSON answer, after its body parsed and
   *  the session checks passed (history pages' `X-Next-Cursor`, the catalogue's
   *  `X-Catalogue-Scope`). Capture into a local; never publish state from inside it. */
  responseHeaders?: (headers: Headers) => void;
  /** Internal: the HTTP 428 vault codes this request has already been re-sent for. Each code is
   *  answered at most once, so the re-sends are bounded and never loop. */
  _grantAnswered?: string[];
  /** Internal grant flag: attach `dk_private` (`flags & 0x01`); set only by the server's 428. */
  _grantIncludePrivate?: boolean;
  /** Internal grant flag: attach the ingest seed (`flags & 0x02`); set only by the server's 428. */
  _grantIncludeBlindSeeds?: boolean;
  /** The family whose keys the request needs, where its path names none: a new API key or AI
   *  assistant connection wraps them. TWIN: Android `NamesFamily` ↔ iOS `keysOf`. */
  familyIdOverride?: string;
}

/** Options for a create that may be retried after a lost response (see `lib/idempotency.ts`). */
export interface CreateOptions {
  /** Sent as `Idempotency-Key`. Pass the SAME key on every retry of one intent, so a retry after
   *  a lost response replays the first write instead of adding a second row. */
  idempotencyKey?: string;
  /** Sent as `X-Step-Up-Token`: the sharing receipt `withSharingAuth` hands its sender. */
  stepUp?: string;
}

/** API-key expiry badges and the sign-out note share this rule. Twin: native isApiTokenExpired. */
export function isApiTokenExpired(token: Schemas["ApiTokenOut"]): boolean {
  return token.expires_at != null && new Date(token.expires_at).getTime() <= Date.now();
}

function idempotencyHeader(opts?: CreateOptions): Record<string, string> | undefined {
  if (!opts?.idempotencyKey && !opts?.stepUp) return undefined;
  return { ...(opts.idempotencyKey ? { "idempotency-key": opts.idempotencyKey } : {}),
    ...(opts.stepUp ? { "X-Step-Up-Token": opts.stepUp } : {}) };
}

// TWIN: Android FoodBatchCreateResult / iOS ApiModelsNutrition.swift.
function foodBatchResult(value: unknown, memberId: unknown): Schemas["FoodEntryOut"][] | Schemas["FoodEntryBatchReplayOut"] {
  const object = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);
  const nonblank = (v: unknown): v is string => typeof v === "string" && v.trim().length > 0;
  if (nonblank(memberId) && Array.isArray(value) && value.length > 0 && value.every((row) =>
    object(row) && nonblank(row.id) && row.member_id === memberId &&
    ["logged_on", "meal", "name"].every((key) => typeof row[key] === "string") &&
    object(row.nutrients) && Object.values(row.nutrients).every((n) => typeof n === "number" && Number.isFinite(n)) &&
    (row.quantity === undefined || (typeof row.quantity === "number" && Number.isFinite(row.quantity))) &&
    (row.serving_unit === undefined || typeof row.serving_unit === "string") &&
    (row.source === undefined || typeof row.source === "string") &&
    (row.confidence == null || (typeof row.confidence === "number" && Number.isFinite(row.confidence))) &&
    ["brand", "meal_photo_id"].every((key) => row[key] == null || typeof row[key] === "string")
  )) return value as Schemas["FoodEntryOut"][];
  if (object(value) && nonblank(value.id) && value.id === memberId && value.idempotent_replay === true)
    return { id: value.id, idempotent_replay: true };
  throw new NetworkError(UNCONFIRMED_WRITE_MESSAGE);
}

/** The deadline, combined with the caller's own cancellation when there is one — through an
 *  AbortController, because `AbortSignal.any` is newer than the ES2021 target. */
function deadlineSignal(timeoutMs: number, caller?: AbortSignal): AbortSignal {
  const deadline = AbortSignal.timeout(timeoutMs);
  if (!caller) return deadline;
  const ctrl = new AbortController();
  const abort = () => ctrl.abort();
  if (caller.aborted || deadline.aborted) ctrl.abort();
  caller.addEventListener("abort", abort, { once: true });
  deadline.addEventListener("abort", abort, { once: true });
  return ctrl.signal;
}

/** A downloaded body. The deadline covers the body stream too, so a download cut off mid-way
 *  rejects HERE (a DOMException/TypeError), not at fetch() — the same "couldn't reach", which
 *  otherwise escaped raw and never raised the offline banner. */
const responseOwners = new WeakMap<Response, number>();
async function readBlob(res: Response, signal?: AbortSignal): Promise<Blob> {
  try {
    const blob = await res.blob();
    const owner = responseOwners.get(res);
    if (owner !== undefined && owner !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
    return blob;
  } catch (e) {
    // A caller's cancellation is not an outage (the RequestOptions `signal` contract).
    if (signal?.aborted) throw e;
    markOffline();
    throw new NetworkError();
  }
}

/** Create/update body for a supplement. The timing is a chosen time-of-day label (or
 *  null = unset); `reminder_times` is a list of "HH:MM" clock-times — on PATCH it
 *  REPLACES all reminders ([] clears them). The old single `reminder` field is gone. */
export interface SupplementWriteBody {
  member_id?: string;
  kind?: string; // "supplement" | "medication"
  name?: string;
  brand?: string | null;
  // Medication-specific (encrypted in the payload).
  route?: string | null;
  prescriber?: string | null;
  dose?: number | null;
  dose_unit?: string | null;
  form?: string | null;
  // When it is taken — the source of truth. When present the server ignores `frequency` and
  // `reminder_times` in the same request; send it through `normalizeForSave` (lib/doseSchedule).
  schedule?: DoseSchedule;
  // LEGACY (pre-schedule clients): the server derives a schedule from these only when
  // `schedule` is absent. New code sends `schedule` instead.
  frequency?: SupplementFrequency;
  timing?: string | null;
  // Food-relationship label ("with_food", "empty_stomach", …) or null = no preference.
  intake_timing?: string | null;
  // Optional product / source URL.
  source_url?: string | null;
  // LEGACY — see `frequency` above.
  reminder_times?: string[];
  reminder_days_before?: number;
  notes?: string | null;
  // Optional storage instructions ("Keep refrigerated", …).
  storage?: string | null;
  // Supply tracking settings; null turns tracking off, absent leaves it unchanged. `on_hand` is
  // sent only when the person changed the number (components/SupplyFields.tsx supplyBody).
  supply?: Schemas["SupplyIn"] | null;
  // Optional nutrient contributions per dose-day (nutrient key -> amount).
  nutrients?: Record<string, number>;
  // Structured identity: ingredient class + FDA UNII code/display (free text always works).
  supplement_class?: string | null;
  unii_code?: string | null;
  unii_display?: string | null;
  active?: boolean;
  // A finite course (ended_on = planned last day) vs an ongoing regimen.
  is_course?: boolean;
  started_on?: string | null;
  ended_on?: string | null;
  // "Keep private": exclude from reports, the caregiver digest, and the assistant.
  exclude_from_processing?: boolean;
}

const ISSUERS = new Set(["/auth/login", "/auth/demo-session", "/auth/register", "/auth/register/verify",
  "/auth/register-and-accept", "/auth/register-and-graduate", "/auth/invitations/verify",
  "/auth/passkeys/login/begin", "/auth/passkeys/login/complete", "/auth/2fa/verify",
  "/auth/passkey-factor/begin", "/auth/passkey-factor/complete", "/capabilities/verify_email/confirm",
  "/auth/opaque/register/finish", "/auth/opaque/login/finish", "/auth/opaque/invitations/finish"]);
// Twins: Android ui/Roles.kt ↔ iOS UI/Roles.swift. Hub forms retain HubCopy.
export function privateEgressMessage(status: number, code: string | null, action: "share" | "processing" = "share"): string | null {
  if (status !== 409 || code !== "private_source") return null;
  return action === "processing" ? "This document contains private information and cannot be processed."
    : "This item contains private information and cannot be shared.";
}

async function responseError(res: Response, receivedAt = Date.now() / 1000): Promise<ApiError> {
  let detail = res.statusText || `The request failed (HTTP ${res.status}).`;
  let structured: unknown;
  try {
    const data = await res.json();
    // This build is under the server's floor (ADR-0062). Shows the Update required screen and
    // nothing else: the error below is an ordinary ApiError, and no session or storage is touched.
    if (isApiResponse(res) && isClientUpgradeRequired(res.status, data)) markUpgradeRequired();
    structured = data?.detail;
    // A key epoch mismatch that reaches a caller is one the refresh below could not answer.
    if (isApiResponse(res) && isVaultKeyEpochMismatch(res.status, data)) detail = VAULT_KEYS_CHANGED;
    else if (typeof data?.detail === "string") {
      detail = data.detail;
    } else if (data?.detail && typeof data.detail === "object" && "message" in data.detail) {
      // A structured detail carries a human sentence plus machine fields (e.g. the
      // sleep duplicate-night 409's entry_id). Show the sentence, keep the rest on the
      // error for the caller to act on.
      detail = String((data.detail as { message: unknown }).message);
    } else if (Array.isArray(data?.detail)) {
      // FastAPI/pydantic validation errors arrive as a LIST of {loc, msg, input, ctx}.
      // Falling through to JSON.stringify put that whole object in a toast — the user saw
      // `[{"type":"value_error","loc":["body"],"msg":"Value error, low must be ≤ high",
      // "input":{"member_id":"3dbc..."}}]`, i.e. a stack-trace-shaped blob containing their
      // own member UUID. Take the sentences.
      detail =
        (data.detail as { msg?: unknown }[])
          .map((e) => String(e?.msg ?? "").replace(/^Value error,\s*/i, ""))
          .filter(Boolean)
          .join("; ") || detail;
    } else {
      /* Keep the fixed status fallback; unknown objects may contain submitted secrets. */
    }
  } catch {
    /* keep the status fallback */
  }
  // Safety net for a viewer's write slipping past the UI gates: the backend's
  // role-check detail reads like an API doc — surface one friendly message instead.
  if (res.status === 403 && detail.includes("read-only access")) {
    detail = "You have view-only access to this family";
  }
  // Malware-scan rejections come from every file-ingest path (document/collection upload,
  // health-import CSV, GPX/TCX route import, archive import) — one friendly message for all.
  if (res.status === 422 && detail.startsWith("malware_detected")) {
    detail = MALWARE_DETECTED_MESSAGE;
  } else if (detail === "malware_scanner_unavailable") {
    detail = MALWARE_SCANNER_UNAVAILABLE_MESSAGE;
  } else {
    // Background scan: a file still being checked (409) or removed (410).
    detail = scanErrorMessage(res.status, detail) ?? detail;
  }
  const retry = authResponseRetry(res.status, res.headers?.get?.("Retry-After"),
    res.headers?.get?.("Date"), structured, receivedAt);
  if (retry?.securityStoreUnavailable) detail = SECURITY_STORE_UNAVAILABLE;
  const code = structured && typeof structured === "object" && "code" in structured && typeof structured.code === "string" ? structured.code : null;
  detail = privateEgressMessage(res.status, code) ?? policyDeniedMessage(detail) ?? detail;
  // A newer owner replaced the session: never a session end; queued work is kept.
  if (res.status === 409 && code === "refresh_superseded") detail = REFRESH_SUPERSEDED;
  // An exact quota/family/churn refusal reads its fixed copy, plus the server's own wait
  // for the daily person limit. Capacity, never a session end (none is a 401/403).
  detail = quotaRefusalText(res.status, code, retry,
    retry ? formatDateTime(retry.deadlineEpochSeconds * 1000) : "") ?? detail;
  // Exact recovery/busy refusals keep the server's delta-seconds wait.
  const reportRetry = reportRetryDelaySeconds(res.status, code,
    retryAfterHeaderSeconds(res.headers?.get?.("Retry-After")));
  const error = new ApiError(res.status, detail, structured, isApiResponse(res),
    isApiResponse(res) ? sanitizeRequestId(res.headers?.get?.("X-Request-ID")) : undefined,
    retry?.retryAfterSeconds ?? reportRetry ?? undefined, retry?.deadlineEpochSeconds);
  // An exact foreground admission 503 keeps its kind, code and receipt deadline.
  if (isApiResponse(res)) {
    error.serverTimeMs = Date.parse(res.headers?.get?.("Date") ?? "") || undefined;
    error.foregroundRetry = foregroundRetry(res.status, code, res.headers?.get?.("Retry-After"),
      res.headers?.get?.("Date"), receivedAt);
  }
  return error;
}

/**
 * Answer a 428 `vault_key_epoch_mismatch`: the family's keys on the server moved to another epoch
 * than the bundle this browser sealed into its grant. Re-read this login's wraps and adopt THAT
 * family's bundle through the unlock path (`unlockFromVaultKeys`, which keeps the wrap's own
 * signature and epoch binding and refuses a lower epoch than the one held). True only when the
 * held epoch moved forward, and at least to the epoch the server named. `expected` is used for
 * nothing else. Never ends the session and never touches another family's bundle.
 *
 * This browser keeps no login key after unlock, so only a demo family (whose bundles the server
 * hands over) refreshes here. For anyone else the request fails with `VAULT_KEYS_CHANGED` and the
 * unlock prompt opens (`VAULT_LOCKED_EVENT`); its unlock adopts the new wrap under the same rules.
 */
async function refreshFamilyKey(familyId: string, expected: unknown): Promise<boolean> {
  try {
    const held = await heldKeyEpoch(familyId);
    await unlockFromVaultKeys(await api.vaultKeys(), null, { onlyFamily: familyId });
    const now = await heldKeyEpoch(familyId);
    return now !== null && held !== null && now > held && (typeof expected !== "number" || now >= expected);
  } catch {
    return false;
  }
}

/** Whether a 428 vault code is answered by sealing a fresh grant and sending the request again. */
async function grantRetryCode(code: string, familyId: string, detail?: Record<string, unknown> | null): Promise<boolean> {
  if (code === VAULT_KEY_EPOCH_CODE) return refreshFamilyKey(familyId, detail?.expected_key_epoch);
  return code === "vault_private_key_required" || code === "vault_pending_batches" ||
    code === "vault_grant_stale" || (code === "vault_locked" && (await hasVaultBundle(familyId)));
}

/**
 * The grant scope for the re-send a 428 asked for: what the server named PLUS what this request
 * already carries, so a request that needs both the private key and the ingest seed gets there in
 * two bounded steps. The escalation is server-directed: no client table says which endpoint may
 * hold the private key (the server keeps none either), so a request carries it only after the
 * server's own `vault_private_key_required` for that request, and each code is answered once.
 * The private ingest seed is sealed only when both flags are set (`vaultGrantHeaderForRequest`).
 */
function escalatedGrantScope(includePrivate: boolean | undefined, includeBlindSeeds: boolean | undefined, code: string) {
  return {
    _grantIncludePrivate: Boolean(includePrivate) || code === "vault_private_key_required",
    _grantIncludeBlindSeeds: Boolean(includeBlindSeeds) || code === "vault_pending_batches",
  };
}

async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  // A bounded caller may have expired while waiting on the shared token refresh. Never
  // dispatch its retry after cancellation, even when that refresh later succeeds.
  if (opts.signal?.aborted) throw new DOMException("The request was aborted.", "AbortError");
  assertSafeApiPath(path);
  const { method = "GET", body, auth = true, retry = true, raw = false } = opts;
  const emailConfirmation = path === "/capabilities/verify_email/confirm" && !(body && typeof body === "object" && "password" in body);
  if (ISSUERS.has(path) && !emailConfirmation && !opts.browserReservation) {
    let attemptedIdentity = sessionIdentity();
    try {
      const signin = browserSession.completeSignin((reservation, signal) => {
        attemptedIdentity = sessionIdentity();
        return request<T>(path, {
          ...opts, browserReservation: reservation, browserSignal: signal, auth: false, retry: false,
        }).then((res) => opts.recoveryCode && res && typeof res === "object" && "access_token" in res
          ? { ...res, recovery_code: opts.recoveryCode } as T : res);
      }, { onlyWhenSignedOut: path === "/auth/demo-session" });
      // beginSignin clears the prior owner synchronously, before awaiting the context.
      attemptedIdentity = sessionIdentity();
      return await signin as T;
    } catch (e) {
      if (sessionIdentity() !== attemptedIdentity) throw new NetworkError(SESSION_CHANGED);
      const error = e instanceof BrowserSessionError ? new ApiError(e.status,
        e.retry?.securityStoreUnavailable ? SECURITY_STORE_UNAVAILABLE : e.message, e.detail, e.isApiResponse,
        sanitizeRequestId(e.requestId), e.retry?.retryAfterSeconds, e.retry?.deadlineEpochSeconds) : e;
      if (error instanceof ApiError) error.authAttemptEpoch = attemptedIdentity;
      throw error;
    }
  }
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  // A sealed outward envelope goes up as raw bytes (`PUT …/outward-blobs/{id}`).
  const isBinary = typeof Blob !== "undefined" && body instanceof Blob;
  const headers: Record<string, string> = { ...clientHeaders(), ...opts.headers };
  if (emailConfirmation) Object.assign(headers, { "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1" });
  if (opts.browserReservation) Object.assign(headers, {
    "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1", "X-Auth-Context-Epoch": String(opts.browserReservation.epoch),
  });
  if (isBinary) headers["content-type"] = "application/octet-stream";
  else if (body !== undefined && !isForm) headers["content-type"] = "application/json";
  // Uploads, binary downloads and long jobs get the generous budget; everything else must
  // answer inside REQUEST_TIMEOUT_MS or be treated as unreachable. Created BEFORE any async
  // vault-grant sealing so caller signals & AbortSignal.timeout attach synchronously on tick 0.
  const timeoutMs = opts.timeoutMs ?? (isForm || isBinary || raw ? LONG_REQUEST_TIMEOUT_MS : REQUEST_TIMEOUT_MS);
  const signal = deadlineSignal(timeoutMs, opts.browserSignal ?? opts.signal);
  // The session this call carries: a 401 may only refresh or end the session it was sent for.
  const keysAtSend = privateKeyArrivals();
  let sent: SessionOwner = null;
  if (auth) {
    const tokens = browserSession.snapshot();
    if (tokens) {
      headers["authorization"] = `Bearer ${tokens.access_token}`;
      if (!headers["X-Vault-Grant"] && canSealVaultGrantSync(path, opts.familyIdOverride)) {
        Object.assign(
          headers,
          await prepareVaultRequestHeaders({
            path,
            method,
            bearerToken: tokens.access_token,
            familyIdOverride: opts.familyIdOverride,
            includePrivate: opts._grantIncludePrivate,
            includeBlindSeeds: opts._grantIncludeBlindSeeds,
          }),
        );
        if (opts.signal?.aborted) throw new DOMException("The request was aborted.", "AbortError");
      }
    }
    sent = tokens;
  }

  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers,
      credentials: headers["X-Session-Transport"] === "browser" ? browserCredentials(import.meta.env.VITE_BROWSER_CREDENTIALS) : "same-origin",
      body: body === undefined ? undefined : isForm ? (body as FormData) : isBinary ? (body as Blob) : JSON.stringify(body),
      signal,
    });
  } catch (e) {
    // The caller cancelled (a superseded typeahead, an unmounted query): not an outage.
    if (opts.signal?.aborted) throw e;
    // fetch rejects (TypeError) when the browser can't reach the host at all, and aborts on
    // the timeout above. Neither is an answer from DossierMD, so neither may end the session.
    markOffline();
    // With the caller's own abort excluded above, an aborted signal means the deadline fired. A
    // write cut off there may already have committed, so its outcome is unknown — "you may be
    // offline" sent people to retry something that went through. Still a NetworkError, so the
    // banner and the session rules are unchanged. Twin: Android `ui/FormWriteState.kt`
    // UNCONFIRMED_WRITE_MESSAGE ↔ iOS `unconfirmedWriteMessage`.
    if (signal.aborted && method !== "GET" && !opts.read) {
      throw new NetworkError(UNCONFIRMED_WRITE_MESSAGE);
    }
    throw new NetworkError();
  }
  if (auth && sent && sent.identity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
  const receivedAt = Date.now() / 1000;
  // Before markOnline() and before the 401 branch: an appliance's page is neither "online" nor a
  // reason to refresh — an HTML 401 from a proxy auth gate used to refresh, fail, and sign out.
  if (isUnreachableResponse(res)) throw unreachable(res);
  const epochHdr = res.headers?.get?.("X-Vault-Epoch");
  if (epochHdr) await cacheVaultEpochFromHeader(epochHdr, res.headers?.get?.("Date"));
  // A body about to be parsed proves nothing until it parses: a captive portal answers 200 with
  // its sign-in page. Marking online on the status flipped an offline app online and straight back
  // offline, and the refetches that "online" set off met the same page, round after round. So a
  // 2xx whose body is parsed marks online once it has parsed (below); the rest mark it here.
  const parsesBody = res.ok && !raw && res.status !== 204;
  if (!parsesBody) markOnline();

  let expectedIdentity = sent?.identity;
  const checkOwner = () => {
    if (auth && sent && expectedIdentity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
  };
  if (res.status === 401 && auth && retry) {
    const outcome = await refresh(sent);
    // A terminal refusal advances identity once; a later sign-in still supersedes it.
    if (outcome === "rejected" && sent && browserSession.snapshot() === null && sessionIdentity() === sent.identity + 1) expectedIdentity = sessionIdentity();
    checkOwner();
    if (outcome === "ok") return request<T>(path, { ...opts, retry: false });
    // "offline" leaves the session alone: we never got to ask whether it's still valid.
    if (outcome === "offline") throw new NetworkError();
    // A new sign-in replaced this call's session since it was sent. Not a verdict on the
    // session now stored (an ApiError 401 would read as one and sign the new user out).
    if (outcome === "superseded") throw new NetworkError(SESSION_CHANGED);
  }

  if (!res.ok) {
    checkOwner();
    if (isApiResponse(res)) updateVaultClockSkew(res.headers?.get?.("Date"));
    const error = await responseError(res, receivedAt);
    checkOwner();
    if (res.status === 428 && auth && isApiResponse(res)) {
      const dObj = error.detail && typeof error.detail === "object"
        ? (error.detail as Record<string, unknown>)
        : null;
      const nextEpoch = parseSignedEpoch(dObj?.vault_epoch);
      if (nextEpoch) await cacheVaultEpoch(nextEpoch, res.headers?.get?.("Date"));
      const addressedFid = (opts.familyIdOverride?.trim() || familyIdFromApiPath(path))?.toLowerCase() ?? null;
      const detailFamilyId =
        typeof dObj?.family_id === "string" && dObj.family_id.trim()
          ? dObj.family_id.trim().toLowerCase()
          : null;
      if (detailFamilyId && (!addressedFid || detailFamilyId !== addressedFid)) {
        throw new ApiError(
          428,
          "Server requested vault keys for a different family than the one addressed by this request.",
          dObj,
          true,
        );
      }
      const code = typeof dObj?.code === "string" ? dObj.code : null;
      const answered = opts._grantAnswered ?? [];
      if (addressedFid && code && !answered.includes(code) && (await grantRetryCode(code, addressedFid, dObj))) {
        return request<T>(path, {
          ...opts,
          _grantAnswered: [...answered, code],
          ...escalatedGrantScope(opts._grantIncludePrivate, opts._grantIncludeBlindSeeds, code),
        });
      }
      if ((dObj?.code === "vault_locked" || dObj?.code === VAULT_KEY_EPOCH_CODE) && typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent(VAULT_LOCKED_EVENT, { detail: dObj }));
      }
    }
    // Public password gates cannot end the signed-in browser session.
    if (res.status === 401 && auth && isApiResponse(res)) clearTokensIfCurrent(sent?.access_token);
    throw error;
  }

  if (raw) {
    if (auth && sent) responseOwners.set(res, sent.identity);
    return res as unknown as T;
  }
  if (res.status === 204) return undefined as T;
  try {
    const data = (await res.json()) as T;
    if (auth && sent && sent.identity !== sessionIdentity()) throw new NetworkError(SESSION_CHANGED);
    updateVaultClockSkew(res.headers?.get?.("Date"));
    markOnline();
    opts.responseHeaders?.(res.headers);
    const hubId = path.endsWith("/hub-data") ? (body as { hub_id?: string | null }).hub_id : undefined;
    if (method === "GET" || hubId) {
      notePrivateOmitted(path, res.headers?.get?.(PRIVATE_OMITTED_HEADER) === "1", hubId ?? undefined, keysAtSend);
    }
    return data;
  } catch (e) {
    if (opts.signal?.aborted) throw e;
    // A JSON read that fails decoding is unavailable (native ReadFailure twins).
    if (e instanceof SyntaxError && isApiResponse(res) && (method === "GET" || opts.read)) throw e;
    // The abort signal covers the body stream too, so a large response cut off mid-download
    // rejects here rather than at fetch(). Same meaning, same handling — otherwise a raw
    // DOMException escapes and the offline banner never rises. A non-JSON SyntaxError can
    // be a captive portal's sign-in page; writes keep their existing ambiguity handling.
    if (e instanceof DOMException || e instanceof TypeError || e instanceof SyntaxError) {
      markOffline();
      // A 2xx write whose body read hit the deadline committed, but we never saw the answer:
      // same unconfirmed copy as a deadline at fetch() above.
      if (signal.aborted && method !== "GET" && !opts.read) {
        throw new NetworkError(UNCONFIRMED_WRITE_MESSAGE);
      }
      throw new NetworkError();
    }
    throw e;
  }
}

/** The browser-transport headers of a call that replaces this tab's session (password and
 *  factor changes): the server binds the replacement to the tab's own auth context. */
function replacementHeaders(epoch: number): Record<string, string> {
  return { "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1", "X-Auth-Context-Epoch": String(epoch) };
}

/** Seconds left on this tab's access token, read from its own `exp` claim. Scheduling only
 *  (the server alone decides validity); null when unreadable. */
function accessSecondsLeft(owner: BrowserOwner): number | null {
  try {
    const payload = owner.access_token.split(".")[1] ?? "";
    const claims = JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))) as { exp?: unknown };
    return typeof claims.exp === "number" ? claims.exp - Date.now() / 1000 : null;
  } catch {
    return null;
  }
}

/** A session-replacing change is sent once (`retry: false`) and never refreshed-and-resent, so
 *  a JSON 401 on an access token that ran out while the person typed a code would end the
 *  session. Refresh first when less than this is left (access lives at most 15 minutes). */
export const CHANGE_ACCESS_MARGIN_S = 60;

/** Renew an access token about to run out before a credential change holds the lock. */
async function freshAccessForChange(): Promise<void> {
  const owner = currentOwner();
  const left = owner ? accessSecondsLeft(owner) : null;
  if (owner && left !== null && left < CHANGE_ACCESS_MARGIN_S) {
    const outcome = await refresh(owner);
    // An access token that has already run out would get a JSON 401, which ends the session:
    // without a fresh one, send nothing (nothing was sent, so this is "can't reach", not
    // "unconfirmed"). With time still left, the change goes ahead on the old token.
    if (outcome !== "ok" && left <= 0) throw new NetworkError(outcome === "offline" ? undefined : SESSION_CHANGED);
  }
}

/** Send a session-replacing change on a fresh access token. The coordinator settles a lost
 *  answer: `undefined` means the change was saved and only its answer is gone. */
async function changeOnFreshAccess<T>(
  path: string, body: Record<string, unknown>, notSaved: string, session: (result: T) => unknown, timeoutMs?: number,
): Promise<T | undefined> {
  await freshAccessForChange();
  return browserSession.recoverableChange((owner, signal, change_id) => {
    const opts: RequestOptions = { method: "POST", body: { ...body, change_id }, retry: false, signal, headers: replacementHeaders(owner.epoch) };
    return timeoutMs === undefined ? request<T>(path, opts) : requestWithin<T>(path, opts, timeoutMs);
  }, notSaved, session);
}

async function changePasswordOnFreshAccess(path: string, body: Record<string, unknown>): Promise<void> {
  await changeOnFreshAccess<Schemas["BrowserSessionOut"]>(path, body, PASSWORD_NOT_CHANGED, (r) => r);
}

/** One budget across the original request, shared refresh, retry and response body. Expiring
 *  this caller cancels its fetch/retry, while the shared refresh remains usable by other calls. */
function requestWithin<T>(path: string, opts: RequestOptions, timeoutMs: number): Promise<T> {
  const controller = new AbortController();
  // A caller's own signal (the credential-change lock's) still cancels this call, also when it
  // was already aborted before this call began.
  if (opts.signal?.aborted) controller.abort();
  else opts.signal?.addEventListener("abort", () => controller.abort(), { once: true });
  let timer: ReturnType<typeof setTimeout>;
  const deadline = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      markOffline();
      reject(new NetworkError((opts.method ?? "GET") !== "GET" && !opts.read ? UNCONFIRMED_WRITE_MESSAGE : undefined));
      controller.abort();
    }, timeoutMs);
  });
  return Promise.race([request<T>(path, { ...opts, timeoutMs, signal: controller.signal }), deadline])
    .finally(() => clearTimeout(timer));
}

/** One history page: `limit` (default the 500 maximum) and `cursor` ride the query with
 *  the caller's filters; the next, older page's cursor is the `X-Next-Cursor` header, absent on
 *  the last page. Send it back with the SAME filters. Twins: Android/iOS `HistoryPage`. */
async function historyRead<T>(path: string, query: URLSearchParams, page: HistoryPageRequest = {}): Promise<HistoryPage<T>> {
  query.set("limit", String(page.limit ?? HISTORY_PAGE_LIMIT));
  if (page.cursor) query.set("cursor", page.cursor);
  let nextCursor: string | null = null;
  const items = await request<T[]>(`${path}?${query.toString()}`, {
    signal: page.signal,
    responseHeaders: (headers) => { nextCursor = headers.get("X-Next-Cursor") || null; },
  });
  return { items, nextCursor };
}

export interface AuditFilters {
  view?: "all" | "recent_changes";
  action?: string;
  actor?: "people" | "system";
  q?: string;
  start?: string;
  end?: string;
}

/** A catalogue typeahead read: the rows plus `X-Catalogue-Scope` — `suggestions` (a query under
 *  three characters searched only this family's own and the curated items) or `full`. */
async function catalogueRead<T>(path: string, signal?: AbortSignal): Promise<CatalogueAnswer<T>> {
  let scope: CatalogueAnswer<T>["scope"] = null;
  const items = await request<T[]>(path, {
    signal,
    responseHeaders: (headers) => {
      const value = headers.get("X-Catalogue-Scope");
      scope = value === "suggestions" || value === "full" ? value : null;
    },
  });
  return { items, scope };
}

/** The handle header for a `/capabilities/*` action; never a token in a URL. */
export function capability(handle: CapabilityHandle, password?: string): Record<string, string> {
  return { "X-Capability-Handle": handle, ...(password ? { "X-Share-Password": password } : {}) };
}

/** A sealed copy's read: the handle and, for a password layer, the derived proof only. */
function sealedCapability(handle: CapabilityHandle, auth?: string): Record<string, string> {
  return { "X-Capability-Handle": handle, ...(auth ? { "X-Share-Auth": auth } : {}) };
}

/** A custody refusal as the sign-in forms show it. They print an `ApiError`'s own message and
 *  replace anything else with a generic line. Status 0: built here, never a server answer. */
function custodyError(err: unknown, fallback: string, keepServerAnswer = true): Error {
  if (err instanceof NetworkError || (keepServerAnswer && err instanceof ApiError)) return err;
  const message = err instanceof Error ? err.message : "";
  return new ApiError(
    0,
    message === SERVER_KEY_MISMATCH_MESSAGE || message === SERVER_KEY_NOT_CONFIRMED_MESSAGE ? message : fallback,
  );
}

/**
 * Authenticate this server's grant-epoch issuer key and recovery key against the pins (the bundled
 * `shared/tno-pins.json`, else a confirmed first-use pin) before a sign-in or sign-up seals or
 * sends anything to it. A mismatch and a declined first-use prompt keep their own sentence; a
 * check that cannot be completed (no usable epoch, a malformed answer) is a refusal as well.
 * Twin: iOS `MainViewModel.serverKeysVerified` ↔ Android `ui/MainViewModel.kt`.
 */
export async function verifyServerKeys(pubRecovery?: string | null): Promise<SignedGrantEpochWire> {
  let epoch: SignedGrantEpochWire | null = null;
  try {
    const out = await api.vaultEpoch();
    epoch = parseSignedEpoch(out.epoch);
    if (!epoch) throw new Error("no usable grant epoch");
    await ensureServerKeysPinned({
      epoch,
      pubRecovery: pubRecovery ?? out.pub_recovery ?? null,
      requireConfirmation: true,
    });
    return epoch;
  } catch (err) {
    // A device clock far enough off puts the server's freshly signed epoch outside its validity
    // window. Say so, rather than blame the server's keys (a mismatch keeps its own sentence).
    // Twin: Android DossierMDRepository.checkServerKeys ↔ iOS checkServerKeyPin.
    const message = err instanceof Error ? err.message : "";
    if (
      epoch && !(err instanceof NetworkError) && !(err instanceof ApiError) &&
      message !== SERVER_KEY_MISMATCH_MESSAGE && message !== SERVER_KEY_NOT_CONFIRMED_MESSAGE &&
      epochOutsideDeviceClock(Math.floor(Date.now() / 1000) + vaultClockSkewSec(), epoch.issued_at, epoch.expires_at)
    ) {
      throw new ApiError(0, DEVICE_CLOCK_WRONG);
    }
    throw custodyError(err, SERVER_KEYS_UNVERIFIED_MESSAGE);
  }
}

/** Give up the session a sign-in just saved: with the vault locked it could open nothing.
 *  Returns the error to throw. Twin: iOS `MainViewModel.vaultUnlockFailed`. */
async function abandonSignin(err: unknown): Promise<Error> {
  await Promise.resolve(browserSession.logout()).catch(() => {});
  const error = custodyError(err, VAULT_UNLOCK_FAILED_MESSAGE, false);
  if (error instanceof ApiError) {
    error.detail = { code: SIGNIN_ABANDONED };
    // The owner advanced when the session was given up; this refusal belongs to the form.
    error.authAttemptEpoch = sessionIdentity();
  }
  return error;
}

const SIGNIN_ABANDONED = "signin_abandoned";
/** A sign-in that answered but was given up because the vault stayed locked: the challenge is
 *  spent and only a fresh password step can continue. `message` is the sentence to show. */
export function signinAbandoned(err: unknown): err is ApiError {
  return err instanceof ApiError && err.status === 0 &&
    (err.detail as { code?: unknown } | undefined)?.code === SIGNIN_ABANDONED;
}

/** After an unlock: seal again any 72-hour recovery copy an email change left out of date.
 *  It runs on its own; nothing waits for it, and it never fails the unlock. */
function resealRecoveryCopiesInBackground(vk: Schemas["VaultKeysOut"]): void {
  void resealStaleRecoveryCopies({
    vaultKeys: vk,
    email: async () => (await api.me()).email,
    pubRecovery: async () => (await api.vaultEpoch()).pub_recovery,
    send: (body) => api.setStrictTno(body),
  });
}

/** Unlock the vault with the key the OPAQUE flow derived in the browser, and mark the session as
 *  one that flow opened. A vault that stays locked fails the sign-in: never a signed-in app that
 *  silently cannot read or seal. Zeroizes `muk`. */
async function unlockAfterOpaqueSignin(muk: Uint8Array): Promise<void> {
  try {
    const vk = await api.vaultKeys();
    await unlockFromVaultKeys(vk, muk);
    markOpaqueSession(vk.user_id);
    resealRecoveryCopiesInBackground(vk);
  } catch (err) {
    throw await abandonSignin(err);
  } finally {
    muk.fill(0);
  }
}

/** Shown (never thrown) when a correct password could not be confirmed with the server: the
 *  action went ahead, but the attempt its proof charged was not cleared. */
export const REAUTH_NOT_SETTLED =
  "Your password was right, but we couldn't confirm it with the server. If a later password check is refused, wait a few minutes and try again.";

/**
 * The signed-in login's password-derived key, for a use that sends no sensitive request of its
 * own (unlocking the vault in place, sharing a family key). It runs the SAME exchange as
 * re-authentication, never a sign-in: `POST /auth/opaque/reauth/start {ke1}` → `{ceremony_id,
 * ke2}`, the key is derived here, and the proof is then ALWAYS settled with
 * `POST /auth/opaque/reauth/finish {ceremony_id, ke3}`. The start is charged as a failed
 * attempt and only that finish clears it: a sign-in start (`/auth/opaque/login/start`) left
 * unfinished would lock the person out of their own account after a few unlocks.
 *
 * A wrong password is detected here, from the server's answer: `wrongPassword()` is thrown and
 * no finish is sent (the attempt stays charged, as a wrong guess should). A finish that cannot
 * be delivered is tried once more; if it still is not, the key is returned with
 * `settled: false` (the caller says so with `REAUTH_NOT_SETTLED`), because the password WAS
 * right. A finish the server answered and refused is not repeated: the ceremony is spent.
 * The caller zeroizes `muk`.
 */
export async function currentPasswordKey(
  params: { email: string; password: string; secretKey?: string | null },
  wrongPassword: () => Error,
): Promise<{ muk: Uint8Array; settled: boolean }> {
  const { state, ke1B64 } = await startOpaqueLoginClient(params);
  const started = await api.opaqueReauthStart({ ke1: ke1B64 });
  let ke3B64: string;
  let muk: Uint8Array;
  try {
    ({ ke3B64, muk } = await finishOpaqueLoginClient(state, started.ke2));
  } catch {
    throw wrongPassword();
  }
  let settled = false;
  for (let attempt = 0; attempt < 2 && !settled; attempt++) {
    try {
      await api.opaqueReauthFinish({ ceremony_id: started.ceremony_id, ke3: ke3B64 });
      settled = true;
    } catch (err) {
      if (err instanceof ApiError && err.isApiResponse && err.status < 500) break;
    }
  }
  return { muk, settled };
}

/** A sign-up waiting for its mailed code. The ceremony (the finished key bundle) lives in this
 *  page's memory only; it holds no password. Complete it in the tab that started it. */
export interface PendingOpaqueSignup {
  status: "verification_sent";
  legacy?: undefined;
  finish(code: string): Promise<OpaqueSignupResult>;
  /** Wipe the ceremony: the code step was left. A new start mints a new one. */
  discard(): void;
}
/** A finished sign-up. `keys_not_stored`: the account exists but this browser could not keep its
 *  keys; the recovery phrase is still returned, because it is never shown again. */
export type OpaqueSignupResult = RegisterResponse & { keys_not_stored?: true };
/** The password-era code step, offered only by a server that is not in the new mode. */
export interface LegacySignupPending { status: "verification_sent"; legacy: true }

export const SIGNUP_NOT_STARTED = "We couldn't start your sign-up. Select Create account to try again.";

/**
 * Whether this server accepts only password-never-sent logins (`tno_mode: "enforce"`). Read from
 * the public `GET /auth/vault-epoch` BEFORE any credential is built or sent; an answer that
 * cannot be read throws, and the caller sends nothing. A server without the endpoint (404/405)
 * predates the mode. A mode this build does not know (`tnoModeOf`) raises Update required and
 * throws too.
 *
 * The server's answer can only ever ADD the requirement. When this browser already holds
 * evidence of the mode (`holdsPasswordNeverSentEvidence`: a session that login opened, a stored
 * server-key pin, a bundled pin entry for this host), the answer is not asked for and cannot
 * take it away: a server that then will not run the new flow gets a refusal, never the password.
 */
export async function serverRequiresOpaque(): Promise<boolean> {
  if (holdsPasswordNeverSentEvidence()) return true;
  try {
    const mode = tnoModeOf((await api.vaultEpoch()).tno_mode);
    if (mode === "update_required") {
      // A mode this build does not know is never read as the password era: nothing is sent.
      markUpgradeRequired();
      throw new Error(SERVER_NEEDS_NEWER_APP);
    }
    return mode === "enforce";
  } catch (err) {
    if (err instanceof ApiError && err.isApiResponse && (err.status === 404 || err.status === 405)) return false;
    throw err;
  }
}

/** The one request primitive, for the hosted calls of a client extension. */
export const apiRequest = request;

export const api = {
  // Public (pre-auth) instance info — exactly {demo_enabled}, nothing more. Drives the
  // "Try the demo" button on the login page.
  instanceInfo: () => request<{ demo_enabled: boolean }>("/instance-info", { auth: false }),
  // --- auth ---
  // Mint a read-only session into the shared demo family (404 unless demo is enabled + seeded).
  demoSession: async () => {
    const pair = await request<TokenPair>("/auth/demo-session", { method: "POST", auth: false, read: true });
    markDemoSession();
    return pair;
  },
  // --- TNO v3 OPAQUE sign-in (the password is never sent), vault unlock & 72h recovery escrow ---
  vaultEpoch: () => request<Schemas["VaultEpochOut"]>("/auth/vault-epoch", { auth: false }),
  opaqueRegisterStart: (body: Schemas["OpaqueRegisterStartIn"]) =>
    request<Schemas["OpaqueRegisterStartOut"]>("/auth/opaque/register/start", {
      method: "POST",
      body,
      auth: false,
      read: true,
    }),
  opaqueRegisterFinish: (body: Schemas["OpaqueRegisterFinishIn"], recoveryCode?: string) =>
    request<RegisterResponse>("/auth/opaque/register/finish", {
      method: "POST",
      body,
      auth: false,
      recoveryCode,
    }),
  opaqueLoginStart: (body: Schemas["OpaqueLoginStartIn"]) =>
    request<Schemas["OpaqueLoginStartOut"]>("/auth/opaque/login/start", {
      method: "POST",
      body,
      auth: false,
      read: true,
    }),
  opaqueLoginFinish: (body: Schemas["OpaqueLoginFinishIn"]) =>
    request<Schemas["BrowserSessionOut"] | Schemas["TwofaChallengeOut"] | Schemas["PasskeyFactorChallengeOut"]>(
      "/auth/opaque/login/finish",
      { method: "POST", body, auth: false, read: true },
    ),
  vaultKeys: () => request<Schemas["VaultKeysOut"]>("/auth/vault-keys"),
  familyKeyChange: (familyId: string) =>
    request<Schemas["FamilyKeyChangeOut"]>(`/families/${familyId}/key-change`),
  /** The new keys travel sealed to the server like the current ones in `X-Vault-Grant`, which has
   *  to carry all of them from the start: a second try would find the password proof spent. */
  requestFamilyKeyChange: async (
    familyId: string,
    body: Omit<Schemas["FamilyKeyChangeIn"], "new_keys">,
    keys: { bundle: VaultKeyBundle; epoch: SignedGrantEpochWire },
  ) => {
    // Before the seal, which is bound to the access token.
    await freshAccessForChange();
    const tokens = browserSession.snapshot();
    if (!tokens) throw new NetworkError(SESSION_CHANGED);
    const newKeys = await sealNewFamilyKeys({ ...keys, bearerToken: tokens.access_token, familyId });
    return requestWithin<Schemas["FamilyKeyChangeOut"]>(
      `/families/${familyId}/key-change`,
      {
        method: "POST",
        body: { ...body, new_keys: newKeys },
        retry: false,
        _grantIncludePrivate: true,
        _grantIncludeBlindSeeds: true,
      },
      FORM_WRITE_TIMEOUT_MS,
    );
  },
  // The strict-mode switch and the proof steps keep the session.
  setStrictTno: (body: Omit<Schemas["StrictTnoIn"], "opaque_record" | "change_id">) =>
    requestWithin<Schemas["StrictTnoOut"]>("/auth/strict-tno", { method: "POST", body }, FORM_WRITE_TIMEOUT_MS),
  // A new login record replaces it. Resolves once the change is known to be saved, also when its
  // answer was lost.
  activateSecretKey: async (body: Schemas["StrictTnoIn"] & { opaque_record: string }): Promise<void> => {
    await changeOnFreshAccess<Schemas["StrictTnoOut"]>("/auth/strict-tno", body, CHANGE_NOT_SAVED, (r) => r?.tokens, FORM_WRITE_TIMEOUT_MS);
  },
  recoveryEscrowStart: (body: Schemas["RecoveryEscrowStartIn"]) =>
    request<Schemas["RecoveryEscrowStartOut"]>("/auth/recovery-escrow/start", {
      method: "POST",
      body,
      auth: false,
    }),
  recoveryEscrowRelease: (body: Schemas["RecoveryEscrowReleaseIn"]) =>
    request<Schemas["RecoveryEscrowReleaseOut"]>("/auth/recovery-escrow/release", {
      method: "POST",
      body,
      auth: false,
      read: true,
    }),
  // --- account flows for password-never-sent logins (invite, re-auth, password change, reset) ---
  opaqueInvitationStart: (handle: CapabilityHandle, body: Schemas["OpaqueInviteStartIn"]) =>
    request<Schemas["OpaqueInviteStartOut"]>("/auth/opaque/invitations/start", {
      method: "POST", body, auth: false, headers: capability(handle),
    }),
  opaqueInvitationFinish: (handle: CapabilityHandle, body: Schemas["OpaqueInviteFinishIn"], graduationKey?: string | null) =>
    request<Schemas["BrowserInvitationVerifiedOut"]>("/auth/opaque/invitations/finish", {
      method: "POST", body, auth: false,
      headers: { ...capability(handle), ...(graduationKey ? { "X-Graduation-Key": graduationKey } : {}) },
    }),
  // One proof of the current password for ONE sensitive request; never retried by itself.
  opaqueReauthStart: (body: Schemas["OpaqueProofStartIn"]) =>
    request<Schemas["OpaqueProofStartOut"]>("/auth/opaque/reauth/start", { method: "POST", body, retry: false, read: true }),
  // Settles a proof that rides no sensitive request of its own: a valid KE3 clears the attempt
  // the start charged and grants nothing else. Local type until the contract is regenerated.
  opaqueReauthFinish: (body: Schemas["OpaqueProofFinishIn"]) =>
    request<void>("/auth/opaque/reauth/finish", { method: "POST", body, retry: false }),
  opaqueChangePasswordStart: (body: Schemas["OpaqueChangePasswordStartIn"]) =>
    request<Schemas["OpaqueChangePasswordStartOut"]>("/auth/opaque/change-password/start", { method: "POST", body, retry: false, read: true }),
  // Replaces the session like /auth/change-password: published through the ONE credential-change lock.
  opaqueChangePasswordFinish: (body: Schemas["OpaqueChangePasswordFinishIn"]) =>
    changePasswordOnFreshAccess("/auth/opaque/change-password/finish", body),
  opaqueResetStart: (body: Schemas["OpaqueResetStartIn"]) =>
    request<Schemas["OpaqueResetStartOut"]>("/auth/opaque/reset/start", { method: "POST", body, auth: false, retry: false, read: true }),
  opaqueResetFinish: (body: Schemas["OpaqueResetFinishIn"]) =>
    request<Schemas["OpaqueResetOut"]>("/auth/opaque/reset/finish", { method: "POST", body, auth: false, retry: false }),
  // The family's logins with their public keys, and whether each holds the family key.
  memberPublicKeys: (familyId: string) =>
    request<Schemas["MemberPublicKeyOut"][]>(`/units/${seg(familyId)}/member-keys/public`),
  shareMemberKey: (familyId: string, body: Schemas["MemberKeyWrapIn"]) =>
    request<Schemas["MemberKeyWrapOut"]>(`/units/${seg(familyId)}/member-keys`, { method: "POST", body, retry: false }),
  familyClaimStart: (body: Schemas["FamilyClaimStartIn"]) =>
    request<Schemas["FamilyClaimStartOut"]>("/family-claims/start", { method: "POST", body, retry: false }),
  familyClaimFinish: (body: Schemas["FamilyClaimFinishIn"]) =>
    request<Schemas["FamilyClaimFinishOut"]>("/family-claims/finish", { method: "POST", body, retry: false }),
  opaqueRegister: async (params: {
    email: string;
    password: string;
    secretKey?: string | null;
    display_name: string;
    family_name: string;
    country: Schemas["OpaqueRegisterStartIn"]["country"];
    acceptance: Schemas["AccountAcceptanceRequest"];
    strict_tno?: boolean;
    /** A first-owner setup link's token (`bootstrap-owner`): opens a closed sign-up once. */
    setup_token?: string | null;
  }): Promise<OpaqueSignupResult | PendingOpaqueSignup | LegacySignupPending> => {
    const { blindScalar, blindedElementB64 } = await prepareOpaqueRegistration(
      params.password,
      params.secretKey,
    );
    const startOut = await api.opaqueRegisterStart({
      email: params.email,
      blinded_element: blindedElementB64,
      display_name: params.display_name,
      family_name: params.family_name,
      country: params.country,
      acceptance: params.acceptance,
      ...(params.setup_token ? { setup_token: params.setup_token } : {}),
    });
    if (isVerificationSent(startOut)) {
      // The password-era reply shape: only a server that is not in the new mode may be given
      // the password-era code step. The mode is read here, before that step exists.
      if (await serverRequiresOpaque()) throw new ApiError(0, SIGNUP_NOT_STARTED);
      return { status: "verification_sent", legacy: true };
    }
    // Nothing has been sealed yet (the start request carries only the blinded element): the key
    // bundle and the recovery escrow are built only once this server's keys are authenticated.
    const parsedEpoch = await verifyServerKeys(startOut.pub_recovery);
    const { finishIn, bundle, vkJournal, recoveryPhrase } = await buildOpaqueRegistrationFinish({
      password: params.password,
      secretKey: params.secretKey,
      email: params.email,
      blindScalar,
      startOut,
      strictTno: params.strict_tno,
    }).then((built) =>
      params.setup_token ? { ...built, finishIn: { ...built.finishIn, setup_token: params.setup_token } } : built,
    ).catch((err: unknown) => {
      // A recovery key the pins do not accept: say so, rather than the form's generic line.
      throw err instanceof Error && err.message === SERVER_KEY_MISMATCH_MESSAGE ? custodyError(err, err.message) : err;
    });
    let wiped = false;
    const wipe = () => {
      if (wiped) return;
      wiped = true;
      vkJournal.fill(0);
      wipeVaultBundle(bundle);
    };
    const finish = async (emailCode?: string): Promise<OpaqueSignupResult> => {
      if (wiped) throw new ApiError(0, SIGNUP_NOT_STARTED);
      const res = await api.opaqueRegisterFinish(emailCode ? { ...finishIn, email_code: emailCode } : finishIn, recoveryPhrase);
      const recovery_code = res.recovery_code || recoveryPhrase;
      try {
        markOpaqueSession(startOut.user_id);
        await storeJournalKey(startOut.user_id, vkJournal, { persistReload: false });
        await storeVaultBundles([bundle], parsedEpoch);
        return { ...res, recovery_code };
      } catch {
        // The account exists from here on, so its recovery phrase is returned whatever this
        // browser could keep: it is shown once, and a thrown error would lose it for good.
        return { ...res, recovery_code, keys_not_stored: true };
      } finally {
        wipe();
      }
    };
    if (startOut.verification_required) {
      // Verify-first: nothing exists until the mailed code is proven. What waits for the code is
      // the finished key bundle, in this page's memory only: no password, and nothing stored.
      return {
        status: "verification_sent",
        finish: async (code: string) => {
          try {
            return await finish(normalizeCode(code));
          } catch (err) {
            // A wrong code may be tried again with the same ceremony; a spent one may not.
            const code_ = err instanceof ApiError ? (err.detail as { code?: unknown } | undefined)?.code : undefined;
            if (code_ === "signup_unavailable") wipe();
            throw err;
          }
        },
        discard: wipe,
      };
    }
    try {
      return await finish();
    } finally {
      wipe();
    }
  },
  opaqueLogin: async (params: {
    email: string;
    password: string;
    secretKey?: string | null;
    /** A mailed code's grant: admits this one attempt past the account's wait. */
    proof?: OwnerProof;
  }) => {
    // Before the sign-in sends anything: an unauthenticated server gets no login round and,
    // later, no sealed grant.
    await verifyServerKeys();
    const { state, ke1B64 } = await startOpaqueLoginClient(params);
    const startOut = await api.opaqueLoginStart({ email: params.email, ke1: ke1B64, ...params.proof });
    let ke3B64: string;
    let muk: Uint8Array;
    try {
      ({ ke3B64, muk } = await finishOpaqueLoginClient(state, startOut.ke2));
    } catch {
      // A wrong password is detected here, in the browser; it reads as any refused sign-in.
      throw new ApiError(401, "Invalid email, password, or Secret Key", undefined, true);
    }
    const release = holdForVaultOpening();
    try {
      const res = await api.opaqueLoginFinish({ ceremony_id: startOut.ceremony_id, ke3: ke3B64 });
      if (
        (("totp_required" in res && res.totp_required) || "passkey_required" in res) &&
        res.challenge
      ) {
        stashPendingTwofaMuk(muk, res.challenge);
      } else {
        await unlockAfterOpaqueSignin(muk);
      }
      return res;
    } finally {
      release();
      muk.fill(0);
    }
  },
  /**
   * One second-factor round of a sign-in the OPAQUE flow began. The key derived at the password
   * step is held across the round (`withPendingTwofaMuk`) and unlocks the vault once the factor is
   * accepted. A key that outlived its five minutes cannot unlock anything, so that sign-in fails
   * rather than opening a session with a locked vault. A challenge that never had a key (a
   * passkey sign-in asking for a code) is untouched.
   */
  completeOpaqueFactor: async <T>(
    challenge: string,
    round: () => Promise<T>,
    /** What the person does first (the passkey prompt): keeps the key, never holds the app. */
    prompt?: () => Promise<void>,
  ): Promise<T> => {
    let release = () => {};
    try {
      const { result, muk, lapsed } = await withPendingTwofaMuk(challenge, async () => {
        await prompt?.();
        release = holdForVaultOpening();
        return round();
      });
      if (muk) await unlockAfterOpaqueSignin(muk);
      else if (lapsed) throw await abandonSignin(null);
      return result;
    } finally {
      release();
    }
  },
  unlockVaultInPlace: async (params: {
    email: string;
    password: string;
    secretKey?: string | null;
  }): Promise<{ unlocked: number; settled: boolean }> => {
    const { muk, settled } = await currentPasswordKey(
      params,
      () => new ApiError(401, "Incorrect password or Secret Key.", undefined, true),
    );
    try {
      const vk = await api.vaultKeys();
      const unlocked = await unlockFromVaultKeys(vk, muk);
      markOpaqueSession(vk.user_id);
      resealRecoveryCopiesInBackground(vk);
      return { unlocked, settled };
    } catch (err) {
      // The password was right; the keys could not be opened here. Never a raw crypto error.
      throw custodyError(err, VAULT_UNLOCK_FAILED_MESSAGE);
    } finally {
      muk.fill(0);
    }
  },
  unlockDemoVaultIfNeeded: async () => {
    await restoreVaultCustodyFromReloadShare();
    const vk = await api.vaultKeys();
    return unlockFromVaultKeys(vk, null);
  },

  accountPolicy: () => request<Schemas["AccountPolicyOut"]>("/auth/account-policy", { auth: false }),
  register: (input: Schemas["RegisterRequest"]) =>
    request<RegisterResponse | Schemas["VerificationSentOut"]>("/auth/register", { method: "POST", body: input, auth: false }),
  /**
   * Whether someone in `country` may create an account, so the signup form can say so the
   * moment a country is picked rather than after the whole form is filled in.
   */
  countryAvailability: (country: string) =>
    request<{ country: string; available: boolean; message: string | null }>(
      `/auth/country-availability?country=${encodeURIComponent(country)}`,
      { auth: false },
    ),
  requestSigninLink: (email: string) => request<void>("/auth/signin-link/request", { method: "POST", body: { email }, auth: false, retry: false }),
  exchangeSigninLink: (body: Schemas["SigninLinkExchangeRequest"]) => request<Schemas["AttemptGrantOut"]>("/auth/signin-link/exchange", { method: "POST", body, auth: body.stage === "reauth", retry: false }),
  // The opened mail link: the same one-use exchange; still never a session.
  exchangeSigninCapability: (handle: CapabilityHandle, body: Schemas["CapabilitySigninExchangeRequest"]) =>
    request<Schemas["AttemptGrantOut"]>("/capabilities/signin/exchange", {
      method: "POST", body, auth: body.stage === "reauth", retry: false, headers: capability(handle),
    }),
  login: (input: Schemas["LoginRequest"]) =>
    request<Schemas["BrowserSessionOut"] | Schemas["TwofaChallengeOut"] | Schemas["PasskeyFactorChallengeOut"]>("/auth/login", { method: "POST", body: input, auth: false, read: true }),
  // A correct password on an account whose factor is a passkey: the challenge opens one
  // assertion, and completing it issues the session /2fa/verify would have.
  passkeyFactorBegin: (body: Schemas["PasskeyFactorBeginRequest"]) =>
    request<Schemas["PasskeyFactorOptionsOut"]>("/auth/passkey-factor/begin", { method: "POST", body, auth: false, read: true }),
  passkeyFactorComplete: (body: Schemas["PasskeyFactorCompleteRequest"]) =>
    request<TokenPair>("/auth/passkey-factor/complete", { method: "POST", body, auth: false, read: true }),
  // --- passkeys (WebAuthn) ---
  listPasskeys: () =>
    request<{ id: string; name: string; created_at: string; last_used_at: string | null }[]>(
      "/auth/passkeys",
    ),
  passkeyRegisterBegin: (body: Schemas["PasskeyRegisterBeginRequest"]) =>
    request<Record<string, unknown>>("/auth/passkeys/register/begin", { method: "POST", body }),
  passkeyRegisterComplete: (body: { credential: unknown; name: string }) =>
    request<{ id: string; name: string }>("/auth/passkeys/register/complete", {
      method: "POST",
      body,
    }),
  deletePasskey: (id: string, body: Schemas["PasskeyRegisterBeginRequest"]) =>
    request<void>(`/auth/passkeys/${seg(id)}`, { method: "DELETE", body }),
  passkeyLoginBegin: (email?: string) =>
    request<{ handle: string; options: Record<string, unknown> }>("/auth/passkeys/login/begin", {
      method: "POST",
      body: { email: email || null },
      auth: false,
      read: true,
    }),
  passkeyLoginComplete: (body: { handle: string; credential: unknown }) =>
    request<Schemas["BrowserSessionOut"] | Schemas["TwofaChallengeOut"]>(
      "/auth/passkeys/login/complete",
      { method: "POST", body, auth: false, read: true },
    ),
  // --- two-factor auth (TOTP) ---
  twofaStatus: (opts: { timeoutMs?: number } = {}) => opts.timeoutMs === undefined
    ? request<Schemas["TwoFAStatus"]>("/auth/2fa/status")
    : requestWithin<Schemas["TwoFAStatus"]>("/auth/2fa/status", {}, opts.timeoutMs),
  // Setup needs the current password; it writes only a pending secret.
  twofaSetup: (body: Schemas["TwoFASetupRequest"]) =>
    requestWithin<{ secret: string; uri: string }>("/auth/2fa/setup", { method: "POST", body }, FORM_WRITE_TIMEOUT_MS),
  // Enable and disable replace the session: the answer's nested `session` publishes through the
  // ONE credential-change lock before the envelope (codes, generation) returns. The change is
  // never retried; after a lost answer the next refresh settles it. `null`: it was saved, but
  // the codes are gone. TWIN: Android DossierMDRepository.twofaEnable ↔ iOS
  // DossierMDRepository.twofaEnable.
  // The nested session is published, then stripped: nothing else may keep session authority.
  twofaEnable: async (body: Schemas["TwoFAEnableRequest"]): Promise<Omit<Schemas["TwoFAEnableResponse"], "session"> | null> => {
    const out = await changeOnFreshAccess<Schemas["TwoFAEnableResponse"]>("/auth/2fa/enable", body, CHANGE_NOT_SAVED, (r) => r.session, FORM_WRITE_TIMEOUT_MS);
    if (!out) return null;
    const { session: _published, ...envelope } = out;
    return envelope;
  },
  twofaAcknowledge: (body: Schemas["TwoFARecoveryAcknowledgeRequest"]) =>
    requestWithin<void>("/auth/2fa/recovery/acknowledge", { method: "POST", body, retry: false }, FORM_WRITE_TIMEOUT_MS),
  twofaDisable: async (code: string, proof: Omit<Schemas["TwoFACodeRequest"], "code">) => {
    await changeOnFreshAccess<Schemas["TwoFADisableResponse"] | undefined>("/auth/2fa/disable", { code, ...proof }, CHANGE_NOT_SAVED, (r) => r?.session, FORM_WRITE_TIMEOUT_MS);
  },
  twofaVerify: (challenge: string, code: string, proof?: Pick<Schemas["TwoFAVerifyRequest"], "preauth_nonce" | "attempt_grant">) =>
    request<TokenPair>("/auth/2fa/verify", {
      method: "POST",
      body: { challenge, code, ...proof },
      auth: false,
      read: true,
    }),
  changePassword: async (current_password: string, new_password: string, proof?: Pick<Schemas["ChangePasswordRequest"], "preauth_nonce" | "attempt_grant" | "totp_code">) =>
    changePasswordOnFreshAccess("/auth/change-password", { current_password, new_password, ...proof }),
  verifySignup: (email: string, code: string, password: string) =>
    request<RegisterResponse>("/auth/register/verify", {
      method: "POST",
      body: { email, code: normalizeCode(code), password },
      auth: false,
    }),
  resendSignup: (email: string) =>
    request<Schemas["VerificationSentOut"]>("/auth/register/resend", {
      method: "POST",
      body: { email },
      auth: false,
    }),
  changeEmail: (new_email: string, current_password: string, proof?: Pick<Schemas["ChangeEmailRequest"], "preauth_nonce" | "attempt_grant" | "totp_code" | "passkey_handle" | "passkey_assertion" | "opaque_ceremony_id" | "opaque_ke3" | "opaque_rebind">) =>
    // 202 + body when this server verifies new addresses; 204 (undefined) when it doesn't.
    request<Schemas["ChangeEmailStartOut"] | undefined>("/auth/change-email", {
      method: "POST",
      body: { new_email, current_password, ...proof },
    }),
  startEmailVerify: () =>
    request<Schemas["VerificationSentOut"]>("/auth/email/verify", { method: "POST" }),
  confirmEmail: (code: string) =>
    request<void>("/auth/email/confirm", { method: "POST", body: { code: normalizeCode(code) } }),
  resendEmailCode: () =>
    request<Schemas["VerificationSentOut"]>("/auth/email/resend", { method: "POST" }),
  // An explicit confirmation of an opened verification link.
  verifyEmailLink: (handle: CapabilityHandle, password?: string) =>
    request<Schemas["BrowserSignupLinkOut"] | Schemas["EmailNonIssuingOut"]>("/capabilities/verify_email/confirm", {
      method: "POST",
      body: password === undefined ? {} : { password },
      auth: false,
      headers: capability(handle),
    }),
  requestPasswordReset: (email: string, evidence?: Pick<Schemas["RequestResetRequest"], "prior_mail_token" | "prior_signin_code">) =>
    request<void>("/auth/request-reset", { method: "POST", body: { email, ...evidence }, auth: false, retry: false }),
  // Self-service password reset with your recovery phrase when the email link is unreachable.
  // Sign-in is a separate step. Uniform 400 on any mismatch (no account enumeration).
  recoverAccount: (body: { email: string; recovery_code: string; new_password: string }) =>
    request<void>("/auth/recover-account", { method: "POST", body, auth: false }),
  // An opened reset link: the same single-use reset; sign in separately.
  // 204 applied it; 202 only placed a hold: nothing has changed yet.
  resetPassword: (handle: CapabilityHandle, new_password: string) =>
    request<Schemas["PasswordResetHeldOut"] | undefined>("/capabilities/reset/confirm", {
      method: "POST",
      body: { new_password },
      auth: false,
      headers: capability(handle),
    }),
  // A mailed rescue link: public, sent once by an explicit press, never replayed.
  rescueAccount: (token: string) =>
    request<Schemas["AccountRescueOut"]>("/auth/rescue", { method: "POST", body: { token }, auth: false, retry: false }),
  // Cancelling needs the current password or a passkey made before the reset was requested.
  cancelResetHold: (body: Schemas["ResetHoldCancelRequest"]) => request<void>("/auth/reset-hold", { method: "DELETE", body }),
  securityActivity: (params: { limit?: number; before?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.before) query.set("before", params.before);
    const qs = query.toString();
    return request<Schemas["SecurityActivityOut"][]>(`/me/security-activity${qs ? `?${qs}` : ""}`);
  },
  getCloseAccountPreview: () => request<Schemas["ClosePreviewOut"]>("/auth/close-account/preview"),
  // Re-auth is required when closure removes family data; omitted choices retain everything.
  closeAccount: (
    shared_data: "revoke" | "keep",
    choices?: Pick<Schemas["CloseAccountRequest"], "password" | "totp_code" | "shared_families" | "preauth_nonce" | "attempt_grant">
      & { passkey_handle?: string; passkey_assertion?: Record<string, unknown> },
  ) =>
    request<Schemas["CloseAccountResponse"]>("/auth/close-account", {
      method: "POST",
      body: { confirm: true, shared_data, ...choices },
    }),
  // --- developer API keys (Settings → Advanced → Developer) ---
  apiScopes: () => request<Schemas["ApiScopeOut"][]>("/me/api-tokens/scopes"),
  listApiTokens: () => request<Schemas["ApiTokenOut"][]>("/me/api-tokens"),
  // The response's `token` field is present ONLY here — shown once, never again.
  createApiToken: (body: Schemas["ApiTokenCreate"]) =>
    requestWithin<Schemas["ApiTokenOut"]>("/me/api-tokens", { method: "POST", body, familyIdOverride: body.family_id ?? undefined }, FORM_WRITE_TIMEOUT_MS),
  revokeApiToken: (id: string) => request<void>(`/me/api-tokens/${seg(id)}`, { method: "DELETE" }),
  apiTokenUsage: (id: string, days = 30) =>
    request<Schemas["ApiUsageOut"]>(`/me/api-tokens/${seg(id)}/usage?days=${days}`),

  // --- AI assistants (patient MCP connector; flag mcp_connector) ---
  mcpOverview: () => request<Schemas["McpOverviewOut"]>("/me/mcp"),
  // An outward share: callers wrap it in withSharingAuth. The raw `token` is returned only here.
  createMcpToken: (body: Schemas["McpTokenCreate"], opts?: CreateOptions) =>
    requestWithin<Schemas["McpTokenCreatedOut"]>("/me/mcp/tokens", { method: "POST", body, headers: idempotencyHeader(opts), familyIdOverride: body.family_id }, FORM_WRITE_TIMEOUT_MS),
  revokeMcpGrant: (id: string) =>
    requestWithin<void>(`/me/mcp/grants/${seg(id)}`, { method: "DELETE" }, FORM_WRITE_TIMEOUT_MS),
  mcpAuthorizeRequest: (handle: string) =>
    request<Schemas["McpAuthorizeRequestOut"]>(`/me/mcp/authorize/${seg(handle)}`),
  // Approving is an outward share (withSharingAuth); the request handle is single use.
  decideMcpAuthorization: (handle: string, body: Schemas["McpAuthorizeDecision"], opts?: CreateOptions) =>
    requestWithin<Schemas["McpAuthorizeRedirectOut"]>(`/me/mcp/authorize/${seg(handle)}`, { method: "POST", body, headers: idempotencyHeader(opts), familyIdOverride: body.family_id }, FORM_WRITE_TIMEOUT_MS),
  // Denying shares nothing, so it needs no sharing proof (the server checks it on approve only).
  denyMcpAuthorization: (handle: string, familyId: string) =>
    requestWithin<Schemas["McpAuthorizeRedirectOut"]>(`/me/mcp/authorize/${seg(handle)}`, { method: "POST", body: { family_id: familyId, scope: "read", approve: false } }, FORM_WRITE_TIMEOUT_MS),

  // --- signed-in devices (sessions) ---
  // Server-side sign-out of THIS device (revokes its refresh token); best-effort — the
  // client discards its tokens regardless (see AuthProvider.logout).
  logout: () => browserSession.logout(),
  listDevices: () => request<Schemas["DeviceOut"][]>("/me/devices"),
  revokeDevice: (id: string) => request<void>(`/me/devices/${seg(id)}/revoke`, { method: "POST" }),
  // Sign out everywhere: kills every session including this one (token_version bump).
  revokeAllDevices: () => request<void>("/me/devices/revoke-all", { method: "POST" }),

  // --- user / units ---
  me: () => request<Me>("/me"),
  // A new family needs the leave re-auth fields (password, TOTP, owner admission, passkey).
  createUnit: (body: Schemas["UnitCreate"]) => request<UnitCreated>("/units", { method: "POST", body }),
  renameUnit: (familyId: string, name: string) =>
    request<Unit>(`/units/${seg(familyId)}`, { method: "PATCH", body: { name } }),
  updateUnit: (
    familyId: string,
    body: {
      name?: string;
      preferred_taxonomy?: string;
      default_private?: boolean;
      nutrition_units?: "metric" | "imperial";
      hide_past_reminders?: boolean;
      caregiver_digest_enabled?: boolean;
      digest_email_enabled?: boolean;
    },
  ) =>
    request<Unit>(`/units/${seg(familyId)}`, { method: "PATCH", body }),
  unitUsage: (familyId: string) => request<UnitUsage>(`/families/${seg(familyId)}/usage`),
  // Reissue (invalidate + mint fresh) this unit's recovery phrase — owner/admin only, re-auth
  // with the caller's current password. The new phrase is returned ONCE (never shown again).
  reissueRecoveryPhrase: (familyId: string, password: string, proof?: Pick<Schemas["RecoveryReissueRequest"], "preauth_nonce" | "attempt_grant" | "totp_code" | "opaque_ceremony_id" | "opaque_ke3"> & { passkey_handle?: string; passkey_assertion?: Record<string, unknown> }) =>
    request<{ recovery_phrase: string }>(`/units/${seg(familyId)}/recovery-phrase`, {
      method: "POST",
      body: { password, ...proof },
    }),
  // Update the signed-in user's own profile (display name + self-declared country).
  // Site administration lives in the SEPARATE operator console (admin/ app); the
  // patient web SPA no longer carries an admin surface.
  updateProfile: (body: Schemas["ProfileUpdate"]) => request<Me>("/me", { method: "PATCH", body }),
  // Resolved feature-flag map for the current user; absent key ⇒ enabled.
  featureFlags: (familyId?: string, signal?: AbortSignal) => request<Record<string, boolean>>(`/feature-flags${familyId ? `?family_id=${encodeURIComponent(familyId)}` : ""}`, { signal }),
  // Global search across people, documents, records (decrypted titles), and lab panels.
  // Twins: Android / iOS ApiService.search; only foreground search opts in.
  search: (familyId: string, q: string, includeOwnPrivateRegimen = false, signal?: AbortSignal) =>
    request<SearchResults>(`/families/${seg(familyId)}/search?q=${encodeURIComponent(q)}&include_own_private_regimen=${includeOwnPrivateRegimen}`, { signal }),

  auditLog: (familyId: string, filters: AuditFilters = {}, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (filters.view) q.set("view", filters.view);
    if (filters.action) q.set("action", filters.action);
    if (filters.actor) q.set("actor", filters.actor);
    if (filters.q) q.set("q", filters.q);
    if (filters.start) q.set("start", filters.start);
    if (filters.end) q.set("end", filters.end);
    return historyRead<AuditEntry>(`/families/${seg(familyId)}/audit`, q, page);
  },
  // Searches the curated common concepts (always returned) plus the bulk-imported
  // full ICD-10/SNOMED set under the unit's preferred taxonomy — but only when `q`
  // is non-empty, so always pass the typed text to reach the full set.
  conditionCatalog: (familyId: string, params?: { q?: string; category?: string }, signal?: AbortSignal) => {
    const p = new URLSearchParams();
    if (params?.q) p.set("q", params.q);
    if (params?.category) p.set("category", params.category);
    const qs = p.toString();
    return request<ConditionCatalogOut>(
      `/families/${seg(familyId)}/condition-catalog${qs ? `?${qs}` : ""}`, { signal }
    );
  },
  listUnits: () => request<Unit[]>("/units"),
  inviteMember: (
    familyId: string,
    input: { email: string; role?: string; member_id?: string; name?: string },
    opts?: CreateOptions,
  ) =>
    request<Invitation>(`/units/${seg(familyId)}/invitations`, {
      method: "POST",
      body: input,
      headers: idempotencyHeader(opts),
    }),
  // Invite a MANAGED person (no login) to set up their OWN account and take their record
  // with them — the mirror image of `inviteMember(member_id=…)` ("a login IN this family").
  // Accepting runs the move-out with the retention / connection choices captured here.
  createGraduationInvite: (
    familyId: string,
    memberId: string,
    body: Schemas["GraduationInviteCreate"],
    opts?: CreateOptions,
  ) =>
    request<Invitation>(`/families/${seg(familyId)}/members/${seg(memberId)}/graduation-invite`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  listInvitations: (familyId: string) =>
    request<Invitation[]>(`/units/${seg(familyId)}/invitations`),
  cancelInvitation: (familyId: string, invitationId: string) =>
    request<void>(`/units/${seg(familyId)}/invitations/${seg(invitationId)}`, { method: "DELETE" }),
  resendInvitation: (familyId: string, invitationId: string, opts?: CreateOptions) =>
    request<Invitation>(`/units/${seg(familyId)}/invitations/${seg(invitationId)}/resend`, {
      method: "POST",
      headers: idempotencyHeader(opts),
    }),
  // Invitations opened from mail: the handle names the offer or its proof; no
  // request carries the raw invitation token.
  startInvitationAccept: (handle: CapabilityHandle) =>
    request<Schemas["InvitationProofSentOut"]>("/invitations/accept/start", { method: "POST", body: {}, headers: capability(handle) }),
  acceptInvitation: (handle: CapabilityHandle, input: Schemas["CapabilityInvitationAcceptRequest"]) =>
    request<Unit>("/capabilities/invite/accept", { method: "POST", body: input, headers: capability(handle) }),
  lookupInvitation: (handle: CapabilityHandle) =>
    request<InvitationLookup>("/capabilities/invite/preview", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle),
    }),
  registerAndAccept: (handle: CapabilityHandle, input: Schemas["RegisterAndAcceptRequest"]) =>
    request<Schemas["InvitationProofSentOut"]>("/auth/register-and-accept", { method: "POST", body: input, auth: false, headers: capability(handle) }),
  registerAndGraduate: (handle: CapabilityHandle, input: Schemas["RegisterAndGraduateRequest"]) =>
    request<Schemas["InvitationProofSentOut"]>("/auth/register-and-graduate", { method: "POST", body: input, auth: false, headers: capability(handle) }),
  verifyInvitation: (
    handle: CapabilityHandle,
    input: Schemas["InvitationVerifyRequest"],
    graduationKey?: string | null,
  ) =>
    request<Schemas["BrowserInvitationVerifiedOut"]>("/auth/invitations/verify", {
      method: "POST",
      body: input,
      auth: false,
      headers: {
        ...capability(handle),
        ...(graduationKey ? { "X-Graduation-Key": graduationKey } : {}),
      },
    }),

  // --- family users / memberships (Users page) ---
  listMemberships: (familyId: string) =>
    request<Membership[]>(`/families/${seg(familyId)}/memberships`),
  updateMembership: (familyId: string, userId: string, role: string) =>
    request<Membership>(`/families/${seg(familyId)}/memberships/${seg(userId)}`, {
      method: "PATCH",
      body: { role },
    }),
  confirmMembershipRole: (familyId: string, userId: string) =>
    request<Membership>(`/families/${seg(familyId)}/memberships/${seg(userId)}/confirm-role`, { method: "POST" }),
  declineMembershipRole: (familyId: string, userId: string) =>
    request<Membership>(`/families/${seg(familyId)}/memberships/${seg(userId)}/decline-role`, { method: "POST" }),
  removeMembership: (familyId: string, userId: string) =>
    request<void>(`/families/${seg(familyId)}/memberships/${seg(userId)}`, { method: "DELETE" }),

  // --- members & tree ---
  listMembers: (familyId: string) => request<Member[]>(`/families/${seg(familyId)}/members`),
  getMember: (familyId: string, memberId: string) =>
    request<Member>(`/families/${seg(familyId)}/members/${seg(memberId)}`),
  // `cause_of_death` (+ `_hereditary`) are write-only: on the transition to deceased the
  // server records them as a hereditary condition, not a member column (so not on Member).
  // `relationship` relates the new person to someone already here in the SAME transaction —
  // build it with lib/relationships.ts newMemberRelationship; a failure saves nothing.
  createMember: (
    familyId: string,
    body: Partial<Member> & {
      display_name: string;
      cause_of_death?: string;
      cause_of_death_hereditary?: boolean;
      relationship?: Schemas["NewMemberRelationship"];
    },
    opts?: CreateOptions,
  ) =>
    request<Member>(`/families/${seg(familyId)}/members`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateMember: (
    familyId: string,
    memberId: string,
    body: Partial<Member> & { cause_of_death?: string; cause_of_death_hereditary?: boolean },
  ) => request<Member>(`/families/${seg(familyId)}/members/${seg(memberId)}`, { method: "PATCH", body }),
  // The re-auth fields ride as a JSON body on the DELETE.
  deleteMember: (familyId: string, memberId: string, body: Schemas["MemberDeleteRequest"]) =>
    request<Schemas["ErasureAcceptedOut"] | undefined>(`/families/${seg(familyId)}/members/${seg(memberId)}`, { method: "DELETE", body }),
  leaveFamily: (familyId: string, body: Schemas["LeaveFamilyRequest"]) =>
    request<Schemas["LeaveFamilyOut"]>(`/families/${seg(familyId)}/leave`, { method: "POST", body }),
  // Move a login member out into their OWN new personal family, seeded with their data. Their
  // person stays here as managed (history retained); optionally auto-link the two families.
  // Returns the NEW family's one-time recovery phrase (shown ONCE, never again).
  moveOutMember: (familyId: string, memberId: string, body: Schemas["MoveOutRequest"]) =>
    request<Schemas["MoveOutResult"]>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/move-out`,
      { method: "POST", body },
    ),
  // Link the caller's login to an existing (unclaimed) person — "is this you?" — and retire
  // their own empty starter profile. See ClaimSelfDialog.
  claimSelf: (familyId: string, memberId: string, grantToken: string) =>
    request<Member>(`/families/${seg(familyId)}/members/${seg(memberId)}/claim-self`, { method: "POST", body: { grant_token: grantToken } }),
  createClaimGrant: (familyId: string, memberId: string, body: Schemas["ClaimGrantCreate"], opts?: CreateOptions) =>
    request<Schemas["ClaimGrantOut"]>(`/families/${seg(familyId)}/members/${seg(memberId)}/claim-grants`, { method: "POST", body, headers: idempotencyHeader(opts) }),
  revokeClaimGrants: (familyId: string, memberId: string) =>
    request<void>(`/families/${seg(familyId)}/members/${seg(memberId)}/claim-grants`, { method: "DELETE" }),
  // Hereditary conditions recorded for this person's blood relatives (their inherited
  // risk), derived server-side with relation/degree relative to this person.
  hereditaryRisk: (familyId: string, memberId: string, signal?: AbortSignal) =>
    request<HereditaryRiskItem[]>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/hereditary-risk`, { signal }
    ),
  // --- physician report share links (time-boxed, section-scoped public report) ---
  listReportLinks: (familyId: string, memberId: string) =>
    request<ReportShareLink[]>(`/families/${seg(familyId)}/members/${seg(memberId)}/report-links`),
  createReportLink: (
    familyId: string,
    memberId: string,
    body: {
      sections: ReportSection[];
      expires_in_days: number;
      password_protect?: boolean;
      recipient_email?: string | null;
      condition_ids?: string[];
      hub_ref?: string | null;
      window_days?: number | null;
      // The receipt from previewReport for exactly this scope (409 without one).
      review_token?: string;
      label?: string | null;
    },
    opts?: CreateOptions,
  ) =>
    request<ReportShareLink>(`/families/${seg(familyId)}/members/${seg(memberId)}/report-links`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  // What the doctor will see + a ten-minute review receipt; creates nothing.
  // The receipt lives only in component memory — never a URL, cache, storage or queue.
  previewReport: (familyId: string, memberId: string, body: ReportPreviewRequest) =>
    request<ReportPreview>(`/families/${seg(familyId)}/members/${seg(memberId)}/report-preview`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  revokeReportLink: (familyId: string, linkId: string) =>
    request<void>(`/families/${seg(familyId)}/report-links/${seg(linkId)}`, { method: "DELETE" }),
  // --- device-sealed outward copies (ADR-0061): prepare → seal on this device → upload → activate.
  // Nothing here carries the link key or the password: the upload is the sealed envelope, and
  // activate sends only the password layer's salt and verifier.
  prepareReportLink: (familyId: string, memberId: string, body: Schemas["ReportLinkPrepare"], opts?: CreateOptions) =>
    request<Schemas["OutwardPrepared"]>(`/families/${seg(familyId)}/members/${seg(memberId)}/report-links/prepare`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  prepareDocumentLink: (familyId: string, documentId: string, body: Schemas["SealedDocumentLinkPrepare"], opts?: CreateOptions) =>
    request<Schemas["OutwardPrepared"]>(`/families/${seg(familyId)}/documents/${seg(documentId)}/share-links/prepare`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  prepareCollectionLink: (familyId: string, collectionId: string, body: Schemas["SealedDocumentLinkPrepare"], opts?: CreateOptions) =>
    request<Schemas["OutwardPrepared"]>(`/families/${seg(familyId)}/collections/${seg(collectionId)}/share-links/prepare`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  uploadOutwardBlob: (familyId: string, blobId: string, envelope: Uint8Array) =>
    request<void>(`/families/${seg(familyId)}/outward-blobs/${seg(blobId)}`, {
      method: "PUT",
      body: new Blob([envelope as BlobPart], { type: "application/octet-stream" }),
    }),
  activateReportLink: (familyId: string, linkId: string, body: Schemas["SealedLinkActivate"]) =>
    request<Schemas["SealedLinkCreated"]>(`/families/${seg(familyId)}/report-links/${seg(linkId)}/activate`, {
      method: "POST",
      body,
    }),
  activateShareLink: (familyId: string, linkId: string, body: Schemas["SealedLinkActivate"]) =>
    request<Schemas["SealedLinkCreated"]>(`/families/${seg(familyId)}/share-links/${seg(linkId)}/activate`, {
      method: "POST",
      body,
    }),
  outwardPending: (familyId: string, privateKeys: boolean) =>
    request<Schemas["OutwardPendingOut"]>(
      `/families/${seg(familyId)}/outward/pending${privateKeys ? "?private_keys=true" : ""}`,
    ),
  prepareScheduleRun: (familyId: string, scheduleId: string) =>
    request<Schemas["OutwardPrepared"]>(`/families/${seg(familyId)}/report-schedules/${seg(scheduleId)}/runs/prepare`, {
      method: "POST",
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  activateScheduleRun: (familyId: string, scheduleId: string, runId: string) =>
    request<void>(`/families/${seg(familyId)}/report-schedules/${seg(scheduleId)}/runs/${seg(runId)}/activate`, {
      method: "POST",
    }),
  prepareEmergencySnapshot: (familyId: string, grantId: string) =>
    request<Schemas["OutwardPrepared"]>(`/families/${seg(familyId)}/breakglass/grants/${seg(grantId)}/snapshot/prepare`, {
      method: "POST",
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  activateEmergencySnapshot: (familyId: string, grantId: string, body: Schemas["EmergencySnapshotActivate"]) =>
    request<void>(`/families/${seg(familyId)}/breakglass/grants/${seg(grantId)}/snapshot/activate`, {
      method: "POST",
      body,
    }),
  // --- DIY condition hubs — a hub id may be VIRTUAL ("r:<record>:<n>"), so
  // every hub path segment is encoded. Hub-data is a READ sent as POST (the unsaved tile list
  // is too long for a query string); it is named get… so the story harness never echo-mocks it.
  listHubTemplates: (familyId: string) => request<HubTemplate[]>(`/families/${seg(familyId)}/hub-templates`),
  listMemberHubs: (familyId: string, memberId: string) =>
    request<HubSummary[]>(`/families/${seg(familyId)}/members/${seg(memberId)}/hubs`),
  getHub: (familyId: string, hubId: string) =>
    request<Hub>(`/families/${seg(familyId)}/hubs/${encodeURIComponent(hubId)}`),
  createHub: (familyId: string, memberId: string, body: HubCreate, opts?: CreateOptions) =>
    request<Hub>(`/families/${seg(familyId)}/members/${seg(memberId)}/hubs`, { method: "POST", body, headers: idempotencyHeader(opts) }),
  updateHub: (familyId: string, hubId: string, body: HubUpdate) =>
    request<Hub>(`/families/${seg(familyId)}/hubs/${encodeURIComponent(hubId)}`, { method: "PUT", body }),
  deleteHub: (familyId: string, hubId: string, revert = false) =>
    request<void>(`/families/${seg(familyId)}/hubs/${encodeURIComponent(hubId)}${revert ? "?revert=true" : ""}`, { method: "DELETE" }),
  setHubHidden: (familyId: string, hubId: string, hidden: boolean) =>
    request<HubSummary>(
      `/families/${seg(familyId)}/hubs/${encodeURIComponent(hubId)}/${hidden ? "hide" : "unhide"}`,
      { method: "POST" },
    ),
  listHubSeries: (familyId: string, memberId: string) =>
    request<HubSeries[]>(`/families/${seg(familyId)}/members/${seg(memberId)}/hub-series`),
  getHubData: (familyId: string, memberId: string, body: HubDataRequest) =>
    // One decrypt pass over every tile's series — a real read on a long window.
    request<HubData>(`/families/${seg(familyId)}/members/${seg(memberId)}/hub-data`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  getHubSharePreview: (familyId: string, hubId: string) =>
    request<HubSharePreview>(`/families/${seg(familyId)}/hubs/${encodeURIComponent(hubId)}/share-preview`),
  // --- reports builder (authenticated assembly + saved templates + email schedules) ---
  // Assemble the report for the signed-in user (print/preview) — no link is minted.
  getMemberReport: (
    familyId: string,
    memberId: string,
    opts?: { sections?: ReportSection[]; window_days?: number | null; tz?: string },
  ) => {
    const params = new URLSearchParams();
    // Omitted = the server's safe defaults; a given list is always sent.
    if (opts?.sections) params.set("sections", opts.sections.join(","));
    if (opts?.window_days) params.set("window_days", String(opts.window_days));
    params.set("tz", opts?.tz || effectiveTimeZone() || "UTC");
    const qs = params.toString();
    // The whole feed is assembled server-side through the crypto boundary — on a large unit
    // that is real work, not a lookup.
    return request<Report>(`/families/${seg(familyId)}/members/${seg(memberId)}/report${qs ? `?${qs}` : ""}`, {
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    });
  },
  listReportTemplates: (familyId: string) =>
    request<ReportTemplate[]>(`/families/${seg(familyId)}/report-templates`),
  createReportTemplate: (
    familyId: string,
    body: {
      member_id: string;
      name: string;
      sections: ReportSection[];
      window_days?: number | null;
      review_token?: string;
    },
   opts?: CreateOptions) => request<ReportTemplate>(`/families/${seg(familyId)}/report-templates`, { method: "POST", headers: idempotencyHeader(opts), body }),
  updateReportTemplate: (
    familyId: string,
    templateId: string,
    body: {
      name?: string;
      sections?: ReportSection[];
      window_days?: number | null;
      member_id?: string;
      review_token?: string;
    },
    // Widening a scheduled template's scope is a sharing step-up (428 → withSharingAuth).
    opts?: { stepUp?: string },
  ) =>
    request<ReportTemplate>(`/families/${seg(familyId)}/report-templates/${seg(templateId)}`, {
      method: "PATCH",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteReportTemplate: (familyId: string, templateId: string) =>
    request<void>(`/families/${seg(familyId)}/report-templates/${seg(templateId)}`, { method: "DELETE" }),
  listReportSchedules: (familyId: string) =>
    request<ReportSchedule[]>(`/families/${seg(familyId)}/report-schedules`),
  createReportSchedule: (
    familyId: string,
    body: {
      template_id: string;
      recipient_email: string;
      cadence: ReportCadence;
      shows_password?: boolean;
    },
    opts?: CreateOptions,
  ) =>
    request<Schemas["ReportScheduleCreated"]>(`/families/${seg(familyId)}/report-schedules`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  replaceReportSchedulePassword: (familyId: string, scheduleId: string) =>
    request<Schemas["ReportSchedulePasswordOut"]>(
      `/families/${seg(familyId)}/report-schedules/${seg(scheduleId)}/password`,
      { method: "POST" },
    ),
  updateReportSchedule: (
    familyId: string,
    scheduleId: string,
    body: { recipient_email?: string; cadence?: ReportCadence; active?: boolean; sealed_keys?: Schemas["SealedScheduleKeys"] },
    opts?: CreateOptions,
  ) =>
    request<ReportSchedule>(`/families/${seg(familyId)}/report-schedules/${seg(scheduleId)}`, {
      method: "PATCH",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteReportSchedule: (familyId: string, scheduleId: string) =>
    request<void>(`/families/${seg(familyId)}/report-schedules/${seg(scheduleId)}`, { method: "DELETE" }),
  // Public, no-auth metadata for an opened report link (does it need a password?).
  getSharedReportMeta: (handle: CapabilityHandle) =>
    request<ReportShareMeta>("/capabilities/report/meta", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle),
    }),
  // Public, no-auth read of an opened report (404 when the link is gone, 401 when a password
  // is required/incorrect). The password rides its header, never a URL.
  getSharedReport: (handle: CapabilityHandle, password?: string) =>
    request<Report>("/capabilities/report/content", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle, password),
    }),
  // Public, no-auth read of a device-sealed report's envelope. A password-protected copy is
  // opened with `auth` (derived from the password on this device), never the password itself.
  getSealedReport: async (handle: CapabilityHandle, auth?: string): Promise<Uint8Array> => {
    const res = await request<Response>("/capabilities/report/sealed", {
      method: "POST", body: {}, auth: false, raw: true, read: true, headers: sealedCapability(handle, auth),
    });
    return new Uint8Array(await res.arrayBuffer());
  },
  createRelationship: (
    familyId: string,
    body: {
      from_member_id: string;
      to_member_id: string;
      relation_type: string;
      link_shared_parents?: boolean;
      half?: boolean;
      biological?: boolean;
    },
    opts?: CreateOptions,
  ) =>
    request<Relationship>(`/families/${seg(familyId)}/relationships`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  listRelationships: (familyId: string) =>
    request<Relationship[]>(`/families/${seg(familyId)}/relationships`),
  deleteRelationship: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/relationships/${seg(id)}`, { method: "DELETE" }),
  tree: (familyId: string) => request<TreeResponse>(`/families/${seg(familyId)}/tree`),

  // --- source-bounded record explanations ---
  recordExplanationCapability: (familyId: string, signal?: AbortSignal) =>
    request<Schemas["CapabilityOut"]>(`/families/${seg(familyId)}/record-explanations/capability`, { signal }),
  recordExplanationSource: (familyId: string, source: Schemas["SourceRef"], signal?: AbortSignal) =>
    request<Schemas["SourcePreviewOut"]>(
      `/families/${seg(familyId)}/record-explanations/sources/${source.kind}/${seg(source.id)}`,
      { signal },
    ),
  createRecordExplanation: (familyId: string, body: Schemas["ExplanationCreate"], signal?: AbortSignal) =>
    request<Schemas["ExplanationOut"]>(`/families/${seg(familyId)}/record-explanations`, {
      method: "POST",
      body,
      signal,
    }),
  getRecordExplanation: (familyId: string, explanationId: string, signal?: AbortSignal) =>
    request<Schemas["ExplanationOut"]>(
      `/families/${seg(familyId)}/record-explanations/${seg(explanationId)}`,
      { signal },
    ),
  saveRecordExplanationQuestions: (familyId: string, id: string, indices: number[], signal?: AbortSignal) =>
    request<Schemas["ExplanationOut"]>(`/families/${seg(familyId)}/record-explanations/${seg(id)}/saved-questions`, {
      method: "PUT", body: { indices }, signal,
    }),
  listSavedRecordExplanationQuestions: (familyId: string, memberId: string, cursor?: string, signal?: AbortSignal) => {
    const query = new URLSearchParams({ member_id: memberId });
    if (cursor) query.set("cursor", cursor);
    return request<Schemas["SavedQuestionsPage"]>(`/families/${seg(familyId)}/record-explanations/saved-questions?${query}`, { signal });
  },
  deleteRecordExplanation: (familyId: string, explanationId: string) =>
    request<void>(`/families/${seg(familyId)}/record-explanations/${seg(explanationId)}`, {
      method: "DELETE",
    }),
  recordExplanationCacheStatus: (familyId: string, ids: string[]) => {
    const query = ids.map((id) => `ids=${encodeURIComponent(id)}`).join("&");
    return request<Schemas["CacheStatusOut"][]>(
      `/families/${seg(familyId)}/record-explanations/cache-status?${query}`,
    );
  },

  // --- records ---
  listRecords: (
    familyId: string,
    params?: {
      member_id?: string;
      record_type?: string;
      is_hereditary?: boolean;
      limit?: number;
      offset?: number;
    }, signal?: AbortSignal
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.record_type) q.set("record_type", params.record_type);
    if (params?.is_hereditary != null) q.set("is_hereditary", String(params.is_hereditary));
    if (params?.limit != null) q.set("limit", String(params.limit));
    if (params?.offset != null) q.set("offset", String(params.offset));
    const qs = q.toString();
    return request<MedicalRecord[]>(`/families/${seg(familyId)}/records${qs ? `?${qs}` : ""}`, { signal });
  },
  createRecord: (
    familyId: string,
    body: RecordCreateBody,
    opts?: CreateOptions,
  ) =>
    request<MedicalRecord>(`/families/${seg(familyId)}/records`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  getRecord: (familyId: string, recordId: string) =>
    request<MedicalRecord>(`/families/${seg(familyId)}/records/${seg(recordId)}`),
  updateRecord: (
    familyId: string,
    recordId: string,
    body: Schemas["RecordUpdate"],
  ) =>
    request<MedicalRecord>(`/families/${seg(familyId)}/records/${seg(recordId)}`, { method: "PATCH", body }),
  deleteRecord: (familyId: string, recordId: string) =>
    request<void>(`/families/${seg(familyId)}/records/${seg(recordId)}`, { method: "DELETE" }),

  // --- calendar / schedule ---
  // Defaults to future events + the last 366 days when no start/end/limit is passed;
  // pass start/end (YYYY-MM-DD) to window a month grid / agenda to what it displays, or
  // start="1900-01-01" where full history is genuinely required (a lifetime timeline).
  listEvents: (
    familyId: string,
    params?: { member_id?: string; status?: string; start?: string; end?: string; limit?: number },
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.status) q.set("status", params.status);
    if (params?.start) q.set("start", params.start);
    if (params?.end) q.set("end", params.end);
    if (params?.limit != null) q.set("limit", String(params.limit));
    // The zone a reminder's time is read in when neither it nor the account names one.
    q.set("viewer_tz", effectiveTimeZone());
    return request<CalendarEvent[]>(`/families/${seg(familyId)}/events?${q}`);
  },
  createEvent: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<CalendarEvent>(`/families/${seg(familyId)}/events`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateEvent: (familyId: string, eventId: string, body: Record<string, unknown>) =>
    request<CalendarEvent>(`/families/${seg(familyId)}/events/${seg(eventId)}`, { method: "PATCH", body }),
  // `scheduledFor` is the occurrence the person answered for: a living reminder's row rolls
  // forward, and the server must never log the dose for the day it has moved on to.
  resolveEvent: (
    familyId: string,
    eventId: string,
    status: "completed" | "cancelled" | "missed",
    scheduledFor: string,
    opts?: CreateOptions,
  ) =>
    request<CalendarEvent>(`/families/${seg(familyId)}/events/${seg(eventId)}/resolve`, {
      method: "POST",
      body: { status, scheduled_for: scheduledFor } satisfies Schemas["EventResolve"],
      headers: idempotencyHeader(opts),
    }),
  deleteEvent: (familyId: string, eventId: string) =>
    request<void>(`/families/${seg(familyId)}/events/${seg(eventId)}`, { method: "DELETE" }),
  listNotifications: (familyId: string) =>
    request<ReminderNotification[]>(`/families/${seg(familyId)}/notifications`),
  caregiverOverview: (familyId: string) =>
    request<CaregiverOverview>(`/families/${seg(familyId)}/caregiver/overview`),
  markNotificationRead: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/notifications/${seg(id)}/read`, { method: "POST" }),
  snoozeNotification: (familyId: string, id: string, minutes: number) =>
    request<void>(`/families/${seg(familyId)}/notifications/${seg(id)}/snooze?minutes=${minutes}`, {
      method: "POST",
    }),

  // --- measurements ---
  // Defaults to the last 90 days when start, end AND limit are all absent. Pass an explicit
  // start (e.g. "1900-01-01") for all-time, or start/end to window to a chart's visible range.
  // `offset` pages newest-first (page 2 = older); `limit` selects the most recent N.
  // `custom_metric` narrows metric_type "other" to ONE custom series, so `limit` counts that
  // series' readings rather than every custom series the person logs.
  listMeasurements: (
    familyId: string,
    params?: {
      member_id?: string;
      metric_type?: string;
      custom_metric?: string;
      tz?: string;
      start?: string;
      end?: string;
      limit?: number;
      offset?: number;
      max_points?: number;
    },
  ) => {
    const bounds = measurementRequestBounds(params);
    const q = new URLSearchParams();
    q.set("tz", bounds.tz);
    if (bounds.start) q.set("start", bounds.start);
    if (bounds.end) q.set("end", bounds.end);
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.metric_type) q.set("metric_type", params.metric_type);
    if (params?.custom_metric) q.set("custom_metric", params.custom_metric);
    if (params?.limit != null) q.set("limit", String(params.limit));
    if (params?.offset != null) q.set("offset", String(params.offset));
    if (params?.max_points) q.set("max_points", String(params.max_points));
    const qs = q.toString();
    return request<Measurement[]>(`/families/${seg(familyId)}/measurements${qs ? `?${qs}` : ""}`);
  },
  /** What names a person's series over the last 90 days: `complete` says `readings` is the whole
   *  window, otherwise it holds each series' first and newest readings (and the body readings that
   *  need review). Never draw a line from, or count, an incomplete one. */
  getMeasurementIndex: (familyId: string, memberId: string) =>
    request<MeasurementIndex>(`/families/${seg(familyId)}/measurements/index?member_id=${encodeURIComponent(memberId)}`),
  /** The newest reading of each series, one decrypt per series: a tile's headline, which a
   *  bucket can never supply. */
  listLatestMeasurements: (familyId: string, params: { member_id: string; active_days: number }) =>
    request<Measurement[]>(
      `/families/${seg(familyId)}/measurements/latest?member_id=${encodeURIComponent(params.member_id)}&active_days=${params.active_days}`,
    ),
  // Bucketed aggregates from the rollup table — one point per day (grain="day") or per hour
  // (grain="hour"), each with the bucket's EXACT min/max, without decrypting the raw rows.
  // Used for wide chart windows so an all-time view is cheap. Returns the envelope
  // {coverage, days}: `coverage.complete === false` means the cache is missing/rebuilding and
  // the caller must fall back to raw (lib/rollup.ts `canRenderBuckets`), `truncated` that the
  // oldest buckets were dropped. Defaults to the last 5 years when start and end are both
  // omitted; a span beyond ~10 years is a 422 (clamp with `clampWindow`).
  getMeasurementsDaily: (
    familyId: string,
    params: {
      member_id?: string;
      metric_type?: string;
      custom_metric?: string;
      grain?: "day" | "hour";
      start?: string;
      end?: string;
      limit?: number;
    },
  ) => {
    const q = new URLSearchParams();
    if (params.member_id) q.set("member_id", params.member_id);
    if (params.metric_type) q.set("metric_type", params.metric_type);
    if (params.custom_metric) q.set("custom_metric", params.custom_metric);
    if (params.grain) q.set("grain", params.grain);
    if (params.start) q.set("start", params.start);
    if (params.end) q.set("end", params.end);
    if (params.limit != null) q.set("limit", String(params.limit));
    const qs = q.toString();
    return request<MeasurementDailyResponse>(
      `/families/${seg(familyId)}/measurements/daily${qs ? `?${qs}` : ""}`,
    );
  },
  /**
   * Reading-level statistics for each metric series in a window, computed server-side over
   * EVERY reading in it.
   *
   * Use this — never `listMeasurements` — for anything about spread, distribution, order
   * statistics or time-in-range. That endpoint's `max_points` min/max-decimates the series,
   * which keeps both extremes of each bucket and discards the middle: right for drawing a
   * line, and it inflates SD/CV and replaces the reading count with a payload size
   *. It deliberately takes no `max_points`.
   */
  getMeasurementsSummary: (
    familyId: string,
    params: {
      member_id?: string;
      metric_type?: string;
      /** One custom series of metric_type "other" — without it the response summarises (and
       *  the server decrypts) every custom series the person logs. */
      custom_metric?: string;
      start?: string;
      end?: string;
      hist_bins?: number;
      /** Ascending time-in-range thresholds; N thresholds return N+1 bands. */
      bands?: number[];
      threshold_unit?: string;
      /** IANA zone for by-hour/by-weekday. "By time of day" means the person's clock. */
      tz?: string;
      /** Day-overlay (AGP) slots: 0 omits the profile, 24 = hourly, 48 = half-hourly. */
      agp_slots?: number;
    },
  ) => {
    const bounds = measurementRequestBounds(params);
    const q = new URLSearchParams();
    q.set("tz", bounds.tz);
    if (bounds.start) q.set("start", bounds.start);
    if (bounds.end) q.set("end", bounds.end);
    if (params.member_id) q.set("member_id", params.member_id);
    if (params.metric_type) q.set("metric_type", params.metric_type);
    if (params.custom_metric) q.set("custom_metric", params.custom_metric);
    if (params.hist_bins != null) q.set("hist_bins", String(params.hist_bins));
    if (params.bands?.length) q.set("bands", params.bands.join(","));
    if (params.threshold_unit != null) q.set("threshold_unit", params.threshold_unit);
    if (params.agp_slots) q.set("agp_slots", String(params.agp_slots));
    const qs = q.toString();
    return request<SeriesSummary[]>(
      `/families/${seg(familyId)}/measurements/summary${qs ? `?${qs}` : ""}`,
    );
  },
  /** Per-metric plausibility bounds. Clients mirror `hard_*` onto their number inputs and
   *  use `soft_*` to ask for confirmation — published so they can't drift from the server. */
  getMeasurementReference: () => request<Schemas["MeasurementReferenceOut"]>("/measurement-reference"),
  batchMeasurements: async (familyId: string, body: Schemas["MeasurementBatch"]): Promise<Omit<Required<Schemas["MeasurementBatchOut"]>, "measurements"> & { measurements: Measurement[] }> => {
    const response=await request<Schemas["MeasurementBatchOut"] | Measurement[]>(`/families/${seg(familyId)}/measurements/batch?report_rejections=true`, {method:"POST",body});
    return Array.isArray(response)
      ? {measurements:response,skipped_cloud:0,skipped_invalid:0,skipped_stored:0,rejected:[]}
      : {...response,skipped_cloud:response.skipped_cloud ?? 0,skipped_invalid:response.skipped_invalid ?? 0,skipped_stored:response.skipped_stored ?? 0,rejected:response.rejected ?? []};
  },
  getMeasurementBounds: () => request<MetricBounds[]>("/measurement-bounds"),
  /**
   * Readings outside the metric's SOFT band — the "these look unusual" review.
   *
   * The bounds stop new corruption; this is how a person finds and fixes rows written before
   * them, since a migration must never rewrite someone's readings unasked
   *. Honours a personal range override.
   */
  getMeasurementOutliers: (
    familyId: string,
    params: { member_id?: string; metric_type?: string; limit?: number; start?: string; end?: string; tz?: string },
  ) => {
    const bounds = measurementRequestBounds(params);
    const q = new URLSearchParams();
    q.set("tz", bounds.tz);
    if (bounds.start) q.set("start", bounds.start);
    if (bounds.end) q.set("end", bounds.end);
    if (params.member_id) q.set("member_id", params.member_id);
    if (params.metric_type) q.set("metric_type", params.metric_type);
    if (params.limit != null) q.set("limit", String(params.limit));
    const qs = q.toString();
    return request<MeasurementOutlier[]>(
      `/families/${seg(familyId)}/measurements/outliers${qs ? `?${qs}` : ""}`,
    );
  },
  createMeasurement: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Measurement | Schemas["MeasurementCreateReplayOut"]>(`/families/${seg(familyId)}/measurements`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateMeasurement: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Measurement>(`/families/${seg(familyId)}/measurements/${seg(id)}`, { method: "PATCH", body }),
  deleteMeasurement: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/measurements/${seg(id)}`, { method: "DELETE" }),
  // --- daily journal (private diary — one entry per person per day) ---
  // `before` is a keyset cursor (entries strictly older than that day) — history is paged,
  // never fetched whole: an unbounded window decrypts every entry ever written.
  listJournalEntries: async (
    familyId: string,
    memberId: string,
    opts?: { start?: string; end?: string; before?: string; limit?: number },
  ) => {
    const params = new URLSearchParams({ member_id: memberId });
    if (opts?.start) params.set("start", opts.start);
    if (opts?.end) params.set("end", opts.end);
    if (opts?.before) params.set("before", opts.before);
    if (opts?.limit != null) params.set("limit", String(opts.limit));
    const rows = await request<JournalEntry[]>(
      `/families/${seg(familyId)}/journal-entries?${params.toString()}`,
    );
    return Promise.all(
      rows.map(async (row) => {
        if (!row.text && row.encrypted_text && row.author_user_id) {
          const decrypted = await decryptClientJournalText(
            row.author_user_id,
            row.entry_date,
            row.encrypted_text,
            { familyId, entryId: row.id },
          );
          if (decrypted !== null) return { ...row, text: decrypted };
        }
        return row;
      }),
    );
  },
  putJournalEntry: async (
    familyId: string,
    body: {
      member_id: string;
      entry_date: string;
      text: string;
      encrypted_text?: string | null;
      mood: number | null;
      tags: string[];
      record_ids: string[];
      expected_updated_at: string | null;
      /** The person agreed to replace a saved entry that can't be opened. */
      replace_unreadable?: boolean;
    },
    opts?: CreateOptions & { sealAuthorUserId?: string | null; entryId?: string | null },
  ) => {
    let wireBody = body;
    if (opts?.sealAuthorUserId && body.text && !body.encrypted_text) {
      const sealed = await requireClientJournalCiphertext(
        opts.sealAuthorUserId,
        body.entry_date,
        body.text,
        { familyId, entryId: opts.entryId },
      );
      wireBody = { ...body, text: "", encrypted_text: sealed };
    }
    const res = await request<JournalEntry | Schemas["IdempotentReplayOut"]>(
      `/families/${seg(familyId)}/journal-entries`,
      { method: "PUT", body: wireBody, headers: idempotencyHeader(opts) },
    );
    if ("entry_date" in res && !res.text && res.encrypted_text && wireBody !== body) {
      return { ...res, text: body.text };
    }
    return res;
  },
  /** Deletes only the version shown (`updated_at`): 409 `journal_entry_conflict` when it changed. */
  deleteJournalEntry: (familyId: string, entry: Pick<JournalEntry, "id" | "updated_at">) =>
    request<void>(
      `/families/${seg(familyId)}/journal-entries/${seg(entry.id)}?expected_updated_at=${seg(entry.updated_at ?? "")}`,
      { method: "DELETE" },
    ),
  // Author-only: open this person's journal to the family, or close it again. Sharing
  // grants READ only.
  setJournalVisibility: (familyId: string, memberId: string, visibility: JournalVisibility) =>
    request<{ member_id: string; journal_visibility: JournalVisibility }>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/journal-visibility`,
      { method: "PATCH", body: { journal_visibility: visibility } },
    ),
  // --- lifestyle: social history + weight goal (one row per person each) ---
  getSocialHistory: (familyId: string, memberId: string) =>
    request<SocialHistory>(`/families/${seg(familyId)}/members/${seg(memberId)}/social-history`),
  putSocialHistory: (
    familyId: string,
    memberId: string,
    body: Omit<SocialHistory, "member_id" | "updated_at">,
  ) =>
    request<SocialHistory>(`/families/${seg(familyId)}/members/${seg(memberId)}/social-history`, {
      method: "PUT",
      body,
    }),
  getWeightGoal: (familyId: string, memberId: string) =>
    request<WeightGoal | null>(`/families/${seg(familyId)}/members/${seg(memberId)}/weight-goal`),
  putWeightGoal: (
    familyId: string,
    memberId: string,
    body: Omit<WeightGoal, "member_id" | "updated_at">,
  ) =>
    request<WeightGoal>(`/families/${seg(familyId)}/members/${seg(memberId)}/weight-goal`, {
      method: "PUT",
      body,
    }),
  deleteWeightGoal: (familyId: string, memberId: string) =>
    request<void>(`/families/${seg(familyId)}/members/${seg(memberId)}/weight-goal`, {
      method: "DELETE",
    }),
  // --- per-person reference ranges ---
  listMetricRanges: (familyId: string, memberId?: string) => {
    const qs = memberId ? `?member_id=${seg(memberId)}` : "";
    return request<MetricRange[]>(`/families/${seg(familyId)}/metric-ranges${qs}`);
  },
  setMetricRange: (familyId: string, body: MetricRangeUpsert) =>
    request<MetricRange>(`/families/${seg(familyId)}/metric-ranges`, { method: "PUT", body }),
  favoriteMetric: (familyId: string, body: MetricRangeFavorite) =>
    request<MetricRange | null>(`/families/${seg(familyId)}/metric-ranges/favorite`, {
      method: "PUT",
      body,
    }),
  deleteMetricRange: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/metric-ranges/${seg(id)}`, { method: "DELETE" }),
  // --- ad-hoc dose log ---
  // NOTE: passing `end` or `limit` DISABLES the endpoint's own 366-day default window
  // (app/api/measurement.py) — so a caller that passes either must also pass `start`.
  listDoses: (
    familyId: string,
    params?: {
      member_id?: string;
      kind?: string;
      start?: string;
      end?: string;
      limit?: number;
    },
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.kind) q.set("kind", params.kind);
    if (params?.start) q.set("start", params.start);
    if (params?.end) q.set("end", params.end);
    if (params?.limit) q.set("limit", String(params.limit));
    const qs = q.toString();
    return request<DoseLog[]>(`/families/${seg(familyId)}/doses${qs ? `?${qs}` : ""}`);
  },
  createDose: (familyId: string, body: DoseLogCreate, opts?: CreateOptions) =>
    request<DoseLog>(`/families/${seg(familyId)}/doses`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteDose: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/doses/${seg(id)}`, { method: "DELETE" }),
  // --- episode / flare diary ---
  // `start`/`end` bound a call that is otherwise UNBOUNDED (app/api/episodes.py has no
  // default window and no limit), so pass them wherever a window is known.
  listEpisodes: (
    familyId: string,
    params?: { member_id?: string; start?: string; end?: string },
    page?: HistoryPageRequest,
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.start) q.set("start", params.start);
    if (params?.end) q.set("end", params.end);
    return historyRead<EpisodeItem>(`/families/${seg(familyId)}/episodes`, q, page);
  },
  createEpisode: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<EpisodeItem>(`/families/${seg(familyId)}/episodes`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateEpisode: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<EpisodeItem>(`/families/${seg(familyId)}/episodes/${seg(id)}`, { method: "PATCH", body }),
  deleteEpisode: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/episodes/${seg(id)}`, { method: "DELETE" }),

  // Trigger / pattern-finder + daily check-in (care hub).
  getConditionPackCatalog: (familyId: string) =>
    request<ConditionPackCatalog>(`/families/${seg(familyId)}/condition-pack-catalog`),
  getTriggerAnalysis: (familyId: string, memberId: string, pack: string, days?: number) => {
    const q = new URLSearchParams({ pack });
    if (days) q.set("days", String(days));
    return request<TriggerAnalysis>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/trigger-analysis?${q.toString()}`,
      // A case-crossover run over months of decrypted data — server-side compute, not a lookup.
      { timeoutMs: LONG_REQUEST_TIMEOUT_MS },
    );
  },
  listCheckins: (familyId: string, memberId: string, start?: string, end?: string) => {
    const q = new URLSearchParams({ member_id: memberId });
    if (start) q.set("start", start);
    if (end) q.set("end", end);
    return request<DailyCheckin[]>(`/families/${seg(familyId)}/daily-checkins?${q.toString()}`);
  },
  createCheckin: (familyId: string, body: DailyCheckinCreate, opts?: CreateOptions) =>
    request<DailyCheckin>(`/families/${seg(familyId)}/daily-checkins`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  listStandTests: (familyId: string, memberId: string) =>
    request<StandTest[]>(`/families/${seg(familyId)}/stand-tests?member_id=${seg(memberId)}`),
  createStandTest: (familyId: string, body: StandTestCreate, opts?: CreateOptions) =>
    request<StandTest>(`/families/${seg(familyId)}/stand-tests`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteStandTest: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/stand-tests/${seg(id)}`, { method: "DELETE" }),
  getOrthostaticSummary: (familyId: string, memberId: string) =>
    request<OrthostaticSummary>(`/families/${seg(familyId)}/members/${seg(memberId)}/orthostatic-summary`),
  // --- care team directory ---
  listCareProviders: (familyId: string, params?: { member_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    return historyRead<Schemas["CareProviderOut"]>(`/families/${seg(familyId)}/care-providers`, q, page);
  },
  createCareProvider: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["CareProviderOut"]>(`/families/${seg(familyId)}/care-providers`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  updateCareProvider: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Schemas["CareProviderOut"]>(`/families/${seg(familyId)}/care-providers/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteCareProvider: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/care-providers/${seg(id)}`, { method: "DELETE" }),
  // --- insurance policies (care admin) ---
  listInsurancePolicies: (familyId: string, params?: { member_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    return historyRead<Schemas["InsurancePolicyOut"]>(`/families/${seg(familyId)}/insurance-policies`, q, page);
  },
  createInsurancePolicy: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["InsurancePolicyOut"]>(`/families/${seg(familyId)}/insurance-policies`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  updateInsurancePolicy: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Schemas["InsurancePolicyOut"]>(`/families/${seg(familyId)}/insurance-policies/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteInsurancePolicy: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/insurance-policies/${seg(id)}`, { method: "DELETE" }),
  // --- insurance claims ---
  listInsuranceClaims: (familyId: string, params?: { member_id?: string; policy_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.policy_id) q.set("policy_id", params.policy_id);
    return historyRead<Schemas["InsuranceClaimOut"]>(`/families/${seg(familyId)}/insurance-claims`, q, page);
  },
  createInsuranceClaim: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["InsuranceClaimOut"]>(`/families/${seg(familyId)}/insurance-claims`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  updateInsuranceClaim: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Schemas["InsuranceClaimOut"]>(`/families/${seg(familyId)}/insurance-claims/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteInsuranceClaim: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/insurance-claims/${seg(id)}`, { method: "DELETE" }),
  // --- out-of-pocket medical expenses ---
  listMedicalExpenses: (familyId: string, params?: { member_id?: string; policy_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.policy_id) q.set("policy_id", params.policy_id);
    return historyRead<Schemas["MedicalExpenseOut"]>(`/families/${seg(familyId)}/medical-expenses`, q, page);
  },
  createMedicalExpense: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["MedicalExpenseOut"]>(`/families/${seg(familyId)}/medical-expenses`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  updateMedicalExpense: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Schemas["MedicalExpenseOut"]>(`/families/${seg(familyId)}/medical-expenses/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteMedicalExpense: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/medical-expenses/${seg(id)}`, { method: "DELETE" }),
  // --- newborn care log ---
  listNewbornLogs: (
    familyId: string,
    params?: { member_id?: string; start?: string; end?: string },
    page?: HistoryPageRequest,
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.start) q.set("start", params.start);
    if (params?.end) q.set("end", params.end);
    return historyRead<NewbornLogItem>(`/families/${seg(familyId)}/newborn-logs`, q, page);
  },
  createNewbornLog: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<NewbornLogItem>(`/families/${seg(familyId)}/newborn-logs`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateNewbornLog: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<NewbornLogItem>(`/families/${seg(familyId)}/newborn-logs/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteNewbornLog: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/newborn-logs/${seg(id)}`, { method: "DELETE" }),
  // --- data quality (Tier-0 only) ---
  getDataQuality: (familyId: string) =>
    request<Schemas["DataQualityOut"]>(`/families/${seg(familyId)}/data-quality`),
  // --- structured genetics (variant records; Tier-2 by default) ---
  listGeneticVariants: (familyId: string, params?: { member_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    return historyRead<Schemas["GeneticVariantOut"]>(`/families/${seg(familyId)}/genetic-variants`, q, page);
  },
  createGeneticVariant: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["GeneticVariantOut"]>(`/families/${seg(familyId)}/genetic-variants`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  updateGeneticVariant: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Schemas["GeneticVariantOut"]>(`/families/${seg(familyId)}/genetic-variants/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteGeneticVariant: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/genetic-variants/${seg(id)}`, { method: "DELETE" }),
  // --- treatment cycles (chemo / biologics / infusions) ---
  listTreatmentCycles: (
    familyId: string,
    params?: { member_id?: string; limit?: number; offset?: number },
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.limit != null) q.set("limit", String(params.limit));
    if (params?.offset != null) q.set("offset", String(params.offset));
    const qs = q.toString();
    return request<TreatmentCycleItem[]>(
      `/families/${seg(familyId)}/treatment-cycles${qs ? `?${qs}` : ""}`,
    );
  },
  createTreatmentCycle: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<TreatmentCycleItem>(`/families/${seg(familyId)}/treatment-cycles`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateTreatmentCycle: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<TreatmentCycleItem>(`/families/${seg(familyId)}/treatment-cycles/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteTreatmentCycle: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/treatment-cycles/${seg(id)}`, { method: "DELETE" }),
  // Infusion reminders are armed/disarmed SERVER-side: the anchor maths (which cycle is
  // next), the one-series-per-cycle rule and the cancel-on-stop rule all live in the
  // backend so the three clients can't drift on when a chemo patient is told to turn up.
  // The client used to compose a POST /events body itself.
  armTreatmentReminders: (familyId: string, id: string) =>
    request<TreatmentCycleItem>(`/families/${seg(familyId)}/treatment-cycles/${seg(id)}/reminders`, {
      method: "POST",
    }),
  disarmTreatmentReminders: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/treatment-cycles/${seg(id)}/reminders`, {
      method: "DELETE",
    }),
  // --- clinical assessments (standardized questionnaires) ---
  getQuestionnaireCatalog: (familyId: string) =>
    request<QuestionnaireCatalog>(`/families/${seg(familyId)}/questionnaire-catalog`),
  listAssessments: (
    familyId: string,
    params?: { member_id?: string; questionnaire_key?: string },
  ) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.questionnaire_key) q.set("questionnaire_key", params.questionnaire_key);
    const qs = q.toString();
    return request<Assessment[]>(`/families/${seg(familyId)}/assessments${qs ? `?${qs}` : ""}`);
  },
  createAssessment: (familyId: string, body: AssessmentCreate, opts?: CreateOptions) =>
    request<Assessment>(`/families/${seg(familyId)}/assessments`, { method: "POST", body, headers: idempotencyHeader(opts) }),
  // Corrects the date/note only — the answers were scored at write time and are immutable
  // (a different set of answers is a different take).
  updateAssessment: (
    familyId: string,
    id: string,
    body: { taken_on?: string; notes?: string | null },
  ) => request<Assessment>(`/families/${seg(familyId)}/assessments/${seg(id)}`, { method: "PATCH", body }),
  deleteAssessment: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/assessments/${seg(id)}`, { method: "DELETE" }),
  // --- measurement chart annotations ---
  listAnnotations: (
    familyId: string,
    params: { member_id: string; metric_type?: string; custom_metric?: string },
  ) => {
    const q = new URLSearchParams();
    q.set("member_id", params.member_id);
    if (params.metric_type) q.set("metric_type", params.metric_type);
    if (params.custom_metric) q.set("custom_metric", params.custom_metric);
    return request<MeasurementAnnotation[]>(
      `/families/${seg(familyId)}/measurement-annotations?${q.toString()}`,
    );
  },
  createAnnotation: (familyId: string, body: MeasurementAnnotationCreate, opts?: CreateOptions) =>
    request<MeasurementAnnotation>(`/families/${seg(familyId)}/measurement-annotations`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  deleteAnnotation: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/measurement-annotations/${seg(id)}`, { method: "DELETE" }),
  // --- sleep ---
  // Defaults to the last 366 days (night_of) when neither start nor end is given; pass a
  // window (YYYY-MM-DD) where the UI has a range selector (Sleep page 7/30/90).
  listSleep: (
    familyId: string,
    memberId?: string,
    opts?: { start?: string; end?: string; limit?: number },
  ) => {
    const q = new URLSearchParams();
    if (memberId) q.set("member_id", memberId);
    if (opts?.start) q.set("start", opts.start);
    if (opts?.end) q.set("end", opts.end);
    if (opts?.limit != null) q.set("limit", String(opts.limit));
    const qs = q.toString();
    return request<SleepEntry[]>(`/families/${seg(familyId)}/sleep-entries${qs ? `?${qs}` : ""}`);
  },
  createSleep: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<SleepEntry>(`/families/${seg(familyId)}/sleep-entries`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  // Partial edit of a logged night. An omitted key is left as it is; an explicit null
  // clears that field. `member_id` is not editable — moving a night to another person
  // isn't an edit.
  updateSleep: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<SleepEntry>(`/families/${seg(familyId)}/sleep-entries/${seg(id)}`, { method: "PATCH", body }),
  deleteSleep: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/sleep-entries/${seg(id)}`, { method: "DELETE" }),

  // --- menstrual cycle ---
  listCycle: (familyId: string, memberId?: string, intimacyOnly = false) => {
    const params = new URLSearchParams();
    if (memberId) params.set("member_id", memberId);
    if (intimacyOnly) {
      params.set("intimacy_only", "true");
      params.set("since", "1900-01-01");
      params.set("limit", "10000");
    }
    const qs = params.size ? `?${params}` : "";
    return request<CycleLog[]>(`/families/${seg(familyId)}/cycle-logs${qs}`);
  },
  /** One day however old, null when none is saved: `listCycle` holds only the latest days. */
  getCycleDay: async (familyId: string, memberId: string, day: string) => {
    const params = new URLSearchParams({ member_id: memberId, since: day, until: day });
    const rows = await request<CycleLog[]>(`/families/${seg(familyId)}/cycle-logs?${params}`);
    return rows.find((row) => row.logged_on === day) ?? null;
  },
  logCycle: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<CycleLog>(`/families/${seg(familyId)}/cycle-logs`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  logIntimacy: (
    familyId: string,
    body: { member_id: string; logged_on: string; sexual_activity: "protected" | "unprotected" },
    opts?: CreateOptions,
  ) =>
    request<CycleLog>(`/families/${seg(familyId)}/intimacy-log`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  /** Deletes only the version shown (`updated_at`): 409 `cycle_day_conflict` when it changed. */
  deleteCycle: (familyId: string, day: Pick<CycleLog, "id" | "updated_at">) =>
    request<void>(
      `/families/${seg(familyId)}/cycle-logs/${seg(day.id)}?expected_updated_at=${seg(day.updated_at ?? "")}`,
      { method: "DELETE" },
    ),
  getCyclePreference: (familyId: string, memberId: string) =>
    request<CyclePreference>(
      `/families/${seg(familyId)}/cycle-preference?member_id=${seg(memberId)}`,
    ),
  setCyclePreference: (
    familyId: string,
    memberId: string,
    body: {
      expected_cycle_length: number | null;
      expected_period_length: number | null;
      suppresses_ovulation?: boolean;
    },
  ) =>
    request<CyclePreference>(`/families/${seg(familyId)}/cycle-preference?member_id=${seg(memberId)}`, {
      method: "PUT",
      body,
    }),
  // --- pregnancy (week-by-week, kicks, contractions) ---
  listPregnancies: (familyId: string, memberId?: string, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (memberId) q.set("member_id", memberId);
    return historyRead<Pregnancy>(`/families/${seg(familyId)}/pregnancies`, q, page);
  },
  createPregnancy: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Pregnancy>(`/families/${seg(familyId)}/pregnancies`, { method: "POST", headers: idempotencyHeader(opts), body }),
  updatePregnancy: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<Pregnancy>(`/families/${seg(familyId)}/pregnancies/${seg(id)}`, { method: "PATCH", body }),
  deletePregnancy: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/pregnancies/${seg(id)}`, { method: "DELETE" }),
  listPregnancyLogs: (
    familyId: string,
    pregnancyId: string,
    params?: { start?: string; end?: string },
    page?: HistoryPageRequest,
  ) => {
    const q = new URLSearchParams({ pregnancy_id: pregnancyId });
    if (params?.start) q.set("start", params.start);
    if (params?.end) q.set("end", params.end);
    return historyRead<PregnancyLog>(`/families/${seg(familyId)}/pregnancy-logs`, q, page);
  },
  createPregnancyLog: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<PregnancyLog>(`/families/${seg(familyId)}/pregnancy-logs`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  deletePregnancyLog: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/pregnancy-logs/${seg(id)}`, { method: "DELETE" }),
  // --- immunisations ---
  listImmunizations: (familyId: string, memberId?: string) => {
    const qs = memberId ? `?member_id=${seg(memberId)}` : "";
    return request<Immunization[]>(`/families/${seg(familyId)}/immunizations${qs}`);
  },
  createImmunization: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Immunization>(`/families/${seg(familyId)}/immunizations`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteImmunization: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/immunizations/${seg(id)}`, { method: "DELETE" }),
  // --- nutrition (food diary, catalog, goals) ---
  listFoodEntries: (familyId: string, memberId: string, start?: string, end?: string, page?: HistoryPageRequest) => {
    const p = new URLSearchParams({ member_id: memberId });
    if (start) p.set("start", start);
    if (end) p.set("end", end);
    return historyRead<FoodEntry>(`/families/${seg(familyId)}/food-entries`, p, page);
  },
  logFood: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<FoodEntry>(`/families/${seg(familyId)}/food-entries`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteFood: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/food-entries/${seg(id)}`, { method: "DELETE" }),
  // Confirm several rows at once — what an estimate's card saves. One request, one boundary
  // open server-side, one realtime publish.
  logFoodBatch: async (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) => {
    const memberId = body.member_id;
    const result = await request<unknown>(`/families/${seg(familyId)}/food-entries/batch`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    });
    return foodBatchResult(result, memberId);
  },
  // --- estimating a meal from a description or a photo ---
  // What this deployment can actually do. Fetched at PAGE level and cached: `photo` is false
  // on any install with no vision model, and the camera affordance is hidden rather than
  // offered and then failing. The description tier needs nothing and is always available.
  foodEstimateStatus: (familyId: string) =>
    request<FoodEstimateStatus>(`/families/${seg(familyId)}/food-estimate/status`),
  grantFoodPhotoConsent: (familyId: string) =>
    request<FoodEstimateStatus>(`/families/${seg(familyId)}/food-estimate/consent`, {
      method: "POST",
    }),
  withdrawFoodPhotoConsent: (familyId: string) =>
    request<FoodEstimateStatus>(`/families/${seg(familyId)}/food-estimate/consent`, {
      method: "DELETE",
    }),
  uploadMealPhoto: (
    familyId: string,
    body: { member_id: string; logged_on: string; meal: string; file: File | Blob },
    opts?: CreateOptions,
  ) => {
    const fd = new FormData();
    fd.append("member_id", body.member_id);
    fd.append("logged_on", body.logged_on);
    fd.append("meal", body.meal);
    fd.append("file", body.file, "meal.jpg");
    return request<MealPhoto>(`/families/${seg(familyId)}/meal-photos`, { method: "POST", body: fd, headers: idempotencyHeader(opts) });
  },
  deleteMealPhoto: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/meal-photos/${seg(id)}`, { method: "DELETE" }),
  // The endpoint is authenticated, so a bare <img src> would 401 — fetch the bytes and
  // render an object URL, exactly like MemberAvatar does for a profile photo.
  getMealPhoto: async (familyId: string, id: string): Promise<Blob> => {
    const res = await request<Response>(`/families/${seg(familyId)}/meal-photos/${seg(id)}`, {
      raw: true,
    });
    return readBlob(res);
  },
  // Propose diary rows. Writes nothing — the user edits and confirms, then logFoodBatch saves.
  estimateFood: (
    familyId: string,
    body: { member_id: string; description?: string; meal_photo_id?: string },
  ) =>
    request<FoodEstimate>(`/families/${seg(familyId)}/food-estimate`, {
      method: "POST",
      body,
      read: true,
      // A vision model on CPU takes ~40 s per photo (server ai_vision_timeout). TWIN: Android
      // Network.kt LongDownloadTimeoutInterceptor ↔ iOS ApiService.estimateFood.
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  // `signal`: the typeahead's cancellation, so a superseded keystroke's read stops instead of
  // running to the deadline (and landing over a newer answer).
  searchFoodCatalog: (familyId: string, q: string, signal?: AbortSignal) =>
    catalogueRead<FoodCatalogItem>(`/families/${seg(familyId)}/food-catalog?q=${encodeURIComponent(q)}`, signal),
  // Look a barcode up in the local catalog (no external call). 404 when not found —
  // the caller catches the ApiError to show a friendly message.
  foodBarcode: (familyId: string, barcode: string) =>
    request<FoodCatalogItem>(
      `/families/${seg(familyId)}/food-barcode/${encodeURIComponent(barcode)}`,
    ),
  createCustomFood: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<FoodCatalogItem>(`/families/${seg(familyId)}/food-catalog`, { method: "POST", headers: idempotencyHeader(opts), body }),
  // Foods commonly high in one nutrient (USDA only — see the backend docstring). Empty
  // until an operator has imported USDA data; the caller hides the section on [].
  nutrientSources: (familyId: string, nutrient: string, limit = 5) =>
    request<Schemas["NutrientSourceOut"][]>(
      `/families/${seg(familyId)}/food-catalog/sources?nutrient=${encodeURIComponent(nutrient)}&limit=${limit}`,
    ),
  getNutritionGoal: (familyId: string, memberId: string) =>
    request<NutritionGoal>(`/families/${seg(familyId)}/nutrition-goal?member_id=${seg(memberId)}`),
  setNutritionGoal: (familyId: string, memberId: string, body: Record<string, unknown>) =>
    request<NutritionGoal>(`/families/${seg(familyId)}/nutrition-goal?member_id=${seg(memberId)}`, {
      method: "PUT",
      body,
    }),
  // --- saved meals (reusable presets re-logged to the diary in one tap) ---
  listMealPresets: (familyId: string) =>
    request<MealPreset[]>(`/families/${seg(familyId)}/meal-presets`),
  createMealPreset: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<MealPreset>(`/families/${seg(familyId)}/meal-presets`, { method: "POST", headers: idempotencyHeader(opts), body }),
  deleteMealPreset: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/meal-presets/${seg(id)}`, { method: "DELETE" }),
  logMealPreset: (
    familyId: string,
    id: string,
    body: { member_id: string; logged_on: string; meal?: string },
    opts?: CreateOptions,
  ) =>
    request<FoodEntry>(`/families/${seg(familyId)}/meal-presets/${seg(id)}/log`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  // --- exercise / workouts (encrypted session→exercise→set diary) ---
  // NO server default window BY DESIGN — callers pass start/end to bound what they display, and
  // page through the rest (at most 500 per page; an all-time board collects pages).
  listWorkouts: (
    familyId: string,
    memberId: string,
    start?: string,
    end?: string,
    page?: HistoryPageRequest,
  ) => {
    const p = new URLSearchParams({ member_id: memberId });
    if (start) p.set("start", start);
    if (end) p.set("end", end);
    return historyRead<WorkoutSession>(`/families/${seg(familyId)}/workout-sessions`, p, page);
  },
  logWorkout: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<WorkoutSession | Schemas["IdempotentReplayOut"]>(`/families/${seg(familyId)}/workout-sessions`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateWorkout: (familyId: string, id: string, body: Record<string, unknown>) =>
    request<WorkoutSession>(`/families/${seg(familyId)}/workout-sessions/${seg(id)}`, {
      method: "PUT",
      body,
    }),
  deleteWorkout: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/workout-sessions/${seg(id)}`, { method: "DELETE" }),
  // The decrypted GPS track for one session (lazy — never in the list response).
  getWorkoutRoute: (familyId: string, id: string) =>
    request<{ points: RoutePoint[] }>(`/families/${seg(familyId)}/workout-sessions/${seg(id)}/route`),
  // Import a GPS route file (GPX/TCX/FIT) as a cardio workout — parsed server-side, no egress.
  importWorkoutRoute: (familyId: string, memberId: string, file: File, opts?: CreateOptions) => {
    const fd = new FormData();
    fd.append("member_id", memberId);
    fd.append("file", file);
    return request<WorkoutSession>(`/families/${seg(familyId)}/workout-sessions/import`, {
      method: "POST",
      body: fd,
      headers: idempotencyHeader(opts),
    });
  },
  // --- AI assistant (local RAG over the family's records) ---
  assistantStatus: (familyId: string) =>
    request<{
      configured: boolean;
      reachable: boolean;
      chat_provider: string;
      embed_model: string | null;
    }>(`/families/${seg(familyId)}/assistant/status`),
  assistantChat: (
    familyId: string,
    body: {
      question: string;
      history?: { role: string; content: string }[];
      thread_id?: string;
      member_id?: string | null;
    },
  ) =>
    request<{
      answer: string;
      citations: AssistantCitation[];
      used_context: boolean;
      thread_id: string;
      // An LLM answer routinely takes longer than the default deadline.
    }>(`/families/${seg(familyId)}/assistant/chat`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  listAssistantThreads: (familyId: string) =>
    request<AssistantThreadSummary[]>(`/families/${seg(familyId)}/assistant/threads`),
  createAssistantThread: (
    familyId: string,
    body: { title?: string; member_id?: string | null },
  ) =>
    request<AssistantThreadSummary>(`/families/${seg(familyId)}/assistant/threads`, {
      method: "POST",
      body,
    }),
  getAssistantThread: (familyId: string, threadId: string) =>
    request<AssistantThreadDetail>(`/families/${seg(familyId)}/assistant/threads/${seg(threadId)}`),
  renameAssistantThread: (familyId: string, threadId: string, title: string) =>
    request<AssistantThreadSummary>(`/families/${seg(familyId)}/assistant/threads/${seg(threadId)}`, {
      method: "PATCH",
      body: { title },
    }),
  deleteAssistantThread: (familyId: string, threadId: string) =>
    request<void>(`/families/${seg(familyId)}/assistant/threads/${seg(threadId)}`, { method: "DELETE" }),
  searchExerciseCatalog: (
    familyId: string,
    q: string,
    opts?: { category?: string; equipment?: string; signal?: AbortSignal },
  ) => {
    const p = new URLSearchParams({ q });
    if (opts?.category) p.set("category", opts.category);
    if (opts?.equipment) p.set("equipment", opts.equipment);
    return catalogueRead<ExerciseCatalogItem>(`/families/${seg(familyId)}/exercise-catalog?${p.toString()}`, opts?.signal);
  },
  createCustomExercise: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<ExerciseCatalogItem>(`/families/${seg(familyId)}/exercise-catalog`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),
  listRoutines: (familyId: string) =>
    request<WorkoutRoutine[]>(`/families/${seg(familyId)}/workout-routines`),
  createRoutine: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<WorkoutRoutine>(`/families/${seg(familyId)}/workout-routines`, { method: "POST", headers: idempotencyHeader(opts), body }),
  updateRoutine: (familyId: string, id: string, body: { shared?: boolean; name?: string }) =>
    request<WorkoutRoutine>(`/families/${seg(familyId)}/workout-routines/${seg(id)}`, {
      method: "PATCH",
      body,
    }),
  deleteRoutine: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/workout-routines/${seg(id)}`, { method: "DELETE" }),
  listSharedRoutines: (familyId: string, connectionId: string) =>
    request<WorkoutRoutine[]>(`/connections/${seg(connectionId)}/shared-routines?family_id=${seg(familyId)}`),
  /** Copies into `familyId`: a retry sends the family the copy was started for. */
  copyRoutine: (familyId: string, connectionId: string, routineId: string, opts?: CreateOptions) =>
    request<WorkoutRoutine>(`/connections/${seg(connectionId)}/copy-routine?family_id=${seg(familyId)}`, {
      method: "POST", headers: idempotencyHeader(opts),
      body: { routine_id: routineId },
    }),
  listPlans: (familyId: string) =>
    request<WorkoutPlan[]>(`/families/${seg(familyId)}/workout-plans`),
  createPlan: (familyId: string, body: WorkoutPlanCreate, opts?: CreateOptions) =>
    request<WorkoutPlan>(`/families/${seg(familyId)}/workout-plans`, { method: "POST", headers: idempotencyHeader(opts), body }),
  deletePlan: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/workout-plans/${seg(id)}`, { method: "DELETE" }),
  getWorkoutGoal: (familyId: string, memberId: string) =>
    request<WorkoutGoal>(`/families/${seg(familyId)}/workout-goal?member_id=${seg(memberId)}`),
  setWorkoutGoal: (familyId: string, memberId: string, body: Record<string, unknown>) =>
    request<WorkoutGoal>(`/families/${seg(familyId)}/workout-goal?member_id=${seg(memberId)}`, {
      method: "PUT",
      body,
    }),
  // --- supplements (regimen, intake log, catalog) ---
  listSupplements: (
    familyId: string,
    params?: { member_id?: string; include_inactive?: boolean; kind?: string },
    signal?: AbortSignal,
  ) => {
    const p = new URLSearchParams();
    if (params?.member_id) p.set("member_id", params.member_id);
    if (params?.include_inactive) p.set("include_inactive", "true");
    if (params?.kind) p.set("kind", params.kind);
    const qs = p.toString();
    return request<Supplement[]>(`/families/${seg(familyId)}/supplements${qs ? `?${qs}` : ""}`, { signal });
  },
  addSupplement: (familyId: string, body: SupplementWriteBody, opts?: CreateOptions) =>
    request<Supplement>(`/families/${seg(familyId)}/supplements`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  // The edit dialog keys its PATCH (a body carrying `supply.on_hand` records a count, which a
  // re-sent edit must replay, never record twice); the one-field toggles send no key.
  updateSupplement: (familyId: string, id: string, body: SupplementWriteBody, opts?: CreateOptions) =>
    request<Supplement>(`/families/${seg(familyId)}/supplements/${seg(id)}`, {
      method: "PATCH",
      body,
      headers: idempotencyHeader(opts),
    }),
  deleteSupplement: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/supplements/${seg(id)}`, { method: "DELETE" }),
  logSupplement: (
    familyId: string,
    id: string,
    // `dose` records a different dose than the regimen's; `taken_at` an ISO time
    // other than now. Both optional — {} logs the standard dose as-prescribed.
    body?: { taken_on?: string; source?: string; taken_at?: string; dose?: string },
    opts?: CreateOptions,
  ) =>
    request<SupplementIntake>(`/families/${seg(familyId)}/supplements/${seg(id)}/log`, {
      method: "POST",
      body: body ?? {},
      headers: idempotencyHeader(opts),
    }),
  // Supply tracking. A refill, count or removal answers 200 with the FULL
  // SupplementOut; the panel invalidates ["supplements", fid] rather than reading it. The
  // Idempotency-Key makes a refill/count retry harmless.
  recordSupplyStock: (
    familyId: string,
    id: string,
    body: Schemas["StockEventIn"],
    opts?: CreateOptions,
  ) =>
    request<Supplement>(`/families/${seg(familyId)}/supplements/${seg(id)}/stock`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  listSupplyStock: (familyId: string, id: string) =>
    request<Schemas["StockEventOut"][]>(`/families/${seg(familyId)}/supplements/${seg(id)}/stock`),
  deleteSupplyStock: (familyId: string, id: string, eventId: string) =>
    request<Supplement>(`/families/${seg(familyId)}/supplements/${seg(id)}/stock/${seg(eventId)}`, { method: "DELETE" }),
  listSupplementIntakes: (
    familyId: string,
    params?: {
      supplement_id?: string;
      member_id?: string;
      start?: string;
      end?: string;
      // IANA account zone: timestamped intakes then match by their instant in that zone
      // (needs start and end); date-only intakes still match by taken_on.
      day_timezone?: string;
    },
  ) => {
    const p = new URLSearchParams();
    if (params?.supplement_id) p.set("supplement_id", params.supplement_id);
    if (params?.member_id) p.set("member_id", params.member_id);
    if (params?.start) p.set("start", params.start);
    if (params?.end) p.set("end", params.end);
    if (params?.day_timezone) p.set("day_timezone", params.day_timezone);
    const qs = p.toString();
    return request<SupplementIntake[]>(
      `/families/${seg(familyId)}/supplement-intakes${qs ? `?${qs}` : ""}`,
    );
  },
  deleteSupplementIntake: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/supplement-intakes/${seg(id)}`, { method: "DELETE" }),
  // `signal`: as searchFoodCatalog.
  searchSupplementCatalog: (familyId: string, q: string, kind?: string, signal?: AbortSignal) =>
    catalogueRead<SupplementCatalogItem>(
      `/families/${seg(familyId)}/supplement-catalog?q=${encodeURIComponent(q)}${kind ? `&kind=${kind}` : ""}`,
      signal,
    ),
  createCustomSupplement: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<SupplementCatalogItem>(`/families/${seg(familyId)}/supplement-catalog`, {
      method: "POST", headers: idempotencyHeader(opts),
      body,
    }),

  // --- integrations (server-pulled sources) ---
  listIntegrations: (familyId: string) =>
    request<Integration[]>(`/families/${seg(familyId)}/integrations`),
  // The sync handler still runs the vendor pull INLINE (app/api/integrations.py) — a backfill is
  // many upstream HTTP calls plus encrypted writes, well past the default deadline.
  syncIntegration: (familyId: string, id: string) =>
    request<Integration>(`/families/${seg(familyId)}/integrations/${seg(id)}/sync`, {
      method: "POST",
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  deleteIntegration: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/integrations/${seg(id)}`, { method: "DELETE" }),
  // OAuth wearable connectors (Withings/Oura/Fitbit/Dexcom): /authorize returns the vendor
  // consent URL (we send the browser there); the vendor redirects back to /integrations/callback,
  // which posts the code + signed state to /complete. Fails with 400 if the provider isn't
  // configured on this self-hosted server (no client id/secret in env).
  oauthAuthorize: (familyId: string, provider: string, memberId: string) =>
    request<{ provider: string; authorize_url: string }>(
      `/families/${seg(familyId)}/integrations/oauth/${provider}/authorize?member_id=${encodeURIComponent(memberId)}`,
    ),
  completeOauth: (
    familyId: string,
    provider: string,
    body: { member_id: string; code: string; state: string },
  ) =>
    // Also runs an initial sync inline — same budget as connect/sync above.
    request<Integration>(`/families/${seg(familyId)}/integrations/oauth/${provider}/complete`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  // Connected health sources: the provenance inventory ("where your readings come from").
  // READ + DELETE only. There is deliberately no register call — a file import creates its own
  // source server-side, one per (member, format), so the old registerHealthSource had zero
  // callers in web/ and the help copy built on it was describing something that never worked.
  listHealthSources: (familyId: string, memberId?: string) =>
    request<HealthSource[]>(
      `/families/${seg(familyId)}/health-sources${memberId ? `?member_id=${seg(memberId)}` : ""}`,
    ),
  deleteHealthSource: (familyId: string, sourceId: string) =>
    request<void>(`/families/${seg(familyId)}/health-sources/${seg(sourceId)}`, { method: "DELETE" }),
  // Mirror the user's existing readings across all units they belong to.
  syncProfile: (familyId: string) =>
    request<{ mirrored: number }>(`/families/${seg(familyId)}/profile-sync`, { method: "POST" }),
  importMeasurements: (
    familyId: string,
    memberId: string,
    file: File,
    sourceId?: string,
    fmt: string = "csv",
  ) => {
    const fd = new FormData();
    fd.append("member_id", memberId);
    fd.append("fmt", fmt);
    if (sourceId) fd.append("source_id", sourceId);
    fd.append("file", file);
    return request<MeasurementImportResult>(`/families/${seg(familyId)}/measurements/import`, {
      method: "POST",
      body: fd,
    });
  },
  /** Dry run: stage a health export and report what committing it WOULD do. Writes no
   *  measurements — the server persists a `pending` import run holding the parsed samples,
   *  which expires on its own if the user walks away (there is no discard call).
   *  `format` is OPTIONAL: omit it and the server sniffs the file. There is deliberately no
   *  client-side format detector — a heuristic replicated in TypeScript, Kotlin and Swift is
   *  exactly how the format list drifted 4-vs-7 twice.
   *  A FormData body already gets LONG_REQUEST_TIMEOUT_MS automatically (see request()). */
  previewMeasurementImport: (familyId: string, memberId: string, file: File, format?: string) => {
    const fd = new FormData();
    fd.append("member_id", memberId);
    if (format) fd.append("format", format);
    fd.append("file", file);
    return request<ImportPreview>(`/families/${seg(familyId)}/measurements/import/preview`, {
      method: "POST",
      body: fd,
    });
  },
  /** Write a staged run. NO body: the run's member_id is immutable, because every figure the
   *  preview is showing (duplicates, staged, truncated, the per-series ranges) was computed by
   *  deduping against THAT person's history. Re-targeting someone else means re-running the
   *  preview with the same File, not re-posting here.
   *  Bodyless POSTs get the 30 s default deadline, and committing 10,000 readings will blow
   *  straight through it — hence the explicit long budget.
   *  409 = the run is no longer `pending` (a retried tap). 410 = it expired; re-upload. */
  commitMeasurementImport: (familyId: string, runId: string) =>
    request<ImportRun>(`/families/${seg(familyId)}/measurements/import/${seg(runId)}/commit`, {
      method: "POST",
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  /** Import history — completed/failed runs only, newest first; `pending` staging rows never
   *  appear. The response also carries the server's ceilings, so the Import data page can state
   *  "up to N MB" and "up to N readings per file" on first paint, before any file is chosen and
   *  without a second round trip. Readable by viewers (history of what already happened stays
   *  visible even when an operator switches new imports off). */
  listImportRuns: (familyId: string, params?: { member_id?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    if (params?.limit != null) q.set("limit", String(params.limit));
    const qs = q.toString();
    return request<ImportRunList>(`/families/${seg(familyId)}/import-runs${qs ? `?${qs}` : ""}`);
  },

  // --- travel health ---
  getTravelCatalog: (familyId: string) =>
    request<TravelCatalog>(`/families/${seg(familyId)}/travel-catalog`),

  // --- lab / test results ---
  getLabCatalog: (familyId: string, signal?: AbortSignal) => request<LabCatalog>(`/families/${seg(familyId)}/lab-catalog`, { signal }),
  listLabPanels: (familyId: string, memberId?: string, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (memberId) q.set("member_id", memberId);
    return historyRead<LabPanel>(`/families/${seg(familyId)}/lab-panels`, q, page);
  },
  /** Levine PhenoAge from recent bloodwork. 404s (rather than guessing) when any of the nine
   *  markers is missing or stale — callers should treat a 404 as "not available", not an error. */
  getBiologicalAge: (familyId: string, memberId: string, signal?: AbortSignal) =>
    request<Schemas["PhenoAgeOut"]>(`/families/${seg(familyId)}/members/${seg(memberId)}/biological-age`, { signal }),
  createLabPanel: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<LabPanel>(`/families/${seg(familyId)}/lab-panels`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateLabPanel: (familyId: string, panelId: string, body: Record<string, unknown>) =>
    request<LabPanel>(`/families/${seg(familyId)}/lab-panels/${seg(panelId)}`, { method: "PATCH", body }),
  deleteLabPanel: (familyId: string, panelId: string) =>
    request<void>(`/families/${seg(familyId)}/lab-panels/${seg(panelId)}`, { method: "DELETE" }),
  /** One page of an analyte's results: ascending by date WITHIN the page, each further page
   *  older. Dedup by the result `id` (never `panel_id`) and sort by date once collected. */
  analyteTrend: (familyId: string, memberId: string, analyte: string, page?: HistoryPageRequest) =>
    historyRead<LabTrendPoint>(
      `/families/${seg(familyId)}/lab-results`, new URLSearchParams({ member_id: memberId, analyte }), page,
    ),

  // --- documents ---
  getDocument: (familyId: string, documentId: string, signal?: AbortSignal) =>
    request<DocumentMeta>(`/families/${seg(familyId)}/documents/${seg(documentId)}`, { signal }),
  listDocuments: (
    familyId: string,
    filters?: {
      member_id?: string;
      document_type?: DocumentType;
      year?: number;
      record_id?: string;
      sort?: string;
      sort_by?: "document_date" | "uploaded";
      ungrouped?: boolean;
      limit?: number;
      offset?: number;
    }, signal?: AbortSignal
  ) => {
    const q = new URLSearchParams();
    if (filters?.member_id) q.set("member_id", filters.member_id);
    if (filters?.document_type) q.set("document_type", filters.document_type);
    if (filters?.year) q.set("year", String(filters.year));
    if (filters?.record_id) q.set("record_id", filters.record_id);
    if (filters?.sort) q.set("sort", filters.sort);
    if (filters?.sort_by) q.set("sort_by", filters.sort_by);
    if (filters?.ungrouped) q.set("ungrouped", "true");
    if (filters?.limit != null) q.set("limit", String(filters.limit));
    if (filters?.offset != null) q.set("offset", String(filters.offset));
    const qs = q.toString();
    return request<DocumentMeta[]>(`/families/${seg(familyId)}/documents${qs ? `?${qs}` : ""}`, { signal });
  },
  updateDocument: (
    familyId: string,
    documentId: string,
    body: Schemas["DocumentUpdate"],
  ) =>
    request<DocumentMeta>(`/families/${seg(familyId)}/documents/${seg(documentId)}`, {
      method: "PATCH",
      body,
    }),
  uploadDocument: (
    familyId: string,
    input: {
      file: File;
      member_id: string;
      document_type: DocumentType;
      document_date?: string;
      display_name?: string;
      exclude_from_processing?: boolean;
      password?: string;
    },
    opts?: CreateOptions,
  ) => {
    const fd = new FormData();
    fd.append("file", input.file);
    fd.append("member_id", input.member_id);
    fd.append("document_type", input.document_type);
    if (input.document_date) fd.append("document_date", input.document_date);
    if (input.display_name) fd.append("display_name", input.display_name);
    // Omitted, the server applies the family's "Private by default".
    if (input.exclude_from_processing !== undefined) fd.append("exclude_from_processing", String(input.exclude_from_processing));
    if (input.password) fd.append("password", input.password);
    // A .zip is unpacked server-side, so this returns one document per file.
    return request<DocumentMeta[]>(`/families/${seg(familyId)}/documents`, {
      method: "POST",
      body: fd,
      headers: idempotencyHeader(opts),
    });
  },
  downloadDocument: async (familyId: string, documentId: string, signal?: AbortSignal): Promise<Blob> => {
    const res = await request<Response>(`/families/${seg(familyId)}/documents/${seg(documentId)}/content`, {
      raw: true, signal,
    });
    return readBlob(res, signal);
  },
  /** The bytes a share link may carry: a photo without its location and camera details. */
  downloadDocumentForSharing: async (familyId: string, documentId: string): Promise<Blob> => {
    const res = await request<Response>(
      `/families/${seg(familyId)}/documents/${seg(documentId)}/content?for_sharing=true`, { raw: true },
    );
    return readBlob(res);
  },
  deleteDocument: (familyId: string, documentId: string) =>
    request<void>(`/families/${seg(familyId)}/documents/${seg(documentId)}`, { method: "DELETE" }),
  extractDocument: (familyId: string, documentId: string, dateFormat?: string, signal?: AbortSignal) =>
    request<DocumentExtract>(
      `/families/${seg(familyId)}/documents/${seg(documentId)}/extract${
        dateFormat ? `?date_format=${encodeURIComponent(dateFormat)}` : ""
      }`,
      { signal, method: "POST" },
    ),
  labExtractDocument: (familyId: string, documentId: string, dateFormat?: string, signal?: AbortSignal) =>
    request<LabExtract>(
      `/families/${seg(familyId)}/documents/${seg(documentId)}/lab-extract${
        dateFormat ? `?date_format=${encodeURIComponent(dateFormat)}` : ""
      }`,
      { signal, method: "POST" },
    ),
  reparseDocument: (familyId: string, documentId: string) =>
    // Queues ONE durable preparation job per document version; the server never
    // parses in this request. A direct foreground call — callers never auto-retry it.
    request<DocumentMeta>(`/families/${seg(familyId)}/documents/${seg(documentId)}/reparse`, {
      method: "POST",
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),

  // --- document collections (scan studies / uploaded folders) ---
  uploadCollection: (
    familyId: string,
    input: {
      files: File[];
      member_id: string;
      name: string;
      document_type?: DocumentType;
      collection_date?: string;
      exclude_from_processing?: boolean;
    },
    opts?: CreateOptions,
  ) => {
    const fd = new FormData();
    for (const f of input.files) fd.append("files", f);
    fd.append("member_id", input.member_id);
    fd.append("name", input.name);
    fd.append("document_type", input.document_type ?? "imaging");
    if (input.collection_date) fd.append("collection_date", input.collection_date);
    // Omitted, the server applies the family's "Private by default".
    if (input.exclude_from_processing !== undefined) fd.append("exclude_from_processing", String(input.exclude_from_processing));
    return request<DocumentCollectionDetail>(`/families/${seg(familyId)}/collections`, {
      method: "POST",
      body: fd,
      headers: idempotencyHeader(opts),
    });
  },
  listCollections: (familyId: string, params?: { member_id?: string }, signal?: AbortSignal) => {
    const q = new URLSearchParams();
    if (params?.member_id) q.set("member_id", params.member_id);
    const qs = q.toString();
    return request<DocumentCollection[]>(`/families/${seg(familyId)}/collections${qs ? `?${qs}` : ""}`, { signal });
  },
  getCollection: (familyId: string, collectionId: string, signal?: AbortSignal) =>
    request<DocumentCollectionDetail>(`/families/${seg(familyId)}/collections/${seg(collectionId)}`, { signal }),
  deleteCollection: (familyId: string, collectionId: string) =>
    request<void>(`/families/${seg(familyId)}/collections/${seg(collectionId)}`, { method: "DELETE" }),
  downloadCollection: async (familyId: string, collectionId: string): Promise<Blob> => {
    const res = await request<Response>(
      `/families/${seg(familyId)}/collections/${seg(collectionId)}/download`,
      { raw: true },
    );
    return readBlob(res);
  },
  listShareLinks: (familyId: string, documentId: string) =>
    request<ShareLink[]>(`/families/${seg(familyId)}/documents/${seg(documentId)}/share-links`),
  createShareLink: (
    familyId: string,
    documentId: string,
    body: { expires_in_days: number; password_protect?: boolean; recipient_email?: string | null },
    opts?: CreateOptions,
  ) =>
    request<ShareLink>(`/families/${seg(familyId)}/documents/${seg(documentId)}/share-links`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  revokeShareLink: (familyId: string, linkId: string) =>
    request<void>(`/families/${seg(familyId)}/document-share-links/${seg(linkId)}`, { method: "DELETE" }),
  // Central "Sharing & access" dashboard: every active outbound grant in one list.
  sharesOverview: (familyId: string) =>
    request<Schemas["SharesOverview"]>(`/families/${seg(familyId)}/shares/overview`),
  clearShareHistoryItem: (familyId: string, linkId: string) =>
    request<void>(`/families/${seg(familyId)}/share-history/${seg(linkId)}`, { method: "DELETE" }),
  clearShareHistory: (familyId: string) =>
    request<void>(`/families/${seg(familyId)}/share-history/clear`, { method: "POST" }),
  revokeRecordShare: (familyId: string, sharedId: string) =>
    request<void>(`/families/${seg(familyId)}/shares/${seg(sharedId)}/revoke`, { method: "POST" }),
  // Public, no-auth metadata for an opened document/collection link (drives the viewer gate).
  getShareMeta: (handle: CapabilityHandle, password?: string) =>
    request<ShareLinkMeta>("/capabilities/document/meta", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle, password),
    }),
  // Public, no-auth POST of the shared file (or collection .zip). Returns the raw Response so
  // the viewer can make a revocable blob URL; never a token-bearing src/href. 401 if the
  // password is required/incorrect.
  fetchSharedFile: (handle: CapabilityHandle, password?: string) =>
    request<Response>("/capabilities/document/content", {
      method: "POST",
      body: { download: false },
      auth: false,
      raw: true,
      read: true,
      headers: capability(handle, password),
    }),
  // Public, no-auth read of one device-sealed document envelope (`index` picks a collection's file).
  getSealedDocument: async (handle: CapabilityHandle, index: number, auth?: string): Promise<Uint8Array> => {
    const res = await request<Response>("/capabilities/document/sealed", {
      method: "POST", body: { index }, auth: false, raw: true, read: true, headers: sealedCapability(handle, auth),
    });
    return new Uint8Array(await res.arrayBuffer());
  },
  // Collection share links + condition links — uniform with documents.
  listCollectionShareLinks: (familyId: string, collectionId: string) =>
    request<ShareLink[]>(`/families/${seg(familyId)}/collections/${seg(collectionId)}/share-links`),
  createCollectionShareLink: (
    familyId: string,
    collectionId: string,
    body: { expires_in_days: number; password_protect?: boolean; recipient_email?: string | null },
    opts?: CreateOptions,
  ) =>
    request<ShareLink>(`/families/${seg(familyId)}/collections/${seg(collectionId)}/share-links`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  linkCollection: (familyId: string, collectionId: string, record_id: string) =>
    request<DocumentCollectionDetail>(`/families/${seg(familyId)}/collections/${seg(collectionId)}/links`, {
      method: "POST",
      body: { record_id },
    }),
  unlinkCollection: (familyId: string, collectionId: string, recordId: string) =>
    request<void>(`/families/${seg(familyId)}/collections/${seg(collectionId)}/links/${seg(recordId)}`, {
      method: "DELETE",
    }),

  // --- member profile photos ---
  uploadMemberPhoto: (familyId: string, memberId: string, file: File, signal?: AbortSignal) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<Member>(`/families/${seg(familyId)}/members/${seg(memberId)}/photo`, {
      method: "PUT",
      body: fd,
      signal,
    });
  },
  getMemberPhoto: async (familyId: string, memberId: string): Promise<Blob> => {
    // A raw response otherwise inherits the 5-minute download budget: an avatar is small, and a
    // page of them on a dead network held their spinners for five minutes.
    const res = await request<Response>(`/families/${seg(familyId)}/members/${seg(memberId)}/photo`, {
      raw: true,
      timeoutMs: REQUEST_TIMEOUT_MS,
    });
    return readBlob(res);
  },
  deleteMemberPhoto: (familyId: string, memberId: string) =>
    request<void>(`/families/${seg(familyId)}/members/${seg(memberId)}/photo`, { method: "DELETE" }),

  stepUp: (body: Schemas["StepUpRequest"]) => request<Schemas["StepUpOut"]>("/auth/step-up", { method: "POST", body, retry: false }),
  stepUpPasskeyBegin: (body: Schemas["StepUpPasskeyBeginRequest"]) => request<Schemas["StepUpPasskeyBeginOut"]>("/auth/step-up/passkey/begin", { method: "POST", body, retry: false }),
  // --- data portability ---
  downloadArchive: async (
    familyId: string,
    passphrase?: string,
    options?: { stepUpToken?: string; memberIds?: readonly string[] },
  ): Promise<{ blob: Blob; filename: string }> => {
    // Passphrase rides a header, never the URL query — a self-custody secret must not be
    // co-logged with the request line by a reverse proxy / access log.
    const res = await request<Response>(`/families/${seg(familyId)}/archive${options?.memberIds?.length ? `?${new URLSearchParams(options.memberIds.map(id => ["member_id", id]))}` : ""}`, {
      raw: true,
      headers: { ...(passphrase ? { "X-Archive-Passphrase": archivePassphraseHeader(passphrase) } : {}), ...(options?.stepUpToken ? { "X-Step-Up-Token": options.stepUpToken } : {}) },
    });
    const disp = res.headers.get("content-disposition") ?? "";
    const match = /filename="?([^"]+)"?/.exec(disp);
    return { blob: await readBlob(res), filename: match?.[1] ?? "dossiermd-archive.zip" };
  },
  // The ENCRYPTED, restorable backup (still-ciphertext ZIP) — restore needs the recovery
  // phrase. Distinct from the decrypted, readable portable archive above.
  downloadBackup: async (familyId: string, options?: { stepUpToken?: string }): Promise<{ blob: Blob; filename: string }> => {
    const res = await request<Response>(`/families/${seg(familyId)}/backup`, { raw: true, headers: options?.stepUpToken ? {"X-Step-Up-Token": options.stepUpToken} : undefined });
    const disp = res.headers.get("content-disposition") ?? "";
    const match = /filename="?([^"]+)"?/.exec(disp);
    return { blob: await readBlob(res), filename: match?.[1] ?? "dossiermd-backup.zip" };
  },
  // Whole-family erasure (K20, crypto-shred) — Tier-0 counts of what would be removed.
  // Owner only; the server itself checks the caller against the family, never trust
  // the UI-level gate alone.
  erasePreview: (familyId: string) =>
    request<Schemas["FamilyErasePreviewOut"]>(`/families/${seg(familyId)}/erase-preview`),
  // Immediate, irreversible. Re-verifies password (+ TOTP when 2FA is on) server-side,
  // same as sign-in; `confirm` must be the literal string "DELETE".
  eraseFamily: (
    familyId: string,
    body: { password: string; totp_code?: string | null; confirm: string },
  ) => request<Schemas["FamilyEraseOut"]>(`/families/${seg(familyId)}/erase`, { method: "POST", body }),
  getErasureRequest: (id: string) =>
    request<Schemas["ErasureRequestOut"]>(`/erasure-requests/${seg(id)}`),
  // Full decrypted CSV of a member's readings, built server-side with constant memory (keyset
  // pagination) — safe at 100k+ rows, unlike the old client-side "join what's paged in".
  exportMeasurementsCsv: async (
    familyId: string,
    params: {
      member_id?: string;
      metric_type?: string;
      /** One custom series of metric_type "other" — without it every custom series exports. */
      custom_metric?: string;
      /** Match the table's source filter, so "export" means what's on screen. */
      source?: string;
      tz?: string;
      start?: string;
      end?: string;
    } = {},
    options?: { stepUpToken?: string },
  ): Promise<{ blob: Blob; filename: string }> => {
    const qs = new URLSearchParams(
      Object.entries({...params, ...measurementRequestBounds(params)}).filter(([, v]) => v != null && v !== "") as [string, string][],
    ).toString();
    const res = await request<Response>(
      `/families/${seg(familyId)}/measurements/export.csv${qs ? `?${qs}` : ""}`,
      { raw: true, headers: options?.stepUpToken ? {"X-Step-Up-Token": options.stepUpToken} : undefined },
    );
    const disp = res.headers.get("content-disposition") ?? "";
    const match = /filename="?([^"]+)"?/.exec(disp);
    return { blob: await readBlob(res), filename: match?.[1] ?? "measurements.csv" };
  },
  /** A legacy family's phrase check; a zero-standing-key family's runs on the device
   *  (`checkRecoveryPhrase` in `opaqueAccount.ts`). */
  verifyRecoveryPhrase: (familyId: string, phrase: string) =>
    request<{ valid: boolean; well_formed: boolean }>(
      `/units/${seg(familyId)}/recovery-phrase/verify`,
      { method: "POST", body: { phrase } },
    ),
  recoveryPhraseWrap: (familyId: string) =>
    request<Schemas["RecoveryWrapOut"]>(`/units/${seg(familyId)}/recovery-phrase/wrap`),
  importArchive: (familyId: string, file: File, passphrase?: string, force = false) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<Schemas["ArchiveImportResult"]>(
      `/families/${seg(familyId)}/archive/import${force ? "?force=true" : ""}`,
      {
        method: "POST",
        body: fd,
        headers: passphrase ? { "X-Archive-Passphrase": archivePassphraseHeader(passphrase) } : undefined,
      },
    );
  },
  // --- Async export/backup/import (worker-offloaded — for large families) ---
  requestExport: (familyId: string, kind: "archive" | "backup", options?: { stepUpToken?: string }) =>
    request<ExportJob>(`/families/${seg(familyId)}/exports`, { method: "POST", retry: false, body: { kind }, headers: options?.stepUpToken ? {"X-Step-Up-Token": options.stepUpToken} : undefined }),
  requestImport: (familyId: string, file: File, passphrase?: string) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<ExportJob>(`/families/${seg(familyId)}/exports/import`, {
      method: "POST",
      body: fd,
      headers: passphrase ? { "X-Archive-Passphrase": archivePassphraseHeader(passphrase) } : undefined,
    });
  },
  listExports: (familyId: string) => request<ExportJob[]>(`/families/${seg(familyId)}/exports`),
  deleteExport: (familyId: string, jobId: string) =>
    request<void>(`/families/${seg(familyId)}/exports/${seg(jobId)}`, { method: "DELETE" }),
  downloadExportJob: async (
    familyId: string,
    jobId: string,
    options?: { stepUpToken?: string },
  ): Promise<{ blob: Blob; filename: string }> => {
    const res = await request<Response>(`/families/${seg(familyId)}/exports/${seg(jobId)}/download`, {
      raw: true, headers: options?.stepUpToken ? {"X-Step-Up-Token": options.stepUpToken} : undefined,
    });
    const disp = res.headers.get("content-disposition") ?? "";
    const match = /filename="?([^"]+)"?/.exec(disp);
    return { blob: await readBlob(res), filename: match?.[1] ?? "export.zip" };
  },
  linkDocument: (familyId: string, documentId: string, record_id: string) =>
    request<DocumentMeta>(`/families/${seg(familyId)}/documents/${seg(documentId)}/links`, {
      method: "POST",
      body: { record_id },
    }),
  unlinkDocument: (familyId: string, documentId: string, recordId: string) =>
    request<void>(`/families/${seg(familyId)}/documents/${seg(documentId)}/links/${seg(recordId)}`, {
      method: "DELETE",
    }),
  /** Everything linked to one record — direct documents and whole collections, metadata only. */
  recordDocumentLinks: (familyId: string, recordId: string, signal?: AbortSignal) =>
    request<Schemas["RecordDocumentsOut"]>(
      `/families/${seg(familyId)}/records/${seg(recordId)}/document-links`,
      { signal },
    ),

  // --- connections ---
  listConnections: (familyId: string) =>
    request<Connection[]>(`/units/${seg(familyId)}/connections`),
  // --- break-glass emergency access ---
  // Owner side: manage standing grants + veto incoming requests.
  listBreakGlassGrants: (familyId: string) =>
    request<Schemas["BreakGlassGrantOut"][]>(`/families/${seg(familyId)}/break-glass-grants`),
  createBreakGlassGrant: (familyId: string, body: Record<string, unknown>, opts?: CreateOptions) =>
    request<Schemas["BreakGlassGrantOut"]>(`/families/${seg(familyId)}/break-glass-grants`, {
      method: "POST",
      body,
      headers: idempotencyHeader(opts),
    }),
  updateBreakGlassGrant: (familyId: string, id: string, body: Record<string, unknown>, opts?: { stepUp?: string }) =>
    request<Schemas["BreakGlassGrantOut"]>(`/families/${seg(familyId)}/break-glass-grants/${seg(id)}`, {
      method: "PATCH",
      body,
      headers: idempotencyHeader(opts),
    }),
  /** Install a grant's emergency key epoch (ADR-0061) and nothing else. The server needs
   *  no sharing proof for it: a new epoch for the same terms widens nothing. Any other change
   *  goes through `updateBreakGlassGrant` and `withSharingAuth`. */
  setBreakGlassGrantKeys: (familyId: string, id: string, emergencyKeys: Schemas["EmergencyKeys"]) =>
    request<Schemas["BreakGlassGrantOut"]>(`/families/${seg(familyId)}/break-glass-grants/${seg(id)}`, {
      method: "PATCH",
      body: { emergency_keys: emergencyKeys },
    }),
  /** The contact family's vault public key for an emergency grant's keys (ADR-0061). */
  getEmergencyContactKey: (familyId: string, connectionId: string) =>
    request<Schemas["EmergencyContactKeyOut"]>(
      `/families/${seg(familyId)}/break-glass-contacts/${seg(connectionId)}/key`,
    ),
  deleteBreakGlassGrant: (familyId: string, id: string) =>
    request<void>(`/families/${seg(familyId)}/break-glass-grants/${seg(id)}`, { method: "DELETE" }),
  listBreakGlassRequests: (familyId: string) =>
    request<Schemas["BreakGlassRequestOut"][]>(`/families/${seg(familyId)}/break-glass-requests`),
  vetoBreakGlassRequest: (familyId: string, id: string) =>
    request<Schemas["BreakGlassRequestOut"]>(
      `/families/${seg(familyId)}/break-glass-requests/${seg(id)}/veto`,
      { method: "POST" },
    ),
  // Grantee side: see what you may request, invoke it, and poll for the released link. `familyId`
  // is the family whose page this is: one person can belong to both sides.
  listAvailableBreakGlass: (familyId: string, connectionId: string) =>
    request<Schemas["BreakGlassGrantOut"][]>(`/connections/${seg(connectionId)}/break-glass-grants?family_id=${seg(familyId)}`),
  listBreakGlassOutgoing: (familyId: string, connectionId: string) =>
    request<Schemas["BreakGlassRequestOut"][]>(`/connections/${seg(connectionId)}/break-glass?family_id=${seg(familyId)}`),
  requestBreakGlass: (familyId: string, connectionId: string, body: { member_id: string; reason?: string }) =>
    request<Schemas["BreakGlassRequestOut"]>(`/connections/${seg(connectionId)}/break-glass?family_id=${seg(familyId)}`, {
      method: "POST",
      body,
    }),
  // Owner/admin of the requesting family: replace a lost emergency link (same scope and expiry;
  // the previous link stops working). The response carries the new one-time url.
  reissueBreakGlass: (familyId: string, connectionId: string, requestId: string, opts?: CreateOptions) =>
    request<Schemas["BreakGlassRequestOut"]>(
      `/connections/${seg(connectionId)}/break-glass/${seg(requestId)}/reissue?family_id=${seg(familyId)}`,
      { method: "POST", headers: idempotencyHeader(opts) },
    ),
  connectionCodeStatus: (familyId: string) =>
    request<Schemas["ConnectionCodeStatus"]>(`/units/${seg(familyId)}/connection-code`),
  createConnectionCode: (familyId: string, opts?: CreateOptions) =>
    requestWithin<Schemas["ConnectionCodeIssued"]>(`/units/${seg(familyId)}/connection-code`, { method: "POST", headers: idempotencyHeader(opts) }, FORM_WRITE_TIMEOUT_MS),
  deleteConnectionCode: (familyId: string) =>
    requestWithin<void>(`/units/${seg(familyId)}/connection-code`, { method: "DELETE" }, FORM_WRITE_TIMEOUT_MS),
  requestConnection: (familyId: string, connection_code: string, relationship_label?: string, opts?: CreateOptions) =>
    request<Connection>(`/units/${seg(familyId)}/connections`, {
      method: "POST",
      body: { connection_code, ...(relationship_label ? { relationship_label } : {}) },
      timeoutMs: FORM_WRITE_TIMEOUT_MS,
      headers: idempotencyHeader(opts),
    }),
  acceptConnection: (connectionId: string, opts?: CreateOptions) =>
    request<Connection>(`/connections/${seg(connectionId)}/accept`, { method: "POST", headers: idempotencyHeader(opts) }),
  rejectConnection: (connectionId: string) =>
    request<Connection>(`/connections/${seg(connectionId)}/reject`, { method: "POST" }),
  revokeConnection: (
    /** The family whose page this is: its tree keeps the people and its shares are taken back. */
    familyId: string,
    connectionId: string,
    /** The status on screen. If it changed meanwhile the server answers 409 and does nothing. */
    expected_status: "pending" | "accepted",
    mode: "preserve" | "remove" = "remove",
    revoke_shares = false,
  ) =>
    request<Schemas["ConnectionRevokeOut"]>(
      `/connections/${seg(connectionId)}/revoke?family_id=${seg(familyId)}&expected_status=${expected_status}&mode=${mode}&revoke_shares=${revoke_shares}`,
      { method: "POST" },
    ),

  // --- cross-unit member links & combined tree ---
  listLinks: (connectionId: string) =>
    request<MemberLink[]>(`/connections/${seg(connectionId)}/links`),
  listCandidateMembers: (connectionId: string) =>
    request<LinkCandidate[]>(`/connections/${seg(connectionId)}/candidate-members`),
  proposeLink: (connectionId: string, member_id: string, suggested_member_id?: string | null) =>
    request<MemberLink>(`/connections/${seg(connectionId)}/links`, {
      method: "POST",
      body: { member_id, suggested_member_id: suggested_member_id ?? null },
    }),
  confirmLink: (linkId: string, member_id: string) =>
    request<MemberLink>(`/links/${seg(linkId)}/confirm`, { method: "POST", body: { member_id } }),
  removeLink: (linkId: string) =>
    request<MemberLink>(`/links/${seg(linkId)}/remove`, { method: "POST" }),
  connectedTree: (familyId: string) =>
    request<ConnectedTree>(`/families/${seg(familyId)}/tree/connected`),

  // --- family history & policy ---
  familyHistory: (familyId: string, params?: { root_member_id?: string }, signal?: AbortSignal) =>
    request<{ entries: FamilyHistoryEntry[] }>(
      `/families/${seg(familyId)}/family-history${
        params?.root_member_id ? `?root_member_id=${encodeURIComponent(params.root_member_id)}` : ""
      }`, { signal }
    ),
  getPolicy: (familyId: string) => request<SharingPolicy>(`/families/${seg(familyId)}/sharing-policy`),
  // Widening automatic sharing is a sharing step-up (428 → withSharingAuth).
  updatePolicy: (familyId: string, body: Partial<SharingPolicy>, opts?: { stepUp?: string }) =>
    request<SharingPolicy>(`/families/${seg(familyId)}/sharing-policy`, { method: "PUT", body, headers: idempotencyHeader(opts) }),

  // --- email in: forwarding address + trusted senders (USER-scoped) ---
  // The address and its trusted senders belong to the login, not the family.
  getInboundAddress: () => request<Schemas["InboundAddressOut"]>("/me/inbound-address"),
  updateInboundAddress: (body: Schemas["InboundAddressAction"]) =>
    request<Schemas["InboundAddressOut"]>("/me/inbound-address", {
      method: "POST",
      body,
    }),
  listTrustedSenders: () => request<Schemas["TrustedSenderOut"][]>("/me/trusted-senders"),
  // Adding one of YOUR addresses emails it a single-use confirmation link (24 h).
  addTrustedSender: (address: string) =>
    request<Schemas["TrustedSenderOut"]>("/me/trusted-senders", {
      method: "POST",
      body: { address },
    }),
  removeTrustedSender: (senderId: string) =>
    request<void>(`/me/trusted-senders/${seg(senderId)}`, { method: "DELETE" }),
  // PUBLIC — the confirmation link is opened from an email on any device, so no bearer token.
  verifyTrustedSender: (handle: CapabilityHandle) =>
    request<Schemas["ConfirmSenderOut"]>("/capabilities/sender_confirmation/confirm", {
      method: "POST",
      body: {},
      auth: false,
      headers: capability(handle),
    }),

  // --- email in: the Inbox (FAMILY-scoped routes; the server returns only the caller's items) ---
  listInbox: (familyId: string, signal?: AbortSignal) =>
    request<Schemas["InboxItemOut"][]>(`/families/${seg(familyId)}/inbox`, { signal }),
  inboxCounts: (familyId: string, signal?: AbortSignal) =>
    request<Schemas["InboxCountsOut"]>(`/families/${seg(familyId)}/inbox/counts`, { signal }),
  getInboxItem: (familyId: string, itemId: string, signal?: AbortSignal) =>
    request<Schemas["InboxItemDetailOut"] & { parts: Schemas["InboxPartOut"][] }>(`/families/${seg(familyId)}/inbox/${seg(itemId)}`, { signal }),
  // One attachment's bytes, for the in-place preview (safe inline types only, else a download).
  downloadInboxPart: async (
    familyId: string,
    itemId: string,
    partId: string,
    signal?: AbortSignal,
  ): Promise<Blob> => {
    const res = await request<Response>(
      `/families/${seg(familyId)}/inbox/${seg(itemId)}/parts/${encodeURIComponent(partId)}`,
      { raw: true, signal },
    );
    return readBlob(res, signal);
  },
  acceptInboxItem: (familyId: string, itemId: string, alwaysTrust = false) =>
    request<Schemas["InboxItemOut"]>(`/families/${seg(familyId)}/inbox/${seg(itemId)}/accept`, {
      method: "POST",
      body: { always_trust: alwaysTrust },
    }),
  discardInboxItem: (familyId: string, itemId: string) =>
    request<void>(`/families/${seg(familyId)}/inbox/${seg(itemId)}/discard`, { method: "POST" }),
  retryInboxItem: (familyId: string, itemId: string) =>
    request<Schemas["InboxItemOut"]>(`/families/${seg(familyId)}/inbox/${seg(itemId)}/retry`, {
      method: "POST",
    }),
  fileInboxItem: (familyId: string, itemId: string, body: Schemas["InboxFileRequest"]) =>
    request<Schemas["InboxFileResult"]>(`/families/${seg(familyId)}/inbox/${seg(itemId)}/file`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),

  // --- health-history intake ---
  // The curated question set both the authenticated wizard and the public filler render
  // generically (Tier-0 reference content — never PHI).
  intakeCatalog: (familyId: string) =>
    request<Schemas["IntakeCatalogOut"]>(`/families/${seg(familyId)}/intake-catalog`),
  // Owner/member filling in a history in-app: applies to the chart IMMEDIATELY (trusted).
  submitIntake: (
    familyId: string,
    memberId: string,
    answers: Schemas["IntakeAnswers"],
    opts?: CreateOptions,
  ) =>
    request<Schemas["IntakeSubmissionOut"]>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/intake-submissions`,
      { method: "POST", body: { answers }, headers: idempotencyHeader(opts) },
    ),
  // Review queue: one newest-first history page of METADATA only — no answers, no
  // counts. Filter by person and status on the server; open a row's answers with
  // `getIntakeSubmission`.
  listIntakeSubmissions: (familyId: string, params?: { status?: string; member_id?: string }, page?: HistoryPageRequest) => {
    const q = new URLSearchParams();
    if (params?.status) q.set("status", params.status);
    if (params?.member_id) q.set("member_id", params.member_id);
    return historyRead<Schemas["IntakeSubmissionSummaryOut"]>(`/families/${seg(familyId)}/intake-submissions`, q, page);
  },
  // One submission's decrypted answers + summary counts (owner/admin/member; else 404).
  getIntakeSubmission: (familyId: string, submissionId: string, signal?: AbortSignal) =>
    request<Schemas["IntakeSubmissionOut"]>(
      `/families/${seg(familyId)}/intake-submissions/${seg(submissionId)}`,
      { signal },
    ),
  applyIntakeSubmission: (familyId: string, submissionId: string) =>
    request<Schemas["IntakeSubmissionOut"]>(
      `/families/${seg(familyId)}/intake-submissions/${seg(submissionId)}/apply`,
      { method: "POST" },
    ),
  rejectIntakeSubmission: (familyId: string, submissionId: string) =>
    request<Schemas["IntakeSubmissionOut"]>(
      `/families/${seg(familyId)}/intake-submissions/${seg(submissionId)}/reject`,
      { method: "POST" },
    ),
  // Capability link a relative (no account) opens to submit a history for one person.
  createIntakeLink: (familyId: string, memberId: string, body: Schemas["IntakeLinkCreate"], opts?: CreateOptions) =>
    request<Schemas["IntakeLinkOut"]>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/intake-links`,
      { method: "POST", body, headers: idempotencyHeader(opts) },
    ),
  listIntakeLinks: (familyId: string, memberId: string) =>
    request<Schemas["IntakeLinkOut"][]>(
      `/families/${seg(familyId)}/members/${seg(memberId)}/intake-links`,
    ),
  revokeIntakeLink: (familyId: string, linkId: string) =>
    request<void>(`/families/${seg(familyId)}/intake-links/${seg(linkId)}`, { method: "DELETE" }),

  // PUBLIC (UNAUTHENTICATED — the intake fill page). These must NOT attach the bearer
  // token; when the link is password-protected, send it via the X-Share-Password header.
  intakeShareMeta: (handle: CapabilityHandle) =>
    request<Schemas["IntakeShareMeta"]>("/capabilities/intake/meta", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle),
    }),
  intakeShareForm: (handle: CapabilityHandle, password?: string) =>
    request<Schemas["IntakeCatalogOut"]>("/capabilities/intake/catalog", {
      method: "POST", body: {}, auth: false, read: true, headers: capability(handle, password),
    }),
  submitSharedIntake: async (handle: CapabilityHandle, answers: Schemas["IntakeAnswers"], password?: string, opts?: CreateOptions) => {
    const result = await request<Schemas["IntakePublicSubmitResult"]>("/capabilities/intake/submit", {
      method: "POST",
      body: { answers },
      auth: false,
      headers: { ...idempotencyHeader(opts), ...capability(handle, password) },
    });
    if (!result || typeof result !== "object" || Array.isArray(result) || result.ok !== true || Object.keys(result).length !== 1)
      throw new NetworkError(UNCONFIRMED_WRITE_MESSAGE);
    return result;
  },

  // --- voice (hands-free quick-entry: transcribe → parse → confirm → apply) ---
  voiceAvailable: () => request<boolean>("/voice/status"),
  // Proxy a short audio clip to the in-deployment Whisper sidecar. Multipart, field `file`.
  // Throws ApiError 503 when transcription isn't configured on this server (graceful — the
  // client offers a "type instead" fallback rather than treating it as a hard error).
  // `hints` = the person's regimen names (≤600 chars) — biases the sidecar's Whisper toward
  // "levothyroxine". They go only where the audio goes (the in-deployment sidecar).
  // The server reads the regimen to check them, so the request carries this family's keys.
  transcribeAudio: (familyId: string, blob: Blob, hints?: string) => {
    const form = new FormData();
    form.append("file", blob, "audio.webm");
    if (hints) form.append("hints", hints.slice(0, 600));
    return request<Schemas["VoiceTranscribeOut"]>(`/voice/transcribe?family_id=${encodeURIComponent(familyId)}`, { method: "POST", body: form, familyIdOverride: familyId });
  },
  // Parse an utterance into a PROPOSED action (no write) — the client renders a confirm card.
  parseVoiceIntent: (familyId: string, body: Schemas["VoiceIntentRequest"]) =>
    // LLM intent parsing — same budget as the assistant.
    request<Schemas["VoiceIntentOut"]>(`/families/${seg(familyId)}/voice-intent`, {
      method: "POST",
      body,
      timeoutMs: LONG_REQUEST_TIMEOUT_MS,
    }),
  // Write every confirmed (possibly user-edited) action — re-validated server-side — in ONE
  // transaction (all or nothing). `idempotencyKey` is minted per confirm attempt and REUSED on a
  // retry of that attempt, so a double tap or a retry after a dropped response never writes
  // twice (a replay answers `idempotent_replay: true`).
  applyVoiceBatch: async (
    familyId: string,
    body: Schemas["VoiceApplyBatch"],
    idempotencyKey: string,
    opts?: VoiceJournalSeal,
  ) => {
    // One at a time: two dictated notes for the same day must each see the other's text.
    const actions: Schemas["VoiceApplyRequest"][] = [];
    const sealedDays = new Map<string, SealedDay>();
    for (const action of body.actions) {
      actions.push(await sealVoiceJournalAction(familyId, action, opts, sealedDays));
    }
    return request<Schemas["VoiceApplyBatchOut"]>(`/families/${seg(familyId)}/voice-intent/apply-batch`, {
      method: "POST",
      body: { ...body, actions },
      headers: { "Idempotency-Key": idempotencyKey },
    });
  },
  // The single-action endpoint remains available to callers that do not use the review batch.
  applyVoiceIntent: async (
    familyId: string,
    body: Schemas["VoiceApplyRequest"],
    opts?: CreateOptions & VoiceJournalSeal,
  ) => {
    const wireBody = await sealVoiceJournalAction(familyId, body, opts, new Map());
    return request<Schemas["VoiceApplyOut"]>(`/families/${seg(familyId)}/voice-intent/apply`, {
      method: "POST",
      body: wireBody,
      headers: idempotencyHeader(opts),
    });
  },

};

/** Whose dictated journal notes are sealed before a voice apply leaves the browser. */
export interface VoiceJournalSeal {
  /** The signed-in login. Absent or null: nothing is sealed. */
  sealAuthorUserId?: string | null;
  /** That login's own person in the family. Only their journal is sealed (a managed person's
   *  journal is shared with caregivers and the server refuses sealed prose for it). `undefined`
   *  (a caller that does not know) seals every dictated note. */
  sealMemberId?: string | null;
}

/** A day a dictated note is added to: its text so far, and the saved entry it was built on. */
type SealedDay = { text: string; entryId: string | null; revision: string | null };

/** The calendar day the server files a voice journal action under (`_apply_one`: the confirmed
 *  instant in the request's zone). The sealed prose is bound to that day. */
function voiceJournalDay(occurredAt: string, tz: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit" })
    .format(new Date(occurredAt));
}

/**
 * A dictated note for the signed-in person's own sealed journal never leaves as `journal_text`.
 * The server cannot append to sealed prose, so the browser reads the day's entry, opens it,
 * appends the note, seals the WHOLE text and sends that as `encrypted_text`. With the journal key
 * unavailable, or the day's sealed prose unreadable here, the apply is refused with the journal
 * page's message and nothing is sent. Mood and tags carry no prose and are untouched.
 * (The transcript itself was already parsed by the server before this confirm step.)
 * Twin: iOS `VoiceApplyRequest.sealedJournal` ↔ Android ui/VoiceCard.kt `sealedJournal`.
 */
async function sealVoiceJournalAction(
  familyId: string,
  action: Schemas["VoiceApplyRequest"],
  seal: VoiceJournalSeal | undefined,
  sealedDays: Map<string, SealedDay>,
): Promise<Schemas["VoiceApplyRequest"]> {
  if (action.kind !== "journal") return action;
  const spoken = (action.journal_text ?? "").trim();
  if (!spoken || action.encrypted_text) return action;
  const author = seal?.sealAuthorUserId?.trim() || null;
  const ownMemberId = seal?.sealMemberId;
  const ownJournal = ownMemberId === undefined || action.member_id == null || action.member_id === ownMemberId;
  if (!author || !ownJournal || !(await mustSealOwnJournal(author))) return action;
  const memberId = action.member_id ?? ownMemberId;
  if (!memberId) throw journalKeyLockedError();

  // Pin the instant and the zone, so the server files the entry under the day it was sealed for.
  const occurredAt = action.occurred_at ?? new Date().toISOString();
  let tz = action.tz ?? "UTC";
  let day: string;
  try {
    day = voiceJournalDay(occurredAt, tz);
  } catch {
    tz = "UTC";
    day = voiceJournalDay(occurredAt, tz);
  }
  const dayKey = `${memberId}:${day}`;
  let before = sealedDays.get(dayKey);
  if (!before) {
    const stored = (await api.listJournalEntries(familyId, memberId, { start: day, end: day, limit: 1 }))
      .find((entry) => entry.entry_date === day);
    // A saved entry that can't be opened reads as empty: the note would replace it unseen.
    if (stored?.unreadable)
      throw Object.assign(new Error(JOURNAL_UNREADABLE_COPY.refused), { nothingSent: true });
    // Sealed prose this browser could not open: appending would overwrite it.
    if (stored?.encrypted_text && !stored.text) throw journalKeyLockedError();
    before = { text: (stored?.text ?? "").trim(), entryId: stored?.id ?? null, revision: stored?.updated_at ?? null };
  }
  const whole = before.text ? `${before.text}\n\n${spoken}` : spoken;
  const tooLong = clinicalTextError(whole);
  if (tooLong) throw Object.assign(new Error(tooLong), { nothingSent: true });
  const sealed = await requireClientJournalCiphertext(author, day, whole, {
    familyId,
    entryId: before.entryId,
  });
  sealedDays.set(dayKey, { ...before, text: whole });
  const wire: Schemas["VoiceApplyRequest"] = {
    ...action,
    occurred_at: occurredAt,
    tz,
    encrypted_text: sealed,
    // The sealed text replaces the day's prose, so the server checks it against the entry read here.
    journal_expected_updated_at: before.revision,
  };
  delete wire.journal_text;
  return wire;
}
