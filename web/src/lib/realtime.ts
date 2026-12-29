// Types only: the offline viewer builds from web/src/lib and its forbidModules() firewall bans
// @tanstack/* at runtime.
import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { isExplanationSourceResource } from "@/lib/recordExplanations";

/**
 * Server realtime resource (app/realtime.py publish_change) → the query-key PREFIXES of every
 * OTHER view built from it, beyond its own [resource, familyId]. Every key here is
 * [prefix, familyId, …]. A cross-family view MUST be listed, or it goes stale for the family that
 * didn't run the mutation (it never runs that mutation's local invalidations). NEVER add a key
 * whose GET has side effects — put its prefix in NEVER_AUTO_REFRESH instead.
 */
export const REALTIME_FANOUT: Readonly<Record<string, readonly string[]>> = {
  // A layout change changes what every open hub resolves.
  hubs: ["hub-data"],
  // A condition added/removed/renamed changes the person's VIRTUAL (template) hubs.
  // A deleted record clears its open linked-documents panel.
  // A record's hereditary flag, onset or privacy changes relatives' hereditary risk.
  // (`shares` needs no such entry: hereditary risk reads this family's own records only — the
  // connected half arrives through family-history, which `shares` already refreshes.)
  records: [
    "hubs", "share-links", "report-links", "family-history", "shares-overview",
    "record-document-links", "hereditary-risk",
  ],
  // A link/unlink (the server publishes `documents`) changes every list, document and
  // record-side panel that shows the association. NOT ["collection", …]: a study upload publishes
  // one event per file, and refetching the whole (large) study read per event is ~200 reads;
  // an open study refreshes on its own scan polling, focus and its own link dialog instead.
  documents: [
    "share-links", "report-links", "shares-overview",
    "collections", "document", "record-document-links",
  ],
  connections: ["shares-overview"],
  links: ["connected-tree", "family-history"],
  tree: ["connected-tree", "hereditary-risk"],
  // Sent with `tree` when kinship changed. Listed so that a read in flight is cancelled first.
  "family-history": [],
  shares: ["family-history", "shares-overview"],
  // A measurement summary leaves out the adult blood pressure category for a minor, so it
  // depends on the person's birth and death dates. `member` is one person's own page.
  members: ["measurements", "member"],
  "report-schedules": ["shares-overview"],
  "break-glass": ["break-glass-grants", "break-glass-requests", "break-glass-available", "shares-overview"],
};
// Query-key prefixes whose GET has side effects — never auto-refetched or cancelled by the realtime
// fan-out, reconnect resync or TanStack's reconnect refetch: break-glass-outgoing mints a one-time
// capability URL; extract re-runs a document extraction (a POST) and reseeds the user's review
// rows. The one deliberate exception is a session boundary, where lib/queryClient.ts cancels and
// drops EVERY query so nothing of one account survives into the next.
export const NEVER_AUTO_REFRESH: readonly string[] = ["break-glass-outgoing", "extract"];

/**
 * Realtime resources whose rows feed hub tiles (incl. reference ranges, which set
 * a stat tile's in-range band). Handled beside the fan-out rather than inside it: the fan-out
 * path cancels-then-invalidates the resource's OWN key too, and `measurements` rides ownWrite's
 * echo coalescing — its own-key behaviour must not change for a view it doesn't own.
 */
export const HUB_DATA_SOURCES: readonly string[] = [
  "measurements",
  "supplements",
  "lab-panels",
  "sleep",
  "journal",
  "doses",
  "episodes",
  "assessments",
  "nutrition",
  "workouts",
  "checkins",
  "stand-tests",
  "events",
  "measurement-annotations",
  "metric-ranges",
];

/** hub re-resolves are coalesced — a CGM streaming a reading every few minutes (or an
 *  import landing hundreds) must not re-decrypt a whole hub per event. */
export const HUB_DATA_DEBOUNCE_MS = 2_000;

// Open coalescing windows per client and family. Keyed by the QueryClient too (a WeakMap), so
// a session boundary's fresh client — or a test's — never inherits another client's window.
const hubRefreshTimers = new WeakMap<QueryClient, Map<string, ReturnType<typeof setTimeout>>>();

/** Refresh a family's hub data and series catalog at most once per `HUB_DATA_DEBOUNCE_MS`: the
 *  first event opens the window, the rest join it, and the refresh fires when it closes. */
export function scheduleHubDataRefresh(qc: QueryClient, familyId: string): void {
  let timers = hubRefreshTimers.get(qc);
  if (!timers) {
    timers = new Map();
    hubRefreshTimers.set(qc, timers);
  }
  if (timers.has(familyId)) return;
  const open = timers;
  open.set(
    familyId,
    setTimeout(() => {
      open.delete(familyId);
      void qc.invalidateQueries({ queryKey: ["hub-data", familyId] });
      void qc.invalidateQueries({ queryKey: ["hub-series", familyId] });
    }, HUB_DATA_DEBOUNCE_MS),
  );
}


/** Every query key a realtime `resource` event for `familyId` must refresh (de-duplicated). A
 *  resource with no fan-out entry ("members", "measurements", …) yields just its own key. */
export function realtimeQueryKeys(resource: string, familyId: string): QueryKey[] {
  // Own keys only: a resource named like an Object.prototype member ("constructor") must not
  // pick up an inherited function and throw.
  const fanout = Object.prototype.hasOwnProperty.call(REALTIME_FANOUT, resource)
    ? REALTIME_FANOUT[resource]
    : [];
  const prefixes = [resource, ...fanout];
  return [...new Set(prefixes)]
    .filter((p) => !NEVER_AUTO_REFRESH.includes(p))
    .map((p) => [p, familyId]);
}

/** Cancel THEN invalidate: TanStack's invalidate only cancels an in-flight fetch of a query that
 *  already has data, so without the cancel a response requested before a revoke could land
 *  afterwards and be cached as fresh. */
export async function refreshQuery(qc: QueryClient, queryKey: QueryKey, exact = false): Promise<void> {
  await qc.cancelQueries({ queryKey, exact });
  await qc.invalidateQueries({ queryKey, exact });
}

/** Refresh every view of these resources for one family (the SSE bridge and local mutations). */
export async function refreshRealtimeResources(
  qc: QueryClient,
  familyId: string,
  resources: readonly string[],
): Promise<void> {
  const keys = new Map<string, QueryKey>();
  for (const resource of resources) {
    for (const key of realtimeQueryKeys(resource, familyId)) keys.set(JSON.stringify(key), key);
  }
  await Promise.all([...keys.values()].map((key) => refreshQuery(qc, key)));
}

/** What a `resource` change in `familyId` refreshes — the ONE rule, run by the SSE bridge for an
 *  event and by `ownWrite` for this tab's own write, so absorbing an echo can never skip a view
 *  the event would have reached. */
export function applyFamilyEvent(qc: QueryClient, familyId: string, resource: string, own = false): void {
  if (Object.prototype.hasOwnProperty.call(REALTIME_FANOUT, resource)) {
    // Cross-family views (connected tree, family history, sharing, emergency access) are keyed
    // differently from the resource — refresh every one, cancelling any in-flight fetch first so
    // a pre-change response can't land as fresh.
    void refreshRealtimeResources(qc, familyId, [resource]);
  } else if (!NEVER_AUTO_REFRESH.includes(resource)) {
    // Never a side-effecting GET, whatever name the server publishes.
    const queryKey = [resource, familyId];
    // An invalidate joins a first load still under way, which may answer from before the change.
    // Only an own write replaces it: a phone syncing batch after batch would restart it for ever.
    const firstLoads = own
      ? qc.getQueryCache().findAll({ queryKey, fetchStatus: "fetching", predicate: (q) => q.state.data === undefined })
      : [];
    // At once for the rest: `awaitOwnRefresh` waits for these reads.
    void qc.invalidateQueries({ queryKey, predicate: (q) => !firstLoads.includes(q) });
    for (const q of firstLoads) void refreshQuery(qc, q.queryKey, true);
  }
  if (isExplanationSourceResource(resource)) {
    void qc.invalidateQueries({ queryKey: ["record-explanation-source", familyId] });
    void qc.invalidateQueries({ queryKey: ["record-explanations", familyId] });
  }
  if (HUB_DATA_SOURCES.includes(resource)) {
    // Hub tiles are resolved server-side from these rows; a change stales the answer and the
    // "what can I chart" catalog (a first reading adds a series) — coalesced over 2 s.
    scheduleHubDataRefresh(qc, familyId);
  }
  if (["billing", "usage", "members", "memberships", "profile"].includes(resource)) {
    // A plan change can flip plan-gated features (per-plan features_disabled) — re-resolve the
    // flag map so gated nav/pages appear/disappear live.
    void refreshQuery(qc, ["feature-flags"]);
  }
}

/** How long after this tab's own write its not-yet-seen SSE echo is still expected. */
export const OWN_ECHO_WINDOW_MS = 3_000;

// Own-write echo bookkeeping per (family, resource). Only events the server marked as this
// tab's own count; which of the tab's writes caused one is not known: `inFlight` writes running, `unseen` of them started on a live stream whose echo
// hasn't arrived, `deferred` = an event was absorbed during flight, `owed` = expiry instants of
// echoes still expected after a write finished.
type EchoSlot = { inFlight: number; unseen: number; deferred: boolean; owed: number[] };
const slots = new Map<string, EchoSlot>();
let streamLive = false;
const slotKey = (familyId: string, resource: string) => `${familyId}\u0000${resource}`;
function dropIfIdle(key: string, s: EchoSlot) {
  if (s.inFlight === 0 && s.unseen === 0 && !s.deferred && s.owed.length === 0) slots.delete(key);
}

/** The SSE bridge reports whether its stream is open. An echo is only expected from a write
 *  that started on a live stream, and a drop forgets every expected echo (events published while
 *  down are lost; the reconnect resync covers them). */
export function setRealtimeStreamLive(live: boolean): void {
  streamLive = live;
  if (live) return;
  for (const [key, s] of slots) {
    s.unseen = 0;
    s.owed = [];
    dropIfIdle(key, s);
  }
}

/** The SSE entry point for a family event. Someone else's change is always applied. This tab's own is absorbed while its write is in flight (the write's refresh
 *  comes after it), or as the one echo a finished write still owes; otherwise applied. */
export function handleFamilyEvent(
  qc: QueryClient,
  familyId: string,
  resource: string,
  own = false,
): void {
  const key = slotKey(familyId, resource);
  const s = slots.get(key);
  if (s && own) {
    const now = Date.now();
    s.owed = s.owed.filter((t) => t > now);
    if (s.inFlight > 0) {
      s.deferred = true;
      if (s.unseen > 0) s.unseen--;
      else s.owed.shift();
      return;
    }
    if (s.owed.length > 0) {
      s.owed.shift();
      dropIfIdle(key, s);
      return;
    }
    dropIfIdle(key, s);
  }
  applyFamilyEvent(qc, familyId, resource);
}

/**
 * Run this tab's own write, then refresh what its `resource` events would (one refetch
 * per write, not one for the write plus one for its SSE echo). Name every resource the write
 * publishes and the caller would otherwise refresh itself. The refresh is fired, not awaited,
 * so a caller's pending state ends with the response as before; a failure rethrows the ORIGINAL
 * error (callers test `instanceof ApiError`).
 *
 * `publishes` says from the answer whether the server sent the event (a keyed receipt replay
 * sends nothing). Where the answer cannot tell, leave it out: an echo that never comes can only
 * absorb another event of this tab's own, and only within `OWN_ECHO_WINDOW_MS`.
 */
export async function ownWrite<T>(
  qc: QueryClient,
  familyId: string,
  resources: string | readonly string[],
  send: () => Promise<T>,
  publishes: (result: T, resource: string) => boolean = () => true,
  canPublish: (resource: string) => boolean = () => true,
): Promise<T> {
  if (typeof resources !== "string") {
    const [first, ...rest] = resources;
    if (first === undefined) return send();
    const inner = () => ownWrite(qc, familyId, rest, send, publishes, canPublish);
    return ownWrite(qc, familyId, first, inner, publishes, canPublish);
  }
  const resource = resources;
  const key = slotKey(familyId, resource);
  let s = slots.get(key);
  if (!s) {
    s = { inFlight: 0, unseen: 0, deferred: false, owed: [] };
    slots.set(key, s);
  }
  s.inFlight++;
  const counted = streamLive;
  if (counted) s.unseen++;
  let result: T;
  try {
    result = await send();
  } catch (err) {
    s.inFlight--;
    // A failed write publishes nothing, so it gives back the one echo it was expected to cause:
    // from `unseen`, or — when an event absorbed in its name already spent that — from `owed`,
    // where an earlier write's already-delivered echo would otherwise swallow a foreign change.
    if (counted) {
      if (s.unseen > 0) s.unseen--;
      else s.owed.shift();
    }
    // Nothing changed here, but an event absorbed meanwhile may have been someone else's.
    if (s.deferred && s.inFlight === 0) {
      s.deferred = false;
      if (canPublish(resource)) applyFamilyEvent(qc, familyId, resource, true);
    }
    dropIfIdle(key, s);
    throw err;
  }
  s.inFlight--;
  // The refresh below is issued after every event absorbed during the flight.
  s.deferred = false;
  if (counted && !publishes(result, resource)) {
    if (s.unseen > 0) s.unseen--;
    else s.owed.shift();
  } else if (counted && s.unseen > 0) {
    s.unseen--;
    if (streamLive) s.owed.push(Date.now() + OWN_ECHO_WINDOW_MS);
  }
  if (canPublish(resource)) applyFamilyEvent(qc, familyId, resource, true);
  dropIfIdle(key, s);
  return result;
}

/** Resolves once the refresh `ownWrite` started for this open view has landed — joining that
 *  in-flight fetch, never starting one. For a mutation that must stay pending until its list is
 *  fresh (the next tap reads it, e.g. an upsert), where a returned invalidation used to wait. */
export async function awaitOwnRefresh(qc: QueryClient, queryKey: QueryKey): Promise<void> {
  await qc.refetchQueries(
    { queryKey, type: "active", fetchStatus: "fetching" },
    { cancelRefetch: false },
  );
}

/** After the event stream re-opens: pub/sub has no replay, so anything published while it was
 *  down is lost — refetch every ACTIVE query once (heavy GETs such as trigger analysis and family
 *  history included; acceptable once per reconnect), except the side-effecting prefixes. */
export async function resyncAll(qc: QueryClient): Promise<void> {
  await qc.invalidateQueries({
    predicate: (q) => !NEVER_AUTO_REFRESH.includes(String(q.queryKey[0])),
  });
}
