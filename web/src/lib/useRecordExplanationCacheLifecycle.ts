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
    const clear = (departingFamily?: string) => {
      const owned = (key: QueryKey | undefined) => explanationOwned(key) &&
        (departingFamily === undefined || key?.[1] === departingFamily);
      const predicate = (query: { queryKey: QueryKey }) => owned(query.queryKey);
      // Cancellation fences ignored/late network responses before removing their cache objects.
      void client.cancelQueries({ predicate });
      client.removeQueries({ predicate });
      for (const mutation of client.getMutationCache().getAll()) {
        if (owned(mutation.options.mutationKey)) client.getMutationCache().remove(mutation);
      }
    };
    if (previous.current.scope !== scope && previous.current.familyId) clear(previous.current.familyId);
    previous.current = { scope, familyId };
    const clearAll = () => clear();
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clearAll);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clearAll);
  }, [client, scope, familyId]);
}
