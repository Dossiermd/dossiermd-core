import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  continueHistory,
  HISTORY_LOAD_FAILED,
  HISTORY_LOAD_MORE,
  HISTORY_LOADING,
  HISTORY_TOTALS_UNAVAILABLE,
  type CompleteHistory,
  type HistoryRead,
} from "@/lib/historyPage";
import { privateRereads } from "@/lib/privateOmitted";
import { readBudgetErrorMessage } from "@/lib/readBudgetMessages";

/**
 * The ONE "Load more" for a history list that `collectHistoryWindow` could not finish.
 * Twins: Android `ui/HistoryContinuation.kt` ↔ iOS `UI/HistoryContinuation.swift`.
 *
 * Renders nothing once the history is complete. A click walks further pages from the history's
 * cursor and appends them (dedup by id) into the SAME cache entry — only while that entry still
 * holds the history it continued, so a late answer never lands in another person's or filter's
 * list. A failure keeps everything already shown and says so; a list the server says changed
 * (`invalid_history_cursor`), or a walk that hit a repeated cursor, reloads from the start.
 */
export function HistoryContinuation<T extends { id: string }>({
  queryKey,
  history,
  read,
}: {
  queryKey: QueryKey;
  history: CompleteHistory<T> | undefined;
  read: HistoryRead<T>;
}) {
  const qc = useQueryClient();
  const scope = JSON.stringify(queryKey);
  const [state, setState] = useState<{ scope: string; loading: boolean; error: string | null; restart: boolean }>({
    scope, loading: false, error: null, restart: false,
  });
  const own = state.scope === scope ? state : { scope, loading: false, error: null, restart: false };
  if (!history || history.complete) return null;

  const loadMore = async () => {
    setState({ scope, loading: true, error: null, restart: false });
    if (own.restart || history.nextCursor === null) {
      await qc.refetchQueries({ queryKey, exact: true });
      setState((s) => (s.scope === scope ? { ...s, loading: false } : s));
      return;
    }
    const rereads = privateRereads();
    try {
      const merged = await continueHistory(history, (cursor) => read({ cursor }));
      if (qc.getQueryData(queryKey) === history && privateRereads() === rereads) qc.setQueryData(queryKey, merged);
      setState((s) => (s.scope === scope ? { ...s, loading: false } : s));
    } catch (e) {
      const budget = readBudgetErrorMessage(e);
      const restart = budget !== null && (e as { detail?: { code?: string } }).detail?.code === "invalid_history_cursor";
      setState((s) => (s.scope === scope ? { scope, loading: false, error: budget ?? HISTORY_LOAD_FAILED, restart } : s));
    }
  };

  return (
    <div className="flex flex-col items-center gap-2 py-3 print:hidden">
      {own.error && <p role="alert" className="text-center text-sm text-muted-foreground">{own.error}</p>}
      <Button type="button" variant="outline" size="sm" onClick={() => void loadMore()}
        disabled={own.loading} aria-busy={own.loading || undefined}>
        {own.loading ? HISTORY_LOADING : HISTORY_LOAD_MORE}
      </Button>
    </div>
  );
}

/** In place of a total, maximum or trend computed from a history that is not complete. */
export function HistoryTotalsUnavailable({ className }: { className?: string }) {
  return <p className={className ?? "text-sm text-muted-foreground"}>{HISTORY_TOTALS_UNAVAILABLE}</p>;
}
