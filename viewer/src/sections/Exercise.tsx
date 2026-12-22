import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Exercise — one hub, five views, exactly the split the app's nav makes.
 *
 * `activityView` (`@/lib/workouts`) routes every session to exactly ONE sub-page, so a run
 * appears under Cardio and a bench session under Strength — the same mapping the app and
 * Android use, imported rather than re-derived. Every number on these pages comes from that
 * module too: `sessionVolume`, `exercisePRs`, `cardioPRs`, `activityBreakdown`,
 * `trainingDays`/`workoutStreak`, `acwr`, and the `formatDistance`/`formatPace`/
 * `formatDuration` formatters. Web's own `OneRepMaxBoard` and `LoadGauge` render two of them.
 *
 * **Everything is anchored on the export date.** `workoutStreak` and `acwr` both take "today"
 * as a parameter and both are fed `manifest.created_at`: a streak counted against the reader's
 * clock is zero the day after the export, and an acute:chronic ratio would read as "no
 * training" forever. Anchored on the export, both say what the app said.
 *
 * **Two things the app shows that an archive cannot.**
 *
 * * *The muscle heat map.* `setsByMuscle` credits a set to a muscle through the EXERCISE
 *   CATALOG (`primary_muscles`/`secondary_muscles`), a server-side reference table that no
 *   archive carries — so every set would be silently skipped and `MuscleBodyMap` would draw
 *   an untrained body over a hard training week. Hard sets are listed per exercise instead,
 *   which is the same information without the false picture.
 * * *The route map.* A workout's GPS track is deliberately left out of the shards (it is the
 *   single biggest payload in an archive — `_adapt_workouts` sets `route: null`), so there
 *   are no points to draw. The Tier-0 route SUMMARY does ride along, so Cardio shows real
 *   distance, elevation, moving time and pace, and points at `data/workouts.json` for the
 *   track itself.
 */
import { ActivityProvenance } from "~/components/ActivityProvenance";
import { LoadGauge } from "@/components/exercise/LoadGauge";
import { OneRepMaxBoard } from "@/components/exercise/OneRepMaxBoard";
import { StatCard } from "@/components/StatCard";
import {
  acwr,
  acwrLabel,
  activityBreakdown,
  activityLabel,
  activityView,
  cardioPRs,
  countedSetCount,
  exerciseNames,
  exercisePRs,
  formatDistance,
  formatDuration,
  formatPaceIn,
  isCountedSet,
  kgToDisplay,
  movingTimeLabel,
  sessionDistanceM,
  sessionDurationSeconds,
  sessionElapsedSeconds,
  sessionVolume,
  trainingDays,
  weightUnitLabel,
  workoutStreak,
  type ExerciseView,
  type UnitSystem,
} from "@/lib/workouts";
import type { WorkoutSession } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Dumbbell } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { toWorkoutSession } from "~/data/datasets";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import type { DatasetStatus } from "~/data/store";
import { useUnitSystem } from "~/shell/units";

/** The app defaults to metric when an account states no preference; so does the archive. */
function systemOf(value: "metric" | "imperial" | null): UnitSystem {
  return value === "imperial" ? "imperial" : "metric";
}

/**
 * The sessions one view draws, newest first, plus the two things every view needs: the export
 * date to anchor "now" on, and the unit system to render weights in.
 */
function useExercise(view: ExerciseView) {
  const boot = useBoot();
  const { memberId } = useMemberScope();
  // Returned so every view can scope its own extra datasets to the same person.
  const { rows, status } = useMemberRows("workouts", memberId);
  const system = systemOf(useUnitSystem());
  const exportedOn = (boot?.manifest.created_at ?? "").slice(0, 10);
  const all = useMemo(() => rows.map(toWorkoutSession), [rows]);
  const sessions = useMemo(
    () =>
      (view === "overview" ? all : all.filter((s) => activityView(s.activity_type) === view)).sort(
        (a, b) => b.performed_on.localeCompare(a.performed_on),
      ),
    [all, view],
  );
  return { sessions, all, status, system, exportedOn, memberId };
}

function Empty({ what, status }: { what: string; status: DatasetStatus }) {
  return (
    <SectionEmpty
      status={status}
      icon={<Dumbbell />}
      loading="Loading workouts…"
      title={`No ${what} in this archive`}
      description="Sessions logged in the app appear here with their exercises, sets and totals."
    />
  );
}

// --- overview ------------------------------------------------------------------------

export function ExerciseOverview() {
  const { sessions, status, system, exportedOn, memberId } = useExercise("overview");
  const { rows: goals } = useMemberRows("workout_goals", memberId);
  const { rows: plans } = useMemberRows("workout_plans", memberId);

  const days = useMemo(() => trainingDays(sessions), [sessions]);
  const streak = useMemo(
    () => (exportedOn ? workoutStreak(sessions, exportedOn) : { current: 0, longest: 0 }),
    [sessions, exportedOn],
  );
  const load = useMemo(
    () => (exportedOn ? acwr(sessions, exportedOn) : null),
    [sessions, exportedOn],
  );
  const goal = goals[0];

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Exercise"
        subtitle="Every session in this archive, and how training stood on the day it was exported."
      />
      {sessions.length === 0 ? (
        <Empty what="workouts" status={status} />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="exercise-consistency">
            <h2 id="exercise-consistency" className="sr-only">
              Consistency
            </h2>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <StatCard label="Sessions" value={String(sessions.length)} />
              <StatCard label="Days trained" value={String(days.size)} />
              <StatCard label="Streak at export" value={`${streak.current} d`} />
              <StatCard label="Longest run" value={`${streak.longest} d`} />
            </div>
          </section>

          {load && (
            <Card className="p-4">
              <LoadGauge ratio={load.ratio} building={load.building} />
              <p className="mt-2 text-sm text-muted-foreground">
                {acwrLabel(load.ratio, load.building)} — measured over the four weeks before the
                export.
              </p>
            </Card>
          )}

          {goal && <Goals goal={goal} />}

          <section aria-labelledby="exercise-recent">
            <h2
              id="exercise-recent"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Sessions
            </h2>
            <div className="mt-3">
              <SessionTable sessions={sessions} system={system} />
            </div>
          </section>

          <Plans plans={plans} />
        </div>
      )}
    </div>
  );
}

function Goals({ goal }: { goal: DatasetRows["workout_goals"] }) {
  const lines: [string, string][] = [];
  if (goal.weekly_sessions_target) lines.push(["Sessions a week", String(goal.weekly_sessions_target)]);
  if (goal.weekly_active_minutes_target)
    lines.push(["Active minutes a week", String(goal.weekly_active_minutes_target)]);
  if (goal.weekly_sets_target) lines.push(["Hard sets a week", String(goal.weekly_sets_target)]);
  if (goal.weekly_distance_m_target)
    lines.push(["Distance a week", formatDistance(goal.weekly_distance_m_target)]);
  if (goal.resting_hr) lines.push(["Resting heart rate", `${goal.resting_hr} bpm`]);
  if (lines.length === 0) return null;
  return (
    <section aria-labelledby="exercise-goals">
      <h2
        id="exercise-goals"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Targets
      </h2>
      <Card className="mt-3 p-4">
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
          {lines.map(([label, value]) => (
            <div key={label} className="flex justify-between gap-4 text-sm">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="font-medium tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </Card>
    </section>
  );
}

function Plans({ plans }: { plans: DatasetRows["workout_plans"][] }) {
  const { rows: routines } = useMemberRows("workout_routines", null);
  if (plans.length === 0) return null;
  const routineName = (id: string | null | undefined) =>
    routines.find((r) => r.id === id)?.name ?? "Rest";
  return (
    <section aria-labelledby="exercise-plans">
      <h2
        id="exercise-plans"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Training plans
      </h2>
      <div className="mt-3 space-y-3">
        {plans.map((plan) => (
          <Card key={plan.id} className="p-4">
            <span className="font-semibold">{plan.name}</span>
            {plan.notes && <p className="mt-1 text-sm text-muted-foreground">{plan.notes}</p>}
            <ul className="mt-2 space-y-1 text-sm text-muted-foreground">
              {(plan.days ?? []).map((day, index) => (
                <li key={`${plan.id}-${index}`}>
                  <span className="font-medium text-foreground">{day.label}</span> —{" "}
                  {routineName(day.routine_id)}
                </li>
              ))}
            </ul>
          </Card>
        ))}
      </div>
    </section>
  );
}

// --- strength ------------------------------------------------------------------------

export function ExerciseStrength() {
  const { sessions, status, system } = useExercise("strength");
  const { rows: routines } = useMemberRows("workout_routines", null);
  const lifts = useMemo(() => liftRows(sessions), [sessions]);

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Strength"
        subtitle="Resistance sessions, the lifts inside them, and the bests they produced."
        back={{ to: "/exercise", label: "Exercise overview" }}
      />
      {sessions.length === 0 ? (
        <Empty what="strength sessions" status={status} />
      ) : (
        <div className="space-y-8">
          <OneRepMaxBoard sessions={sessions} unitSystem={system} />

          <section aria-labelledby="strength-lifts">
            <h2
              id="strength-lifts"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Lifts
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Exercise</TH>
                    <TH align="right">Hard sets</TH>
                    <TH align="right">Best set</TH>
                    <TH align="right">Best est. 1RM</TH>
                    <TH align="right">Best volume</TH>
                  </TR>
                </THead>
                <TBody>
                  {lifts.map((lift) => (
                    <TR key={lift.name}>
                      <TD>{lift.name}</TD>
                      <TD align="right" className="tabular-nums">
                        {lift.hardSets}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {lift.prs.bestWeight > 0
                          ? `${Math.round(kgToDisplay(lift.prs.bestWeight, system))} ${weightUnitLabel(system)}`
                          : "—"}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {lift.prs.bestE1RM > 0
                          ? `${Math.round(kgToDisplay(lift.prs.bestE1RM, system))} ${weightUnitLabel(system)}`
                          : "—"}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {lift.prs.bestVolume > 0
                          ? `${Math.round(kgToDisplay(lift.prs.bestVolume, system)).toLocaleString()} ${weightUnitLabel(system)}`
                          : "—"}
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
            <p className="mt-2 text-xs text-ink-3">
              The app also colours a body map by weekly sets per muscle. That needs the
              exercise catalog, which is a server-side reference table an archive doesn&rsquo;t
              carry — so the sets are listed per exercise instead of coloured onto a body that
              would look untrained.
            </p>
          </section>

          <section aria-labelledby="strength-sessions">
            <h2
              id="strength-sessions"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Sessions
            </h2>
            <div className="mt-3 space-y-3">
              {sessions.map((session) => (
                <SessionCard key={session.id} session={session} system={system} />
              ))}
            </div>
          </section>

          <Routines routines={routines} view="strength" />
        </div>
      )}
    </div>
  );
}

function SessionElapsedTime({ session }: { session: WorkoutSession }) {
  const seconds = sessionElapsedSeconds(session);
  if (session.source !== "strava" || !(seconds > 0)) return null;
  return <span className="ml-2 text-xs tabular-nums text-muted-foreground">Elapsed: {formatDuration(seconds)}</span>;
}

function SessionCard({ session, system }: { session: WorkoutSession; system: UnitSystem }) {
  useFormatPreferences();
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold">
          {session.title || activityLabel(session.activity_type)}
          <ActivityProvenance session={session} />
          <SessionElapsedTime session={session} />
        </span>
        <span className="text-sm text-muted-foreground">{formatDate(session.performed_on)}</span>
        <span className="text-sm tabular-nums text-muted-foreground">
          {countedSetCount(session)} hard set{countedSetCount(session) === 1 ? "" : "s"} ·{" "}
          {Math.round(kgToDisplay(sessionVolume(session), system)).toLocaleString()}{" "}
          {weightUnitLabel(system)} volume
        </span>
        {session.status !== "completed" && (
          <Badge variant="secondary" className="shrink-0">
            {session.status}
          </Badge>
        )}
      </div>
      {session.exercises.length > 0 && (
        <ul className="mt-2 space-y-1 text-sm">
          {session.exercises.map((exercise) => (
            <li key={exercise.id}>
              <span className="font-medium">{exercise.name}</span>
              <span className="ml-2 text-muted-foreground">
                {exercise.sets
                  .filter((s) => s.completed)
                  .map((s) => setLine(s, system))
                  .filter(Boolean)
                  .join("  ·  ") || "no completed sets"}
              </span>
            </li>
          ))}
        </ul>
      )}
      {session.notes && <p className="mt-1 text-sm text-muted-foreground">{session.notes}</p>}
    </Card>
  );
}

function Routines({
  routines,
  view,
}: {
  routines: DatasetRows["workout_routines"][];
  view: ExerciseView;
}) {
  const mine = routines.filter((r) => activityView(r.activity_type) === view);
  if (mine.length === 0) return null;
  return (
    <section aria-labelledby="exercise-routines">
      <h2
        id="exercise-routines"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Saved routines
      </h2>
      <div className="mt-3 space-y-3">
        {mine.map((routine) => (
          <Card key={routine.id} className="p-4">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className="font-semibold">{routine.name}</span>
              <span className="text-xs uppercase tracking-[0.1em] text-ink-3">
                {activityLabel(routine.activity_type)}
              </span>
            </div>
            <ul className="mt-2 space-y-1 text-sm text-muted-foreground">
              {(routine.exercises ?? []).map((exercise, index) => (
                <li key={`${routine.id}-${index}`}>
                  <span className="font-medium text-foreground">{exercise.name}</span> ·{" "}
                  {(exercise.sets ?? []).length} set
                  {(exercise.sets ?? []).length === 1 ? "" : "s"}
                </li>
              ))}
            </ul>
            {routine.notes && (
              <p className="mt-1 text-sm text-muted-foreground">{routine.notes}</p>
            )}
          </Card>
        ))}
      </div>
    </section>
  );
}

// --- cardio --------------------------------------------------------------------------

export function ExerciseCardio() {
  useFormatPreferences();
  const { sessions, status, system } = useExercise("cardio");
  const prs = useMemo(() => cardioPRs(sessions), [sessions]);
  const withRoute = sessions.filter((s) => s.has_route);

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Cardio"
        subtitle="Runs, rides, swims and rows — with the distance, climb and pace each recorded."
        back={{ to: "/exercise", label: "Exercise overview" }}
      />
      {sessions.length === 0 ? (
        <Empty what="cardio sessions" status={status} />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="cardio-prs">
            <h2
              id="cardio-prs"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Personal bests
            </h2>
            <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
              <StatCard label="Longest" value={formatDistance(prs.longestDistanceM)} />
              <StatCard
                label="Fastest pace"
                value={
                  prs.fastestPaceSecPerKm != null
                    ? formatPaceIn(1000, prs.fastestPaceSecPerKm, system)
                    : "—"
                }
              />
              <StatCard label="Most climb" value={`${Math.round(prs.mostElevationM)} m`} />
              <StatCard label="Longest time" value={formatDuration(prs.longestDurationSec)} />
              <StatCard label="Biggest week" value={formatDistance(prs.biggestWeekM)} />
            </div>
          </section>

          <section aria-labelledby="cardio-sessions">
            <h2
              id="cardio-sessions"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Sessions
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Session</TH>
                    <TH>Date</TH>
                    <TH align="right">Distance</TH>
                    <TH align="right">Climb</TH>
                    <TH align="right">Time</TH>
                    <TH align="right">Pace</TH>
                  </TR>
                </THead>
                <TBody>
                  {sessions.map((session) => {
                    const distance = session.total_distance_m ?? sessionDistanceM(session);
                    const seconds =
                      sessionDurationSeconds(session);
                    const movingLabel = movingTimeLabel(session.source, session.duration_min);
                    const knownMoving = (session.moving_seconds != null && Number.isFinite(session.moving_seconds) && session.moving_seconds >= 0) || movingLabel === "Moving";
                    return (
                      <TR key={session.id}>
                        <TD>
                          {session.title || activityLabel(session.activity_type)}
                          <ActivityProvenance session={session} />
                          <SessionElapsedTime session={session} />
                        </TD>
                        <TD>{formatDate(session.performed_on)}</TD>
                        <TD align="right" className="tabular-nums">
                          {distance > 0 ? formatDistance(distance) : "—"}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {session.elevation_gain_m != null
                            ? `${Math.round(session.elevation_gain_m)} m`
                            : "—"}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {seconds > 0 || knownMoving
                            ? `${seconds === 0 ? "0s" : formatDuration(seconds)} ${knownMoving ? movingLabel : "elapsed"}`
                            : "—"}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {distance >= 400 && seconds > 0
                            ? formatPaceIn(distance, seconds, system)
                            : "—"}
                        </TD>
                      </TR>
                    );
                  })}
                </TBody>
              </Table>
            </div>
            {withRoute.length > 0 && (
              <p className="mt-2 text-xs text-ink-3">
                {withRoute.length} of these session{withRoute.length === 1 ? " has" : "s have"} a
                recorded GPS track. The track itself is deliberately left out of the viewer&rsquo;s
                data — it is the biggest thing in an archive — but it is complete in{" "}
                <code className="rounded bg-muted px-1 py-0.5 text-foreground">
                  data/workouts.json
                </code>
                . The distance, climb and pace above are the route&rsquo;s own summary.
              </p>
            )}
          </section>
        </div>
      )}
    </div>
  );
}

// --- classes -------------------------------------------------------------------------

export function ExerciseClasses() {
  useFormatPreferences();
  const { sessions, status } = useExercise("classes");
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Classes"
        subtitle="Yoga, pilates, mobility and stretching sessions, with the studio and instructor recorded."
        back={{ to: "/exercise", label: "Exercise overview" }}
      />
      {sessions.length === 0 ? (
        <Empty what="classes" status={status} />
      ) : (
        <Table>
          <THead>
            <TR>
              <TH>Class</TH>
              <TH>Date</TH>
              <TH>Studio</TH>
              <TH>Instructor</TH>
              <TH align="right">Time</TH>
            </TR>
          </THead>
          <TBody>
            {sessions.map((session) => {
              const seconds = sessionDurationSeconds(session);
              return (
                <TR key={session.id}>
                  <TD>
                    {session.class_name || session.title || activityLabel(session.activity_type)}
                    <ActivityProvenance session={session} />
                    <SessionElapsedTime session={session} />
                  </TD>
                  <TD>{formatDate(session.performed_on)}</TD>
                  <TD>{session.studio || "—"}</TD>
                  <TD>{session.instructor || "—"}</TD>
                  <TD align="right" className="tabular-nums">
                    {seconds > 0 ? formatDuration(seconds) : session.moving_seconds === 0 || (session.source === "strava" && session.duration_min === 0) ? "0s" : "—"}
                  </TD>
                </TR>
              );
            })}
          </TBody>
        </Table>
      )}
    </div>
  );
}

// --- sport ---------------------------------------------------------------------------

export function ExerciseSport() {
  const { sessions, status, system } = useExercise("sport");
  const breakdown = useMemo(() => activityBreakdown(sessions), [sessions]);
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Sport & other"
        subtitle="Everything that isn't lifting, cardio or a class — by activity, and session by session."
        back={{ to: "/exercise", label: "Exercise overview" }}
      />
      {sessions.length === 0 ? (
        <Empty what="sport sessions" status={status} />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="sport-breakdown">
            <h2
              id="sport-breakdown"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              By activity
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    <TH>Activity</TH>
                    <TH align="right">Sessions</TH>
                    <TH align="right">Time</TH>
                  </TR>
                </THead>
                <TBody>
                  {breakdown.map((row) => (
                    <TR key={row.activity}>
                      <TD>{activityLabel(row.activity)}</TD>
                      <TD align="right" className="tabular-nums">
                        {row.sessions}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {Math.round(row.minutes)}
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </section>

          <section aria-labelledby="sport-sessions">
            <h2
              id="sport-sessions"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Sessions
            </h2>
            <div className="mt-3">
              <SessionTable sessions={sessions} system={system} />
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

// --- shared pieces -------------------------------------------------------------------

/** The one session list every view that doesn't need a specialised table uses. */
function SessionTable({
  sessions,
  system,
}: {
  sessions: WorkoutSession[];
  system: UnitSystem;
}) {
  useFormatPreferences();
  return (
    <Table>
      <THead>
        <TR>
          <TH>Session</TH>
          <TH>Date</TH>
          <TH>Activity</TH>
          <TH align="right">Time</TH>
          <TH align="right">Hard sets</TH>
          <TH align="right">Volume</TH>
        </TR>
      </THead>
      <TBody>
        {sessions.map((session) => {
          const volume = sessionVolume(session);
          const seconds = sessionDurationSeconds(session);
          return (
            <TR key={session.id}>
              <TD>
                {session.title || activityLabel(session.activity_type)}
                <ActivityProvenance session={session} />
                <SessionElapsedTime session={session} />
              </TD>
              <TD>{formatDate(session.performed_on)}</TD>
              <TD>{activityLabel(session.activity_type)}</TD>
              <TD align="right" className="tabular-nums">
                {seconds > 0 ? formatDuration(seconds) : session.moving_seconds === 0 || (session.source === "strava" && session.duration_min === 0) ? "0s" : "—"}
              </TD>
              <TD align="right" className="tabular-nums">
                {countedSetCount(session) || "—"}
              </TD>
              <TD align="right" className="tabular-nums">
                {volume > 0
                  ? `${Math.round(kgToDisplay(volume, system)).toLocaleString()} ${weightUnitLabel(system)}`
                  : "—"}
              </TD>
            </TR>
          );
        })}
      </TBody>
    </Table>
  );
}

/** One logged set as a line — the app's own composition ("60 × 8", "5.20 km · 28:30"). */
function setLine(
  s: WorkoutSession["exercises"][number]["sets"][number],
  system: UnitSystem,
): string {
  const parts: string[] = [];
  if (s.weight != null && s.reps != null) {
    parts.push(`${Math.round(kgToDisplay(s.weight, system) * 100) / 100} × ${s.reps}`);
  } else if (s.reps != null) {
    parts.push(`× ${s.reps}`);
  }
  if (s.distance_m) parts.push(formatDistance(s.distance_m));
  if (s.duration_seconds) parts.push(formatDuration(s.duration_seconds));
  return parts.join(" · ");
}

/** Per-exercise hard sets + the app's own all-time PRs, biggest lift first. */
function liftRows(sessions: WorkoutSession[]) {
  return exerciseNames(sessions)
    .map((name) => ({
      name,
      hardSets: sessions.reduce(
        (total, session) =>
          total +
          session.exercises
            .filter((ex) => ex.name === name)
            .reduce((n, ex) => n + ex.sets.filter(isCountedSet).length, 0),
        0,
      ),
      prs: exercisePRs(sessions, name),
    }))
    .sort((a, b) => b.prs.bestE1RM - a.prs.bestE1RM || b.hardSets - a.hardSets);
}
