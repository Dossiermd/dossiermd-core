import { hashKey, skipToken, useQuery, useInfiniteQuery, type UseInfiniteQueryOptions, type InfiniteData, type UseInfiniteQueryResult, type QueryFunction, type QueryKey, type UseQueryOptions, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useFeatureReadGate } from "@/lib/featureFlags";

/** A refused imperative read settles like TanStack's ordinary failed refetch.
 * Keep it local to this observer: a retired callback cannot poison a new owner or cache. */
function useReadActions<Result>(gate: ReturnType<typeof useFeatureReadGate>, enabled: boolean, query: Result) {
  const owner = useRef(gate.assertCurrent);
  owner.current = gate.assertCurrent;
  const [refusal, setRefusal] = useState<{ owner: typeof gate.assertCurrent; error: Error } | null>(null);
  const failed = (error: Error) => ({ ...query, data: undefined, error, status: "error" as const,
    isError: true, isSuccess: false, isPending: false, isLoading: false, isFetching: false,
    isRefetching: false, isLoadingError: true, isRefetchError: false, fetchStatus: "idle" as const });
  const wrap = <Args extends unknown[], Outcome,>(read: (...args: Args) => Promise<Outcome>) => async (...args: Args) => {
    try {
      if (!enabled) throw new DOMException("Read superseded", "AbortError");
      if (owner.current === gate.assertCurrent) setRefusal(null);
      return await gate.guardRead(read)(...args);
    } catch (error) {
      // By name, not `instanceof DOMException`: an abort raised in another realm (a worker, an
      // iframe, jsdom beside Node's AbortController) is a different class and must still settle here.
      if ((error as { name?: unknown } | null)?.name !== "AbortError") throw error;
      const unavailable = new Error("This information couldn't be loaded. Try again.");
      if (owner.current === gate.assertCurrent) setRefusal({ owner: gate.assertCurrent, error: unavailable });
      return failed(unavailable);
    }
  };
  return { result: refusal?.owner === gate.assertCurrent ? failed(refusal.error) : query, wrap };
}

/** Foreground queries share the same admission for automatic reads, retained retries and
 * publication. Copy/export and background adapters deliberately do not use this hook. */
export function useFeatureQuery<T, Selected = T>(flags: readonly string[], options: Omit<UseQueryOptions<T, Error, Selected>, "queryFn" | "enabled"> & {
  queryFn: QueryFunction<T, QueryKey>;
  enabled?: boolean;
}) {
  const gate = useFeatureReadGate(flags, `${hashKey(options.queryKey)}|${options.enabled !== false}`);
  const family = gate.scopeKey[3];
  const queryFamily = options.queryKey[1];
  const allowed = gate.allowed && !!family && (queryFamily === family ||
    (options.queryKey[0] === "condition-catalog" && typeof queryFamily === "string" && queryFamily.startsWith(`${family}|`)));
  const enabled = allowed && options.enabled !== false;
  const wasAllowed = useRef(allowed);
  const resuming = useRef(false);
  resuming.current = allowed && !wasAllowed.current;
  const query = useQuery({
    ...options,
    // Suppress only the enable transition after policy resolution. The observer stays
    // enabled afterward so reconnect and invalidation can recover ordinary errors.
    enabled: current => enabled && (!resuming.current || !current.state.error || current.state.error.name === "AbortError"),
    queryFn: enabled ? context => gate.readQuery(context.signal, signal => options.queryFn({ ...context, signal })) : skipToken,
    refetchInterval: enabled ? options.refetchInterval : false,
  });
  useEffect(() => { wasAllowed.current = allowed; resuming.current = false; });
  const { result, wrap } = useReadActions(gate, enabled, query);
  const refetch = wrap(query.refetch);
  // A disabled observer can still hold data: it is not evidence of current availability.
  return (allowed ? { ...result, refetch } : {
    ...query, data: undefined, error: null, status: "pending", isSuccess: false,
    isError: false, isPending: true, isLoading: false, isFetching: false, refetch,
  }) as UseQueryResult<Selected, Error>;
}

/** Pagination has the same admission as the first page, including retained Load more. */
export function useFeatureInfiniteQuery<T, Page>(flags: readonly string[], options: Omit<UseInfiniteQueryOptions<T, Error, InfiniteData<T, Page>, QueryKey, Page>, "queryFn" | "enabled"> & {
  queryFn: QueryFunction<T, QueryKey, Page>; enabled?: boolean;
}) {
  const gate = useFeatureReadGate(flags, `${hashKey(options.queryKey)}|${options.enabled !== false}`);
  const allowed = gate.allowed && !!gate.scopeKey[3] && options.queryKey[1] === gate.scopeKey[3];
  const enabled = allowed && options.enabled !== false;
  const query = useInfiniteQuery({
    ...options, enabled,
    queryFn: enabled ? context => gate.readQuery(context.signal, signal => options.queryFn({ ...context, signal })) : skipToken,
  });
  const { result, wrap } = useReadActions(gate, enabled, query);
  const refetch = wrap(query.refetch);
  const fetchNextPage = wrap(query.fetchNextPage);
  return (enabled || (allowed && result !== query) ? { ...result, refetch, fetchNextPage } : {
    ...query, data: undefined, error: null, status: "pending", isSuccess: false, isError: false,
    isPending: true, isLoading: false, isFetching: false, hasNextPage: false, refetch, fetchNextPage,
  }) as UseInfiniteQueryResult<InfiniteData<T, Page>, Error>;
}
