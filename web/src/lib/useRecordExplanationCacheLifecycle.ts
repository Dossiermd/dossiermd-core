import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useLayoutEffect, useRef } from "react";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";

function explanationOwned(key: QueryKey | undefined): boolean {
  return !!key && (["record-explanations", "record-explanation-source", "record-explanation-capability"].includes(String(key[0])) || key.includes("explanation-picker"));
}

/** Mounted with UnitProvider, including when no explanation panel exists. */
export function useRecordExplanationCacheLifecycle(userId: string | undefined, familyId: string | undefined) {
  const client = useQueryClient();
  const scope = `${userId ?? ""}:${familyId ?? ""}`;
  const previous = useRef({ scope, familyId });
  useLayoutEffect(() => {
    const removeMutations = (owned: (key: QueryKey | undefined) => boolean) => {
      for (const mutation of client.getMutationCache().getAll()) {
        if (owned(mutation.options.mutationKey)) client.getMutationCache().remove(mutation);
      }
    };
    const departing = previous.current.familyId;
    if (previous.current.scope !== scope && departing) {
      const owned = (key: QueryKey | undefined) => explanationOwned(key) && key?.[1] === departing;
      const predicate = (query: { queryKey: QueryKey }) => owned(query.queryKey);
      // Cancellation fences ignored/late network responses before removing their cache objects.
      void client.cancelQueries({ predicate });
      client.removeQueries({ predicate });
      removeMutations(owned);
    }
    previous.current = { scope, familyId };
    // Mutations only. clearQueriesOnSessionBoundary empties the queries, and skips a session that
    // is already dead: clearing them here as well restarted an in-flight read on each of its own
    // 401s, without end.
    const onBoundary = () => removeMutations(explanationOwned);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, onBoundary);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, onBoundary);
  }, [client, scope, familyId]);
}
