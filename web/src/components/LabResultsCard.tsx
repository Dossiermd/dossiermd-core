import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, Lock, Pencil, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { PollReadError } from "@/components/PollReadError";
import { MeasurementChart } from "@/components/MeasurementChart";
import { RegimenOverlayChips } from "@/components/RegimenOverlayChips";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { useRegimenOverlayControl } from "@/lib/useRegimenOverlay";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { Select } from "@/components/ui/input";
import { THead, TBody, TR, TH, TD } from "@/components/ui/table";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { useFeatureFlags } from "@/lib/featureFlags";
import {
  labTrendPointRanges,
  labTrendRanges,
  labTrendSeries,
  FLAG_LABEL,
  flagVariant,
  isAbnormal,
  humanizeAnalyte,
  isCritical,
  formatLabValue,
  LAB_DISCLAIMER,
  PER_POINT_RANGES_SPOKEN,
  RANGES_DIFFER_NOTE,
  REFERENCE_BAND_LABEL,
  referenceText,
  refSourceSuffix,
  resultValue,
  SOME_SUGGESTED_NOTE,
  SOURCE_LABEL,
  SUGGESTED_BAND_LABEL,
  unitNote,
  type LabPointRange,
} from "@/lib/labs";
import { readState, sectionReadError } from "@/lib/readState";
import { inRange, TIME_RANGE_PRESETS, type TimeRangeSel } from "@/lib/timeRange";
import type { AnalyteCatalogEntry, LabPanel, Measurement, Member, ResultFlag } from "@/lib/types";
import { civilNoonIso, cn, formatDate } from "@/lib/utils";

export function LabResultsCard({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  const flag = useFeatureFlags();
  const [confirmPanel, setConfirmPanel] = useState<LabPanel | null>(null);
  const [editPanel, setEditPanel] = useState<LabPanel | null>(null);

  const catalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId],
    queryFn: ({ signal }) => api.getLabCatalog(familyId, signal),
    staleTime: 60 * 60_000,
  });
  const panels = useFeatureQuery(["labs"], {
    queryKey: ["lab-panels", familyId, member.id],
    queryFn: ({ signal }) => historyWindow((page) => api.listLabPanels(familyId, member.id, page), signal),
    enabled: !!familyId && !!member.id,
  });

  const analyteMap: Record<string, AnalyteCatalogEntry> = useMemo(
    () => Object.fromEntries((catalog.data?.analytes ?? []).map((a) => [a.key, a])),
    [catalog.data],
  );
  const analyteLabel = (key: string) => analyteMap[key]?.label ?? humanizeAnalyte(key);

  const present = useMemo(() => {
    const keys = new Set<string>();
    for (const p of panels.data?.items ?? []) for (const r of p.results) keys.add(r.analyte);
    return [...keys];
  }, [panels.data]);

  const del = useMutation({
    mutationFn: (id: string) => api.deleteLabPanel(familyId, id),
    onSuccess: () => {
      // Prefix key: also refreshes the Labs page's all-family list.
      qc.invalidateQueries({ queryKey: ["lab-panels", familyId] });
      // ...and the per-analyte trend chart + band (sibling key — not covered by the prefix above).
      qc.invalidateQueries({ queryKey: ["lab-trend", familyId] });
      toast.success("Panel removed");
    },
    onError: () => toast.error("Could not remove panel."),
  });

  // "No test results yet." is only said from a read that landed: `?? []` typeset a failed or
  // still-pending read as a person with no bloodwork.
  const read = readState(panels, (history) => history.items);
  const subject = "this person's test results";
  if (!flag("labs")) return null;

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <FlaskConical className="size-4 text-muted-foreground" /> Test results
        </CardTitle>
        <div className="flex flex-wrap items-center gap-2">
          {flag("labs") && (
            <Link
              to={`/labs/${member.id}`}
              className={cn(buttonVariants({ variant: "ghost", size: "sm" }))}
            >
              Open
            </Link>
          )}
          <WriteGate>
            {catalog.data && <AddLabPanelDialog familyId={familyId} member={member} catalog={catalog.data} />}
          </WriteGate>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void panels.refetch()}
            checking={false}
          />
        ) : read.value.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No test results yet.
            <WriteGate> Use “Add results” to record bloods like HbA1c, a lipid panel, or thyroid.</WriteGate>
          </p>
        ) : (
          <>
            {present.length > 0 && (
              <LabTrendBox
                familyId={familyId}
                memberId={member.id}
                present={present}
                analyteLabel={analyteLabel}
                // Only this call site opts in — LabsPage and HubRichTile render the
                // same component and stay exactly as they were.
                overlay
                isSelf={!!member.is_self}
              />
            )}

            <div className="space-y-3">
              {read.value.map((p) => (
                <PanelBlock
                  key={p.id}
                  familyId={familyId}
                  panel={p}
                  analyteLabel={analyteLabel}
                  onDelete={() => setConfirmPanel(p)}
                  onEdit={() => setEditPanel(p)}
                />
              ))}
            </div>
            <MedicalDisclaimer>{LAB_DISCLAIMER}</MedicalDisclaimer>
          </>
        )}
      </CardContent>

      {catalog.data && editPanel && (
        <AddLabPanelDialog
          familyId={familyId}
          member={member}
          catalog={catalog.data}
          panel={editPanel}
          open
          onOpenChange={(o) => !o && setEditPanel(null)}
        />
      )}

      <ConfirmDialog
        open={!!confirmPanel}
        onOpenChange={(o) => !o && setConfirmPanel(null)}
        destructive
        title={confirmPanel ? `Delete “${confirmPanel.panel_name}”?` : ""}
        description="This removes the panel and all its results. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => {
          if (confirmPanel) del.mutate(confirmPanel.id, { onSuccess: () => setConfirmPanel(null) });
        }}
      />
    </Card>
  );
}

/**
 * One analyte's cross-panel trend: analyte picker + the shared chart, with each result's own
 * reference range — one band when every plotted result shares it, else a whisker per result.
 * Shared by the person-page card and the Labs page — one trend
 * implementation, not two. TWIN: viewer `sections/Labs.tsx` `AnalyteTrend` ↔ Android/iOS
 * `LabTrendSection`.
 */
export function LabTrendBox({
  familyId,
  memberId,
  present,
  analyteLabel,
  numberLocale,
  overlay = false,
  isSelf = false,
  range: controlledRange,
}: {
  familyId: string;
  memberId: string;
  present: string[];
  analyteLabel: (k: string) => string;
  numberLocale?: string;
  range?: TimeRangeSel;
  /** Show the regimen overlay control + lanes. OFF by default: this component is also
   *  rendered by LabsPage and HubRichTile, which must be unaffected. */
  overlay?: boolean;
  /** True ONLY when the charted member is the caller's own record. Fail closed — a
   *  family-unit owner check here would expose another person's private lanes. */
  isSelf?: boolean;
}) {
  useFormatPreferences();
  const [analyte, setAnalyte] = useState<string>("");
  const activeAnalyte = present.includes(analyte) ? analyte : (present[0] ?? "");

  const trend = useFeatureQuery(["labs"], {
    queryKey: ["lab-trend", familyId, memberId, activeAnalyte],
    // Pages run newest to oldest (each ascending within itself): collect, dedup by the RESULT id,
    // then put the series in date order once. An incomplete series draws no trend.
    queryFn: ({ signal }) =>
      historyWindow((page) => api.analyteTrend(familyId, memberId, activeAnalyte, page), signal).then((history) => ({
        ...history,
        items: [...history.items].sort((a, b) => a.collected_on.localeCompare(b.collected_on)),
      })),
    enabled: !!activeAnalyte,
  });

  // A series may span units — a lab switching HbA1c from % (DCCT) to mmol/mol (IFCC) is the
  // common real case. Plotted raw on one axis that reads "%", 42 mmol/mol drew a steep RISE
  // above 6.2 % when it IS 6.0 %, i.e. an improvement rendered as a sixfold deterioration.
  // So: normalise into one canonical unit, label the axis with it, and EXCLUDE (never coerce)
  // a point whose unit we can't convert — stating the exclusion under the chart.
  const points = (trend.data?.items ?? []).filter((p) => p.value != null && (!controlledRange || inRange(Date.parse(`${p.collected_on}T00:00:00`), controlledRange)));
  const plot = labTrendSeries(
    activeAnalyte,
    points,
  );
  const { unit: plotUnit, converted: convertedCount, excluded: excludedCount } = plot;
  const chartData: (Measurement & { flag: ResultFlag })[] = [];
  for (const { point: p, value: v } of plot.points) {
    chartData.push({
      flag: p.flag,
      id: p.id,
      member_id: memberId,
      metric_type: activeAnalyte as Measurement["metric_type"],
      unit: plotUnit,
      measured_at: civilNoonIso(p.collected_on),
      value: v,
      value2: null,
      notes: null,
      source: "lab_import",
      source_id: null,
      source_label: null,
      custom_metric: null,
    });
  }

  // Parent-owned window — starts at the shared default preset ("14d", matching the chart's
  // prior internal default) so the initial paint is unchanged. The chart consumes this via
  // its controlled `range` prop; TimeRangeChips below is the visible selector.
  const [ownRange, setRange] = useState<TimeRangeSel>({ preset: "14d" });
  const range = controlledRange ?? ownRange;

  const {
    lanes: overlayLanes,
    shownLanes,
    selected: overlaySel,
    setSelected: setOverlaySel,
  } = useRegimenOverlayControl({
    familyId,
    memberId,
    range,
    isSelf,
    surface: "labs",
    metricKey: activeAnalyte,
  });
  // Once the user picks a preset by hand we stop auto-widening — respect their choice even
  // if the shorter window has <2 points.
  const [userChosenWindow, setUserChosenWindow] = useState(false);
  // Note surfaced under the chart when we auto-widened, e.g. "Showing all results — 3 in the
  // last 14 days." Cleared as soon as the user picks a preset themselves.
  const [autoWidenNote, setAutoWidenNote] = useState<string | null>(null);

  // Reset the "user chose" latch + note when the analyte changes — each analyte gets one
  // fresh chance to auto-widen.
  const lastAnalyte = useRef(activeAnalyte);
  useEffect(() => {
    if (lastAnalyte.current !== activeAnalyte) {
      lastAnalyte.current = activeAnalyte;
      setUserChosenWindow(false);
      setAutoWidenNote(null);
      setRange({ preset: "14d" });
    }
  }, [activeAnalyte]);

  // Count how many series points fall inside the currently-selected window (client-side —
  // same math the chart uses). Runs on mount and whenever the analyte's series arrives.
  useEffect(() => {
    if (controlledRange || userChosenWindow) return;
    if (chartData.length < 2) return; // single-point card handles this case
    // By the day's start: today's result is plotted at noon, which may still be ahead of now.
    const inWindow = plot.points.filter(({ point }) =>
      inRange(Date.parse(`${point.collected_on}T00:00:00`), range)).length;
    if (inWindow >= 2) {
      // Enough to draw a trend already — clear any stale note.
      if (autoWidenNote) setAutoWidenNote(null);
      return;
    }
    // Auto-widen once: switch to "All" and stamp a caption naming the window we widened from.
    if (range.preset !== "all") {
      const presetLabel = TIME_RANGE_PRESETS.find((p) => p.key === range.preset)?.label ?? "";
      const days = TIME_RANGE_PRESETS.find((p) => p.key === range.preset)?.days;
      const windowLabel = days != null ? `last ${days} days` : (presetLabel || "selected window");
      setAutoWidenNote(`Showing all results — ${inWindow} in the ${windowLabel}.`);
      setRange({ preset: "all" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeAnalyte, trend.data]);

  const onPickRange = (v: TimeRangeSel) => {
    setUserChosenWindow(true);
    setAutoWidenNote(null);
    setRange(v);
  };

  // Each plotted result's OWN range, converted alongside its value (a range left in the source
  // unit is worse than none). One shared range is a band; otherwise each result is drawn with its
  // own, so one report's range never judges another report's result.
  const pointRangeList = labTrendPointRanges(activeAnalyte, plot);
  const trendRanges = labTrendRanges(pointRangeList);
  const pointRanges: Record<string, LabPointRange> | undefined = trendRanges.perPoint
    ? Object.fromEntries(plot.points.map(({ point }, i) => [point.id, pointRangeList[i]]))
    : undefined;
  // "No trend yet — … hasn't been recorded" is a claim about the person's results, so it waits
  // for the series to land: a pending or failed trend read said it too.
  const trendRead = readState(trend);
  const trendSubject = `the ${analyteLabel(activeAnalyte)} trend`;

  return (
    <div className="rounded-md border p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-sm font-medium">Trend</span>
        <Select
          className="w-auto"
          value={activeAnalyte}
          onChange={(e) => setAnalyte(e.target.value)}
          aria-label="Analyte to chart"
        >
          {present.map((k) => (
            <option key={k} value={k}>
              {analyteLabel(k)}
            </option>
          ))}
        </Select>
      </div>
      {trendRead.state === "pending" ? (
        <p className="py-3 text-center text-xs text-muted-foreground">Checking {trendSubject}…</p>
      ) : trendRead.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError(trendSubject)}
          onRetry={() => void trend.refetch()}
          checking={false}
        />
      ) : !trendRead.value.complete ? (
        <HistoryTotalsUnavailable className="py-3 text-center text-xs text-muted-foreground" />
      ) : chartData.length === 1 ? (
        // A single reading across all time — a chart with a lone dot on the far right reads
        // as "broken", so show a centred value card instead. No chart shell, no ref band.
        <>
          <SinglePointCard
            point={chartData[0]}
            collectedOn={plot.points[0].point.collected_on}
            analyte={activeAnalyte}
            flag={chartData[0].flag}
            numberLocale={numberLocale}
          />
          <UnitNote converted={convertedCount} excluded={excludedCount} unit={plotUnit} />
        </>
      ) : chartData.length >= 2 ? (
        <>
          <MeasurementChart
        spokenTrend
            data={chartData}
            formatValueIncludesUnit={false}
            formatAxisTick={null}
            formatValue={(v) => formatLabValue(activeAnalyte, v, plotUnit, numberLocale)}
            range={range}
            showControls={false}
            refLow={trendRanges.band?.low ?? null}
            refHigh={trendRanges.band?.high ?? null}
            refLabel={trendRanges.suggested ? SUGGESTED_BAND_LABEL : REFERENCE_BAND_LABEL}
            pointRanges={pointRanges}
            dateOnly
            regimenLanes={overlay && shownLanes.length > 0 ? shownLanes : undefined}
            yLabel={plotUnit ? `${analyteLabel(activeAnalyte)} (${plotUnit})` : analyteLabel(activeAnalyte)}
            seriesLabel={analyteLabel(activeAnalyte)}
          />
          <div className="mt-2 flex min-w-0 flex-wrap items-center justify-end gap-2">
            {overlay && (
              <RegimenOverlayChips
                lanes={overlayLanes}
                selected={overlaySel}
                onChange={setOverlaySel}
              />
            )}
            {!controlledRange && <TimeRangeChips value={range} onChange={onPickRange} />}
          </div>
          {autoWidenNote && (
            <p className="mt-1 text-center text-xs text-muted-foreground">{autoWidenNote}</p>
          )}
          <UnitNote converted={convertedCount} excluded={excludedCount} unit={plotUnit} />
          {/* Whiskers always carry a caption: why they differ, or (one shared one-sided range)
              simply what they are. */}
          {trendRanges.perPoint && (
            <p className="mt-1 text-center text-xs text-muted-foreground">
              {trendRanges.differ ? RANGES_DIFFER_NOTE : PER_POINT_RANGES_SPOKEN}
            </p>
          )}
          {trendRanges.perPoint && trendRanges.suggested && (
            <p className="mt-1 text-center text-xs text-muted-foreground">{SOME_SUGGESTED_NOTE}</p>
          )}
        </>
      ) : (
        <>
          <p className="py-3 text-center text-xs text-muted-foreground">
            {controlledRange ? `No numeric ${analyteLabel(activeAnalyte)} results in this window.` : `No trend yet — ${analyteLabel(activeAnalyte)} hasn't been recorded with a numeric value.`}
          </p>
          <UnitNote converted={convertedCount} excluded={excludedCount} unit={plotUnit} />
        </>
      )}
    </div>
  );
}

/** States what the chart did to the numbers. Silent conversion is how the mixed-unit bug hid
 *  for so long, so both the conversion AND any excluded point are said out loud. */
function UnitNote({
  converted,
  excluded,
  unit,
}: {
  converted: number;
  excluded: number;
  unit: string | null;
}) {
  const note = unitNote(converted, excluded, unit);
  return note ? <p className="mt-1 text-center text-xs text-muted-foreground">{note}</p> : null;
}

/**
 * Centred value card for one included reading; the server-resolved flag travels with it.
 * The date is the civil `collected_on`; the chart point's `measured_at` is an instant (noon in the
 * display zone).
 */
function SinglePointCard({
  analyte,
  point,
  collectedOn,
  flag,
  numberLocale,
}: {
  analyte: string;
  point: Measurement;
  collectedOn: string;
  flag: ResultFlag;
  numberLocale?: string;
}) {
  useFormatPreferences();
  const showBadge = flag !== "indeterminate";
  return (
    <div className="flex flex-col items-center justify-center gap-1 py-6">
      <div className="text-3xl font-semibold tabular-nums">
        {formatLabValue(analyte, point.value, point.unit, numberLocale)}
        {point.unit ? <span className="ml-1 text-lg text-muted-foreground">{point.unit}</span> : null}
      </div>
      <div className="text-xs text-muted-foreground">on {formatDate(collectedOn)}</div>
      {showBadge && (
        <Badge variant={flagVariant(flag)} className="mt-1">
          {FLAG_LABEL[flag]}
        </Badge>
      )}
    </div>
  );
}

/** One lab panel: header (name, fasting/abnormal badges, meta) + the results table. */
export function PanelBlock({
  familyId,
  panel,
  analyteLabel,
  onDelete,
  onEdit,
  memberName,
}: {
  familyId: string;
  panel: LabPanel;
  analyteLabel: (k: string) => string;
  onDelete: () => void;
  /** Opens the editor for this panel. Omitted on surfaces that don't offer editing. */
  onEdit?: () => void;
  /** Shown in the meta line on all-family lists so rows say whose panel this is. */
  memberName?: string;
}) {
  useFormatPreferences();
  const abnormal = panel.results.filter((r) => isAbnormal(r.flag)).length;
  const critical = panel.results.filter((r) => isCritical(r.flag)).length;
  return (
    <div className="rounded-md border bg-card">
      <div className="flex items-start justify-between gap-2 border-b px-3 py-2">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-1.5 text-sm font-medium">
            {panel.panel_name}
            {panel.fasting && <Badge variant="outline">Fasting</Badge>}
            {/* A panel carrying a CRITICAL result must not summarise itself in the same
                amber as a mildly out-of-range one. */}
            {abnormal > 0 && (
              <Badge variant={critical > 0 ? "destructive" : "warning"}>
                {critical > 0 ? `${critical} critical` : `${abnormal} abnormal`}
              </Badge>
            )}
            {panel.exclude_from_processing && (
              <Badge variant="outline" className="gap-1">
                <Lock aria-hidden="true" className="size-3" /> Private
              </Badge>
            )}
          </p>
          <p className="text-xs text-muted-foreground">
            {memberName ? `${memberName} · ` : ""}
            {formatDate(panel.collected_on)}
            {panel.lab_name ? ` · ${panel.lab_name}` : ""} · {SOURCE_LABEL[panel.source] ?? panel.source}
          </p>
        </div>
        <span className="flex shrink-0 flex-wrap items-center justify-end gap-1">
          <UnderstandRecordButton
            familyId={familyId}
            source={{ kind: "lab_panel", id: panel.id }}
            excluded={!!panel.exclude_from_processing}
          />
          <WriteGate>
            <span className="flex shrink-0 items-center">
              {onEdit && (
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Edit ${panel.panel_name} (${formatDate(panel.collected_on)})`}
                  onClick={onEdit}
                >
                  <Pencil aria-hidden="true" />
                </Button>
              )}
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Remove ${panel.panel_name} (${formatDate(panel.collected_on)})`}
                onClick={onDelete}
              >
                <Trash2 aria-hidden="true" />
              </Button>
            </span>
          </WriteGate>
        </span>
      </div>
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={`Results for ${panel.panel_name} — ${formatDate(panel.collected_on)}`}>
      <table className="w-full text-sm">
        {/* A page renders one table per panel; without a name a screen-reader user tabbing
            the table list cannot tell which panel any of them belongs to. */}
        <caption className="sr-only">
          {panel.panel_name} — {formatDate(panel.collected_on)}
        </caption>
        <THead>
          <tr>
            <TH scope="col">Analyte</TH>
            <TH scope="col">Result</TH>
            <TH scope="col">Reference</TH>
            <TH scope="col" align="right">Flag</TH>
          </tr>
        </THead>
        <TBody>
          {panel.results.map((r) => (
            <TR key={r.id}>
              <TD>{analyteLabel(r.analyte)}</TD>
              <TD className="font-medium">{resultValue(r)}</TD>
              <TD className="text-muted-foreground">{referenceText(r)}{refSourceSuffix(r.ref_source)}</TD>
              <TD align="right">
                {r.flag !== "indeterminate" && <Badge variant={flagVariant(r.flag)}>{FLAG_LABEL[r.flag]}</Badge>}
              </TD>
            </TR>
          ))}
          {panel.notes && (
            <TR>
              {/* Unbounded before the schema cap; a long note used to stretch the page to a
                  1.8-million-pixel horizontal scroll. Wrap defensively for rows written
                  before the cap existed. */}
              <TD colSpan={4} className="whitespace-pre-wrap break-words text-xs text-muted-foreground">
                {panel.notes}
              </TD>
            </TR>
          )}
        </TBody>
      </table>
      </div>
    </div>
  );
}
