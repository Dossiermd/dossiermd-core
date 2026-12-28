import { measurementForComputation, measurementReviewLabel } from "@/lib/units";
import { measurementRequestBounds } from "@/lib/timeRange";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ChevronLeft, Download, Pencil, Trash2 } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { PollReadError } from "@/components/PollReadError";
import { ReadingDocument } from "@/components/ReadingDocument";
import { EditMeasurementDialog } from "@/components/EditMeasurementDialog";
import { WriteGate } from "@/components/WriteGate";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Dot, type Tone } from "@/components/ui/section";
import { Input, Select } from "@/components/ui/input";
import { PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Table, THead, TBody, TR, TH, TD } from "@/components/ui/table";
import { api } from "@/lib/api";
import { RecentAuthBoundary, useRecentAuth } from "@/lib/useRecentAuth";
import { RecentAuthCancelled, publishRecentDownload } from "@/lib/recentAuth";
import { useMemberRoute } from "@/lib/memberRoute";
import { readState, sectionReadError } from "@/lib/readState";
import { ownWrite } from "@/lib/realtime";
import { SOURCE_LABEL } from "@/lib/labs";
import { rangeVerdictLabel } from "@/lib/ranges";
import { customMetricLabel, measurementSourceLabel, METRICS, metricLabel } from "@/lib/schedule";
import { readingStatus, type SummaryState } from "@/lib/measurementSummary";
import { useReadingPolicies } from "@/lib/useMeasurementSummary";
import type { Measurement, MetricType } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";
import { cn, effectiveTimeZone, formatDateTime, today as todayIso } from "@/lib/utils";
import { newFileId } from "@/lib/fileSafety";

type SortKey = "measured_at" | "value";

/**
 * Classify a reading against its effective reference band (the person's own range; there is
 * no built-in default) into a coloured status pill. Returns null when no range applies to the
 * metric (so we can't say whether it's in/out of range). Shared by the table + CSV export.
 */
export function classifyStatus(
  m: Measurement,
  policy: SummaryState,
): { label: string; tone: Tone } | null {
  if (!measurementForComputation(m)) return {label:measurementReviewLabel("unconvertible")!,tone:"ochre"};
  // Each row is judged on its OWN canonical values against the delivered server
  // policy of a summary covering it (BP: both values, high wins a split). No policy → no pill.
  const verdict = readingStatus(m, policy);
  return verdict === "high"
    ? { label: rangeVerdictLabel("high"), tone: "ochre" }
    : verdict === "low"
      ? { label: rangeVerdictLabel("low"), tone: "ochre" }
      : verdict === "normal"
        ? { label: rangeVerdictLabel("normal"), tone: "sage" }
        : null;
}

const STATUS_TEXT: Record<Tone, string> = {
  teal: "text-primary",
  sage: "text-sage",
  clay: "text-clay",
  ochre: "text-ochre",
  plum: "text-plum",
  steel: "text-steel",
  muted: "text-muted-foreground",
};

/**
 * Full raw-measurements table: pick a person, filter by metric/source/note, sort, and
 * edit/delete any reading inline (or add via the shared dialog). Complements the chart view
 * with exact data + bulk-friendly CRUD. Paginated so thousands of rows stay responsive.
 */
export function MeasurementsTablePage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  return <RecentAuthBoundary familyId={activeUnit?.id ?? ""}><MeasurementsTableContent /></RecentAuthBoundary>;
}
function MeasurementsTableContent() {
  const recentAuth = useRecentAuth();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;
  const [params] = useSearchParams();
  // "View all readings" (Measurements page, person card) opens the table on the series being
  // viewed: `?metric=` carries its series key (`weight`, `other:mood`), and this filter keys a
  // custom series by its name. Seeded once; the filter is the user's after that.
  const [metric, setMetric] = useState(() => {
    const key = params.get("metric") ?? "";
    return key.startsWith("other:") ? key.slice(6) : key;
  });
  const [source, setSource] = useState("");
  const [q, setQ] = useState("");
  // "Jump to" — the newest date to page back from. Empty = start at today.
  const [before, setBefore] = useState("");
  const zone = effectiveTimeZone();
  // A date input accepts years past 9999 (and a typed partial date), which the resolver refuses
  // by throwing. Resolve it here, not in render's error path: an unusable date disables the reads
  // and says so beside the field.
  const dateBounds = useMemo(() => {
    try { return measurementRequestBounds({end: before || undefined, tz: zone}); } catch { return null; }
  }, [before, zone]);
  const boundsReady = dateBounds !== null;
  // Only names the disabled queries while the date is unusable; never sent.
  const pageBounds: {start?: string; end?: string; tz: string} = dateBounds ?? {tz: zone || "UTC"};
  // The outlier review: show only readings outside their metric's usual range. The
  // plausibility bounds stop NEW corruption; this is how a person finds and fixes rows
  // written before them, since a migration must never rewrite readings unasked.
  const [unusualOnly, setUnusualOnly] = useState(false);
  const [sort, setSort] = useState<SortKey>("measured_at");
  const [dir, setDir] = useState<"asc" | "desc">("desc");
  const [editing, setEditing] = useState<Measurement | null>(null);
  const [toDelete, setToDelete] = useState<Measurement | null>(null);
  const PAGE = 100;
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  // The table lives under /measurements/table, so the member rides in `?member=` (the page
  // is linked that way from the chart page and the person-page card).
  const { activeMember } = useMemberRoute({ basePath: "/measurements/table", selfId, mode: "query" });
  const activeMemberObj = members.data?.find((m) => m.id === activeMember);

  // The metric/source filter OPTIONS come from a downsampled all-series pull: max_points
  // returns points from EVERY series (even a dense CGM), so the dropdowns list every metric
  // the person tracks — not just whatever the raw pages happen to have loaded. (A CGM user's
  // first raw pages are otherwise all blood glucose, hiding heart rate / steps / weight / etc.)
  const seriesQ = useQuery({
    queryKey: ["measurements", familyId, activeMember, "series-list"],
    queryFn: () => api.listMeasurements(familyId!, { member_id: activeMember, max_points: 100 }),
    enabled: !!familyId && !!activeMember,
  });
  const metrics = useMemo(
    () => [...new Set((seriesQ.data ?? []).map((m) => m.custom_metric || m.metric_type))].sort(),
    [seriesQ.data],
  );
  const sources = useMemo(
    () => [...new Set((seriesQ.data ?? []).map((m) => m.source))].sort(),
    [seriesQ.data],
  );
  // The selected metric's server type — so the raw pagination filters SERVER-SIDE and isn't
  // swamped by the dense CGM stream. Resolved from the series list, else from the key itself:
  // that list is the server's default 90 days, so a series last logged before then is missing
  // from it, and the pages were fetched for every metric (review FW-TABLE-SEED-90D). A key that
  // isn't a built-in metric is a custom series' name.
  const serverMetricType = useMemo((): MetricType | undefined => {
    if (!metric) return undefined;
    const hit = (seriesQ.data ?? []).find((m) => (m.custom_metric || m.metric_type) === metric);
    if (hit) return hit.metric_type;
    return METRICS.some((x) => x.value === metric) ? (metric as MetricType) : "other";
  }, [metric, seriesQ.data]);
  // A custom series also narrows by its name, so a denser custom sibling can't fill the pages
  // (and the export is that series alone, not every custom one).
  const serverCustom = serverMetricType === "other" && metric !== "other" ? metric : undefined;

  // Server-side pagination (newest-first via offset) instead of pulling the person's whole
  // history at once — a CGM user can have tens of thousands of readings. Each page is the next
  // PAGE older readings; "Load older readings" fetches more. A selected metric filters the pages
  // server-side (so e.g. heart rate isn't buried under glucose); other filters/sort/export
  // operate over what's loaded (see the empty-state note).
  const measurements = useInfiniteQuery({
    queryKey: [
      "measurements",
      familyId,
      activeMember,
      "raw",
      serverMetricType ?? "all",
      serverCustom ?? "",
      pageBounds.end ?? "now",
      pageBounds.tz,
    ],
    queryFn: ({ pageParam }) =>
      api.listMeasurements(familyId!, {
        member_id: activeMember,
        metric_type: serverMetricType,
        custom_metric: serverCustom,
        // "Jump to" bounds the SERVER-side page window, so paging starts at that date rather
        // than at today. Without it, reaching a year-old reading among 10,667 meant ~107
        // clicks of "Load older readings".
        ...pageBounds,
        limit: PAGE,
        offset: pageParam,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) =>
      (lastPage?.length ?? 0) < PAGE ? undefined : allPages.length * PAGE,
    enabled: !!familyId && !!activeMember && boundsReady,
  });

  const outliers = useQuery({
    queryKey: ["measurements", familyId, activeMember, "outliers", pageBounds.end ?? "", pageBounds.tz],
    queryFn: () => api.getMeasurementOutliers(familyId!, { member_id: activeMember, ...pageBounds }),
    enabled: !!familyId && !!activeMember && boundsReady,
  });
  const outlierCount = outliers.data?.length ?? 0;

  const all = useMemo(
    () => (unusualOnly ? (outliers.data ?? []) : (measurements.data?.pages ?? []).flat()),
    [unusualOnly, outliers.data, measurements.data],
  );

  const rows = useMemo(() => {
    let r = all;
    if (metric) r = r.filter((m) => (m.custom_metric || m.metric_type) === metric);
    if (source) r = r.filter((m) => m.source === source);
    if (q.trim()) r = r.filter((m) => (m.notes ?? "").toLowerCase().includes(q.trim().toLowerCase()));
    const sgn = dir === "asc" ? 1 : -1;
    return [...r].sort((a, b) => {
      const ca = measurementForComputation(a), cb = measurementForComputation(b);
      if (sort === "value") {
        const groupA = `${a.metric_type}|${a.custom_metric ?? ""}|${ca?.unit ?? a.unit ?? ""}`;
        const groupB = `${b.metric_type}|${b.custom_metric ?? ""}|${cb?.unit ?? b.unit ?? ""}`;
        if (groupA !== groupB) return groupA.localeCompare(groupB);
        if (!ca || !cb) return ca ? -1 : cb ? 1 : 0;
      }
      const av = sort === "value" ? ca!.value : new Date(a.measured_at).getTime();
      const bv = sort === "value" ? cb!.value : new Date(b.measured_at).getTime();
      return (av - bv) * sgn;
    });
  }, [all, metric, source, q, sort, dir]);
  // One label-only summary per visible series span supplies each row's policy.
  const policyFor = useReadingPolicies(familyId ?? undefined, rows);

  // When a single metric is in scope (filtered, or the person only tracks one), surface its
  // name as the page title and its unit in the subtitle — matching the design's header.
  const scopedKey = metric || (metrics.length === 1 ? metrics[0] : "");
  const scopedSample = scopedKey
    ? all.find((m) => (m.custom_metric || m.metric_type) === scopedKey)
    : undefined;
  const scopedLabel = scopedSample
    ? (scopedSample.custom_metric ? customMetricLabel(scopedSample.custom_metric) : metricLabel(scopedSample.metric_type))
    : "";

  // Full member export is built SERVER-SIDE with constant memory (keyset pagination), so it
  // covers the whole series — not just the pages loaded into the browser.
  //
  // It now honours the table's metric/source filters. It used to ignore them: with the table
  // filtered to blood glucose it still returned all 10,667 readings across eight metrics,
  // while the page header said "All readings". The notes
  // search is deliberately NOT sent — it filters on decrypted text the server can't match in
  // SQL, so the button says what it covers instead of quietly dropping it.
  const filtered = !!metric || !!source;
  const anyFilterActive = filtered || !!before || !!q.trim() || unusualOnly;
  const clearFilters = () => {
    setMetric("");
    setSource("");
    setQ("");
    setBefore("");
    setUnusualOnly(false);
  };
  const exportCsv = useMutation({
    mutationFn: () => { const fileId = newFileId(); return recentAuth.run({kind: "csv", familyId: activeUnit!.id, filters: {
      member_id: activeMemberObj?.id, metric_type: serverMetricType,
      custom_metric: serverCustom, source: source || undefined, ...pageBounds,
    }}, async (stepUpToken, action, valid) => {
      if (action.kind !== "csv") return;
      publishRecentDownload(await api.exportMeasurementsCsv(action.familyId, action.filters, {stepUpToken}), valid, fileId, "csv");
    }); },
    onError: (e) => !(e instanceof RecentAuthCancelled) && toast.error(e instanceof Error ? e.message : "Could not export."),
  });

  const del = useMutation({
    // ownWrite refreshes every measurement view once and absorbs the server's echo.
    mutationFn: (id: string) =>
      ownWrite(qc, familyId!, "measurements", () => api.deleteMeasurement(familyId!, id)),
    onSuccess: () => {
      toast.success("Reading deleted");
      setToDelete(null);
    },
    onError: () => toast.error("Could not delete."),
  });

  function toggleSort(k: SortKey) {
    if (sort === k) setDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSort(k);
      setDir("desc");
    }
  }
  const sortIcon = (k: SortKey) =>
    sort === k ? (dir === "asc" ? <ArrowUp className="inline size-3" aria-hidden="true" /> : <ArrowDown className="inline size-3" aria-hidden="true" />) : null;

  if (!activeUnit) return <Spinner />;

  // Queries do not retry, so a REJECTED read is not loading. A failed people read leaves no
  // person, so the readings query never starts and `isPending` held the skeleton for good; a
  // failed readings read said "No readings match."; and a failed person-range read classified
  // every reading against the built-in band instead of the person's own. Each claim below is made
  // only from a read that landed.
  const readings = unusualOnly ? readState(outliers) : readState(measurements);

  return (
    <div className="">
      <Link
        to={`/measurements/${activeMember}`}
        className="mb-3 inline-flex min-h-[44px] items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground hover:text-foreground"
      >
        <ChevronLeft className="size-4" /> Back to Measurements
      </Link>
      <PageHeader
        eyebrow="Measurements"
        title={scopedLabel || "Data table"}
        description={`All readings${activeMemberObj ? ` · ${activeMemberObj.display_name}` : ""}${
          scopedSample?.unit ? ` · ${scopedSample.unit}` : ""
        }`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              onClick={() => exportCsv.mutate()}
              disabled={!activeMemberObj || exportCsv.isPending || !boundsReady}
              title={
                filtered
                  ? "Download the matching readings for the selected metric, source, and date filters"
                  : "Download the full series for this person (all metrics, all time)"
              }
            >
              <Download className="size-4" />{" "}
              {exportCsv.isPending ? "Exporting…" : filtered ? "Export these" : "Export CSV"}
            </Button>
            {activeMemberObj && (
              <WriteGate>
                <AddMeasurementDialog familyId={activeUnit.id} member={activeMemberObj} />
              </WriteGate>
            )}
          </div>
        }
      />

      <div className="mb-4 flex flex-wrap gap-2">
        <Select aria-label="Filter by metric" value={metric} onChange={(e) => setMetric(e.target.value)} className="w-auto">
          <option value="">All metrics</option>
          {/* A metric seeded from the URL is listed even before (or without) the series list,
              so the control never reads "All metrics" over a filtered table. */}
          {(metric && !metrics.includes(metric) ? [...metrics, metric] : metrics).map((m) => (
            <option key={m} value={m}>
              {METRICS.some((x) => x.value === m) ? metricLabel(m as MetricType) : customMetricLabel(m)}
            </option>
          ))}
        </Select>
        <Select aria-label="Filter by source" value={source} onChange={(e) => setSource(e.target.value)} className="w-auto">
          <option value="">All sources</option>
          {sources.map((s) => (
            <option key={s} value={s}>
              {SOURCE_LABEL[s] ?? s}
            </option>
          ))}
        </Select>
        <Input aria-label="Search notes" placeholder="Search notes…" value={q} onChange={(e) => setQ(e.target.value)} className="w-48" />
        {/* The outlier review — offered only when there IS something to review, so a person
            with clean data is never nudged toward a near-miss list. */}
        {outlierCount > 0 && (
          <Button
            variant={unusualOnly ? "default" : "outline"}
            size="sm"
            aria-pressed={unusualOnly}
            onClick={() => setUnusualOnly((v) => !v)}
          >
            {unusualOnly ? `Showing ${outlierCount} unusual` : `Review ${outlierCount} unusual`}
          </Button>
        )}
        {/* Jump straight to a date instead of paging back to it. */}
        <div className="flex items-center gap-1.5">
          <label htmlFor="tbl-before" className="text-xs text-muted-foreground">
            Jump to
          </label>
          <Input
            id="tbl-before"
            type="date"
            max={todayIso()}
            value={before}
            onChange={(e) => setBefore(e.target.value)}
            aria-invalid={!boundsReady || undefined}
            aria-describedby={boundsReady ? undefined : "tbl-before-error"}
            className="w-40"
          />
          {!boundsReady && (
            <p id="tbl-before-error" role="alert" className="text-xs text-destructive">
              Choose a valid date.
            </p>
          )}
          {before && (
            <Button variant="ghost" size="sm" onClick={() => setBefore("")}>
              Latest
            </Button>
          )}
        </div>
      </div>

      {!activeMember && members.isError ? (
        <PollReadError
          message={sectionReadError("the people in this household")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      ) : readings.state === "pending" ? (
        <PageSkeleton kind="table" rows={6} />
      ) : readings.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("this person's readings")}
          onRetry={() => void (unusualOnly ? outliers.refetch() : measurements.refetch())}
          checking={false}
        />
      ) : rows.length === 0 ? (
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-sm text-muted-foreground">
            No readings match{!unusualOnly && measurements.hasNextPage ? " in what's loaded — load older readings below" : ""}.
          </p>
          {anyFilterActive && (
            <Button variant="outline" size="sm" onClick={clearFilters}>
              Clear filters
            </Button>
          )}
        </div>
      ) : (
        <Table>
          <THead>
            <tr>
              <TH
                className="cursor-pointer"
                aria-sort={sort === "measured_at" ? (dir === "asc" ? "ascending" : "descending") : "none"}
                onClick={() => toggleSort("measured_at")}
              >
                <button
                  type="button"
                  className="inline-flex items-center gap-1 font-inherit hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleSort("measured_at");
                  }}
                >
                  Date &amp; time {sortIcon("measured_at")}
                </button>
              </TH>
              <TH>Metric</TH>
              <TH
                align="right"
                className="cursor-pointer"
                aria-sort={sort === "value" ? (dir === "asc" ? "ascending" : "descending") : "none"}
                onClick={() => toggleSort("value")}
              >
                <button
                  type="button"
                  className="inline-flex items-center gap-1 font-inherit hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-sm"
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleSort("value");
                  }}
                >
                  Value {sortIcon("value")}
                </button>
              </TH>
              <TH>Unit</TH>
              <TH>Source</TH>
              <TH>Status</TH>
              <TH>Notes</TH>
              <TH />
            </tr>
          </THead>
          <TBody>
            {rows.map((m) => {
              const rowDescId = `tbl-row-${m.id}`;
              const label = m.custom_metric ? customMetricLabel(m.custom_metric) : metricLabel(m.metric_type);
              return (
              <TR key={m.id}>
                <TD id={rowDescId} className="whitespace-nowrap">
                  {formatDateTime(m.measured_at)}
                  <span className="sr-only">
                    {" "}— {label} {m.value}{m.value2 != null ? `/${m.value2}` : ""}{m.unit ? ` ${m.unit}` : ""}
                  </span>
                </TD>
                <TD>{label}</TD>
                <TD align="right" className="tabular-nums">
                  {m.value}
                  {m.value2 != null ? `/${m.value2}` : ""}
                </TD>
                <TD className="text-muted-foreground">{m.unit ?? "—"}</TD>
                {/* The one source humaniser ("Manual", never the raw enum). */}
                <TD className="text-muted-foreground">
                  {measurementSourceLabel(m)}
                  {m.document_id && <span className="block"><ReadingDocument documentId={m.document_id} /></span>}
                </TD>
                <TD>
                  {(() => {
                    const s = classifyStatus(m, policyFor(m));
                    return s ? (
                      <span
                        className={cn(
                          "inline-flex items-center gap-1.5 whitespace-nowrap text-[11px] font-semibold",
                          STATUS_TEXT[s.tone],
                        )}
                      >
                        <Dot tone={s.tone} /> {s.label}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    );
                  })()}
                </TD>
                <TD className="max-w-40 truncate text-muted-foreground">{m.notes ?? ""}</TD>
                <TD align="right" className="whitespace-nowrap">
                  <WriteGate>
                    <Button variant="ghost" size="icon" aria-label="Edit" aria-describedby={rowDescId} onClick={() => setEditing(m)}>
                      <Pencil className="size-4" />
                    </Button>
                    <Button variant="ghost" size="icon" aria-label="Delete" aria-describedby={rowDescId} onClick={() => setToDelete(m)}>
                      <Trash2 className="size-4" />
                    </Button>
                  </WriteGate>
                </TD>
              </TR>
              );
            })}
          </TBody>
        </Table>
      )}

      {(rows.length > 0 || measurements.hasNextPage) && (
        <div className="mt-3 flex items-center justify-between gap-3 text-sm">
          <span className="text-muted-foreground">
            {rows.length} reading{rows.length === 1 ? "" : "s"} loaded
          </span>
          {/* Review mode is a complete list, not a page of one — offering "load older" there
              would imply there is more behind it. */}
          {!unusualOnly && measurements.hasNextPage && (
            <Button
              variant="outline"
              size="sm"
              disabled={measurements.isFetchingNextPage}
              onClick={() => measurements.fetchNextPage()}
            >
              {measurements.isFetchingNextPage && <Spinner className="size-4" />} Load older readings
            </Button>
          )}
        </div>
      )}
      {/* The loaded pages keep `readings` "known", so a failed older page is said here or not at
          all — the button just coming back looked like a click that did nothing. */}
      {!unusualOnly && measurements.isFetchNextPageError && (
        <div className="mt-2">
          <PollReadError
            message="Couldn't load older readings. The readings above are unchanged."
            onRetry={() => void measurements.fetchNextPage()}
            checking={measurements.isFetchingNextPage}
          />
        </div>
      )}

      {editing && (
        <EditMeasurementDialog
          familyId={activeUnit.id}
          measurement={editing}
          memberName={activeMemberObj?.display_name}
          onClose={() => setEditing(null)}
          // The dialog's own write refreshes the readings (ownWrite).
          onSaved={() => setEditing(null)}
        />
      )}
      <ConfirmDialog
        open={!!toDelete}
        onOpenChange={(o) => !o && setToDelete(null)}
        title="Delete reading?"
        description="This permanently removes this reading."
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => toDelete && del.mutate(toDelete.id)}
      />
    </div>
  );
}
