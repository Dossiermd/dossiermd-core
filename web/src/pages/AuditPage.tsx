import { useQuery } from "@tanstack/react-query";
import { Search, X } from "lucide-react";
import { useEffect, useState } from "react";
import { AuditLogList } from "@/components/AuditLogList";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { LoadError, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { SectionCard, Segmented } from "@/components/ui/section";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { api } from "@/lib/api";
import { rangeBounds, type TimeRangeSel } from "@/lib/timeRange";
import { useUnit } from "@/providers/UnitProvider";

const PAGE = 100;

type Actor = "all" | "people" | "system";

const ACTORS: { value: Actor; label: string }[] = [
  { value: "all", label: "Everyone" },
  { value: "people", label: "People" },
  { value: "system", label: "System" },
];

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
  const [limit, setLimit] = useState(PAGE);

  // Debounce the free-text search so we don't scan on every keystroke.
  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);

  // Any filter change resets paging back to the first page.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => setLimit(PAGE), [actor, q, range]);

  const { start: startMs, end: endMs } = rangeBounds(range);
  const startIso = startMs != null ? new Date(startMs).toISOString() : undefined;
  const endIso = range.preset === "all" ? undefined : new Date(endMs).toISOString();

  const log = useQuery({
    queryKey: ["audit", familyId, { actor, q, range, limit }],
    queryFn: () =>
      api.auditLog(familyId, {
        limit,
        actor: actor === "all" ? undefined : actor,
        q: q || undefined,
        start: startIso,
        end: endIso,
      }),
    enabled: !!familyId,
  });

  const entries = log.data ?? [];
  const hasFilters = actor !== "all" || !!q || range.preset !== "all";

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader
        title="Activity log"
        description="Every action in this unit — by you, co-members, and background services — newest first."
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
        </div>
      </SectionCard>

      <SectionCard>
        {log.isError && (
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
            {entries.length === limit && (
              <div className="mt-3 flex justify-center">
                <Button variant="outline" size="sm" onClick={() => setLimit((l) => l + PAGE)}>
                  Load more
                </Button>
              </div>
            )}
          </>
        )}
      </SectionCard>
    </div>
  );
}
