import { useQuery } from "@tanstack/react-query";
import { CalendarCheck2, Dumbbell, Moon, Pill, Printer, Sparkles, Zap } from "lucide-react";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { episodeKindLabel, episodesPerMonth } from "@/lib/episodes";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  activityLabel,
  formatDistance,
  sessionDistanceM,
  sessionDurationMinutes,
  sessionVolume,
} from "@/lib/workouts";
import { localDaysAgo } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";


/**
 * Year in review — a readable annual summary composed entirely client-side from
 * the existing decrypted lists + the shared twin math (workouts/episodes libs).
 * Print via the browser (the report stylesheet) to hand a copy to a clinician.
 */
export function YearReviewPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/year-review", selfId });

  const since = localDaysAgo(365);
  const workouts = useQuery({
    // workout-sessions has NO server default window — pass the review's own 12-month window.
    queryKey: ["workouts", familyId, activeMember, since],
    queryFn: ({ signal }) => historyWindow((page) => api.listWorkouts(familyId, activeMember, since, undefined, page), signal),
    enabled: !!familyId && !!activeMember,
  });
  const episodes = useQuery({
    queryKey: ["episodes", familyId, activeMember, "year", since],
    queryFn: ({ signal }) => historyWindow((page) => api.listEpisodes(familyId, { member_id: activeMember, start: since }, page), signal),
    enabled: !!familyId && !!activeMember,
  });
  const events = useQuery({
    queryKey: ["events", familyId, activeMember],
    queryFn: () => api.listEvents(familyId, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });
  const sleep = useQuery({
    queryKey: ["sleep", familyId, activeMember],
    queryFn: () => api.listSleep(familyId, activeMember),
    enabled: !!familyId && !!activeMember,
  });
  const assessments = useQuery({
    queryKey: ["assessments", familyId, activeMember],
    queryFn: () => api.listAssessments(familyId, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });
  const supplements = useQuery({
    queryKey: ["supplements", familyId, activeMember],
    queryFn: () => api.listSupplements(familyId, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });

  if (!activeUnit) return <LoadingScreen />;

  // Every list this page counts must have LANDED before it states a total. `isLoading`
  // covered four of the six — and a REJECTED query is not loading at all, so a failed read fell
  // through to `?? []` and the year was typeset as "0 Workouts · 0 Episodes · 0 Attended ·
  // 0 Nights logged · 0 Assessments" beside a Data quality page reporting 735 measurements.
  // TWIN: Android `yearReviewReadState` (ui/YearReviewScreen.kt), iOS YearReviewScreen.swift.
  const reads: {
    isError: boolean;
    isPending: boolean;
    isFetching: boolean;
    refetch: () => unknown;
  }[] = [workouts, episodes, events, sleep, assessments, supplements];
  // The roster is in the gate on web because it is what CHOOSES the person: with no member the
  // six reads are never issued, so a failed roster read could only ever produce a year of zeros.
  const unreadable = members.isError || reads.some((q) => q.isError);
  const person = members.data?.find((m) => m.id === activeMember);
  const description = person
    ? `The last 12 months of ${person.display_name}'s health data, summarised.`
    : "The last 12 months, summarised.";
  const frame = (body: ReactNode) => (
    <div>
      <PageHeader title="Year in review" description={description} />
      {body}
    </div>
  );

  if (unreadable)
    return frame(
      <>
        <p role="alert" className="text-sm text-muted-foreground">
          We can&apos;t summarise this year yet — some of it didn&apos;t load. Nothing has been
          lost.
        </p>
        <Button
          className="mt-3"
          disabled={members.isFetching || reads.some((q) => q.isFetching)}
          onClick={() => {
            if (members.isError) void members.refetch();
            for (const q of reads) if (q.isError) void q.refetch();
          }}
        >
          Try again
        </Button>
      </>,
    );
  if (members.isPending) return frame(<PageSkeleton kind="cards" rows={6} />);
  // Nobody to summarise: the six reads are never issued, so they would stay pending forever.
  if (!activeMember)
    return frame(<p className="text-sm text-muted-foreground">Add a person first.</p>);
  // A read that has not answered has told us nothing either, so it is pending, not empty.
  if (reads.some((q) => q.isPending)) return frame(<PageSkeleton kind="cards" rows={6} />);
  // A year collected only in part cannot be totalled.
  if (!workouts.data!.complete || !episodes.data!.complete) return frame(<HistoryTotalsUnavailable />);

  // --- Workouts (twin math from lib/workouts.ts) ------------------------------
  // `.data!` below the gate, not `?? []`: a future change to the gate becomes a type error rather
  // than a year of zeros.
  const yearWorkouts = workouts.data!.items.filter(
    (w) => w.performed_on >= since && w.status !== "planned",
  );
  const totalMinutes = Math.round(
    yearWorkouts.reduce((sum, w) => sum + sessionDurationMinutes(w), 0),
  );
  const totalVolume = Math.round(yearWorkouts.reduce((sum, w) => sum + sessionVolume(w), 0));
  const totalDistance = yearWorkouts.reduce((sum, w) => sum + sessionDistanceM(w), 0);
  const activityCounts = new Map<string, number>();
  for (const w of yearWorkouts) {
    const key = w.activity_type || "other";
    activityCounts.set(key, (activityCounts.get(key) ?? 0) + 1);
  }
  const topActivity = [...activityCounts.entries()].sort((a, b) => b[1] - a[1])[0];

  // --- Episodes ---------------------------------------------------------------
  const yearEpisodes = episodes.data!.items.filter((e) => e.started_at.slice(0, 10) >= since);
  const episodeKinds = new Map<string, number>();
  for (const e of yearEpisodes)
    episodeKinds.set(e.kind, (episodeKinds.get(e.kind) ?? 0) + 1);
  const topEpisode = [...episodeKinds.entries()].sort((a, b) => b[1] - a[1])[0];
  const monthly = episodesPerMonth(yearEpisodes, 12);
  const firstHalf = monthly.slice(0, 6).reduce((s, m) => s + m.count, 0);
  const secondHalf = monthly.slice(6).reduce((s, m) => s + m.count, 0);

  // --- Appointments / screenings ----------------------------------------------
  const yearEvents = events.data!.filter((e) => e.scheduled_for >= since);
  const attended = yearEvents.filter((e) => e.status === "completed").length;
  const missed = yearEvents.filter((e) => e.status === "missed").length;

  // --- Sleep / supplements ------------------------------------------------------
  const nightsLogged = sleep.data!.filter((e) => e.night_of >= since).length;
  const activeSupps = supplements.data!.filter((s) => s.active);
  const adherences = activeSupps
    .map((s) => s.adherence_30d)
    .filter((a): a is number => a != null);
  const avgAdherence = adherences.length
    ? Math.round((adherences.reduce((s, a) => s + a, 0) / adherences.length) * 100)
    : null;
  const yearAssessments = assessments.data!.filter((a) => a.taken_on >= since).length;

  const highlights: string[] = [];
  if (yearWorkouts.length > 0) {
    highlights.push(
      `${yearWorkouts.length} workouts — ${totalMinutes.toLocaleString()} minutes${
        topActivity ? `, mostly ${activityLabel(topActivity[0]).toLowerCase()}` : ""
      }.`,
    );
    if (totalVolume > 0)
      highlights.push(`${totalVolume.toLocaleString()} kg total volume lifted.`);
    if (totalDistance > 0) highlights.push(`${formatDistance(totalDistance)} covered.`);
  }
  if (yearEpisodes.length > 0 && topEpisode) {
    const trend =
      firstHalf > 0 && secondHalf < firstHalf
        ? " — trending down in the last six months"
        : firstHalf > 0 && secondHalf > firstHalf
          ? " — trending up in the last six months"
          : "";
    highlights.push(
      `${yearEpisodes.length} episodes logged, most often ${episodeKindLabel(topEpisode[0]).toLowerCase()}${trend}.`,
    );
  }
  if (attended > 0)
    highlights.push(
      `${attended} appointment${attended === 1 ? "" : "s"} attended${missed ? ` (${missed} missed)` : ""}.`,
    );
  if (avgAdherence !== null)
    highlights.push(`${avgAdherence}% average adherence across the current regimen.`);
  if (nightsLogged > 0) highlights.push(`${nightsLogged} nights of sleep tracked.`);
  if (yearAssessments > 0)
    highlights.push(`${yearAssessments} questionnaire${yearAssessments === 1 ? "" : "s"} taken.`);

  return (
    <div className="">
      <PageHeader
        title="Year in review"
        description={description}
        actions={
          <Button variant="outline" onClick={() => window.print()}>
            <Printer /> Print
          </Button>
        }
      />

      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Tile icon={<Dumbbell />} label="Workouts" value={`${yearWorkouts.length}`} />
          <Tile icon={<Zap />} label="Episodes" value={`${yearEpisodes.length}`} />
          <Tile icon={<CalendarCheck2 />} label="Attended" value={`${attended}`} />
          <Tile icon={<Moon />} label="Nights logged" value={`${nightsLogged}`} />
          <Tile
            icon={<Pill />}
            label="Adherence"
            value={avgAdherence === null ? "—" : `${avgAdherence}%`}
          />
          <Tile icon={<Sparkles />} label="Assessments" value={`${yearAssessments}`} />
        </div>

        <SectionCard label="Highlights">
          {highlights.length === 0 ? (
            <p className="py-3 text-sm text-muted-foreground">
              Not enough logged in the last year to summarise yet — workouts, episodes,
              appointments, sleep and supplements all feed this page.
            </p>
          ) : (
            <ul className="list-disc space-y-1.5 py-2 pl-5 text-sm text-ink-1">
              {highlights.map((h) => (
                <li key={h}>{h}</li>
              ))}
            </ul>
          )}
        </SectionCard>

        <p className="text-xs text-muted-foreground">
          Composed on your device from your decrypted records — nothing is precomputed or stored.
          Use Print to hand a copy to a clinician.
        </p>
      </div>
    </div>
  );
}

function Tile({ icon, label, value }: { icon: ReactNode; label: string; value: string }) {
  return (
    <div className="rounded-xl border border-border bg-card px-3 py-2.5">
      <div className="flex items-center gap-1.5 text-muted-foreground [&_svg]:size-3.5">
        {icon}
        <p className="text-[11px] font-semibold uppercase tracking-wide">{label}</p>
      </div>
      <p className="mt-0.5 text-lg font-semibold text-ink-1">{value}</p>
    </div>
  );
}
