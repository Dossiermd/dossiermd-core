import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { createOutcomeUnknown, dropsCreateKey, useCreateKey } from "@/lib/idempotency";
import { quotaRefusalOf } from "@/lib/quotaMessages";
import { isDuplicateRefusal, supplyUnitNow } from "@/lib/regimenCreation";

export type WriteOwner = { epoch: number; userId: string; familyId: string; subjectId: string; endpoint: string };
export type CapabilityWriteOwner = { realm: "capability"; epoch: number; scopeId: string; endpoint: string };
export type WriteScope = WriteOwner | CapabilityWriteOwner;
export type WritePhase = "editing" | "submitting" | "confirmed" | "queued" | "failed" | "unknown" | "parked";
export type WriteSnapshot<B, O extends WriteScope = WriteOwner> = Readonly<{
  owner: O;
  body: Readonly<B>;
  key: string;
  capturedAtMs: number;
  capturedMonoMs: number;
}>;
export type WriteAck<R> = { outcome: "confirmed"; result: R } | { outcome: "queued" };
export type WriteClock = { wallMs: () => number; monotonicMs: () => number };
export type FormWriteHandle<B, R, O extends WriteScope = WriteOwner> = {
  phase: WritePhase;
  snapshot: WriteSnapshot<B, O> | null;
  error: string | null;
  fieldErrors: unknown | null;
  result: R | null;
  failureRevision: number;
  /** What the shown attempt failed with, for a form that acts on the refusal itself. */
  failure: unknown;
  busy: boolean;
  editsLocked: boolean;
  /** The held attempt may have stored something: its answer is still due or never came, or only part
   * of it was refused. Leaving the form asks first (components/LeaveFormDialog.tsx); after a refusal
   * that stored nothing it closes at once. TWIN: Android FormWriteState.unconfirmed / iOS
   * CreateSubmit.unconfirmed. */
  unconfirmed: boolean;
  /** The same about the attempt that waits, hidden, for another person or endpoint of this form.
   * A form asks it about the ones it was itself switched away from. */
  waitsUnconfirmed(part: Partial<Pick<WriteOwner, "subjectId" | "endpoint">>): boolean;
  canRetry: boolean;
  submit(body: B, captured?: WriteSnapshot<B, O>): Promise<void>;
  retry(): Promise<void>;
  correct(body: B): void;
  startNewAfterReview(): void;
  clear(): void;
};

/** A definite refusal that stored nothing, raised by a form's own sender (e.g. a routine copy that
 * is stored while DossierMD refused to delete the original). Correctable under the same key; its
 * message leads the form's error. TWIN: Android ui/FormWriteState.kt / iOS UI/WriteSubmit.swift
 * `LocalWriteRefusal`. */
export class LocalWriteRefusal extends Error {
  /** A definite (< 500) status, so the shared classifiers treat it as a known refusal. */
  readonly status = 0;
}

/** A definite refusal of only PART of an attempt whose other part IS stored (a routine copy that
 * was saved while DossierMD refused to delete the original). The attempt fails but stays locked —
 * never correctable, never spent — so Retry resends the frozen attempt: the stored part replays
 * and the refused part runs again. Editing would only replay the old stored part under the same
 * key. Its message leads the form's error. TWIN: Android ui/FormWriteState.kt / iOS
 * UI/WriteSubmit.swift `PartialWriteRefusal`. */
export class PartialWriteRefusal extends Error {
  /** A definite (< 500) status that is neither 422 nor a spent key. */
  readonly status = 0;
}

/** DossierMD's JSON refusals that store nothing and leave the input correctable. 401 (sign-in),
 * 404/409 (a spent key) and any non-JSON answer are excluded. TWIN: Android / iOS
 * `DEFINITE_REFUSAL_STATUSES`. A form opts in through `correctable: isDefiniteRefusal`. */
export const DEFINITE_REFUSAL_STATUSES: ReadonlySet<number> = new Set([400, 403, 413, 415, 422, 429]);
export function isDefiniteRefusal(failure: unknown): boolean {
  return failure instanceof ApiError && failure.isApiResponse
    && (DEFINITE_REFUSAL_STATUSES.has(failure.status) || !!quotaRefusalOf(failure));
}

/** An upload's definite refusals: those above, and DossierMD's own JSON 503 from the document
 * parser's admission lane (`parser_busy` / `parser_unavailable`), which the server answers before
 * it stores anything. The upload forms pass it as `correctable`. TWIN: Android
 * ui/FormWriteState.kt / iOS UI/WriteSubmit.swift `isDefiniteUploadRefusal`. */
export function isDefiniteUploadRefusal(failure: unknown): boolean {
  if (isDefiniteRefusal(failure)) return true;
  const code = failure instanceof ApiError && failure.isApiResponse && failure.status === 503
    ? failure.foregroundRetry?.code : undefined;
  return code === "parser_busy" || code === "parser_unavailable";
}

/** The parser's machine code for an upload refusal: a 422's detail string, or a 400's
 * `detail.code` (a wrong ZIP password is 400 `zip_password_invalid`). TWIN: Android
 * `MainViewModel.uploadErrorCode` / iOS `MainViewModel.uploadErrorCode`. */
export function uploadRefusalCode(failure: unknown): string | null {
  if (!(failure instanceof ApiError)) return null;
  if (failure.status === 422) return failure.message;
  const detail = failure.detail as { code?: unknown } | null | undefined;
  return failure.status === 400 && typeof detail?.code === "string" ? detail.code : null;
}

const RETRY_HORIZON_MS = 6 * 86_400_000;
const UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here.";
const SPENT = "This attempt can't be retried. Check your saved history before starting a new entry.";
/** The server's 409 `event_moved`: the event now has another date, so its answer was not taken.
 * TWIN: Android ui/FormWriteState.kt / iOS UI/WriteSubmit.swift `EVENT_MOVED`
 * (tests/fixtures/event_moved_v1.json). */
export const EVENT_MOVED = "This event has moved to another date, so nothing was saved. Refresh to see it.";
export function isEventMoved(failure: unknown): boolean {
  return failure instanceof ApiError && failure.isApiResponse && failure.status === 409
    && (failure.detail as { code?: unknown } | null | undefined)?.code === "event_moved";
}
const EXPIRED = "This attempt is too old to retry safely. Check your saved history before starting a new entry.";
const realClock: WriteClock = { wallMs: () => Date.now(), monotonicMs: () => performance.now() };

type WriteState<B, R, O extends WriteScope> = Pick<FormWriteHandle<B, R, O>, "phase" | "snapshot" | "error" | "fieldErrors" | "result" | "failureRevision">;
function empty<B, R, O extends WriteScope>(): WriteState<B, R, O> {
  return { phase: "editing", snapshot: null, error: null, fieldErrors: null, result: null, failureRevision: 0 };
}
/** A hidden owner's unresolved attempt, with the recovery facts its Retry needs. */
type Parked<B, R, O extends WriteScope> = { state: WriteState<B, R, O>; uncertain: boolean; partlyStored: boolean; correctable: boolean; failure: unknown; lastWall: number | null };
function isCapability(owner: WriteScope): owner is CapabilityWriteOwner {
  return "realm" in owner && owner.realm === "capability";
}
function sameOwner(a: WriteScope, b: WriteScope): boolean {
  if (isCapability(a) || isCapability(b)) {
    return isCapability(a) && isCapability(b) && a.epoch === b.epoch && a.scopeId === b.scopeId && a.endpoint === b.endpoint;
  }
  return a.epoch === b.epoch && a.userId === b.userId && a.familyId === b.familyId && a.subjectId === b.subjectId && a.endpoint === b.endpoint;
}
/** Same session, user and family: only the subject (person) or endpoint differs. */
function sameSessionScope(a: WriteScope, b: WriteScope): boolean {
  return !isCapability(a) && !isCapability(b) && a.epoch === b.epoch && a.userId === b.userId && a.familyId === b.familyId;
}
/** Where an owner's attempt parks: its session scope (epoch, user, family), then subject and endpoint. */
const scopeKey = (owner: WriteOwner) => `${owner.epoch}\u0000${owner.userId}\u0000${owner.familyId}\u0000`;
const parkKey = (owner: WriteScope) => isCapability(owner) ? "" : `${scopeKey(owner)}${owner.subjectId}\u0000${owner.endpoint}`;
function freeze<T>(value: T): T {
  if (value !== null && typeof value === "object" && !(value instanceof Blob)) {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}
/**
 * The session memory behind `retainAcrossUnmount`: the same parking a mounted form does at a
 * person switch, held at module level so it outlives the form. MEMORY ONLY — an attempt's body is
 * medical data, never localStorage, sessionStorage or IndexedDB — so a reload still loses it.
 * Entries belong to ONE session scope (epoch, user, family): a form of another scope erases them
 * all before it reads or parks, and every PHI clear (`LOCAL_PHI_CLEARED_EVENT`, which fires at each
 * session boundary, mounted forms or not) empties it. TWIN: Android MainViewModel.supplyMemoryFor /
 * iOS CreateSubmitStore (both keyed by session generation and family, erased at the boundary).
 */
const retained = new Map<string, unknown>();
let retainedListener = false;
let retainedSession: string | null = null;
/** The signed-in user and active family the session lot serves. UnitProvider adopts them on every
 * change, so another user or family erases every retained attempt even when no form is mounted to
 * notice (iOS CreateSubmitStore.adoptSession, the same rule). */
export function adoptRetainedWriteScope(userId: string | undefined, familyId: string | undefined): void {
  const next = `${userId ?? ""}\u0000${familyId ?? ""}`;
  if (retainedSession !== null && retainedSession !== next) retained.clear();
  retainedSession = next;
}
function retainedLot<B, R, O extends WriteScope>(owner: WriteOwner): Map<string, Parked<B, R, O>> {
  if (!retainedListener) {
    retainedListener = true;
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, () => retained.clear());
  }
  for (const key of retained.keys()) if (!key.startsWith(scopeKey(owner))) retained.delete(key);
  return retained as unknown as Map<string, Parked<B, R, O>>;
}
/** A form's own attempt record in the same session memory, under the same erasing rules, for a form
 * whose replay policy needs more than `retainAcrossUnmount` parks (the report schedule create).
 * The first read makes it with `create`. Never put a shown-once secret in it. */
export function retainedAttempt<T>(owner: WriteOwner, create: () => T): T {
  const lot = retainedLot(owner) as unknown as Map<string, T>, key = `${parkKey(owner)}\u0000attempt`;
  if (!lot.has(key)) lot.set(key, create());
  return lot.get(key)!;
}
function copyBody<B>(body: B): Readonly<B> {
  // File/Blob bytes are immutable; retain them while copying every mutable JSON container.
  if (body instanceof Blob || body === null || typeof body !== "object") return body;
  if (Array.isArray(body)) return freeze(body.map((value) => copyBody(value))) as unknown as Readonly<B>;
  return freeze(Object.fromEntries(Object.entries(body).map(([name, value]) => [name, copyBody(value)]))) as Readonly<B>;
}

/** Mounted-memory keyed writes only (unless `retainAcrossUnmount`). Native twins extend
 * FormWriteState.kt / WriteSubmit.swift; unkeyed writeOutcome copy and
 * transport/session policy stay separate. */
export function useFormWrite<B, R, O extends WriteScope = WriteOwner>(options: {
  owner: O;
  send: (snapshot: WriteSnapshot<B, O>) => Promise<WriteAck<R>>;
  clock?: WriteClock;
  reviewCopy?: { spent: string; expired: string };
  failureMessage?: (failure: unknown) => string | null;
  /** Which definite refusals leave the input editable under the same key. Default: a 422 or a
   * `LocalWriteRefusal`; an upload passes `isDefiniteRefusal` (nothing was stored). */
  correctable?: (failure: unknown) => boolean;
  /** Which refusals prove that nothing is stored under this key, a lost attempt included. */
  provesUnsaved?: (failure: unknown) => boolean;
  onAcknowledged?: (ack: WriteAck<R>, snapshot: WriteSnapshot<B, O>) => void | Promise<void>;
  /** Opt-in (default off: the attempt ends with the mount). The unresolved attempt shown at
   * unmount parks — exactly as at a person switch, a send still on the wire as unknown — in an
   * in-memory session lot instead of dying with the form, and a later mount for the SAME owner
   * (epoch, user, family, subject, endpoint) restores it with its key, so Retry replays rather
   * than writes twice. A confirmed attempt is never kept; a session boundary, or another user or
   * family, erases the lot; a reload loses it. Account owners only (ignored for a capability).
   * Give each retained item its own owner (e.g. the item id in `endpoint`). The supply
   * Refilled / Count… dialog (components/SupplyPanel.tsx). */
  retainAcrossUnmount?: boolean;
}): FormWriteHandle<B, R, O> {
  const key = useCreateKey();
  const [state, setState] = useState<WriteState<B, R, O>>(empty);
  const data = useRef(state);
  const latest = useRef(options);
  latest.current = options;
  const scope = useRef({
    owner: { ...options.owner }, version: 0, busy: false, mounted: true,
    uncertain: false, correctable: false, failure: null as unknown,
    /** Part of the attempt was stored; a later refusal of its Retry does not undo that. */
    partlyStored: false, lastWall: null as number | null,
  });

  const publish = (next: WriteState<B, R, O>) => {
    data.current = next;
    setState(next);
  };
  const clear = useCallback(() => {
    const s = scope.current;
    s.version++;
    s.busy = s.uncertain = s.partlyStored = s.correctable = false;
    s.failure = s.lastWall = null;
    key.reset();
    const next = empty<B, R, O>();
    data.current = next;
    setState(next);
  }, [key]);

  // A person (or endpoint) switch inside the same session, user and family
  // PARKS the shown owner's unresolved attempt — hidden, never erased — and returning to that owner
  // restores it with the same key. A session, user or family change erases every parked attempt.
  // `retainAcrossUnmount` parks in the session lot (`retainedLot`), so an unmount parks there too.
  // TWIN: Android rememberCreateFormMemory / rememberCreateFormWrite; iOS EpisodesScreen addSubmits.
  const parked = useRef(new Map<string, Parked<B, R, O>>());
  const lotFor = (owner: WriteScope): Map<string, Parked<B, R, O>> =>
    latest.current.retainAcrossUnmount && !isCapability(owner) && owner.epoch === sessionEpoch()
      ? retainedLot<B, R, O>(owner) : parked.current;
  const park = (owner: WriteScope) => {
    const s = scope.current, shown = data.current;
    if (!shown.snapshot) return;
    // An attempt still on the wire cannot report to a hidden owner: it parks as unknown.
    const inFlight = s.busy;
    lotFor(owner).set(parkKey(owner), {
      state: inFlight ? { ...shown, phase: "unknown", error: UNKNOWN, failureRevision: shown.failureRevision + 1 } : shown,
      uncertain: s.uncertain || inFlight, partlyStored: s.partlyStored, correctable: s.correctable && !inFlight, failure: s.failure, lastWall: s.lastWall,
    });
  };
  const restore = (owner: WriteScope): boolean => {
    const lot = lotFor(owner), restored = lot.get(parkKey(owner));
    if (!restored) return false;
    lot.delete(parkKey(owner));
    Object.assign(scope.current, { uncertain: restored.uncertain, partlyStored: restored.partlyStored, correctable: restored.correctable, failure: restored.failure, lastWall: restored.lastWall });
    publish(restored.state);
    return true;
  };
  const forgetAll = useCallback(() => { parked.current.clear(); clear(); }, [clear]);

  // Cut the old scope during render, before any new-owner event handler can use its details.
  if (!sameOwner(scope.current.owner, options.owner)) {
    const previous = scope.current.owner;
    const sameScope = sameSessionScope(previous, options.owner);
    if (sameScope) park(previous);
    else lotFor(previous).clear();
    scope.current.owner = { ...options.owner };
    clear();
    if (sameScope) restore(options.owner);
  }
  useEffect(() => {
    scope.current.mounted = true;
    // StrictMode replays setup after cleanup; publish the new generation's handle — empty, or the
    // attempt an opted-in form parked at an earlier unmount (or at the cleanup StrictMode replays).
    if (!(latest.current.retainAcrossUnmount && restore(scope.current.owner))) setState(data.current);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, forgetAll);
    return () => {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, forgetAll);
      if (latest.current.retainAcrossUnmount) park(scope.current.owner);
      parked.current.clear();
      scope.current.mounted = false;
      scope.current.version++;
      scope.current.busy = scope.current.uncertain = scope.current.partlyStored = scope.current.correctable = false;
      scope.current.failure = scope.current.lastWall = null;
      data.current = empty<B, R, O>();
      key.reset();
    };
  }, [forgetAll, key]);

  function current(snapshot: WriteSnapshot<B, O>, version: number): boolean {
    const s = scope.current;
    if (!s.mounted || s.version !== version || !sameOwner(s.owner, snapshot.owner)) return false;
    if (!isCapability(snapshot.owner) && snapshot.owner.epoch !== sessionEpoch()) {
      forgetAll();
      return false;
    }
    return true;
  }
  function ageSafe(snapshot: WriteSnapshot<B, O>): boolean {
    const clock = latest.current.clock ?? realClock;
    const wall = clock.wallMs(), mono = clock.monotonicMs();
    const s = scope.current;
    const times = [snapshot.capturedAtMs, snapshot.capturedMonoMs, wall, mono];
    const valid = times.every((t) => Number.isFinite(t) && t >= 0)
      && wall >= (s.lastWall ?? snapshot.capturedAtMs)
      && wall >= snapshot.capturedAtMs && mono >= snapshot.capturedMonoMs
      && Math.max(wall - snapshot.capturedAtMs, mono - snapshot.capturedMonoMs) < RETRY_HORIZON_MS;
    if (valid) s.lastWall = wall;
    return valid;
  }
  async function dispatch(snapshot: WriteSnapshot<B, O>): Promise<void> {
    const s = scope.current;
    const version = s.version;
    if (s.busy || !current(snapshot, version)) return;
    if (!ageSafe(snapshot)) {
      s.correctable = false;
      publish({ ...data.current, phase: "parked", snapshot, result: null, error: latest.current.reviewCopy?.expired ?? EXPIRED, failureRevision: data.current.failureRevision + 1 });
      return;
    }
    s.busy = true; // Before send and before React renders: Enter/click cannot dispatch twice.
    publish({ ...data.current, phase: "submitting", snapshot, result: null });
    let ack: WriteAck<R>;
    try {
      ack = await latest.current.send(snapshot);
    } catch (failure) {
      if (!current(snapshot, version)) return;
      s.busy = false;
      s.failure = failure;
      // A form's definite refusal (a 503 the server answers before storing anything) is known,
      // though a lost earlier answer still keeps the attempt uncertain.
      const status = (failure as { status?: unknown } | null)?.status;
      const spent = dropsCreateKey(failure);
      s.partlyStored ||= failure instanceof PartialWriteRefusal;
      s.uncertain ||= createOutcomeUnknown(failure) && !latest.current.correctable?.(failure);
      // A sharing proof declined or refused (always a 428): nothing was stored, the form stays as
      // typed and Retry sends the same key.
      const proofNeeded = status === 428;
      // An exact quota refusal stored nothing; the form keeps its values and key and shows
      // the fixed copy (with the server's own wait for the daily person limit). TWIN: Android
      // FormWriteState / iOS CreateSubmit.end.
      const quota = failure instanceof ApiError && failure.isApiResponse && !!quotaRefusalOf(failure);
      // A possible duplicate medication: the server reads its receipt for this key first, so
      // reaching the review proves that no attempt under the key stored anything, a lost one
      // included. So does a stock amount refused for its unit. TWIN: Android FormWriteState / iOS CreateSubmit.end.
      const unsaved = isDuplicateRefusal(failure) || supplyUnitNow(failure) !== null;
      // The server reads its receipt before it checks the date, so a moved event also proves that
      // nothing was stored under this key.
      const moved = isEventMoved(failure);
      if (unsaved || moved || latest.current.provesUnsaved?.(failure)) s.uncertain = false;
      const correctable = status === 422 || proofNeeded || quota || unsaved || failure instanceof LocalWriteRefusal || !!latest.current.correctable?.(failure);
      s.correctable = correctable && !s.uncertain;
      const guidance = spent ? latest.current.reviewCopy?.spent ?? SPENT : s.uncertain ? UNKNOWN : status === 422
        ? "Check the highlighted details and try again." : status === 429
          ? "Too many requests. Wait a moment and retry." : "Couldn't save this entry. Please retry.";
      // Preserve a domain's safe refusal explanation without replacing recovery semantics.
      const explanation = s.uncertain ? null
        : failure instanceof LocalWriteRefusal || failure instanceof PartialWriteRefusal ? failure.message
          : latest.current.failureMessage?.(failure);
      const error = moved ? EVENT_MOVED : proofNeeded && !s.uncertain ? (failure as Error).message
        : (quota || unsaved) && !s.uncertain ? explanation ?? (failure as Error).message
          // What the form itself names as correctable needs no "please retry" after it.
          : explanation && status === 409 && correctable ? explanation
            : explanation ? `${explanation} ${guidance}` : guidance;
      publish({ ...data.current, phase: spent || !s.uncertain ? "failed" : "unknown", error,
        fieldErrors: status === 422 ? (failure as { detail?: unknown }).detail ?? null : null,
        failureRevision: data.current.failureRevision + 1 });
      return;
    }
    if (!current(snapshot, version)) return;
    s.version++;
    s.busy = s.uncertain = s.partlyStored = s.correctable = false;
    s.failure = s.lastWall = null;
    key.reset();
    publish({ ...data.current, phase: ack.outcome, snapshot: null, error: null, fieldErrors: null,
      result: ack.outcome === "confirmed" ? ack.result : null });
    try { await latest.current.onAcknowledged?.(ack, snapshot); }
    catch {
      // The host owns read/cache recovery. A verified create stays retired even if its
      // notification fails; never surface that failure as another create Retry.
    }
  }

  const displayed = data.current;
  const renderOwner = { ...options.owner }, renderVersion = scope.current.version;
  const handleCurrent = () => scope.current.mounted && scope.current.version === renderVersion && sameOwner(scope.current.owner, renderOwner);
  return {
    ...displayed,
    failure: displayed.phase === "failed" || displayed.phase === "unknown" ? scope.current.failure : null,
    busy: scope.current.busy,
    editsLocked: scope.current.busy || (displayed.snapshot !== null && !scope.current.correctable),
    unconfirmed: displayed.snapshot !== null && (scope.current.busy || scope.current.uncertain || scope.current.partlyStored),
    waitsUnconfirmed(part) {
      const owner = { ...scope.current.owner, ...part }, waiting = lotFor(owner).get(parkKey(owner));
      return !!waiting && (waiting.uncertain || waiting.partlyStored);
    },
    canRetry: displayed.snapshot !== null && displayed.phase !== "parked" && displayed.phase !== "editing" && !dropsCreateKey(scope.current.failure),
    async submit(body, captured) {
      const s = scope.current;
      if (!handleCurrent() || s.busy) return;
      if (!isCapability(s.owner) && s.owner.epoch !== sessionEpoch()) { forgetAll(); return; }
      // After a correctable refusal the form sends what it shows now, under the same key.
      if (data.current.snapshot && data.current.phase !== "editing" && !s.correctable) return;
      if (captured && !sameOwner(s.owner, captured.owner)) return;
      const clock = latest.current.clock ?? realClock;
      let previous = data.current.snapshot;
      // Nothing is stored under a refused attempt's key, so one too old to resend gets a new key.
      if (previous && !s.uncertain && !s.partlyStored && !ageSafe(previous)) {
        previous = s.lastWall = null;
        key.reset();
      }
      const snapshot: WriteSnapshot<B, O> = previous
        ? freeze({ ...previous, body: copyBody(body) })
        : captured
          ? freeze({ ...captured, owner: { ...captured.owner }, body: copyBody(captured.body) })
          : freeze({ owner: { ...s.owner }, body: copyBody(body), key: key.get(), capturedAtMs: clock.wallMs(), capturedMonoMs: clock.monotonicMs() });
      await dispatch(snapshot);
    },
    async retry() {
      if (!handleCurrent()) return;
      const snapshot = data.current.snapshot;
      if (snapshot && data.current.phase !== "parked" && !dropsCreateKey(scope.current.failure)) await dispatch(snapshot);
    },
    correct(body) {
      if (handleCurrent() && !scope.current.busy && scope.current.correctable && data.current.snapshot) {
        publish({ ...data.current, phase: "editing", snapshot: freeze({ ...data.current.snapshot, body: copyBody(body) }), error: null, fieldErrors: null });
      }
    },
    startNewAfterReview() {
      if (handleCurrent() && !scope.current.busy && (data.current.phase === "parked" || dropsCreateKey(scope.current.failure))) clear();
    },
    clear() { if (handleCurrent()) clear(); },
  };
}
