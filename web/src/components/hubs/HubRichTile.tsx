import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CarbsTrendCard } from "@/components/CarbsTrendCard";
import { useGlucoseSummary } from "@/components/GlucoseAnalyticsCard";
import { GlucoseAnalyticsBody } from "@/components/GlucoseAnalyticsView";
import { GLUCOSE_DISPLAY_UNIT } from "@/components/glucoseSummary";
import { InsulinChart, insulinSeries } from "@/components/InsulinChart";
import { LabTrendBox } from "@/components/LabResultsCard";
import { StandTestPanel } from "@/components/StandTestPanel";
import { TriggersPanel } from "@/components/TriggersPanel";
import {
  AssessmentsListView,
  DocumentsListView,
  EpisodesListView,
  MedicationsListView,
  ScreeningListView,
} from "@/components/hubs/RichTileViews";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { PrivateOmittedLine } from "@/components/PrivateOmittedLine";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import type { HubTile as HubTileConfig, TileKind } from "@/lib/hubTypes";
import { hubWindowToSel } from "@/lib/hubEditor";
import { rangeFetchBounds } from "@/lib/timeRange";
import { accountDisplayUnit } from "@/lib/schedule";
import { SCREENING_EVENTS_START, screeningPlan, SCREENINGS } from "@/lib/screening";
import type { TimeRangeSel } from "@/lib/timeRange";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";

/** Feature flag gating each kind in-app (the same keys web's nav uses). A tile whose feature
 *  is off is not rendered at all — an operator-disabled feature must look absent.
 *  TWIN: Android/iOS HubState.tileKindAvailable (analysis remains readable without builder). */
export const TILE_KIND_FLAG: Partial<Record<TileKind, string>> = {
  triggers: "trigger_finder",
  stand_test: "trigger_finder",
  carbs: "nutrition",
  lab_trend: "labs",
  episodes: "episodes",
  assessment: "assessments",
  medications: "medications",
  screening: "screening",
  mood: "journal",
  sleep: "sleep",
  documents: "documents",
};

export function tileKindFlag(kind: TileKind): string | null {
  return TILE_KIND_FLAG[kind] ?? null;
}

const IN_APP_KINDS = new Set<TileKind>([
  "glucose",
  "insulin",
  "carbs",
  "triggers",
  "stand_test",
  "episodes",
  "assessment",
  "documents",
  "screening",
  "medications",
  "lab_trend",
]);

const loading = (
  <div className="flex justify-center py-6">
    <Spinner className="size-5" />
  </div>
);
const note = (text: string) => <p className="py-4 text-sm text-muted-foreground">{text}</p>;
const more = (to: string, label: string) => (
  <Link to={to} className="mt-2 inline-block text-sm text-primary underline">
    {label}
  </Link>
);

interface Ctx {
  familyId: string;
  member: Member;
  recordId: string | null;
  range: TimeRangeSel;
}

function GlucoseTile({ familyId, member, range }: Ctx) {
  const g = useGlucoseSummary(familyId, member.id, range);
  if (g.isLoading) return loading;
  if (g.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void g.refetch()} />;
  if (!g.hasGlucose) return note("No glucose readings recorded yet.");
  // The account's Measurements-page unit (mg/dL for a US account), as GlucoseAnalyticsCard.
  return <GlucoseAnalyticsBody summaryState={g.state} displayUnit={accountDisplayUnit("blood_glucose") ?? GLUCOSE_DISPLAY_UNIT} />;
}

function InsulinTile({ familyId, member, range }: Ctx) {
  const bounds = rangeFetchBounds(range);
  const doses = useQuery({
    queryKey: ["doses", familyId, member.id, "hub", bounds.start, bounds.end ?? ""],
    queryFn: () => api.listDoses(familyId, { member_id: member.id, ...bounds }),
    enabled: !!familyId,
  });
  if (doses.isLoading) return loading;
  if (doses.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void doses.refetch()} />;
  const all = doses.data ?? [];
  return insulinSeries(all).length >= 2 ? <InsulinChart doses={all} /> : note("Not enough insulin doses logged to chart.");
}

function EpisodesTile({ familyId, member, tile, range }: Ctx & { tile: HubTileConfig }) {
  const bounds = rangeFetchBounds(range);
  const q = useQuery({
    queryKey: ["episodes", familyId, member.id, "hub", bounds.start, bounds.end ?? ""],
    queryFn: ({ signal }) => historyWindow((page) => api.listEpisodes(familyId, { member_id: member.id, ...bounds }, page), signal),
    select: (history) => history.items,
    enabled: !!familyId,
  });
  if (q.isLoading) return loading;
  if (q.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void q.refetch()} />;
  const kinds = tile.kind === "episodes" ? tile.kinds : [];
  return (
    <>
      <EpisodesListView episodes={q.data ?? []} kinds={kinds} />
      {more(`/episodes/${member.id}`, "All episodes")}
    </>
  );
}

function AssessmentTile({ familyId, member, tile, range }: Ctx & { tile: HubTileConfig }) {
  const q = useQuery({
    queryKey: ["assessments", familyId, member.id],
    queryFn: () => api.listAssessments(familyId, { member_id: member.id }),
    enabled: !!familyId,
  });
  if (q.isLoading) return loading;
  if (q.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void q.refetch()} />;
  const bounds = rangeFetchBounds(range);
  const key = tile.kind === "assessment" ? tile.questionnaire_key : undefined;
  return (
    <>
      <AssessmentsListView assessments={(q.data ?? []).filter((a) => a.taken_on >= bounds.start && a.taken_on <= (bounds.end ?? today()))} questionnaireKey={key} />
      {more(`/assessments/${member.id}`, "Open assessments")}
    </>
  );
}

function DocumentsTile({ familyId, member, recordId }: Ctx) {
  const navigate = useNavigate();
  const q = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { memberId: member.id }],
    queryFn: ({ signal }) => api.listDocuments(familyId, { member_id: member.id }, signal),
    enabled: !!familyId && !!recordId,
  });
  if (!recordId) return note("Link this hub to a condition to show the documents filed under it.");
  if (q.isLoading) return loading;
  if (q.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void q.refetch()} />;
  const linked = (q.data ?? []).filter((d) => d.linked_record_ids.includes(recordId));
  return (
    <>
      <DocumentsListView documents={linked} onOpen={(id) => navigate(`/documents/${id}`)} />
      <PrivateOmittedLine resources={["documents"]} memberId={member.id} />
    </>
  );
}

function ScreeningTile({ familyId, member, tile }: Ctx & { tile: HubTileConfig }) {
  const q = useQuery({
    queryKey: ["events", familyId, member.id, "screening"],
    queryFn: () => api.listEvents(familyId, { member_id: member.id, start: SCREENING_EVENTS_START }),
    enabled: !!familyId,
  });
  if (q.isLoading) return loading;
  if (q.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void q.refetch()} />;
  const keys = tile.kind === "screening" ? tile.keys ?? [] : [];
  const defs = SCREENINGS.filter((d) => keys.includes(d.key));
  return (
    <>
      <ScreeningListView statuses={screeningPlan(member, q.data ?? [], [], today(), defs)} deceased={member.is_deceased} />
      <PrivateOmittedLine resources={["events"]} memberId={member.id} />
      {more(`/screening/${member.id}`, "Open screening")}
    </>
  );
}

function MedicationsTile({ familyId, member, tile }: Ctx & { tile: HubTileConfig }) {
  const q = useQuery({
    queryKey: ["supplements", familyId, member.id, "medication"],
    queryFn: () => api.listSupplements(familyId, { member_id: member.id, kind: "medication" }),
    enabled: !!familyId,
  });
  if (q.isLoading) return loading;
  if (q.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void q.refetch()} />;
  // A hub lists the medications it was built around; an empty pick = every active one.
  const picked = tile.kind === "medications" ? tile.supplement_ids ?? [] : [];
  const items = (q.data ?? []).filter(
    (s) => s.active && !s.course_complete && (picked.length === 0 || picked.includes(s.id)),
  );
  return (
    <>
      <MedicationsListView items={items} />
      <PrivateOmittedLine resources={["supplements"]} memberId={member.id} />
      {more(`/medications/${member.id}`, "Open medications")}
    </>
  );
}

function LabTrendTile({ familyId, member, tile, range }: Ctx & { tile: HubTileConfig }) {
  const catalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId],
    queryFn: ({ signal }) => api.getLabCatalog(familyId, signal),
    enabled: !!familyId,
    staleTime: 60 * 60_000,
  });
  const analyte = tile.kind === "lab_trend" ? tile.analyte : "";
  const label = (k: string) => catalog.data?.analytes.find((a) => a.key === k)?.label ?? k;
  return <LabTrendBox familyId={familyId} memberId={member.id} present={[analyte]} range={range} analyteLabel={label} />;
}

/** The live, self-fetching body for a rich-panel tile (resolver status `client`). */
export function HubRichTile(props: Ctx & { tile: HubTileConfig }) {
  const { tile, familyId, member, recordId } = props;
  switch (tile.kind) {
    case "glucose":
      return <GlucoseTile {...props} />;
    case "insulin":
      return <InsulinTile {...props} />;
    case "carbs":
      return <CarbsTrendCard familyId={familyId} member={member} range={props.range} framed={false} />;
    case "triggers":
      return <>{note("Trigger analysis uses the last 180 days; the selected hub window does not apply.")}<TriggersPanel familyId={familyId} member={member} packKey={tile.pack} recordId={recordId} framed={false} /></>;
    case "stand_test":
      return <>{note("Stand-test summary uses all recorded tests; the selected hub window does not apply.")}<StandTestPanel familyId={familyId} member={member} framed={false} /></>;
    case "episodes":
      return <EpisodesTile {...props} />;
    case "assessment":
      return <AssessmentTile {...props} />;
    case "documents":
      return <DocumentsTile {...props} />;
    case "screening":
      return <ScreeningTile {...props} />;
    case "medications":
      return <MedicationsTile {...props} />;
    case "lab_trend":
      return <LabTrendTile {...props} />;
    default:
      return null;
  }
}

export function makeInApp(ctx: Ctx): (tile: HubTileConfig) => ReactNode | undefined {
  return (tile) => (IN_APP_KINDS.has(tile.kind) ? <HubRichTile {...ctx} range={tile.window ? hubWindowToSel(tile.window) : ctx.range} tile={tile} /> : undefined);
}
