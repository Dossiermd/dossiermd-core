import { hashKey, useQuery, useQueryClient, type QueryClient, type QueryKey } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { Navigate } from "react-router-dom";
import { FeatureOffPage } from "@/components/FeatureOffPage";
import { LoadError } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { withAbortSignals } from "@/lib/abortSignals";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const FLAG_FRESH_MS = 5 * 60 * 1000;
export type FlagStatus = "pending" | "error" | "resolved";
export type FeatureFlagState = {
  status: FlagStatus;
  scopeKey: readonly ["feature-flags", string | undefined, number, string | undefined];
  raw: Readonly<Record<string, boolean>> | undefined;
  operatorFlag: (key: string) => boolean;
  flag: (key: string) => boolean;
  retry: () => Promise<void>;
};

type Scope = { key: FeatureFlagState["scopeKey"]; hidden: readonly string[] };
type FlagContextValue = {
  state: FeatureFlagState; current: () => Scope | null; hiddenKey: string;
  /** Calls back whenever a read admitted under this scope may have to retire. */
  watchScope: (changed: () => void) => () => void;
};
const FlagContext = createContext<FlagContextValue | null>(null);

/** Only explicit true in the resolved server map enables a flag; absence denies.
 * Readiness is enforced by FeatureFlagState.operatorFlag. Twins: operatorFlagValue in
 * Android data/DossierMDRepository.kt and iOS Data/DossierMDRepository.swift. */
export function operatorFlagValue(flags: Readonly<Record<string, boolean>> | undefined, key: string): boolean {
  return flags !== undefined && Object.prototype.hasOwnProperty.call(flags, key) && flags[key] === true;
}

export function resolvedFeatureFlags(client: QueryClient, key: FeatureFlagState["scopeKey"]) {
  const query = client.getQueryState<Record<string, boolean>>(key);
  // same-scope refreshes retain the last successful map, including on error.
  // New writes are checked separately; drafts and admitted results survive.
  return key[1] ? query?.data : undefined;
}

// Only the departing family's live clinical reads; another family's cache cannot be removed.
const CLINICAL_READS = new Set([
  "records", "record", "documents", "document", "document-years", "collections", "collection",
  "lab-catalog", "lab-panels", "lab-panel", "lab-trend", "biological-age", "genetics",
  "family-history", "hereditary-risk", "extract", "lab-extract", "inbox", "inbox-item", "inbox-part",
]);
function belongsToScope(key: QueryKey, scope: FeatureFlagState["scopeKey"]) {
  if (key[0] === "feature-flags") return key.length === scope.length && key.every((part, index) => part === scope[index]);
  if (scope[3] === undefined) return false;
  // AddRecordDialog keys its catalogue by family|member|type|taxonomy.
  if (key[0] === "condition-catalog") return typeof key[1] === "string" && key[1].startsWith(`${scope[3]}|`);
  return CLINICAL_READS.has(String(key[0])) && key[1] === scope[3];
}

/** One query/current-scope owner above the route guards, including while their children are absent. */
export function FeatureFlagProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const client = useQueryClient();
  const epoch = sessionEpoch();
  const scopeKey = useMemo<FeatureFlagState["scopeKey"]>(
    () => ["feature-flags", user?.id, epoch, activeUnit?.id], [user?.id, epoch, activeUnit?.id],
  );
  const query = useQuery({
    queryKey: scopeKey,
    queryFn: ({ signal }) => api.featureFlags(activeUnit?.id, signal),
    enabled: !!user,
    staleTime: FLAG_FRESH_MS,
    refetchOnMount: true,
    notifyOnChangeProps: "all",
  });
  // Observe every cache-state transition; lifetime subscriptions below distinguish
  // actual required-key revocation from same-scope refresh activity.
  const subscribe = useCallback((notify: () => void) => client.getQueryCache().subscribe(event => {
    const key: QueryKey = event.query.queryKey;
    if (key.length === scopeKey.length && key.every((part, index) => part === scopeKey[index])) notify();
  }), [client, scopeKey]);
  const snapshot = useCallback(() => client.getQueryState(scopeKey), [client, scopeKey]);
  useSyncExternalStore(subscribe, snapshot, snapshot);
  // TanStack marks a mounted result stale without fetching it; availability must resolve again.
  useEffect(() => {
    if (user && query.isSuccess && query.isStale && !query.isFetching) void query.refetch();
  }, [user, query.isSuccess, query.isStale, query.isFetching, query.refetch]);
  const committed = useRef<Scope | null>(null);
  const previous = useRef(scopeKey);
  const previousHidden = useRef(JSON.stringify([...(user?.hidden_features ?? [])].sort()));
  const [watchers] = useState(() => new Set<() => void>());
  // Everything a gate's assertScope reads changes through one of these three signals: the flags
  // query itself, a session boundary, or the committed scope and hidden list below. Listening to
  // every cache event instead ran each mounted gate for every unrelated read on the page.
  const watchScope = useCallback((changed: () => void) => {
    const flagsHash = hashKey(scopeKey);
    const unsubscribe = client.getQueryCache().subscribe(event => {
      if (event.query.queryHash === flagsHash) changed();
    });
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, changed);
    watchers.add(changed);
    return () => {
      unsubscribe();
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, changed);
      watchers.delete(changed);
    };
  }, [client, scopeKey, watchers]);
  useLayoutEffect(() => {
    committed.current = { key: scopeKey, hidden: user?.hidden_features ?? [] };
    if (previous.current !== scopeKey) {
      const old = previous.current;
      const predicate = (query: { queryKey: QueryKey }) => belongsToScope(query.queryKey, old);
      void client.cancelQueries({ predicate });
      client.removeQueries({ predicate });
    }
    const hidden = JSON.stringify([...(user?.hidden_features ?? [])].sort());
    if (previous.current === scopeKey && previousHidden.current !== hidden) {
      void client.cancelQueries({ predicate: query => query.queryKey[0] !== "feature-flags" && belongsToScope(query.queryKey, scopeKey) });
    }
    const scopeChanged = previous.current !== scopeKey || previousHidden.current !== hidden;
    previous.current = scopeKey;
    previousHidden.current = hidden;
    if (scopeChanged) for (const changed of [...watchers]) changed();
  });
  useLayoutEffect(() => () => { committed.current = null; }, []);
  const current = useCallback(() => committed.current, []);
  // Reading cache state also covers invalidation before its observer notification is delivered.
  const raw = resolvedFeatureFlags(client, scopeKey);
  const status: FlagStatus = !user ? "pending" : query.isError ? "error" : raw ? "resolved" : "pending";
  const operatorFlag = (key: string) => operatorFlagValue(raw, key);
  const state: FeatureFlagState = {
    status, scopeKey, raw, operatorFlag,
    flag: key => operatorFlag(key) && !(user?.hidden_features ?? []).includes(key),
    retry: async () => {
      if (committed.current?.key === scopeKey && sessionEpoch() === scopeKey[2] && user) await query.refetch();
    },
  };
  return <FlagContext.Provider value={{ state, current, watchScope, hiddenKey: JSON.stringify([...(user?.hidden_features ?? [])].sort()) }}>
    <FeatureAvailabilityNotice />
    {children}
  </FlagContext.Provider>;
}

function useFlagContext() {
  const context = useContext(FlagContext);
  if (!context) throw new Error("FeatureFlagProvider is required");
  return context;
}
export function useFeatureFlagState(): FeatureFlagState { return useFlagContext().state; }
export function FeatureAvailabilityNotice() {
  const state = useFeatureFlagState();
  return state.status === "error" && state.raw !== undefined ? <LoadError variant="inline"
    title="Couldn't check whether this page is available. Try again." onRetry={() => void state.retry()} /> : null;
}
export function useFeatureFlags(): (key: string) => boolean { return useFeatureFlagState().flag; }
export function useOperatorFlag(): (key: string) => boolean { return useFeatureFlagState().operatorFlag; }
/** The operator flag reader, or null outside a FeatureFlagProvider (isolated component mounts). */
export function useOptionalOperatorFlag(): ((key: string) => boolean) | null {
  return useContext(FlagContext)?.state.operatorFlag ?? null;
}
/** The operator switched `key` off, by the last flag map that landed (a failed refresh keeps it).
 *  With no map yet nothing is "off": the caller's own read then decides. False outside a
 *  FeatureFlagProvider. */
export function useOperatorFlagOff(key: string): boolean {
  const state = useContext(FlagContext)?.state;
  return state?.raw !== undefined && !state.operatorFlag(key);
}
/** `useFeatureFlags`, but also true when the flags could not be read at all. For a section that
 *  may hold a warning: a failed read must not hide it. Writes still need the flag itself.
 *  TWIN: Android and iOS `Session.flagOrUnread`. */
export function useFlagOrUnread(key: string): boolean {
  const { user } = useAuth();
  const state = useFeatureFlagState();
  return state.flag(key) ||
    (state.status === "error" && state.raw === undefined && !(user?.hidden_features ?? []).includes(key));
}
// Existing hub/chooser consumers share the same canonical resolution.
export function useFeatureFlagResolution() {
  const state = useFeatureFlagState();
  return { readiness: state.status, refetch: state.retry };
}

/** Live read admission, checked both before transport and before publishing its result.
 * Local retirement is cancellation, never an API denial or a session-ending error. */
export function useFeatureReadGate(requiredFlags: readonly string[], identity?: string) {
  const { state, current, watchScope, hiddenKey } = useFlagContext();
  const client = useQueryClient();
  const requiredKey = JSON.stringify(requiredFlags);
  const visibility = JSON.stringify(requiredFlags.map(state.flag));
  const [retirement, renew] = useReducer((value: number) => value + 1, 0);
  const allowed = requiredFlags.length === 0 ? state.status !== "pending" : requiredFlags.every(state.flag);
  const lifetime = useMemo(() => ({ active: false, controller: new AbortController() }),
    [state.scopeKey, requiredKey, visibility, hiddenKey, identity, allowed, retirement]);
  const assertScope = useCallback(() => {
    const scope = current();
    const query = client.getQueryState(state.scopeKey);
    const flags = resolvedFeatureFlags(client, state.scopeKey);
    const required: string[] = JSON.parse(requiredKey);
    if (!scope || sessionEpoch() !== state.scopeKey[2] || scope.key !== state.scopeKey ||
      JSON.stringify([...scope.hidden].sort()) !== hiddenKey ||
      (required.length === 0 ? !query || query.status === "pending" : flags === undefined) ||
      required.some(key => !operatorFlagValue(flags, key) || scope.hidden.includes(key))) {
      throw new DOMException("Read superseded", "AbortError");
    }
  }, [client, current, state.scopeKey, requiredKey, hiddenKey]);
  useLayoutEffect(() => {
    // StrictMode replays setup after cleanup without recreating the hook state.
    if (lifetime.controller.signal.aborted) lifetime.controller = new AbortController();
    lifetime.active = allowed;
    const retire = () => { lifetime.active = false; lifetime.controller.abort(); };
    // See real denials synchronously, including off→on batched into one render.
    const unsubscribe = watchScope(() => {
      try { assertScope(); } catch { if (lifetime.active) { retire(); renew(); } }
    });
    return () => { unsubscribe(); retire(); };
  }, [watchScope, lifetime, assertScope, allowed]);
  const assertCurrent = useCallback(() => {
    if (!lifetime.active) throw new DOMException("Read superseded", "AbortError");
    assertScope();
  }, [assertScope, lifetime]);
  const assertAvailable = useCallback(() => {
    assertCurrent();
    if (JSON.parse(requiredKey).length && client.getQueryState(state.scopeKey)?.status === "error") {
      throw new DOMException("Availability check failed", "AbortError");
    }
  }, [assertCurrent, client, requiredKey, state.scopeKey]);
  // reads may use confirmed same-scope policy after a recheck error.
  // Twins: Android FeatureReadOwner / iOS foreground read admission.
  const guardRead = useCallback(<Args extends unknown[], Result,>(read: (...args: Args) => Promise<Result>) => async (...args: Args) => {
    assertCurrent();
    const startedWith = lifetime.controller.signal;
    const result = await read(...args);
    startedWith.throwIfAborted();
    assertCurrent();
    return result;
  }, [assertCurrent, lifetime]);
  // Only NEW mutations require a successful availability check; admitted results
  // still publish under the read fence when a same-scope recheck fails.
  const guard = useCallback(<Args extends unknown[], Result,>(write: (...args: Args) => Promise<Result>) => guardRead(async (...args: Args) => {
    assertAvailable();
    return write(...args);
  }), [assertAvailable, guardRead]);
  // TanStack owns shared transport. Retiring ONE observer cannot abort its siblings.
  // Scope/revocation still fences publication, including a rapid off→on answer.
  const readQuery = useCallback(async <Result,>(signal: AbortSignal, read: (signal: AbortSignal) => Result | Promise<Result>) => {
    assertScope();
    const controller = new AbortController();
    const unsubscribe = watchScope(() => {
      try { assertScope(); } catch { controller.abort(); }
    });
    try {
      const result = await withAbortSignals([signal, controller.signal], read);
      controller.signal.throwIfAborted();
      assertScope();
      return result;
    } finally { unsubscribe(); }
  }, [watchScope, assertScope]);
  return { allowed, canWrite: allowed && state.status === "resolved", assertCurrent, assertAvailable, guard, guardRead, readQuery,
    get signal() { return lifetime.controller.signal; }, scopeKey: state.scopeKey };
}

/** Readiness precedes operator concealment and the canonical personal recovery surface.
 * Twins: Android appComposable and iOS RequireFlag. */
export function RequireFlag({ flag, children, redirect = false }: {
  flag: string; children: ReactNode; redirect?: boolean;
}) {
  const state = useFeatureFlagState();
  if (state.status === "pending") return <p role="status">Checking page availability…</p>;
  if (state.status === "error" && state.raw === undefined) return <LoadError variant="inline"
    title="Couldn't check whether this page is available. Try again." onRetry={() => void state.retry()} />;
  if (!state.operatorFlag(flag)) return <Navigate to="/" replace />;
  if (!state.flag(flag)) return redirect ? <Navigate to="/" replace /> : <FeatureOffPage flag={flag} />;
  return <>{children}</>;
}
