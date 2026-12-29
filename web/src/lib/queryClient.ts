import { QueryClient, onlineManager, skipToken, type Query } from "@tanstack/react-query";
import { hasSession, LOCAL_PHI_CLEARED_EVENT, sessionIdentity, NetworkError } from "@/lib/api";
import { forgetReadsBeforeKey, onPrivateKeyArrived } from "@/lib/privateOmitted";
import { NEVER_AUTO_REFRESH } from "@/lib/realtime";

/** TanStack refetches every stale, observed query when the browser comes back online. Left at its
 *  default that bypassed NEVER_AUTO_REFRESH, whose GETs have side effects (minting a one-time
 *  emergency link; re-running a document extraction over the user's review edits). */
export function refetchOnReconnect(query: Query): boolean {
  return !NEVER_AUTO_REFRESH.includes(String(query.queryKey[0]));
}

/**
 * The app's one TanStack Query client configuration (App.tsx mounts it).
 *
 * `networkMode: "always"` on queries AND mutations: request() owns connectivity — its deadline,
 * the unreachable gate and the offline banner. TanStack's default ('online') consults the
 * browser's online flag BEFORE calling our function, so once the browser fired `offline` every
 * save sat "Saving…" (isPending + isPaused) with no request sent, no deadline running and no
 * banner raised — then replayed by itself when the network came back, after its dialog had
 * closed. Always running means an offline write fails fast as a NetworkError the form can show.
 *
 * `refetchOnReconnect` must be explicit: networkMode 'always' flips its default to false, which
 * would leave pages that failed while offline failed after the network returned. It is the
 * [refetchOnReconnect] predicate above, so a reconnect still never re-runs a NEVER_AUTO_REFRESH GET.
 *
 * `staleTime` / `refetchOnMount` hold back REFRESHES of data already on screen while the browser
 * reports offline. Without them, 'always' refetched a stale cached query on every re-mount or
 * key change, failed, and flipped it to `error` — and pages that check `isError` before `data`
 * swapped cached data for an error (a page that checks isError before data — PersonPage did
 * until the failed-read repair — showed "Person not found" over a profile it already held). The staleTime covers re-mounts and key changes of default queries; the mount gate
 * covers queries that set their own staleTime. A query with no data is always stale, so it
 * still fails fast; refetchOnReconnect refreshes the held-back data when the network returns.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        staleTime: () => (onlineManager.isOnline() ? 15_000 : Infinity),
        refetchOnMount: () => onlineManager.isOnline(),
        refetchOnWindowFocus: false,
        networkMode: "always",
        refetchOnReconnect,
      },
      mutations: { networkMode: "always" },
    },
  });
}

/** The invite an accept page is showing. It is read without credentials, keyed by the link's own
 *  token, and gives anyone holding that link the same answer, so no account's data is in it. The
 *  page is not signed-out-only: dropping it at the sign-in inside "Log in & join" re-read the
 *  invite while the accept ran, and a re-read after the accept answers "used", so "Invite
 *  unavailable" replaced an accept that worked. */
const INVITATION_LOOKUP = "invitation-lookup";

/**
 * Empty the query cache at every session boundary: sign-out, a session the server ended,
 * sign-in, and each of those in another tab ([LOCAL_PHI_CLEARED_EVENT] fires for all of them,
 * before the tokens change). The client outlives sessions and signing out navigates in-app, so
 * without this the next account on a shared browser inherited the last one's decrypted health
 * data and any capability URL cached with it, such as a released one-time emergency link.
 *
 * Queries only, and not [INVITATION_LOOKUP]: a mutation still running belongs to the flow on
 * screen (a registration, an invite accept), and nothing renders a finished one. Each query is
 * cancelled before it is removed, so a response requested under the old session is dropped
 * instead of landing afterwards. The cancel reverts rather than going silent, so a mounted read
 * that was in flight re-renders onto a fresh query and ends in its error. A silent cancel left the
 * read that found the session ended (request() ends it inside that read) loading forever.
 *
 * Skipped while nothing cached was read or written under a session. That means a fetch or result
 * recorded while signed in, or any write the app made itself, whoever is signed in by then: a
 * save or an optimistic rollback that settles after sign-out still writes the old account's data.
 * The skip is what stops a dead session looping. Each of its later 401s announces the boundary
 * again, and a reverted read would fetch again.
 *
 * Wire it to a fresh client. Returns the unsubscribe.
 */
export function clearQueriesOnSessionBoundary(client: QueryClient): () => void {
  const mutations = client.getMutationCache().subscribe((event) => {
    if (event.type !== "added") return;
    const mutation = event.mutation;
    const owner = sessionIdentity();
    const current = () => owner === sessionIdentity();
    // Observers replace pending options on re-render, even when no options event fires.
    // Keep the captured owner on every update, including late rollback callbacks.
    const setOptions = mutation.setOptions.bind(mutation);
    mutation.setOptions = (options) => setOptions({ ...options,
      mutationFn: (...args) => {
        if (!current()) throw new NetworkError("Your session changed. Try again.");
        return options.mutationFn!(...args);
      },
      onSuccess: (...args) => current() ? options.onSuccess?.(...args) : undefined,
      onError: (...args) => current() ? options.onError?.(...args) : undefined,
      onSettled: (...args) => current() ? options.onSettled?.(...args) : undefined,
    });
    mutation.setOptions(mutation.options);
  });
  const cache = client.getQueryCache();
  let holdsSessionData = false;
  const unsubscribe = cache.subscribe((event) => {
    if (holdsSessionData || event.type !== "updated") return;
    const { action } = event;
    if (
      (action.type === "success" && action.manual) ||
      ((action.type === "fetch" || action.type === "success") && hasSession())
    ) {
      holdsSessionData = true;
    }
  });
  const leaving = { predicate: (query: Query) => query.queryKey[0] !== INVITATION_LOOKUP };
  const onBoundary = () => {
    if (!holdsSessionData) return;
    holdsSessionData = false;
    void client.cancelQueries(leaving);
    client.removeQueries(leaving);
  };
  window.addEventListener(LOCAL_PHI_CLEARED_EVENT, onBoundary);
  return () => {
    window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, onBoundary);
    unsubscribe();
    mutations();
  };
}

/** Two that the app writes itself and never fetches, and the open conversation, whose fetch would
 *  replace an answer still being written. */
const KEPT_AS_IS = ["import-staging", "hub-data-access", "assistant-thread"];

/**
 * When a family's private key arrives, read again what was read without it. Lists on screen keep
 * their rows until the answer lands, and the "left out" line stays with them until then
 * (lib/privateOmitted.ts). A list no page shows is dropped: opened later from the cache, it would
 * show its short rows with no line. A read in flight is cancelled first, because TanStack's
 * invalidate would settle for the first answer of a list that has none yet.
 *
 * Wire it to a fresh client. Returns the unsubscribe.
 */
export function rereadWhenPrivateKeyArrives(client: QueryClient): () => void {
  const lists = (query: Query) => refetchOnReconnect(query) && !KEPT_AS_IS.includes(String(query.queryKey[0]));
  const cache = client.getQueryCache();
  let short = new Set<Query>();
  let settled = true;
  // A list that failed keeps its short rows, so the notes stay until each is answered or gone.
  const settle = () => {
    if (settled) return;
    if (short.size) return;
    settled = true;
    forgetReadsBeforeKey();
  };
  const prepare = (query: Query) => {
    if (query.getObserversCount() === 0) {
      cache.remove(query);
      return;
    }
    if (query.options.queryFn !== skipToken) return;
    // A part of the page that is switched off set the options last. Read with those of the part
    // that shows the list; with none, nothing shows it.
    const shown = query.observers.find(({ options }) => options.enabled !== false && options.queryFn !== skipToken);
    if (shown) query.setOptions(shown.options);
    else query.reset();
  };
  const changes = cache.subscribe((event) => {
    if (settled || !short.has(event.query)) return;
    // Not at once: the next page may be about to show the same list.
    if (event.type === "observerRemoved") setTimeout(() => {
      if (short.has(event.query) && event.query.getObserversCount() === 0) cache.remove(event.query);
    });
    // A write the app makes itself, such as a saved day, leaves the rest of the list short.
    const read = event.type === "updated" && event.action.type === "success" && !event.action.manual;
    if (read || event.type === "removed") {
      short.delete(event.query);
      settle();
    }
  });
  const arrivals = onPrivateKeyArrived(() => {
    void (async () => {
      settled = true;
      cache.findAll({ predicate: lists }).forEach(prepare);
      await client.cancelQueries({ predicate: lists });
      const reread = client.invalidateQueries({ predicate: lists });
      short = new Set(cache.findAll({ predicate: lists }).filter((query) => query.state.data !== undefined && !query.isStatic()));
      settled = false;
      // A closed dialog that stays mounted opens on what it read before.
      const closed = [...short].filter((query) => !query.isActive()).map((query) => query.fetch().catch(() => {}));
      await Promise.all([reread, ...closed]);
      settle();
    })();
  });
  return () => {
    changes();
    arrivals();
  };
}
