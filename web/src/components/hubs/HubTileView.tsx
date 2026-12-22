import { useCallback, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { CarbsTrendChart } from "@/components/CarbsTrendChart";
import { GlucoseAnalyticsBody } from "@/components/GlucoseAnalyticsView";
import { InsulinChart, insulinSeries } from "@/components/InsulinChart";
import { OrthostaticSummaryView } from "@/components/OrthostaticSummaryView";
import { TRIGGER_FALLBACK_DISCLAIMER, TriggerFindings } from "@/components/TriggerFindings";
import { CompareBars } from "@/components/hubs/CompareBars";
import { FoodNutrientReference } from "@/components/FoodNutrientReference";
import {
  AdherenceTileBody,
  AppointmentsTileBody,
  LabTrendTileBody,
  MoodTileBody,
  NoteTileBody,
  SeriesChartBody,
  SleepTileBody,
} from "@/components/hubs/GlanceTileBodies";
import { HubTileFrame } from "@/components/hubs/HubTileFrame";
import { OverlayChart } from "@/components/hubs/OverlayChart";
import {
  AssessmentsListView,
  DocumentsListView,
  EpisodesListView,
  MedicationsListView,
  ScreeningListView,
  type ScreeningSubject,
} from "@/components/hubs/RichTileViews";
import { ScatterChart } from "@/components/hubs/ScatterChart";
import { StatTile } from "@/components/hubs/StatTile";
import { DividedList, ListRow } from "@/components/ui/section";
import { resolvedWindowDates, resultWindowMs, tileHeading } from "@/lib/hubChart";
import { HubCopy, tileDescription, tilePresentationState, tileStatusMessage, type HubTilePresentation } from "@/lib/hubs";
import type { HubTile as HubTileConfig, TileResult } from "@/lib/hubTypes";
import { egressSummaryState } from "@/lib/measurementSummary";
import { RAW_TIR_DAYS } from "@/lib/rollup";
import { screeningPlan, SCREENINGS } from "@/lib/screening";
import { REMINDER_EVENT_TYPES } from "@/lib/schedule";
import { adherenceOver, regimenDay, rowSchedule } from "@/lib/supplements";
import type { CalendarEvent } from "@/lib/types";
import { formatDate, formatDateTime, today } from "@/lib/utils";

const DAY_MS = 86_400_000;

export interface HubTileProps {
  tile: HubTileConfig;
  result: TileResult | null | undefined;
  loading?: boolean;
  /** Resolver failure, including a failed refresh with a safe same-scope cached result. */
  failed?: boolean;
  memberId: string;
  /** Undefined on old public shares, which carry no condition identity; null is known absent. */
  recordId?: string | null;
  numberLocale?: string;
  /** The resolver's HubData.tz (also used when rendering a shared or offline report). */
  timeZone?: string;
  /** Age/sex for screening plans in static modes (share: the report profile; viewer: the member). */
  subject?: ScreeningSubject | null;
  /** Static archives retain the export date instead of ageing with the reader's clock. */
  asOfDate?: string;
  /** `HubDataOut.generated_at`: when the results were read, so a frozen hub (archive, share,
   *  print) never re-judges a dose that was still due then. Unset = now. */
  generatedAt?: string;
  /** The unit the glucose summary (canonical, like every SeriesSummaryOut) is SHOWN in: the
   *  viewer passes the exporting account's (its Measurements section's unit); share and print
   *  leave it unset — canonical, like the report. Every other measurement tile arrives already
   *  in the account's unit from the resolver (app/services/hubs/display.py). */
  glucoseUnit?: string;
  /** App-only: the self-fetching component for rich kinds; `undefined` = render from `result`. */
  inApp?: (tile: HubTileConfig, onPresentation?: (state: HubTilePresentation) => void, resolvedWindow?: TileResult["window"]) => ReactNode | undefined;
  onPresentation?: (state: HubTilePresentation) => void;
  actions?: ReactNode;
}

/** Unknown payloads are not empty reads. Match each body's filters, including numeric zero. */
function staticContent(tile: HubTileConfig, result: TileResult, subject?: ScreeningSubject | null): boolean | null {
  switch (tile.kind) {
    case "stat": return result.stat ? result.stat.value != null : null;
    case "chart": return result.series ? !!result.series.series[0]?.points.some((p) => p.v != null) : null;
    case "overlay": return result.series ? result.series.series.some((s) => s.points.some((p) => p.v != null)) : null;
    case "lab_trend": return result.series || result.lab_results
      ? !!result.series?.series[0]?.points.some((p) => p.v != null) || !!result.lab_results?.length || result.series?.series.some((s) => (s.excluded ?? 0) > 0) === true : null;
    case "correlation": return result.correlation ? true : null;
    case "compare": return result.compare ? true : null;
    case "sleep": return result.sleep_entries ? result.sleep_entries.length > 0 : null;
    case "mood": return result.mood_points ? result.mood_points.some((p) => typeof p.mood === "number") : null;
    case "appointments": return result.events ? result.events.some((e) => !(REMINDER_EVENT_TYPES as string[]).includes(e.event_type)) : null;
    case "adherence": return result.supplements && result.intakes ? result.supplements.length > 0 : null;
    case "note": return !!tile.text.trim();
    case "glucose": return result.glucose_summary ? result.glucose_summary.n > 0 : null;
    case "insulin": return result.doses ? result.doses.some((d) => d.kind === "insulin") : null;
    case "carbs": return result.carb_days ? result.carb_days.length > 0 : null;
    case "triggers": return result.trigger_analysis ? true : null;
    case "stand_test": return result.orthostatic ? result.orthostatic.count > 0 : null;
    case "episodes": return result.episodes ? result.episodes.some((e) => !tile.kinds?.length || tile.kinds.includes(e.kind)) : null;
    case "assessment": return result.assessments ? result.assessments.some((a) => !tile.questionnaire_key || a.questionnaire_key === tile.questionnaire_key) : null;
    case "documents": return result.documents ? result.documents.length > 0 : null;
    case "screening": return subject && result.events && tile.keys?.length && (subject.is_deceased || ((subject.birth_date || subject.birth_year) && subject.sex))
      ? true : null;
    case "medications": return result.supplements ? result.supplements.length > 0 : null;
  }
}

function staticPresentation(tile: HubTileConfig, result: TileResult, content: boolean | null, timeZone: string, asOf: Date): HubTilePresentation {
  // resolve_adherence returns empty arrays with status=empty when no schedule exists.
  // TWIN: Android/iOS HubState.tileFrameMessage lets that payload reach HubAdherenceBody.
  if (result.status === "ok" || result.status === "client" || (tile.kind === "adherence" && result.status === "empty")) {
    // A static view cannot wait for a client fetch. Missing data in an old archive is unavailable.
    if (content == null) return "unavailable";
    if (tile.kind === "lab_trend" && content && !result.series?.series[0]?.points.some((p) => p.v != null)) return "unavailable";
    if (tile.kind === "triggers" && result.trigger_analysis?.status !== "ready") return "unavailable";
    if (tile.kind === "compare" && !result.compare?.rows.some((r) => !r.withheld && (r.a != null || r.b != null))) return "unavailable";
    if (tile.kind === "glucose" && (result.glucose_summary?.mixed_units || (resultWindowMs(result).endMs - resultWindowMs(result).startMs) / DAY_MS > RAW_TIR_DAYS)) return "unavailable";
    if (tile.kind === "adherence") {
      const dates = resolvedWindowDates(result.window, timeZone);
      const measurable = result.supplements?.some((s) => {
        const schedule = rowSchedule(s, dates.end);
        return adherenceOver(schedule, s, result.intakes!.filter((i) => i.supplement_id === s.id).map((i) => i.taken_on),
          dates.start, dates.end, regimenDay(schedule, timeZone, asOf)) != null;
      });
      if (!measurable) return "unavailable";
    }
  }
  return tilePresentationState(result.status, false, false, content);
}

function emptyCopy(tile: HubTileConfig): string {
  switch (tile.kind) {
    case "insulin": return HubCopy.noInsulin;
    case "carbs": return HubCopy.noCarbs;
    case "lab_trend": return HubCopy.noLabs;
    case "documents": return HubCopy.noDocuments;
    default: return tileStatusMessage("empty", null, null)!;
  }
}

function Body({ tile, result, memberId, subject, timeZone, asOf, asOfDate, numberLocale, glucoseUnit }: { tile: HubTileConfig; result: TileResult; memberId: string; subject?: ScreeningSubject | null; timeZone: string; asOf: Date; asOfDate: string; numberLocale?: string; glucoseUnit?: string }) {
  useFormatPreferences();
  const title = tileHeading(tile, result);
  const description = tileDescription(tile.kind, title, result, tile.kind === "stat" ? tile.ref : undefined, numberLocale);
  const { startMs, endMs } = resultWindowMs(result);
  const nothing = (text = "No data in this window yet.") => <p className="py-4 text-sm text-muted-foreground">{text}</p>;
  switch (tile.kind) {
    case "stat":
      return result.stat?.value != null ? (
        <>
          <StatTile data={result.stat} seriesRef={tile.ref} description={description} numberLocale={numberLocale} />
          {tile.ref?.domain === "nutrition" && (
            <FoodNutrientReference identityKey={`${memberId}:${tile.id}`} meta={result.stat.nutrient_interpretation} subject={subject} />
          )}
        </>
      ) : nothing();
    case "chart":
      return <SeriesChartBody result={result} memberId={memberId} numberLocale={numberLocale} />;
    case "overlay":
      return result.series?.series.some((s) => s.points.some((p) => p.v != null)) ? (
        <>
          <OverlayChart data={result.series} windowStartMs={startMs} windowEndMs={endMs} description={description} />
          {result.series.series.filter((s) => s.ref?.domain === "nutrition").map((s) => (
            <FoodNutrientReference key={s.ref.key} identityKey={`${memberId}:${tile.id}:${s.ref.key}`}
              meta={s.nutrient_interpretation} subject={subject} />
          ))}
        </>
      ) : (
        nothing()
      );
    case "correlation":
      return result.correlation ? <ScatterChart data={result.correlation} description={description} /> : nothing();
    case "compare":
      return result.compare ? <CompareBars data={result.compare} description={description} timeZone={timeZone} numberLocale={numberLocale} /> : nothing();
    case "sleep":
      return <SleepTileBody entries={result.sleep_entries!} />;
    case "mood":
      return <MoodTileBody points={result.mood_points!} />;
    case "adherence": {
      const dates = resolvedWindowDates(result.window, timeZone);
      return (
        <AdherenceTileBody
          supplements={result.supplements!}
          intakes={result.intakes!}
          windowStart={dates.start}
          windowEnd={dates.end}
          timeZone={timeZone}
          asOf={asOf}
        />
      );
    }
    case "lab_trend":
      return <LabTrendTileBody result={result} memberId={memberId} numberLocale={numberLocale} />;
    case "appointments":
      return <AppointmentsTileBody events={result.events!} />;
    case "note":
      return tile.text.trim() ? <NoteTileBody text={tile.text} /> : nothing();
    case "glucose":
      return <GlucoseAnalyticsBody summaryState={egressSummaryState(result.glucose_summary)} displayUnit={glucoseUnit} />;
    case "insulin": {
      const doses = result.doses!.filter((d) => d.kind === "insulin");
      if (!doses.length) return nothing(HubCopy.noInsulin);
      return insulinSeries(doses).length >= 2 ? <InsulinChart doses={doses} /> : (
        <DividedList>{doses.map((d) => <ListRow key={d.id}
          title={d.amount != null ? `${d.amount} ${d.unit ?? "units"}` : d.name}
          subtitle={formatDateTime(d.taken_at)} />)}</DividedList>
      );
    }
    case "carbs": {
      const days = result.carb_days!;
      return days.length >= 2 ? (
        <CarbsTrendChart days={days} memberId={memberId} caption="Daily carbs (g)" />
      ) : (
        days.length ? <DividedList>{days.map((d) => <ListRow key={d.day} title={`${d.carbs_g} g`} subtitle={formatDate(d.day)} />)}</DividedList> : nothing(HubCopy.noCarbs)
      );
    }
    case "triggers":
      return <TriggerFindings analysis={result.trigger_analysis} disclaimer={TRIGGER_FALLBACK_DISCLAIMER} />;
    case "stand_test":
      return <OrthostaticSummaryView summary={result.orthostatic} memberId={memberId} emptyText="No stand tests in this window." />;
    case "episodes":
      return <EpisodesListView episodes={result.episodes!} kinds={tile.kinds} />;
    case "assessment":
      return <AssessmentsListView assessments={result.assessments!} questionnaireKey={tile.questionnaire_key} />;
    case "documents":
      return <DocumentsListView documents={result.documents!} />;
    case "screening": {
      if (!subject) return nothing("Screening needs the person's age and sex, which this view doesn't include.");
      const defs = SCREENINGS.filter((d) => (tile.keys ?? []).includes(d.key));
      const events = result.events as unknown as CalendarEvent[];
      return <ScreeningListView statuses={screeningPlan(subject, events, [], asOfDate, defs)} deceased={subject.is_deceased} />;
    }
    case "medications":
      return <MedicationsListView items={result.supplements!} />;
    default:
      return nothing();
  }
}

/**
 * The ONE tile: kind → renderer. PURE — the app passes `inApp` so rich kinds use
 * their live components (the resolver answers them `client`); the share page, print route and
 * viewer render every kind from `result`.
 */
export function HubTileView(props: HubTileProps) {
  const { tile, result, memberId, timeZone, recordId } = props;
  const allowed = result && ["ok", "client", "empty"].includes(result.status);
  return <PresentedTile key={JSON.stringify([memberId, recordId, tile.id, tile.window, result?.window, timeZone, allowed])} {...props} />;
}

function PresentedTile({ tile, result, loading = false, failed = false, memberId, recordId, subject, timeZone = "UTC", asOfDate = today(), generatedAt, inApp, actions, numberLocale, glucoseUnit, onPresentation }: HubTileProps) {
  const [liveState, setLiveState] = useState<HubTilePresentation>("loading");
  const active = useRef(true);
  const asOf = useMemo(() => (generatedAt ? new Date(generatedAt) : new Date()), [generatedAt]);
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const report = useCallback((state: HubTilePresentation) => {
    if (active.current) setLiveState(state);
  }, []);
  const allowed = result && ["ok", "client", "empty"].includes(result.status);
  const needsCondition = allowed && tile.kind === "documents" && recordId === null;
  const live = allowed && !needsCondition ? inApp?.(tile, report, result.window) : undefined;
  const content = allowed ? staticContent(tile, result, subject) : null;
  const presentation = result?.status === "forbidden" ? "unavailable" : failed ? "error" : needsCondition ? "unavailable" : live !== undefined ? liveState : result
    ? staticPresentation(tile, result, content, timeZone, asOf)
    : tilePresentationState(null, loading, false, null);
  useLayoutEffect(() => { onPresentation?.(presentation); }, [onPresentation, presentation]);
  const title = tileHeading(tile, allowed ? result : null);
  return (
    <HubTileFrame title={title} presentation={presentation} result={!allowed && presentation !== "error" ? result : undefined}
      loading={presentation === "loading" && live === undefined} ownWindow={!!tile.window} actions={actions}>
      {failed && presentation === "error" && <p role="alert" className="py-4 text-sm text-muted-foreground">{HubCopy.tileReadError}</p>}
      {needsCondition ? <p className="py-4 text-sm text-muted-foreground">{HubCopy.documentNeedsCondition}</p> : live !== undefined ? live : failed && (content !== true || result?.status === "empty") ? null : result?.status === "empty" && tile.kind !== "adherence" ? (
        <p className="py-4 text-sm text-muted-foreground">{emptyCopy(tile)}</p>
      ) : allowed && content != null ? (
        <Body tile={tile} result={result} memberId={memberId} subject={subject} timeZone={timeZone} asOf={asOf} asOfDate={asOfDate} numberLocale={numberLocale} glucoseUnit={glucoseUnit} />
      ) : !loading && !failed ? (
        <p className="py-4 text-sm text-muted-foreground">{tile.kind === "screening" && allowed
          ? "Screening needs the person's age, sex and selected checks." : tileStatusMessage("unavailable", null, null)}</p>
      ) : null}
    </HubTileFrame>
  );
}
