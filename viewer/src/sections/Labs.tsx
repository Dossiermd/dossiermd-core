import { useFormatPreferences } from "@/lib/formatPreferences";
import { SavedExplanationLinks } from "./RecordExplanations";
/**
 * Lab & test results — the panels an archive carries, and what each analyte did over time.
 *
 * The flag vocabulary is the app's, imported rather than re-spelt (`@/lib/labs`): the same
 * `FLAG_LABEL`/`flagVariant`/`referenceText` that colour a result in the SPA colour it here,
 * so "high" never means one thing online and another in the copy.
 *
 * The per-analyte trend is the one thing the panel table can't show: a value is only
 * interesting against the person's own previous ones. It reuses `MeasurementChart` by
 * treating the analyte as a series — every panel that measured it, in the unit the newest
 * result used, each result with its OWN reference range: one shaded band when every plotted
 * result shares it, else a whisker at each result.
 */
import { MeasurementChart } from "@/components/MeasurementChart";
import { buildRegimenLanes, type RegimenSupplement } from "@/lib/regimenOverlay";
import {
  FLAG_LABEL, flagVariant, formatLabValue, isAbnormal, labTrendPointRanges, labTrendRanges, labTrendSeries,
  PER_POINT_RANGES_SPOKEN, RANGES_DIFFER_NOTE, REFERENCE_BAND_LABEL, referenceText, refSourceSuffix, resultValue, SOME_SUGGESTED_NOTE,
  SUGGESTED_BAND_LABEL, unitNote, type LabPointRange,
} from "@/lib/labs";
import type { BucketPoint } from "@/lib/rollup";
import type { LabPanel, LabResult } from "@/lib/types";
import { dayStartMs } from "@/lib/timeRange";
import { addDaysIso, civilNoonIso, effectiveTimeZone, formatDate, isoDateInZone, titleCase } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { FlaskConical } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, Navigate, useParams, useSearchParams } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

// --- index ---------------------------------------------------------------------------

export function LabsIndex() {
  const { memberId, members } = useMemberScope();
  const [params] = useSearchParams();
  const { rows: panels, status } = useMemberRows("lab_panels", memberId);
  const grouped = useMemo(() => groupByMember(panels), [panels]);

  // The app's own search route for a panel (`/labs?panel=`), honoured so a result opens it.
  const wanted = params.get("panel");
  if (wanted) return <Navigate to={`/labs/${wanted}`} replace />;

  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Lab results"
        subtitle="Every panel in this archive, newest first. Open one for its analytes and their ranges."
      />
      {panels.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<FlaskConical />}
          loading="Loading panels…"
          title="No lab panels in this archive"
          description="Panels recorded in the app appear here with each analyte's value, range and flag."
        />
      ) : (
        <div className="space-y-8">
          {grouped.map(([owner, list]) => (
            <section key={owner} aria-labelledby={`labs-${owner}`}>
              {grouped.length > 1 && (
                <h2
                  id={`labs-${owner}`}
                  className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
                >
                  {name(owner)}
                </h2>
              )}
              <div className="mt-3 space-y-3">
                {list.map((panel) => (
                  <PanelRow key={panel.id} panel={panel} />
                ))}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}

function PanelRow({ panel }: { panel: LabPanel }) {
  useFormatPreferences();
  const abnormal = (panel.results ?? []).filter((r) => isAbnormal(r.flag));
  return (
    <Card className="p-4 transition-colors hover:border-primary/40">
      <Link to={`/labs/${panel.id}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold">{panel.panel_name || titleCase(panel.panel_type)}</span>
        <span className="text-sm text-muted-foreground">{formatDate(panel.collected_on)}</span>
        {panel.lab_name && <span className="text-sm text-muted-foreground">{panel.lab_name}</span>}
        {panel.fasting && (
          <Badge variant="outline" className="shrink-0">
            fasting
          </Badge>
        )}
        <span className="flex-1" />
        <span className="text-xs text-muted-foreground">
          {(panel.results ?? []).length} analyte{(panel.results ?? []).length === 1 ? "" : "s"}
        </span>
        {abnormal.length > 0 && (
          <Badge variant="warning" className="shrink-0">
            {abnormal.length} out of range
          </Badge>
        )}
      </Link>
      <SavedExplanationLinks source={{ kind: "lab_panel", id: panel.id }} />
    </Card>
  );
}

// --- detail --------------------------------------------------------------------------

export function LabPanelDetail() {
  useFormatPreferences();
  const { panelId } = useParams();
  const { members } = useMemberScope();
  // Deliberately NOT member-scoped: a deep link (or a bookmark) to a panel must open even
  // when the scope picker is on somebody else.
  const { rows: panels, status } = useMemberRows("lab_panels", null);
  const panel = panels.find((p) => p.id === panelId);
  const [analyte, setAnalyte] = useState<string | null>(null);

  if (!panel) {
    return (
      <div className="mx-auto max-w-4xl">
        <PageHeader title="Lab panel" back={{ to: "/labs", label: "All lab results" }} />
        <SectionEmpty
          status={status}
          icon={<FlaskConical />}
          loading="Loading the panel…"
          title="This archive has no panel with that address"
          description="It may have been recorded after the export, or the link is from another archive."
        />
      </div>
    );
  }

  const owner = members.find((m) => m.id === panel.member_id)?.display_name;
  const results = panel.results ?? [];
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={panel.panel_name || titleCase(panel.panel_type)}
        back={{ to: "/labs", label: "All lab results" }}
        subtitle={[owner, formatDate(panel.collected_on), panel.lab_name, panel.fasting ? "fasting" : null]
          .filter(Boolean)
          .join(" · ")}
      />
      <Table>
        <THead>
          <TR>
            <TH>Analyte</TH>
            <TH align="right">Result</TH>
            <TH>Reference</TH>
            <TH>Flag</TH>
            <TH>Notes</TH>
          </TR>
        </THead>
        <TBody>
          {results.map((r) => (
            <TR key={r.id}>
              <TD>
                {/* A real button, not a clickable row: the trend must be reachable and
                    announced without a mouse, and a row-wide handler would hide that. */}
                <button
                  type="button"
                  aria-expanded={analyte === r.analyte}
                  onClick={() =>
                    setAnalyte((current) => (current === r.analyte ? null : r.analyte))
                  }
                  className="font-medium text-foreground underline-offset-2 hover:text-primary hover:underline"
                >
                  {titleCase(r.analyte)}
                </button>
              </TD>
              <TD align="right" className="tabular-nums">
                {resultValue(r)}
              </TD>
              <TD className="tabular-nums">{referenceText(r)}{refSourceSuffix(r.ref_source)}</TD>
              <TD>
                <Badge variant={flagVariant(r.flag)}>{FLAG_LABEL[r.flag]}</Badge>
              </TD>
              <TD>{r.notes || "—"}</TD>
            </TR>
          ))}
        </TBody>
      </Table>
      {panel.notes && <p className="mt-3 text-sm text-muted-foreground">{panel.notes}</p>}
      {analyte && <AnalyteTrend analyte={analyte} memberId={panel.member_id} panels={panels} />}
    </div>
  );
}

/** One analyte across every panel that measured it — the "is this new, or is this me?" view. */
function AnalyteTrend({
  analyte,
  memberId,
  panels,
}: {
  analyte: string;
  memberId: string;
  panels: LabPanel[];
}) {
  const series = useMemo(() => analyteSeries(panels, memberId, analyte), [panels, memberId, analyte]);
  const label = titleCase(analyte);

  // Regimen overlay over the span the analyte actually covers. Private items are shown and
  // "now" is the export date — see sections/Measurements.tsx for why the viewer diverges.
  const { rows: supplements } = useMemberRows("supplements", memberId);
  const { rows: intakes } = useMemberRows("supplement_intakes", memberId);
  const { rows: doses } = useMemberRows("doses", memberId);
  const { rows: episodes } = useMemberRows("episodes", memberId);
  const exportedOn = useBoot()?.manifest.created_at;
  const lanes = useMemo(() => {
    if (series.points.length === 0 || !exportedOn) return [];
    // Whole days: lanes and points both place a day at noon in the archive's zone.
    const days = series.points.map((p) => isoDateInZone(p.measured_at, effectiveTimeZone())).sort();
    return buildRegimenLanes(
      {
        supplements: supplements as RegimenSupplement[],
        intakes: intakes as { supplement_id: string; taken_on: string }[],
        doses: doses as { id: string; kind: string; taken_at: string }[],
        episodes: episodes as {
          id: string;
          started_at: string;
          kind?: string | null;
          notes?: string | null;
        }[],
      },
      { startMs: dayStartMs(days[0]!), endMs: dayStartMs(addDaysIso(days[days.length - 1]!, 1)) - 1 },
      { includePrivate: true, nowMs: Date.parse(exportedOn) },
    );
  }, [series.points, supplements, intakes, doses, episodes, exportedOn]);

  const note = unitNote(series.converted, series.excluded, series.unit);
  if (series.points.length < 2) {
    return (
      <Card className="mt-4 p-4">
        <p className="text-sm text-muted-foreground">
          {series.points.length === 1
            ? `${label} was measured once in this archive, so there is no trend to draw yet.`
            : `No numeric ${label} results in a compatible unit in this archive.`}
        </p>
        {note && <p className="mt-1 text-xs text-muted-foreground">{note}</p>}
      </Card>
    );
  }
  return (
    <Card className="mt-4 p-4">
      <h2 className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {label} over time
      </h2>
      <div className="mt-3">
        <MeasurementChart
        spokenTrend
          data={series.points}
          seriesLabel={label}
          formatValueIncludesUnit={false}
          formatAxisTick={null}
          formatValue={(v) => formatLabValue(analyte, v, series.unit)}
          showControls={false}
          refLow={series.refLow}
          refHigh={series.refHigh}
          refLabel={series.suggested ? SUGGESTED_BAND_LABEL : REFERENCE_BAND_LABEL}
          pointRanges={series.pointRanges}
          dateOnly
          yLabel={series.unit ? `${label} (${series.unit})` : label}
          xLabel="Date"
          regimenLanes={lanes.length > 0 ? lanes : undefined}
        />
      </div>
      {note && <p className="mt-1 text-xs text-muted-foreground">{note}</p>}
      {/* Whiskers always carry a caption: why they differ, or simply what they are. */}
      {series.pointRanges && (
        <p className="mt-1 text-xs text-muted-foreground">
          {series.differ ? RANGES_DIFFER_NOTE : PER_POINT_RANGES_SPOKEN}
        </p>
      )}
      {series.pointRanges && series.suggested && (
        <p className="mt-1 text-xs text-muted-foreground">{SOME_SUGGESTED_NOTE}</p>
      )}
    </Card>
  );
}

// --- helpers -------------------------------------------------------------------------

function groupByMember(panels: LabPanel[]): [string, LabPanel[]][] {
  const byMember = new Map<string, LabPanel[]>();
  for (const panel of [...panels].sort((a, b) => b.collected_on.localeCompare(a.collected_on))) {
    const list = byMember.get(panel.member_id);
    if (list) list.push(panel);
    else byMember.set(panel.member_id, [panel]);
  }
  return [...byMember.entries()];
}

/** Lab factors normalise numeric points only; original archive rows and flags stay intact.
 *  Each plotted result keeps its own range (`labTrendRanges`): `refLow`/`refHigh` is the shared
 *  band, `pointRanges` (keyed by result id, the chart point id) each result's own when they
 *  differ. An excluded result's range is never drawn. TWIN: web `LabTrendBox`. */
export function analyteSeries(
  panels: LabPanel[],
  memberId: string,
  analyte: string,
): {
  points: BucketPoint[]; unit: string | null; refLow: number | null; refHigh: number | null;
  pointRanges: Record<string, LabPointRange> | undefined; differ: boolean; suggested: boolean;
  converted: number; excluded: number;
} {
  const hits: { panel: LabPanel; result: LabResult }[] = [];
  for (const panel of panels) {
    if (panel.member_id !== memberId) continue;
    for (const result of panel.results ?? []) {
      if (result.analyte === analyte && result.value != null) hits.push({ panel, result });
    }
  }
  const plot = labTrendSeries(analyte, hits.map((hit) => ({ ...hit,
    collected_on: hit.panel.collected_on, panel_id: hit.panel.id,
    value: hit.result.value, unit: hit.result.unit,
    // An archive written before `ref_source` existed has none: never read as suggested.
    ref_low: hit.result.ref_low, ref_high: hit.result.ref_high, ref_source: hit.result.ref_source ?? null,
  })));
  const { unit, converted, excluded } = plot;
  const pointRangeList = labTrendPointRanges(analyte, plot);
  const ranges = labTrendRanges(pointRangeList);
  const points: BucketPoint[] = [];
  for (const { point: { panel, result }, value } of plot.points) {
    points.push({
      id: result.id,
      member_id: memberId,
      metric_type: "other",
      custom_metric: analyte,
      unit,
      measured_at: civilNoonIso(panel.collected_on),
      value,
      value2: null,
      notes: result.notes ?? null,
      source: "lab_import",
      source_id: null,
      source_label: panel.lab_name ?? null,
    });
  }
  return {
    unit, points, converted, excluded,
    refLow: ranges.band?.low ?? null,
    refHigh: ranges.band?.high ?? null,
    pointRanges: ranges.perPoint
      ? Object.fromEntries(plot.points.map(({ point }, i) => [point.result.id, pointRangeList[i]]))
      : undefined,
    differ: ranges.differ,
    suggested: ranges.suggested,
  };
}
