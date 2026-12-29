import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, CheckCircle2, FlaskConical, Minus } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { LabTrendBox, PanelBlock } from "@/components/LabResultsCard";
import { PageHeader } from "@/components/PageHeader";
import { PageVerdict, type VerdictMetric, type VerdictTone } from "@/components/PageVerdict";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { pillFilter } from "@/components/ui/pillFilter";
import { DividedList, Dot, ListRow, SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useDoIntent } from "@/lib/intent";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import {
  FLAG_LABEL,
  flagVariant,
  humanizeAnalyte,
  isAbnormal,
  isCritical,
  LAB_DISCLAIMER,
  labTrendRanges,
  type LabPointRange,
  RANGE_CAVEAT,
  referenceText,
  refSourceSuffix,
  resultValue,
} from "@/lib/labs";
import { LINKED_ITEM_RING, linkedItemDomId, useLinkedItem } from "@/lib/linkedItem";
import { useMemberRoute } from "@/lib/memberRoute";
import type { AnalyteCatalogEntry, LabPanel, LabResult, ResultFlag } from "@/lib/types";
import { cn, formatDate, listOf } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

const humanize = (key: string) =>
  key.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

// ── Synthesis ────────────────────────────────────────────────────────────────────────────────
//
// Ten panel tables in reverse-chronological order don't answer "is my anaemia improving?" — the
// reader has to eyeball one analyte across five collapsed panels. So before the tables we state
// the finding: a verdict sentence, then the analytes that are out of range RIGHT NOW with how
// each moved since its previous result.
//
// This lives in the page (not `lib/labs.ts` or `lib/signals.ts`) on purpose for now: `labSignals`
// answers a different question — one row per *panel* for the dashboard sweep — and the values are
// Tier-1, so this is client-side either way. If a second surface needs the same synthesis, lift
// `latestPerAnalyte`/`buildLabVerdict` into `lib/labs.ts` rather than copying them.

/** How an abnormal analyte moved relative to its own reference range since the previous result.
 *  `null` = nothing honest to say (no previous numeric value, or the move is uninterpretable). */
type Direction = "improving" | "worsening" | "unchanged" | null;

/** One analyte's *current* standing: its newest result, the one before it, and the movement
 *  between them. "Current" is per-analyte, not per-panel — the newest panel that happens to
 *  contain that analyte, so a quarterly ferritin isn't hidden by a weekly glucose. */
interface AnalyteNow {
  analyte: string;
  current: LabResult;
  panel: LabPanel;
  previous: LabResult | null;
  previousPanel: LabPanel | null;
  direction: Direction;
  /** Raw movement of the number, for the arrow glyph only — the WORD carries the meaning. */
  moved: "up" | "down" | "flat" | null;
}

/** How far outside its reference range a value sits (0 when inside). The single number that
 *  makes "improving" computable without knowing which way is good for this analyte. */
function outsideBy(v: number, low: number | null, high: number | null): number {
  if (low != null && v < low) return low - v;
  if (high != null && v > high) return v - high;
  return 0;
}

/** The range a result was judged against, in the trend's identity. */
const rangeOf = (r: LabResult): LabPointRange => ({
  low: r.ref_low ?? null,
  high: r.ref_high ?? null,
  suggested: r.ref_source === "suggested",
});

/** Two results judged against different ranges (another lab, a restated range, or our suggestion
 *  beside a printed range with the same numbers) can't be compared on one scale. The identity is
 *  the trend's own — (low, high, suggested) — so the verdict and the chart never disagree. */
const rangesDiffer = (a: LabResult, b: LabResult): boolean => labTrendRanges([rangeOf(a), rangeOf(b)]).differ;

function directionFor(cur: LabResult, prev: LabResult | null): Direction {
  if (!prev || cur.value == null || prev.value == null) return null;
  // Claim nothing rather than measure one result against the other's range.
  if (rangesDiffer(prev, cur)) return null;
  if (cur.value === prev.value) return "unchanged";
  if (cur.ref_low != null || cur.ref_high != null) {
    // Measure BOTH values against the one range they share.
    const now = outsideBy(cur.value, cur.ref_low, cur.ref_high);
    const before = outsideBy(prev.value, cur.ref_low, cur.ref_high);
    if (now < before) return "improving";
    if (now > before) return "worsening";
    // Moved but the same distance out: it crossed to the other side of the range (or both values
    // sit inside it). Neither is "unchanged" — claim nothing; the verdict names a crossing.
    return null;
  }
  // No range on the row: fall back to the direction the flag itself implies.
  if (cur.flag === "low" || cur.flag === "critical_low")
    return cur.value > prev.value ? "improving" : "worsening";
  if (cur.flag === "high" || cur.flag === "critical_high")
    return cur.value < prev.value ? "improving" : "worsening";
  return null;
}

/** The value went to the other side of the ONE range both results share, the same distance out
 *  (130 low → 150 high under 135–145): `directionFor` claims nothing, yet the two results WERE
 *  compared. A further-out crossing is simply "worsening". */
function crossedRange(cur: LabResult, prev: LabResult | null): boolean {
  if (!prev || cur.value == null || prev.value == null || rangesDiffer(prev, cur)) return false;
  const { ref_low: low, ref_high: high } = cur;
  if (low == null || high == null) return false;
  return (prev.value < low && cur.value > high) || (prev.value > high && cur.value < low);
}

/** Newest result per analyte across every panel, plus the result before it. */
function latestPerAnalyte(panels: LabPanel[]): AnalyteNow[] {
  const newestFirst = [...panels].sort((a, b) =>
    a.collected_on === b.collected_on
      ? a.created_at < b.created_at
        ? 1
        : -1
      : a.collected_on < b.collected_on
        ? 1
        : -1,
  );
  const byAnalyte = new Map<string, AnalyteNow>();
  for (const p of newestFirst) {
    for (const r of p.results) {
      const seen = byAnalyte.get(r.analyte);
      if (!seen) {
        byAnalyte.set(r.analyte, {
          analyte: r.analyte,
          current: r,
          panel: p,
          previous: null,
          previousPanel: null,
          direction: null,
          moved: null,
        });
      } else if (seen.previous == null) {
        seen.previous = r;
        seen.previousPanel = p;
      }
    }
  }
  for (const n of byAnalyte.values()) {
    n.direction = directionFor(n.current, n.previous);
    n.moved =
      n.current.value == null || n.previous?.value == null
        ? null
        : n.current.value > n.previous.value
          ? "up"
          : n.current.value < n.previous.value
            ? "down"
            : "flat";
  }
  return [...byAnalyte.values()];
}

/** The flag as a clause inside a sentence ("… except ferritin — low"). */
const FLAG_PHRASE: Record<ResultFlag, string> = {
  normal: "in range",
  low: "low",
  high: "high",
  critical_low: "critically low",
  critical_high: "critically high",
  abnormal: "flagged abnormal",
  indeterminate: "not compared to a range",
};

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

interface LabVerdict {
  headline: string;
  detail: string;
  tone: VerdictTone;
  eyebrow?: string;
  metrics: VerdictMetric[];
}

/**
 * The page's finding, as one sentence. Thresholds → tone:
 *  - no panels, or no result anywhere carries a reference range → `neutral` ("nothing to conclude")
 *  - any current result flagged critical → `urgent`
 *  - nothing out of range → `good`
 *  - out of range, but every one of them is moving back toward its range → `watch`
 *  - otherwise → `attention`
 * It states what the numbers are; it never advises.
 */
function buildLabVerdict(
  panels: LabPanel[],
  nows: AnalyteNow[],
  label: (k: string) => string,
): LabVerdict {
  if (panels.length === 0) {
    return {
      tone: "neutral",
      headline: "No test results recorded yet.",
      detail: "Record a panel and this band will summarise what's in range and what moved.",
      metrics: [],
    };
  }

  const latest = [...panels].sort((a, b) => (a.collected_on < b.collected_on ? 1 : -1))[0];
  const eyebrow = `Latest results · ${formatDate(latest.collected_on)}`;
  const determinate = nows.filter((n) => n.current.flag !== "indeterminate");
  const unrated = nows.length - determinate.length;
  const caveat = unrated
    ? ` ${unrated} ${plural(unrated, "result has", "results have")} no reference range to compare against.`
    : "";

  if (determinate.length === 0) {
    return {
      tone: "neutral",
      eyebrow,
      headline: `${nows.length} ${plural(nows.length, "analyte", "analytes")} recorded — none can be compared to a reference range yet.`,
      detail:
        "Reference ranges come from the lab report, or from a suggested range you accept, when you record a panel. Flags appear here once a result has one.",
      metrics: [
        { label: "Analytes", value: String(nows.length) },
        { label: "Panels", value: String(panels.length) },
        { label: "Latest test", value: formatDate(latest.collected_on) },
      ],
    };
  }

  const abnormal = determinate.filter((n) => isAbnormal(n.current.flag));
  const metrics: VerdictMetric[] = [
    {
      label: "Out of range",
      value: String(abnormal.length),
      hint: `of ${determinate.length}`,
    },
    { label: "Panels", value: String(panels.length) },
    { label: "Latest test", value: formatDate(latest.collected_on) },
  ];

  const critical = abnormal.filter((n) => isCritical(n.current.flag));
  if (critical.length > 0) {
    const names = listOf(critical.map((n) => label(n.analyte)));
    return {
      tone: "urgent",
      eyebrow,
      metrics,
      headline:
        critical.length === 1
          ? `${names} is flagged ${FLAG_PHRASE[critical[0].current.flag]}.`
          : `${critical.length} results are flagged critical — ${names}.`,
      detail: `A critical flag means the report itself marked the result critical. ${RANGE_CAVEAT} Your clinician's reading takes precedence.`,
    };
  }

  if (abnormal.length === 0) {
    return {
      tone: "good",
      eyebrow,
      metrics,
      headline: `All ${determinate.length} ${plural(determinate.length, "analyte", "analytes")} in range across ${panels.length} ${plural(panels.length, "panel", "panels")}.`,
      detail: `The newest result for every test sits inside its reference range.${caveat} ${RANGE_CAVEAT}`,
    };
  }

  // Everything out of range is heading back toward it — a different situation from "3 results
  // out and drifting", so it gets the softer tone.
  const tone: VerdictTone = abnormal.every((n) => n.direction === "improving")
    ? "watch"
    : "attention";

  if (abnormal.length === 1) {
    const n = abnormal[0];
    const when = n.previousPanel ? formatDate(n.previousPanel.collected_on) : "";
    const clause =
      n.direction === "improving"
        ? `, but ${n.moved === "up" ? "rising" : "falling"} since ${when}`
        : n.direction === "worsening"
          ? `, and further out than on ${when}`
          : n.direction === "unchanged"
            ? `, unchanged since ${when}`
            : "";
    return {
      tone,
      eyebrow,
      metrics,
      // "Everything in range except X" only when something else WAS in range: a lone compared
      // result is the whole picture, so it is named plainly.
      headline:
        determinate.length === 1
          ? `${label(n.analyte)} is ${FLAG_PHRASE[n.current.flag]}${clause}.`
          : `Everything in range except ${label(n.analyte)} — ${FLAG_PHRASE[n.current.flag]}${clause}.`,
      detail: `${label(n.analyte)} is ${resultValue(n.current)} against a reference of ${referenceText(n.current)}${refSourceSuffix(n.current.ref_source)}${
        n.previous ? `, from ${resultValue(n.previous)} on ${when}` : ""
      }.${caveat} ${RANGE_CAVEAT}`,
    };
  }

  const panelIds = new Set(abnormal.map((n) => n.panel.id));
  const headline =
    panelIds.size === 1
      ? `${abnormal.length} results outside range on ${abnormal[0].panel.panel_name}.`
      : `${abnormal.length} results outside range across ${panelIds.size} panels.`;

  const counts = {
    improving: abnormal.filter((n) => n.direction === "improving").length,
    worsening: abnormal.filter((n) => n.direction === "worsening").length,
    unchanged: abnormal.filter((n) => n.direction === "unchanged").length,
  };
  const moves: string[] = [];
  if (counts.improving) moves.push(`${counts.improving} improving`);
  if (counts.worsening) moves.push(`${counts.worsening} further out than last time`);
  if (counts.unchanged) moves.push(`${counts.unchanged} unchanged`);
  // A null direction is no earlier result at all, a value that crossed to the other side of the
  // range both results share (`crossedRange`), or an earlier result that can't be compared (judged
  // against another range — `rangesDiffer` — or with nothing to measure a move by: no number on
  // one side, no range and a flag with no direction, or both values inside the range). Every
  // abnormal result lands in exactly one group, so with two or more the sentence is never empty.
  const unmoved = abnormal.filter((n) => n.direction == null);
  const noBaseline = unmoved.filter((n) => !n.previous).length;
  const crossed = unmoved.filter((n) => crossedRange(n.current, n.previous)).length;
  const notComparable = unmoved.length - noBaseline - crossed;
  if (crossed) moves.push(`${crossed} now on the other side of its range`);
  if (noBaseline) moves.push(`${noBaseline} with no earlier result to compare`);
  if (notComparable) moves.push(`${notComparable} not comparable with the earlier result`);

  return {
    tone,
    eyebrow,
    metrics,
    headline,
    detail: `Compared with each analyte's previous result: ${listOf(moves)}.${caveat} ${RANGE_CAVEAT}`,
  };
}

const DIRECTION_LABEL: Record<Exclude<Direction, null>, string> = {
  improving: "Improving",
  worsening: "Worsening",
  unchanged: "Unchanged",
};

const DIRECTION_CLASS: Record<Exclude<Direction, null>, string> = {
  improving: "text-sage",
  worsening: "text-clay",
  unchanged: "text-muted-foreground",
};

/** Movement since the previous result. The word is the message; the arrow (which tracks the raw
 *  value, not the interpretation) is decorative and hidden from assistive tech. */
function DirectionChip({ now }: { now: AnalyteNow }) {
  if (!now.direction) return null;
  const Icon = now.moved === "up" ? ArrowUp : now.moved === "down" ? ArrowDown : Minus;
  return (
    <span
      className={cn(
        "flex shrink-0 items-center gap-1 text-[11px] font-semibold",
        DIRECTION_CLASS[now.direction],
      )}
    >
      <Icon aria-hidden="true" className="size-3.5" />
      {DIRECTION_LABEL[now.direction]}
    </span>
  );
}

/**
 * What's out of range right now — one row per abnormal analyte, newest result first. Each row is
 * a real button that focuses that analyte in the existing trend chart below (the page owns the
 * focus; `LabTrendBox` keeps its own selector). Flags reuse `flagVariant`/`FLAG_LABEL`, the same
 * badge the panel tables render — one flag badge, not two.
 */
function AbnormalNowStrip({
  rows,
  label,
  focusedAnalyte,
  onFocus,
}: {
  rows: AnalyteNow[];
  label: (k: string) => string;
  focusedAnalyte: string | null;
  onFocus: (analyte: string) => void;
}) {
  useFormatPreferences();
  if (rows.length === 0) {
    return (
      <SectionCard label="All results in range">
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <CheckCircle2 aria-hidden="true" className="size-4 shrink-0 text-sage" />
          Every analyte's most recent result is inside its reference range.
        </p>
      </SectionCard>
    );
  }

  return (
    <SectionCard
      label="Out of range now"
      action={
        <span className="text-[12px] font-medium text-muted-foreground">
          Newest result per analyte
        </span>
      }
    >
      <DividedList>
        {rows.map((n) => (
          <ListRow
            key={n.analyte}
            onClick={() => onFocus(n.analyte)}
            className="rounded-md px-1 hover:bg-muted/60"
            leading={<Dot tone={isCritical(n.current.flag) ? "clay" : "ochre"} />}
            title={
              <>
                {label(n.analyte)}{" "}
                <span className="font-normal text-muted-foreground">
                  · {resultValue(n.current)}
                </span>
                <span className="sr-only"> — show in the trend chart</span>
              </>
            }
            subtitle={
              <>
                Reference {referenceText(n.current)}{refSourceSuffix(n.current.ref_source)} · {formatDate(n.panel.collected_on)}
                {n.previous
                  ? ` · was ${resultValue(n.previous)}`
                  : " · first result"}
              </>
            }
            trailing={
              <span className="flex shrink-0 items-center gap-2">
                {focusedAnalyte === n.analyte && (
                  <span className="rounded-full bg-accent px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-primary">
                    In chart
                  </span>
                )}
                <DirectionChip now={n} />
                <Badge variant={flagVariant(n.current.flag)}>{FLAG_LABEL[n.current.flag]}</Badge>
              </span>
            }
          />
        ))}
      </DividedList>
    </SectionCard>
  );
}

/**
 * Lab results for the person picked in the header switcher (like every other member-scoped
 * page — no per-page person picker). Opens with the verdict band + what's out of range now,
 * then the panel tables and the per-analyte trend explorer; the panel renderer and trend box
 * are the same components the person-page card uses.
 */
export function LabsPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const qc = useQueryClient();
  const familyId = activeUnit?.id ?? "";
  const [type, setType] = useState("");
  const [abnormalOnly, setAbnormalOnly] = useState(false);
  const [confirmPanel, setConfirmPanel] = useState<LabPanel | null>(null);
  const [editPanel, setEditPanel] = useState<LabPanel | null>(null);
  // Home's "Add a lab result" (`?do=add-lab`). The dialog waits for the person and the catalogue.
  const [addOpen, setAddOpen] = useState(false);
  useDoIntent("add-lab", () => setAddOpen(true));
  // Which analyte the strip has pushed into the trend chart. `seq` increments on every click so
  // re-clicking a row re-focuses it even after the user has changed the chart's own selector.
  const [focus, setFocus] = useState<{ analyte: string; seq: number } | null>(null);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });

  // Person comes from the global header switcher (via useMemberRoute); no per-page picker.
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember: memberId } = useMemberRoute({ basePath: "/labs", selfId });

  // The chart sits below the panels, so a strip click also brings it on screen.
  const trendRef = useRef<HTMLDivElement>(null);
  const focusKey = ["lab-trend", familyId, memberId, focus?.analyte];
  const trendReads = useIsFetching({ queryKey: focusKey, exact: true });
  const settledFocus = useRef(focus);
  useEffect(() => {
    if (!focus || settledFocus.current === focus) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    trendRef.current?.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    // A chart still loading is shorter than the drawn one: scroll once more when it is there.
    if ((qc.getQueryState(focusKey)?.status ?? "pending") !== "pending") settledFocus.current = focus;
  }, [focus, trendReads]);

  const catalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId],
    queryFn: ({ signal }) => api.getLabCatalog(familyId, signal),
    staleTime: 60 * 60_000,
    enabled: !!familyId,
  });
  const panelsKey = ["lab-panels", familyId, memberId];
  const readPanels = (page: Parameters<typeof api.listLabPanels>[2]) => api.listLabPanels(familyId, memberId, page);
  const panels = useFeatureQuery(["labs"], {
    queryKey: panelsKey,
    queryFn: ({ signal }) => historyWindow(readPanels, signal),
    // `memberId` resolves asynchronously from the members query. Gating on familyId alone
    // fired a FIRST, unscoped request that decrypted every panel of every person in the
    // unit (one crypto-boundary open + an audit row) and threw the result away.
    enabled: !!familyId && !!memberId,
  });
  // Home's "Open panel" names the panel (`?panel=<id>`): scrolled to and marked below.
  const linkedPanel = useLinkedItem("panel", !!panels.data);

  const analyteMap: Record<string, AnalyteCatalogEntry> = useMemo(
    () => Object.fromEntries((catalog.data?.analytes ?? []).map((a) => [a.key, a])),
    [catalog.data],
  );
  const analyteLabel = (key: string) => analyteMap[key]?.label ?? humanizeAnalyte(key);
  const panelTypeLabel = (key: string) =>
    catalog.data?.panels.find((p) => p.key === key)?.label ?? humanize(key);

  const del = useMutation({
    mutationFn: (id: string) => api.deleteLabPanel(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["lab-panels", familyId] });
      qc.invalidateQueries({ queryKey: ["lab-trend", familyId] });
      toast.success("Panel removed");
    },
    onError: () => toast.error("Could not remove panel."),
  });

  if (!activeUnit) return <LoadingScreen />;

  const person = members.data?.find((m) => m.id === memberId);

  const all = panels.data?.items ?? [];
  // The verdict summarises every panel: never from a prefix.
  const complete = panels.data?.complete ?? false;
  const observedTypes = [...new Set(all.map((p) => p.panel_type))];
  const shown = all
    .filter((p) => !type || p.panel_type === type)
    .filter((p) => !abnormalOnly || p.results.some((r) => isAbnormal(r.flag)))
    .sort((a, b) => (a.collected_on < b.collected_on ? 1 : -1));

  // Synthesis runs over ALL panels, not the filtered view: the verdict is what this person's
  // results say, not what the current filter shows.
  const nows = latestPerAnalyte(all);
  const verdict = buildLabVerdict(all, nows, analyteLabel);
  const abnormalNow = nows
    .filter((n) => isAbnormal(n.current.flag))
    .sort((a, b) => {
      const crit = Number(isCritical(b.current.flag)) - Number(isCritical(a.current.flag));
      if (crit !== 0) return crit;
      // Things still drifting outrank things already coming back.
      const rank = (d: Direction) => (d === "worsening" ? 0 : d === "improving" ? 2 : 1);
      const r = rank(a.direction) - rank(b.direction);
      if (r !== 0) return r;
      return analyteLabel(a.analyte).localeCompare(analyteLabel(b.analyte));
    });

  // Analytes present across this person's panels drive the trend explorer. A strip click moves
  // its analyte to the front and remounts the box (whose selector defaults to `present[0]`) —
  // one trend implementation, focused from here rather than a second chart.
  const present = [...new Set(all.flatMap((p) => p.results.map((r) => r.analyte)))];
  const focusedAnalyte = focus && present.includes(focus.analyte) ? focus.analyte : null;
  // With nothing focused the chart opens on `present[0]` — an arbitrary analyte, which meant a
  // page led by a CRITICAL potassium opened its chart on a normal glucose. Lead with the most
  // clinically salient series instead (the strip is already sorted that way).
  const salientFirst = abnormalNow.length > 0 ? abnormalNow[0].analyte : null;
  const lead = focusedAnalyte ?? salientFirst;
  const presentOrdered = lead ? [lead, ...present.filter((k) => k !== lead)] : present;

  return (
    <div className="">
      <PageHeader
        title="Lab results"
        actions={
          person && catalog.data ? (
            <WriteGate>
              <AddLabPanelDialog familyId={familyId} member={person} catalog={catalog.data} primary />
            </WriteGate>
          ) : undefined
        }
      />

      {/* The verdict + "out of range now" lead the page. Deliberately NOT rendered with zero
          panels — the BlurredPreview below is the first-run state and owns that moment; a band
          saying "nothing recorded yet" over it would be the same sentence twice.
          (`buildLabVerdict` still answers for the empty case, so it's total for any caller.) */}
      {all.length > 0 && !complete && <HistoryTotalsUnavailable className="mb-6 text-sm text-muted-foreground" />}
      {all.length > 0 && complete && (
        <div className="mb-6 space-y-4">
          <PageVerdict
            eyebrow={verdict.eyebrow}
            tone={verdict.tone}
            headline={verdict.headline}
            detail={verdict.detail}
            metrics={verdict.metrics}
          />
          <AbnormalNowStrip
            rows={abnormalNow}
            label={analyteLabel}
            focusedAnalyte={focusedAnalyte}
            onFocus={(analyte) => setFocus((f) => ({ analyte, seq: (f?.seq ?? 0) + 1 }))}
          />
        </div>
      )}

      {all.length > 0 && (
        <div className="mb-4 flex flex-wrap gap-2">
          <Select
            className={pillFilter(!!type)}
            value={type}
            onChange={(e) => setType(e.target.value)}
            aria-label="Filter by panel type"
          >
            <option value="">All panel types</option>
            {observedTypes.map((t) => (
              <option key={t} value={t}>
                {panelTypeLabel(t)}
              </option>
            ))}
          </Select>
          <button
            type="button"
            onClick={() => setAbnormalOnly((v) => !v)}
            aria-pressed={abnormalOnly}
            className={cn(
              "rounded-full px-3 py-1 text-xs font-semibold transition-colors",
              abnormalOnly
                ? "bg-accent text-primary"
                : "border border-border bg-card text-muted-foreground hover:bg-muted",
            )}
          >
            Abnormal only
          </button>
        </div>
      )}

      {panels.isLoading ? (
        <PageSkeleton kind="cards" rows={3} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<FlaskConical />}
          title="No test results yet"
          description="Record a panel — bloods like HbA1c, a lipid panel, or thyroid — and trend any analyte across test dates."
          sample="list"
          action={
            person && catalog.data ? (
              <WriteGate>
                <AddLabPanelDialog familyId={familyId} member={person} catalog={catalog.data} />
              </WriteGate>
            ) : undefined
          }
        />
      ) : (
        <div className="space-y-4">
          {shown.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground">
              No panels match these filters.
            </p>
          ) : (
            <div className="space-y-3">
              {shown.map((p) => (
                <div
                  key={p.id}
                  id={linkedItemDomId(p.id)}
                  aria-current={p.id === linkedPanel || undefined}
                  className={cn("rounded-md", p.id === linkedPanel && LINKED_ITEM_RING)}
                >
                  <PanelBlock
                    familyId={familyId}
                    panel={p}
                    analyteLabel={analyteLabel}
                    onDelete={() => setConfirmPanel(p)}
                    onEdit={() => setEditPanel(p)}
                  />
                </div>
              ))}
            </div>
          )}
          <HistoryContinuation queryKey={panelsKey} history={panels.data} read={readPanels} />

          {/* `LabTrendBox` renders the shared MeasurementChart for a single-point
              series (marker + a "1 result on <date>" caption) and shows a clear
              empty message when the selected analyte has no numeric readings —
              so this region is never a blank grey box. */}
          {present.length > 0 && (
            <div ref={trendRef}>
              <LabTrendBox
                key={focus ? `${focus.analyte}#${focus.seq}` : "trend"}
                familyId={familyId}
                memberId={memberId}
                present={presentOrdered}
                analyteLabel={analyteLabel}
              />
            </div>
          )}

          <MedicalDisclaimer>{LAB_DISCLAIMER}</MedicalDisclaimer>
        </div>
      )}

      {/* One dialog component serves create AND edit — `panel` switches it to PATCH. */}
      {person && catalog.data && addOpen && (
        <AddLabPanelDialog familyId={familyId} member={person} catalog={catalog.data} open onOpenChange={setAddOpen} />
      )}
      {person && catalog.data && editPanel && (
        <AddLabPanelDialog
          familyId={familyId}
          member={person}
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
    </div>
  );
}
