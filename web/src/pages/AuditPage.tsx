import { useInfiniteQuery } from "@tanstack/react-query";
import { Download, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { AuditLogList } from "@/components/AuditLogList";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { LoadError, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { SectionCard, Segmented } from "@/components/ui/section";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { api, LONG_REQUEST_TIMEOUT_MS } from "@/lib/api";
import {
  AUDIT_EXPORT_FAILED,
  AUDIT_EXPORT_TOO_LARGE,
  AuditExportTooLarge,
  readAuditExport,
} from "@/lib/auditExport";
import { rangeBounds, type TimeRangeSel } from "@/lib/timeRange";
import { downloadGeneratedFile } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

const PAGE = 100;

type Actor = "all" | "people" | "system";

const ACTORS: { value: Actor; label: string }[] = [
  { value: "all", label: "Everyone" },
  { value: "people", label: "People" },
  { value: "system", label: "System" },
];

function auditBounds(range: TimeRangeSel): { start?: string; end?: string } {
  const { start, end } = rangeBounds(range);
  return {
    start: start != null ? new Date(start).toISOString() : undefined,
    end: range.preset === "custom" ? new Date(end).toISOString() : undefined,
  };
}

/**
 * Activity log — the dedicated, filterable view of this unit's append-only audit trail
 * (every privileged action, newest first). Filters (actor / free-text / date range) and
 * paging are server-side; the row layout is the shared AuditLogList (also used by the
 * compact Settings card).
 */
export function AuditPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";

  const [actor, setActor] = useState<Actor>("all");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState(""); // debounced
  // Shared date-range picker (same as the Measurements page); "all" = no date filter.
  const [range, setRange] = useState<TimeRangeSel>({ preset: "all" });
  const exportRun = useRef<AbortController | null>(null);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  // Debounce the free-text search so we don't scan on every keystroke.
  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);

  // Leaving the page or switching family stops an export, so no file arrives afterwards.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => () => {
    exportRun.current?.abort();
    exportRun.current = null;
    setExporting(false);
    setExportError(null);
  }, [familyId]);

  // Fixed when the range is chosen: a cursor continues only the exact filters it came from. Only
  // chosen dates have an end, so a page left open still reads what was recorded since.
  const { start, end } = useMemo(() => auditBounds(range), [range]);
  const filters = { actor: actor === "all" ? undefined : actor, q: q || undefined, start, end };

  const log = useInfiniteQuery({
    queryKey: ["audit", familyId, "log", filters],
    queryFn: ({ pageParam, signal }) =>
      api.auditLog(familyId, filters, { cursor: pageParam, limit: PAGE, signal }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    enabled: !!familyId,
  });

  const exportJson = async () => {
    const run = new AbortController();
    exportRun.current = run;
    // Read now, not from the list: the search box may be ahead of it, and the range moves on.
    const bounds = auditBounds(range);
    const fixed = { ...filters, q: search.trim() || undefined, start: bounds.start, end: bounds.end ?? new Date().toISOString() };
    const deadline = setTimeout(() => run.abort(), LONG_REQUEST_TIMEOUT_MS);
    setExporting(true);
    setExportError(null);
    try {
      const json = await readAuditExport(familyId, fixed, (cursor, limit) =>
        api.auditLog(familyId, fixed, { cursor, limit, signal: run.signal }));
      run.signal.throwIfAborted();
      downloadGeneratedFile(crypto.randomUUID(), "json", new Blob([json]));
    } catch (e) {
      if (exportRun.current === run) setExportError(e instanceof AuditExportTooLarge ? AUDIT_EXPORT_TOO_LARGE : AUDIT_EXPORT_FAILED);
    } finally {
      clearTimeout(deadline);
      if (exportRun.current === run) setExporting(false);
    }
  };

  const entries = log.data?.pages.flatMap((page) => page.items) ?? [];
  const hasFilters = actor !== "all" || !!q || range.preset !== "all";

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader
        title="Activity log"
        description="Every action in this family — by you, co-members, connected families, and background services — newest first."
      />

      <SectionCard className="mb-4">
        <div className="space-y-3">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              className="pl-9"
              placeholder="Search actions, resources or reasons…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label="Search the activity log"
            />
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <p className="mb-1 text-[12px] font-semibold text-muted-foreground">Actor</p>
              <Segmented options={ACTORS} value={actor} onChange={(v) => setActor(v as Actor)} />
            </div>
            {/* Bounded so TimeRangeChips scrolls inside its own row at 320 px instead of
                growing this flex item past the card. */}
            <div className="min-w-0 max-w-full">
              <p className="mb-1 text-[12px] font-semibold text-muted-foreground">Date range</p>
              <TimeRangeChips value={range} onChange={setRange} />
            </div>
            {hasFilters && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setActor("all");
                  setSearch("");
                  setRange({ preset: "all" });
                }}
              >
                <X className="size-4" /> Clear
              </Button>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" size="sm" disabled={exporting} aria-busy={exporting || undefined} onClick={() => void exportJson()}>
              <Download className="size-4" /> {exporting ? "Preparing export…" : "Export JSON"}
            </Button>
            <p className="min-w-0 flex-1 basis-60 text-xs text-muted-foreground">
              Exports all entries matching these filters, including older pages. The file includes actor names, resource references and recorded reasons.
            </p>
          </div>
          <FormError message={exportError} />
        </div>
      </SectionCard>

      <SectionCard>
        {log.isError && !log.isFetchNextPageError && (
          <LoadError
            variant="inline"
            className={entries.length > 0 ? "mb-3" : undefined}
            title="Couldn't load the activity log"
            description="Nothing has been lost. We just couldn't fetch it."
            onRetry={() => void log.refetch()}
            retrying={log.isFetching}
          />
        )}
        {log.isPending ? (
          <PageSkeleton kind="table" rows={6} />
        ) : entries.length === 0 ? log.isError ? null : (
          <p className="py-6 text-center text-sm text-muted-foreground">
            {hasFilters ? "No activity matches these filters." : "No activity yet."}
          </p>
        ) : (
          <>
            <AuditLogList entries={entries} />
            {log.isFetchNextPageError && (
              <LoadError
                variant="inline"
                className="mt-3"
                title="Couldn't load older entries"
                onRetry={() => void log.fetchNextPage()}
                retrying={log.isFetchingNextPage}
              />
            )}
            {log.hasNextPage && !log.isFetchNextPageError && (
              <div className="mt-3 flex justify-center">
                <Button variant="outline" size="sm" disabled={log.isFetchingNextPage} onClick={() => void log.fetchNextPage()}>
                  {log.isFetchingNextPage ? "Loading…" : "Load more"}
                </Button>
              </div>
            )}
          </>
        )}
      </SectionCard>
    </div>
  );
}
