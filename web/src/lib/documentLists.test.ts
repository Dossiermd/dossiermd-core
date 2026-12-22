import { InfiniteQueryObserver, QueryClient, QueryObserver } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { updateDocumentLists } from "./documentLists";
import type { DocumentMeta } from "./types";

const row = (id: string) => ({ id }) as DocumentMeta;

// The first read started before the change, so its answer lacks it, and an invalidate alone joins
// that read. Writing an array into the paginated query instead would break the picker.
it("re-reads a list that was still loading when the change was made", async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let stored = [row("old")];
  const read = () => {
    const answer = stored;
    return new Promise<DocumentMeta[]>((resolve) => setTimeout(() => resolve(answer), 10));
  };
  const plain = new QueryObserver(qc, { queryKey: ["documents", "f"], queryFn: read });
  const paged = new InfiniteQueryObserver(qc, {
    queryKey: ["documents", "f", "explanation-picker"], queryFn: read, initialPageParam: 0, getNextPageParam: () => undefined,
  });
  const stop = [plain.subscribe(() => {}), paged.subscribe(() => {})];

  stored = [row("new"), row("old")];
  updateDocumentLists(qc, "f", (items) => [row("new"), ...items]);
  void qc.invalidateQueries({ queryKey: ["documents", "f"] });

  await vi.waitFor(() => {
    expect(plain.getCurrentResult().data).toEqual(stored);
    expect(paged.getCurrentResult().data?.pages).toEqual([stored]);
  });
  for (const unsubscribe of stop) unsubscribe();
  qc.clear();
});
