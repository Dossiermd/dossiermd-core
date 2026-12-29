import { type QueryClient, type QueryKey, QueryObserver } from "@tanstack/react-query";
import { expect, vi } from "vitest";
import { eventOrigin } from "@/lib/eventOrigin";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";

/** Watch one open view while a write runs, then deliver the write's own live event: the view must
 *  have been read once, not once for the write and once for its echo. */
export function watchOneRefetch(qc: QueryClient, familyId: string, resource: string) {
  const queryKey: QueryKey = [resource, familyId, "echo-probe"];
  const read = vi.fn(async () => []);
  qc.setQueryData(queryKey, []);
  const stop = new QueryObserver(qc, { queryKey, queryFn: read, staleTime: Infinity }).subscribe(() => {});
  setRealtimeStreamLive(true);
  return async () => {
    try {
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(1));
      handleFamilyEvent(qc, familyId, resource, eventOrigin());
      await new Promise((r) => setTimeout(r, 20));
      expect(read).toHaveBeenCalledTimes(1);
    } finally {
      stop();
      setRealtimeStreamLive(false);
    }
  };
}
