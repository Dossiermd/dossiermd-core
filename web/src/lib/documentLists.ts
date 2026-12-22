import type { InfiniteData, QueryClient } from "@tanstack/react-query";
import type { DocumentMeta } from "@/lib/types";

/**
 * Apply one change to every cached document list of a family. A list under
 * `["documents", familyId, …]` is either a plain array or the record-explanation picker's
 * paginated query; `change` runs on the array or on each page, with the page's index and the
 * whole list. Callers invalidate the key afterwards.
 *
 * A list still on its first load has nothing to change, and invalidating does not restart it, so
 * it would land as it was before the change. It is cancelled here for the invalidate to re-read.
 */
export function updateDocumentLists(
  qc: QueryClient,
  familyId: string,
  change: (items: DocumentMeta[], page: number, all: DocumentMeta[]) => DocumentMeta[],
): void {
  const queryKey = ["documents", familyId];
  void qc.cancelQueries({ queryKey, predicate: (query) => query.state.data === undefined });
  qc.setQueriesData<DocumentMeta[] | InfiniteData<DocumentMeta[]>>({ queryKey }, (old) => {
    if (!old) return old;
    if (Array.isArray(old)) return change(old, 0, old);
    const all = old.pages.flat();
    return { ...old, pages: old.pages.map((items, page) => change(items, page, all)) };
  });
}
