import { gridMonthLabels } from "@/lib/doseHistory";
import { useNewestInView } from "@/lib/newestInView";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronLeft,
  ChevronRight,
  Dumbbell,
  MapPin,
  Pencil,
  Play,
  Plus,
  Repeat,
  Trash2,
  TrendingDown,
  TrendingUp,
  Trophy,
} from "lucide-react";
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { AddEventDialog } from "@/components/AddEventDialog";
import { AddWorkoutDialog } from "@/components/AddWorkoutDialog";
import {
  prefersReducedMotion,
  ResumeWorkoutBanner,
  useLiveWorkoutOpen,
  useWorkoutDraft,
} from "@/components/LiveWorkoutShell";
import { EventDetailDialog } from "@/components/EventDetailDialog";
import { ExerciseGoalDialog } from "@/components/ExerciseGoalDialog";
import { TrainingHero } from "@/components/exercise/TrainingHero";
import { LatestRouteCard } from "@/components/exercise/LatestRouteCard";
import { MuscleLandmarksCard } from "@/components/exercise/MuscleLandmarksCard";
import { OneRepMaxBoard } from "@/components/exercise/OneRepMaxBoard";
import { RecentRoutesCard } from "@/components/exercise/RecentRoutesCard";
import { WeekVsBaselineCard } from "@/components/exercise/WeekVsBaselineCard";
import { WeeklyGoalCard } from "@/components/exercise/WeeklyGoalCard";
import { MuscleBodyMap } from "@/components/MuscleBodyMap";
import { RouteCard } from "@/components/RouteMap";
import { useRouteHeading } from "@/components/RouteFocus";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { MeasurementChart } from "@/components/MeasurementChart";
import { Badge } from "@/components/ui/badge";
import { DividedList, ListRow, SectionCard, SectionLabel } from "@/components/ui/section";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { FormattedDateInput, Input, Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { measurementForComputation } from "@/lib/units";
import { countedInDayTotal } from "@/lib/dayTotals";
import { expendedEnergyKcal } from "@/lib/nutrition";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { ApiError, api, sessionEpoch } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { useMemberRoute } from "@/lib/memberRoute";
import type { Schemas } from "@/lib/schema";
import type {
  CalendarEvent,
  Connection,
  ExerciseCatalogItem,
  Measurement,
  Member,
  WorkoutExercise,
  WorkoutSession,
} from "@/lib/types";
import {
  activityLabel,
  addDays,
  activityView,
  acwr,
  acwrLabel,
  countedSetCount,
  defaultActivityForView,
  estimate1RM,
  type ExerciseView,
  exerciseNames,
  exercisePRs,
  exerciseProgression,
  EXERCISE_VIEWS,
  formatDistance,
  formatDuration,
  isCountedSet,
  isStrength,
  movingTimeLabel,
  sessionDistanceM,
  sessionDurationMinutes,
  sessionDurationSeconds,
  sessionElapsedSeconds,
  sessionPrCount,
  sessionToExercises,
  sessionVolume,
  routineToExercises,
  startOfWeek,
  volumeByMuscle,
  setsByMuscle,
  muscleSetStatus,
  MUSCLE_LANDMARKS,
  workoutStreak,
  trainingDays,
  cardioPRs,
  formatPace,
  activityBreakdown,
  resolveMaxHr,
  hrZoneBounds,
  zoneDistribution,
  kgToDisplay,
  progressTrendBaseline,
  type UnitSystem,
  weeklyGoalStreak,
  weightUnitLabel,
} from "@/lib/workouts";
import type { WorkoutGoal, WorkoutPlan, WorkoutPlanCreate, WorkoutRoutine } from "@/lib/types";
import { measurementFetchBounds, measurementContains, rangeDays, type TimeRangeSel } from "@/lib/timeRange";
import { civilNoonIso, cn, effectiveTimeZone, formatDate, isoDateInZone, today as todayIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Upload a GPS route file (GPX/TCX/FIT) → a cardio workout. Parsed server-side; no egress.
 *  One frozen attempt per chosen file (its bytes, member and key). A lost answer
 *  keeps the button locked with Retry of the same file and key; a definite refusal lets the next
 *  chosen file start a new attempt. */
function ImportRouteButton({
  familyId,
  memberId,
  onImported,
  className,
}: {
  familyId: string;
  memberId: string;
  onImported: () => void;
  className?: string;
}) {
  const ref = useRef<HTMLInputElement>(null);
  const { user } = useAuth();
  const errorId = useId();
  const [nextFile, setNextFile] = useState<File | null>(null);
  const imp = useFormWrite<{ file: File }, WorkoutSession>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "workout-sessions/import" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.importWorkoutRoute(snapshot.owner.familyId, snapshot.owner.subjectId, snapshot.body.file, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (failure) => failure instanceof ApiError && failure.status < 500 && failure.status !== 429
      ? "Couldn't read that route file (expected GPX, TCX or FIT)." : null,
    onAcknowledged: (ack) => {
      if (ack.outcome !== "confirmed") return;
      onImported();
      const s = ack.result;
      toast.success(
        `Imported ${activityLabel(s.activity_type)} route${
          s.total_distance_m ? ` · ${formatDistance(s.total_distance_m)}` : ""
        }`,
      );
    },
  });
  // A refused file was never stored: the next chosen file is a new attempt with a new key.
  // It is submitted after the cleared attempt renders, because a handle belongs to its render.
  useEffect(() => {
    if (!nextFile || imp.snapshot) return;
    setNextFile(null);
    void imp.submit({ file: nextFile });
  }, [nextFile, imp]);
  // In flight or unknown: locked (Retry is the only action). A definite refusal unlocks the picker.
  const locked = imp.editsLocked && imp.phase !== "failed";
  return (
    <>
      <input
        ref={ref}
        type="file"
        accept=".gpx,.tcx,.fit,application/gpx+xml,application/vnd.garmin.tcx+xml,application/xml,text/xml,application/octet-stream"
        aria-label="Import route file"
        aria-describedby={errorId}
        disabled={locked}
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (!f || locked) return;
          if (imp.phase === "failed") imp.clear();
          setNextFile(f);
        }}
      />
      <Button
        variant="outline"
        className={className}
        disabled={locked}
        onClick={() => ref.current?.click()}
        aria-label="Import route (GPX, TCX or FIT)"
      >
        {imp.busy ? <Spinner className="size-4" /> : <MapPin className="size-4" />}
        <span className="hidden sm:inline">Import route</span>
      </Button>
      {imp.snapshot && (
        <div className="basis-full">
          <FormWriteError id={errorId} nothingToCorrect write={imp} onRetry={imp.retry} onStartNewAfterReview={imp.startNewAfterReview} />
        </div>
      )}
    </>
  );
}

export function ExercisePage({ view = "overview" }: { view?: ExerciseView } = {}) {
  useFormatPreferences();
  const routeHeading = useRouteHeading();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;
  // The nav-hub sub-page this render is: "overview" (all types) or one activity family. Drives
  // which sessions/routines/cards show + the logger's default activity type.
  const viewLabel = EXERCISE_VIEWS.find((v) => v.key === view)?.label ?? "Exercise";
  // Weights are stored canonical kg; the user's unit system converts at display.
  const unitSystem: UnitSystem = user?.unit_system === "imperial" ? "imperial" : "metric";
  const basePath = view === "overview" ? "/exercise" : `/exercise/${view}`;
  const isOverview = view === "overview";
  const showStrengthCards = isOverview || view === "strength";
  const [day, setDay] = useState(todayIso());
  const [range, setRange] = useState<TimeRangeSel>({ preset: "30d" });
  // A persisted in-progress live session (survives reload/crash) → resume banner.
  const [workoutDraft, discardWorkoutDraft] = useWorkoutDraft();
  const liveWorkoutOpen = useLiveWorkoutOpen();
  const [resumeOpen, setResumeOpen] = useState(false);
  // Classes view: the booked-class event opened in the detail dialog (mark attended / cancel).
  const [detailEvent, setDetailEvent] = useState<CalendarEvent | null>(null);
  const [analyticsTab, setAnalyticsTab] = useState("overview");
  // The day navigator + day sessions render ABOVE the feed — scroll them into view when a
  // feed row jumps the day, so the tap never reads as a no-op.
  const dayNavRef = useRef<HTMLDivElement>(null);
  const pickDay = (d: string) => {
    setDay(d);
    dayNavRef.current?.scrollIntoView({
      behavior: prefersReducedMotion() ? "auto" : "smooth",
      block: "start",
    });
  };
  // The volume trend is anchored on the navigated `day`; the shared range selector
  // sets its length (presets → days; 1Y/All → 365; Custom → its span, capped).
  const trendDays = (() => {
    const d = rangeDays(range);
    if (d != null) return d;
    if (range.preset === "custom" && range.start && range.end) {
      const span =
        Math.round(
          (new Date(range.end).getTime() - new Date(range.start).getTime()) / 86_400_000,
        ) + 1;
      return Math.min(366, Math.max(1, span));
    }
    return 365; // "all"
  })();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath, selfId });

  const windowStart = addDays(day, -(trendDays - 1));
  const workoutsKey = ["workouts", familyId, activeMember, windowStart, day];
  const readWorkouts = (page: Parameters<typeof api.listWorkouts>[4]) => api.listWorkouts(familyId!, activeMember, windowStart, day, page);
  const workouts = useQuery({
    queryKey: workoutsKey,
    queryFn: ({ signal }) => historyWindow(readWorkouts, signal),
    enabled: !!familyId && !!activeMember,
  });
  // Personal records are ALL-TIME bests, so the PR/progression cards, the feed's PR-count
  // badges and the training-load (ACWR) card read a full-history collection (start=1900, the
  // bounded page walk) rather than the windowed trend data above — otherwise a PR would
  // silently mean "best in the selected range". A walk that could not finish shows no PRs.
  const prKey = ["workouts", familyId, activeMember, "all-time"];
  const readPrWorkouts = (page: Parameters<typeof api.listWorkouts>[4]) =>
    api.listWorkouts(familyId!, activeMember, "1900-01-01", undefined, page);
  const prWorkouts = useQuery({
    queryKey: prKey,
    queryFn: ({ signal }) => historyWindow(readPrWorkouts, signal),
    enabled: !!familyId && !!activeMember,
    // The full-history decrypt is expensive; SSE invalidation + mutation invalidations
    // (both match the ["workouts", familyId] prefix) keep it fresh, so mount refetches
    // across the five exercise views are redundant.
    staleTime: 5 * 60_000,
  });
  // The resume banner's draft may belong to a DIFFERENT person than the active member —
  // fetch the draft owner's own all-time history so ghosts/PR chimes never read another
  // person's records. Usually the same member, so this dedupes onto the query above.
  const draftPrWorkouts = useQuery({
    queryKey: ["workouts", familyId, workoutDraft?.memberId, "all-time"],
    queryFn: ({ signal }) =>
      historyWindow((page) => api.listWorkouts(familyId!, workoutDraft!.memberId, "1900-01-01", undefined, page), signal),
    enabled: !!familyId && !!workoutDraft?.memberId,
    staleTime: 5 * 60_000,
  });

  // The catalog provides each exercise's muscles for the per-muscle volume breakdown.
  const catalog = useQuery({
    // Four elements, so it never shares a cache entry with a typeahead's ["exercise-catalog", fid, text].
    queryKey: ["exercise-catalog", familyId, "browse", "muscles"],
    queryFn: ({ signal }) => api.searchExerciseCatalog(familyId!, "", { signal }).then((answer) => answer.items),
    enabled: !!familyId,
  });

  const goal = useQuery({
    queryKey: ["workout-goal", familyId, activeMember],
    queryFn: () => api.getWorkoutGoal(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });

  const routines = useQuery({
    queryKey: ["routines", familyId],
    queryFn: () => api.listRoutines(familyId!),
    enabled: !!familyId,
  });
  // Deleting a routine/plan/session is irreversible on the server, so each one is confirmed
  // first (Android and iOS always did; web fired the DELETE straight off the icon click). The
  // pending item is held here so the confirm can name it.
  const [pendingRoutine, setPendingRoutine] = useState<WorkoutRoutine | null>(null);
  const delRoutine = useMutation({
    mutationFn: (id: string) => api.deleteRoutine(familyId!, id),
    onSuccess: () => {
      setPendingRoutine(null);
      toast.success("Routine deleted");
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) void qc.invalidateQueries({ queryKey: ["routines", familyId] }); },
  });
  const toggleShare = useMutation({
    mutationFn: ({ id, shared }: { id: string; shared: boolean }) =>
      api.updateRoutine(familyId!, id, { shared }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["routines", familyId] }),
    onError: () => toast.error("Could not update sharing."),
  });
  const connections = useQuery({
    queryKey: ["connections", familyId],
    queryFn: () => api.listConnections(familyId!),
    enabled: !!familyId,
  });
  // Copying, creating a plan and an Undo restore are each one frozen attempt of the
  // canonical primitive with its own key; a lost answer keeps the action locked with Retry of
  // the same key and body. A definite refusal lets the next deliberate action start fresh.
  const writeOwner = (endpoint: string) => ({ epoch: sessionEpoch(), userId: user?.id ?? "", familyId: familyId ?? "", subjectId: activeMember ?? "", endpoint });
  const copyErrorId = useId();
  const planErrorId = useId();
  const restoreErrorId = useId();
  const [nextCopy, setNextCopy] = useState<{ connectionId: string; routineId: string } | null>(null);
  const copyRoutine = useFormWrite<{ connectionId: string; routineId: string }, WorkoutRoutine>({
    owner: writeOwner("connections/copy-routine"),
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.copyRoutine(snapshot.owner.familyId, snapshot.body.connectionId, snapshot.body.routineId, { idempotencyKey: snapshot.key }),
    }),
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["routines", snapshot.owner.familyId] });
      toast.success("Routine copied to your routines");
    },
  });
  // A refused copy made nothing: the next Copy is a new attempt, sent once the cleared one renders.
  useEffect(() => {
    if (!nextCopy || copyRoutine.snapshot) return;
    setNextCopy(null);
    void copyRoutine.submit(nextCopy);
  }, [nextCopy, copyRoutine]);
  const copyLocked = copyRoutine.editsLocked && copyRoutine.phase !== "failed";

  const plans = useQuery({
    queryKey: ["plans", familyId],
    queryFn: () => api.listPlans(familyId!),
    enabled: !!familyId,
  });
  const [pendingPlan, setPendingPlan] = useState<WorkoutPlan | null>(null);
  const delPlan = useMutation({
    mutationFn: (id: string) => api.deletePlan(familyId!, id),
    onSuccess: () => {
      setPendingPlan(null);
      toast.success("Plan deleted");
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) void qc.invalidateQueries({ queryKey: ["plans", familyId] }); },
  });
  const [plansSaved, setPlansSaved] = useState(0);
  const createPlan = useFormWrite<WorkoutPlanCreate, WorkoutPlan>({
    owner: writeOwner("workout-plans"),
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createPlan(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["plans", snapshot.owner.familyId] });
      setPlansSaved((n) => n + 1);
      toast.success("Plan created");
    },
  });

  // Booked fitness classes live on the shared calendar (event_type="class") — reminders +
  // recurrence for free. Only fetched on the Classes view.
  const classEvents = useQuery({
    queryKey: ["events", familyId, activeMember],
    queryFn: () => api.listEvents(familyId!, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember && view === "classes",
  });

  // A session is every set, load, RPE and note of a workout — and the trash icon sits one row
  // above the next session's identical icon. Confirm first, and keep the removed session in
  // hand so the toast can put it back.
  const [pendingSession, setPendingSession] = useState<WorkoutSession | null>(null);
  /** Undo = re-POST the captured session, typed against the contract so a renamed or dropped
   *  field is a build error rather than a silently lossy restore. Every field the create
   *  endpoint takes, so what comes back matches what was removed — except the two it doesn't
   *  accept: a GPS track, which the DELETE drops server-side (`delete_route_blob`) and no client
   *  holds (a routed session is warned about instead), and `position`, which create always
   *  assigns fresh — so a session restored among several on one day lands at the end of that
   *  day rather than back in its old slot. */
  const restoreSession = (s: WorkoutSession) => {
    const body: Schemas["WorkoutSessionCreate"] = {
      member_id: s.member_id,
      performed_on: s.performed_on,
      activity_type: s.activity_type,
      status: s.status,
      started_at: s.started_at,
      ended_at: s.ended_at,
      source: s.source,
      title: s.title,
      notes: s.notes,
      class_name: s.class_name ?? null,
      studio: s.studio ?? null,
      instructor: s.instructor ?? null,
      duration_min: s.duration_min ?? null,
      ...(s.source === "health_app" && {
        distance_m: s.total_distance_m,
        calories: s.calories,
        external_id: s.external_id,
      }),
      exercises: s.exercises.map((ex) => ({
        catalog_item_id: ex.catalog_item_id,
        name: ex.name,
        measurement_type: ex.measurement_type,
        superset_group: ex.superset_group,
        rest_seconds: ex.rest_seconds,
        note: ex.note,
        sets: ex.sets.map((st) => ({
          set_type: st.set_type,
          completed: st.completed,
          weight: st.weight,
          reps: st.reps,
          distance_m: st.distance_m,
          duration_seconds: st.duration_seconds,
          rpe: st.rpe,
          rir: st.rir,
          note: st.note,
        })),
      })),
    };
    // The toast is already gone when this answers, so a lost or failed restore stays on the page
    // with the canonical presenter and Retry of the same key (never a second restored copy).
    // Each deleted session is its own attempt: an Undo while another restore is unresolved waits
    // in line and is sent, under its own key, once that one is resolved — never dropped.
    setRestoreQueue((queue) => [...queue, body]);
  };
  const [restoreQueue, setRestoreQueue] = useState<Schemas["WorkoutSessionCreate"][]>([]);
  const restore = useFormWrite<Schemas["WorkoutSessionCreate"], unknown>({
    owner: writeOwner("workout-sessions/restore"),
    send: async (snapshot) => {
      await api.logWorkout(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key });
      return { outcome: "confirmed", result: null };
    },
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["workouts", snapshot.owner.familyId, snapshot.owner.subjectId] });
      toast.success("Workout restored");
    },
  });
  // Send the next waiting Undo once no restore is unresolved; each gets a fresh key.
  useEffect(() => {
    if (restoreQueue.length === 0 || restore.snapshot || restore.busy) return;
    const [next, ...rest] = restoreQueue;
    setRestoreQueue(rest);
    void restore.submit(next);
  }, [restoreQueue, restore]);

  // From a connected account, whose syncs leave a deleted workout out. A phone's health store
  // gives its workouts an ID too, but those can be restored.
  const fromAccount = (s: WorkoutSession) => !!s.external_id && s.source !== "health_app";
  const del = useMutation({
    mutationFn: (s: WorkoutSession) => api.deleteWorkout(familyId!, s.id),
    onSuccess: (_res, s) => {
      setPendingSession(null);
      // No Undo for a routed session: the GPS track went with it, so an "Undo" here would
      // quietly restore a lesser workout. Say what happened instead of half-recovering it.
      if (s.has_route) {
        toast.success("Workout removed — the GPS track can't be restored");
      } else if (fromAccount(s)) {
        // Nor for a synced one: create takes no heart rate, calories or vendor id, and later
        // syncs leave a deleted workout out.
        toast.success("Workout removed — a synced workout can't be restored");
      } else {
        toast.success("Workout removed", {
          action: { label: "Undo", onClick: () => restoreSession(s) },
        });
      }
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) void qc.invalidateQueries({ queryKey: ["workouts", familyId, activeMember] }); },
  });

  // Sessions scoped to this sub-page's activity family (overview = all types). Everything below
  // (day/week/trend/analytics/logger prefill) reads `all`, so the whole page is view-scoped.
  const raw = workouts.data?.items ?? [];
  // Window totals and PR boards need the whole window / history.
  const windowComplete = workouts.data?.complete ?? true;
  const prComplete = prWorkouts.data?.complete ?? true;
  const all = useMemo(
    () => (isOverview ? raw : raw.filter((s) => activityView(s.activity_type) === view)),
    [raw, isOverview, view],
  );
  // All-time sessions for the PR/progression cards, scoped to this view's activity family.
  const prSessions = useMemo(() => {
    const rawPr = prWorkouts.data?.items ?? [];
    return isOverview ? rawPr : rawPr.filter((s) => activityView(s.activity_type) === view);
  }, [prWorkouts.data, isOverview, view]);
  // Routines carry an activity_type too — show only this view's on non-overview pages.
  const viewRoutines = useMemo(() => {
    const rs = routines.data ?? [];
    return isOverview ? rs : rs.filter((r) => activityView(r.activity_type) === view);
  }, [routines.data, isOverview, view]);
  const daySessions = useMemo(() => all.filter((s) => s.performed_on === day), [all, day]);

  // This week (Mon-based) vs goal.
  const weekStart = startOfWeek(todayIso());
  const week = useMemo(() => all.filter((s) => s.performed_on >= weekStart), [all, weekStart]);
  const weekMinutes = week.reduce((t, s) => t + sessionDurationMinutes(s), 0);
  const weekVolume = week.reduce((t, s) => t + sessionVolume(s), 0);
  const weekSets = week.reduce((t, s) => t + countedSetCount(s), 0);
  const weekDistanceM = week.reduce((t, s) => t + sessionDistanceM(s), 0);

  // Calendar-bucketed trend bars — lifting volume (display units) for strength views,
  // distance for cardio. Every day in range is a bucket (zero days included); ranges over
  // 60 days aggregate to Mon-based weeks so the bars stay readable.
  const trendWeekly = trendDays > 60;
  const trend = useMemo(() => {
    const cardioTrend = view === "cardio";
    const byDay = new Map<string, number>();
    for (const s of all) {
      const v = cardioTrend ? sessionDistanceM(s) / 1000 : kgToDisplay(sessionVolume(s), unitSystem);
      byDay.set(s.performed_on, (byDay.get(s.performed_on) ?? 0) + v);
    }
    const daily = Array.from({ length: trendDays }, (_, i) => {
      const d = addDays(day, -(trendDays - 1 - i));
      return { date: d, value: byDay.get(d) ?? 0 };
    });
    const buckets = trendWeekly
      ? [...daily
          .reduce((m, t) => {
            const wk = startOfWeek(t.date);
            m.set(wk, (m.get(wk) ?? 0) + t.value);
            return m;
          }, new Map<string, number>())
          .entries()]
          .map(([date, value]) => ({ date, value }))
          .sort((a, b) => a.date.localeCompare(b.date))
      : daily;
    return buckets.map((t) => ({
      date: t.date,
      value: cardioTrend ? Math.round(t.value * 10) / 10 : Math.round(t.value),
    }));
  }, [all, day, trendDays, trendWeekly, view, unitSystem]);

  // Hero band: the ACWR training-load summary (strength views) folded into "This week".
  const load = useMemo(
    () => (showStrengthCards && prComplete && prSessions.length > 0 ? acwr(prSessions, todayIso()) : null),
    [showStrengthCards, prComplete, prSessions],
  );

  if (!activeUnit) return <LoadingScreen />;
  const g = goal.data;

  // Training hero ("This week") — ring metric + a plain-language load headline + the stat index.
  const weeklyMinTarget = g?.weekly_active_minutes_target ?? 150;
  const weeklySessTarget = g?.weekly_sessions_target ?? 3;
  const volumeStat = {
    label: "Volume",
    value:
      weekVolume > 0
        ? `${Math.round(kgToDisplay(weekVolume, unitSystem)).toLocaleString()} ${weightUnitLabel(unitSystem)}`
        : "—",
  };
  // Weeks-on-target streak (design: the Overview hero carries Distance + Streak).
  const weeksStreak = isOverview ? weeklyGoalStreak(prSessions, weeklySessTarget, todayIso()) : 0;
  const heroRows = isOverview
    ? [
        volumeStat,
        ...(weekDistanceM > 0 ? [{ label: "Distance", value: formatDistance(weekDistanceM) }] : []),
        ...(weeksStreak > 0 ? [{ label: "Streak", value: `${weeksStreak} wk` }] : []),
      ]
    : view === "cardio"
      ? [{ label: "Distance", value: weekDistanceM > 0 ? formatDistance(weekDistanceM) : "—" }]
      : view === "classes" || view === "sport"
        ? []
        : [{ label: "Working sets", value: `${weekSets}` }, volumeStat];
  const heroStats = [
    { label: view === "classes" ? "Classes" : "Workouts", value: `${week.length} / ${weeklySessTarget}` },
    ...heroRows,
  ];
  // The headline states the conclusion (editorial rule) — load-based on strength views, the
  // view's own summary elsewhere (the ACWR gauge doesn't apply to cardio/classes/sport).
  const heroHeadline =
    view === "cardio"
      ? weekDistanceM > 0
        ? `${formatDistance(weekDistanceM)} this week — keep the rhythm.`
        : "Log a run or ride to start the week."
      : view === "classes"
        ? week.length > 0
          ? `${week.length} class${week.length === 1 ? "" : "es"} in this week.`
          : "Book or log a class to get moving."
        : view === "sport"
          ? week.length > 0
            ? `${week.length} session${week.length === 1 ? "" : "s"} this week — keep it varied.`
            : "Log an activity to start the week."
          : !load || load.building
            ? "Keep logging — building your baseline."
            : load.ratio != null && load.ratio >= 0.8 && load.ratio <= 1.3
              ? "Load's balanced — a good week to push."
              : load.ratio != null && load.ratio > 1.3
                ? "Ramping up fast — protect your recovery."
                : "An easy week — room to add a little.";

  // Day navigator + primary actions — folded into the ink hero (dark-surface styling).
  const dayNav = (
    <div ref={dayNavRef} className="scroll-mt-4">
      <div className="inline-flex items-center rounded-full border border-white/15 bg-white/10 p-1">
        <button
          type="button"
          aria-label="Previous day"
          onClick={() => setDay(addDays(day, -1))}
          className="grid size-7 place-items-center rounded-full text-white/70 transition-colors hover:bg-white/10 hover:text-white"
        >
          <ChevronLeft className="size-4" />
        </button>
        <div className="relative flex items-center rounded-full focus-within:ring-2 focus-within:ring-white/40">
          {day === todayIso() && (
            <span aria-hidden className="pl-2.5 text-[13px] font-semibold leading-none text-[hsl(40_30%_92%)]">
              Today ·
            </span>
          )}
          <FormattedDateInput
            aria-label="Jump to date"
            max={todayIso()}
            value={day}
            onChange={(e) => e.target.value && setDay(e.target.value)}
            faceClassName="block px-2.5 text-[13px] font-semibold leading-none tabular-nums text-[hsl(40_30%_92%)]"
          />
        </div>
        {day !== todayIso() && (
          <button
            type="button"
            className="rounded-full px-2 py-1 text-xs font-semibold leading-none text-[hsl(var(--sage))] transition-colors hover:bg-white/10"
            onClick={() => setDay(todayIso())}
          >
            Today
          </button>
        )}
        <button
          type="button"
          aria-label="Next day"
          disabled={day >= todayIso()}
          onClick={() => setDay(addDays(day, 1))}
          className="grid size-7 place-items-center rounded-full text-white/70 transition-colors hover:bg-white/10 hover:text-white disabled:pointer-events-none disabled:opacity-40"
        >
          <ChevronRight className="size-4" />
        </button>
      </div>
    </div>
  );

  const darkOutline =
    "border-white/25 bg-transparent text-[hsl(40_30%_92%)] hover:bg-white/10 hover:text-white";
  const heroActions = (
    <WriteGate className="w-full sm:w-auto">
      {activeMember && (
        <AddWorkoutDialog
          familyId={activeUnit.id}
          memberId={activeMember}
          loggedOn={day}
          priorSessions={prSessions}
          initialActivity={defaultActivityForView(view)}
          live
          weekMinutes={weekMinutes}
          weekMinutesTarget={g?.weekly_active_minutes_target ?? 150}
          trigger={
            <Button className="flex-1 sm:flex-none">
              <Play className="size-4" /> {view === "classes" ? "Start class" : "Start workout"}
            </Button>
          }
        />
      )}
      {activeMember && (
        <AddWorkoutDialog
          familyId={activeUnit.id}
          memberId={activeMember}
          loggedOn={day}
          priorSessions={prSessions}
          initialActivity={defaultActivityForView(view)}
          weekMinutes={weekMinutes}
          weekMinutesTarget={g?.weekly_active_minutes_target ?? 150}
          trigger={
            <Button variant="outline" className={darkOutline}>
              <Plus className="size-4" /> {view === "classes" ? "Log class" : "Log"}
            </Button>
          }
        />
      )}
      {/* GPS route import is cardio-only. */}
      {activeMember && (isOverview || view === "cardio") && (
        <ImportRouteButton
          familyId={activeUnit.id}
          memberId={activeMember}
          className={darkOutline}
          onImported={() => qc.invalidateQueries({ queryKey: ["workouts", familyId] })}
        />
      )}
    </WriteGate>
  );

  // Analytics organised into in-page tabs (Overview / Muscles / Trends / Cardio) — each a curated
  // set, replacing the single long scroll of cards. Cards are built once and referenced per tab.
  const windowUnavailable = windowComplete ? null : (
    <div>
      <HistoryTotalsUnavailable />
      <HistoryContinuation queryKey={workoutsKey} history={workouts.data} read={readWorkouts} />
    </div>
  );
  const prUnavailable = prComplete ? null : (
    <div>
      <HistoryTotalsUnavailable />
      <HistoryContinuation queryKey={prKey} history={prWorkouts.data} read={readPrWorkouts} />
    </div>
  );
  const aVolumeTrend = windowUnavailable ??
    (all.length > 0 && (showStrengthCards || view === "cardio") ? (
      <VolumeTrend
        trend={trend}
        days={trendDays}
        weekly={trendWeekly}
        rangeControl={<TimeRangeChips value={range} onChange={setRange} />}
        title={view === "cardio" ? `Distance · last ${trendDays} days` : undefined}
        caption={`${trendWeekly ? "Weekly" : "Daily"} ${
          view === "cardio" ? "distance (km)" : `lifting volume (${weightUnitLabel(unitSystem)})`
        }`}
        emptyText={view === "cardio" ? "Log some cardio to see your distance trend." : undefined}
        unit={view === "cardio" ? "km" : weightUnitLabel(unitSystem)}
      />
    ) : null);
  const aMuscleSets = showStrengthCards && windowComplete ? (
    <MuscleSetsCard sessions={all} catalog={catalog.data ?? []} weekStart={weekStart} />
  ) : null;
  const aMuscleLandmarks = showStrengthCards && windowComplete ? (
    <MuscleLandmarksCard sessions={all} catalog={catalog.data ?? []} weekStart={weekStart} />
  ) : null;
  const aExerciseProgress = prUnavailable ??
    (all.length > 0 && view !== "classes" && view !== "sport" ? (
      <ExerciseProgressCard sessions={prSessions} />
    ) : null);
  // Overview pairs the per-lift progression with a 1RM board (two-up), like the design.
  const aProgressBoard =
    all.length > 0 && showStrengthCards && prComplete ? (
      <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
        <ExerciseProgressCard sessions={prSessions} />
        <OneRepMaxBoard sessions={prSessions} unitSystem={unitSystem} />
      </div>
    ) : (
      aExerciseProgress
    );
  const aCardioPR = prComplete && (isOverview || view === "cardio") ? <CardioPRCard sessions={prSessions} /> : null;
  // The design's Δ table — this week vs the previous-4-week baseline, per metric.
  const aWeekBaseline =
    all.length > 0 && prComplete ? <WeekVsBaselineCard sessions={prSessions} unitSystem={unitSystem} /> : null;
  // Cardio view leads with the route map (the design's "purpose-built, not a skin" rule) —
  // the latest GPS session front-and-centre, from the all-time set so it survives the window.
  const aRoute =
    view === "cardio" && activeMember ? (
      <LatestRouteCard familyId={activeUnit.id} sessions={prSessions} onPick={pickDay} />
    ) : null;
  // Consistency matters on Sport too — the calendar shows there as well as on the hub Overview.
  const aTrainingCalendar =
    isOverview || view === "sport" ? (
      <TrainingCalendarCard
        sessions={prSessions}
        days={trendDays}
        weeklyTarget={g?.weekly_sessions_target ?? 3}
      />
    ) : null;
  const aWearables =
    (isOverview || view === "cardio") && activeMember ? (
      <WearablesCard familyId={activeUnit.id} memberId={activeMember} weekStart={weekStart} />
    ) : null;
  const aHrZones =
    (isOverview || view === "cardio") && activeMember ? (
      <HrZonesCard
        familyId={activeUnit.id}
        memberId={activeMember}
        goal={g}
        birthYear={members.data?.find((m) => m.id === activeMember)?.birth_year ?? null}
        sessions={raw}
      />
    ) : null;
  const aMuscleVolume =
    showStrengthCards && all.length > 0 ? (
      <MuscleVolumeCard sessions={all} catalog={catalog.data ?? []} days={trendDays} />
    ) : null;
  const aSport = view === "sport" ? <SportBreakdownCard sessions={all} /> : null;
  const aClassStats = view === "classes" ? <ClassStatsCard sessions={all} weekStart={weekStart} /> : null;

  const analyticsTabs = (
    [
      {
        key: "overview",
        label: "Overview",
        cards: [
          aRoute,
          aMuscleLandmarks,
          aVolumeTrend,
          aProgressBoard,
          aWeekBaseline,
          aCardioPR,
          aSport,
          view === "sport" ? aTrainingCalendar : null,
          aClassStats,
        ],
      },
      { key: "muscles", label: "Muscles", cards: [aMuscleSets, aMuscleVolume] },
      {
        key: "trends",
        label: "Trends",
        cards: [aVolumeTrend, aExerciseProgress, isOverview ? aTrainingCalendar : null],
      },
      // On the Cardio view itself, this tab holds the zone/device depth (the route + distance
      // trend + PRs already lead its Overview) — so it reads "Zones", not a redundant "Cardio".
      {
        key: "cardio",
        label: view === "cardio" ? "Zones" : "Cardio",
        cards: [view === "cardio" ? null : aCardioPR, aHrZones, aWearables],
      },
    ] as { key: string; label: string; cards: (ReactNode | null)[] }[]
  )
    .map((t) => ({ key: t.key, label: t.label, cards: t.cards.filter((c): c is ReactNode => !!c) }))
    .filter((t) => t.cards.length > 0);
  const activeAnalytics = analyticsTabs.find((t) => t.key === analyticsTab) ?? analyticsTabs[0];
  // `Latest route` (aRoute) already features the newest routed session at the top of Cardio's
  // Overview tab — and that same session's day card sits below it, so the map and the splits
  // table rendered TWICE on one page. Note which session is featured (the same pick as
  // `LatestRouteCard`) so its day card can collapse the repeat; every OTHER routed session
  // keeps its route inline.
  const featuredRouteId =
    aRoute && activeAnalytics?.key === "overview"
      ? prSessions
          .filter((s) => s.has_route)
          .sort((a, b) => b.performed_on.localeCompare(a.performed_on))[0]?.id
      : undefined;

  return (
    <div className="mx-auto max-w-[1040px]">
      {restore.snapshot && (
        <div className="mb-3">
          <FormWriteError id={restoreErrorId} nothingToCorrect write={restore} onRetry={restore.retry}
            onStartNewAfterReview={restore.startNewAfterReview} />
          {/* A definite refusal stored nothing: it can be dismissed so the next waiting Undo runs. */}
          {restore.phase === "failed" && restore.canRetry && !restore.busy && (
            <Button type="button" variant="ghost" size="sm" className="mt-1" onClick={() => restore.clear()}>
              Dismiss
            </Button>
          )}
          {restoreQueue.length > 0 && (
            <p className="mt-1 text-sm text-muted-foreground" role="status">
              {restoreQueue.length === 1 ? "1 more workout is" : `${restoreQueue.length} more workouts are`} waiting to be restored.
            </p>
          )}
        </div>
      )}
      {/* Delete is irreversible on the server, so it is asked for first — one shared
          ConfirmDialog per kind, mounted once for the page rather than once per card, with the
          same copy Android and iOS use. */}
      <ConfirmDialog
        open={pendingSession !== null}
        onOpenChange={(o) => { if (!o) { setPendingSession(null); del.reset(); } }}
        error={deleteFailure(del.error, "Could not delete the workout. Try again.")}
        title="Delete workout"
        description={
          pendingSession
            ? // The route blob is deleted with the session and Undo can't bring it back, so a
              // routed session says so here — the last point where it can still be stopped.
              `Delete “${pendingSession.title || activityLabel(pendingSession.activity_type)}”?` +
              (pendingSession.has_route
                ? " Its GPS track is deleted with it and can't be restored."
                : fromAccount(pendingSession)
                  ? " It came from a connected account and can't be restored."
                  : "")
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => pendingSession && del.mutate(pendingSession)}
      />
      <ConfirmDialog
        open={pendingRoutine !== null}
        onOpenChange={(o) => { if (!o) { setPendingRoutine(null); delRoutine.reset(); } }}
        error={deleteFailure(delRoutine.error, "Could not delete the routine. Try again.")}
        title="Delete routine"
        description={
          pendingRoutine
            ? `Delete the routine “${pendingRoutine.name}”? Logged workouts stay.`
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={delRoutine.isPending}
        onConfirm={() => pendingRoutine && delRoutine.mutate(pendingRoutine.id)}
      />
      <ConfirmDialog
        open={pendingPlan !== null}
        onOpenChange={(o) => { if (!o) { setPendingPlan(null); delPlan.reset(); } }}
        error={deleteFailure(delPlan.error, "Could not delete the plan. Try again.")}
        title="Delete plan"
        description={
          pendingPlan
            ? `Delete the plan “${pendingPlan.name}”? Routines and logged workouts stay.`
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={delPlan.isPending}
        onConfirm={() => pendingPlan && delPlan.mutate(pendingPlan.id)}
      />
      {/* Resume a persisted live session after a reload/crash. */}
      {workoutDraft && workoutDraft.familyId === activeUnit.id && !resumeOpen && !liveWorkoutOpen && (
        <WriteGate block>
          <ResumeWorkoutBanner
            draft={workoutDraft}
            onResume={() => setResumeOpen(true)}
            onDiscard={discardWorkoutDraft}
          />
        </WriteGate>
      )}
      {resumeOpen && workoutDraft && (
        <AddWorkoutDialog
          familyId={activeUnit.id}
          memberId={workoutDraft.memberId}
          loggedOn={workoutDraft.loggedOn}
          priorSessions={draftPrWorkouts.data?.items ?? []}
          live
          draft={workoutDraft}
          fromRoutine={
            workoutDraft.routineId
              ? routines.data?.find((r) => r.id === workoutDraft.routineId)
              : undefined
          }
          open={resumeOpen}
          onOpenChange={(o) => {
            if (!o) setResumeOpen(false);
          }}
          weekMinutes={weekMinutes}
          weekMinutesTarget={g?.weekly_active_minutes_target ?? 150}
        />
      )}

      {/* The hero's sentence changes with the week, so the page's name is its own heading. */}
      <h1 ref={routeHeading} tabIndex={-1} className="sr-only">
        {isOverview ? "Exercise" : `Exercise: ${viewLabel}`}
      </h1>
      {workouts.isLoading ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : (
        <div className="space-y-6">
          {/* (1) Training hero — the ink "instrument" band: ring + load headline + acute:chronic
              gauge + hairline stat index. Leads the page. */}
          <TrainingHero
            eyebrow={isOverview ? "This week" : `${viewLabel} · this week`}
            headline={heroHeadline}
            ringValue={weekMinutes}
            ringMax={weeklyMinTarget}
            ringUnit="min"
            load={load}
            note={load && !load.building ? acwrLabel(load.ratio, load.building) : undefined}
            stats={heroStats}
            topLeft={dayNav}
            actions={heroActions}
          />

          {/* Desktop workspace — a wide analytics column beside a first-class planning rail
              (routines / plans / goal), which replaces the old "Manage" disclosure. Stacks to
              one column below `lg` (planning drops under the analytics). */}
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_340px] lg:items-start">
            <div className="min-w-0 space-y-6">
          {/* Classes view leads with the schedule — booking/what's-next is the point of the
              view (the "purpose-built, not a skin" rule), so it sits above the analytics. */}
          {view === "classes" && (
            <UpcomingClassesCard
              familyId={activeUnit.id}
              members={members.data ?? []}
              defaultMemberId={activeMember}
              events={(classEvents.data ?? []).filter(
                (e) =>
                  e.event_type === "class" &&
                  e.status === "scheduled" &&
                  e.scheduled_for >= todayIso(),
              )}
              onOpen={setDetailEvent}
            />
          )}

          {/* (6) Analytics LEAD the column (under the hero), organised into in-page tabs
              (Overview / Muscles / Trends / Cardio) — each a curated set. The session log sits
              below, matching the design's hierarchy (analytics first, "what I did" after). */}
          {analyticsTabs.length > 0 && activeAnalytics && (
            <section aria-label="Analytics">
              {analyticsTabs.length > 1 && (
                <div className="flex flex-wrap gap-x-6 border-b border-border" role="tablist">
                  {analyticsTabs.map((t) => (
                    <button
                      key={t.key}
                      type="button"
                      role="tab"
                      aria-selected={activeAnalytics.key === t.key}
                      onClick={() => setAnalyticsTab(t.key)}
                      className={cn(
                        "-mb-px border-b-2 py-2.5 text-[13px] font-semibold transition-colors",
                        activeAnalytics.key === t.key
                          ? "border-primary text-foreground"
                          : "border-transparent text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>
              )}
              <div className={cn("space-y-6", analyticsTabs.length > 1 && "mt-6")}>
                {activeAnalytics.cards.map((c, i) => (
                  <div key={i}>{c}</div>
                ))}
              </div>
            </section>
          )}

          {/* (3) The navigated day's sessions — never a blocking empty state once any
              history exists (the first-run BlurredPreview stays for a truly empty page). */}
          {daySessions.length > 0 ? (
            <div className="space-y-4">
              {daySessions.map((s) => (
                <SessionCard
                  key={s.id}
                  s={s}
                  familyId={activeUnit.id}
                  memberId={activeMember}
                  priorSessions={prSessions}
                  routeFeatured={s.id === featuredRouteId}
                  onDelete={() => setPendingSession(s)}
                />
              ))}
            </div>
          ) : all.length === 0 ? (
            <BlurredPreview
              icon={<Dumbbell />}
              title="No workouts logged yet"
              description="Log a workout to start tracking your training — sessions, volume and progress appear like the preview behind this."
              sample="workout"
            />
          ) : (
            <p className="py-1 text-center text-sm text-muted-foreground">
              {day === todayIso() ? "Nothing logged today yet." : "Nothing logged on this day."}
            </p>
          )}

          {/* (4) Session log — this week's sessions, compact (like the design); tap a row to
              jump the day navigator. Full history via the day nav / "Show more". */}
          <RecentWorkoutsFeed
            sessions={week.length > 0 ? week : all}
            history={prSessions}
            unitSystem={unitSystem}
            activeDay={day}
            onPick={pickDay}
            title={week.length > 0 ? "This week's sessions" : "Recent workouts"}
            initialVisible={5}
          />

          <EventDetailDialog
            familyId={activeUnit.id}
            event={detailEvent}
            memberName={
              members.data?.find((m) => m.id === detailEvent?.member_id)?.display_name ?? ""
            }
            onOpenChange={(o) => {
              if (!o) setDetailEvent(null);
            }}
          />

            </div>

            {/* (7) Planning rail — routines, plans, goal & family copying, promoted out of the
                old disclosure into a persistent right-hand column (front-and-centre, not buried). */}
            <aside className="space-y-4">
              {/* Cardio rail leads with saved routes — the view's own "library". */}
              {view === "cardio" && (
                <RecentRoutesCard sessions={prSessions} activeDay={day} onPick={pickDay} />
              )}

              {/* Multi-day program (plan schedule) leads the rail — the design's hierarchy. */}
              {showStrengthCards && (
                <PlansCard
                  familyId={activeUnit.id}
                  memberId={activeMember}
                  day={day}
                  priorSessions={prSessions}
                  routines={routines.data ?? []}
                  plans={plans.data ?? []}
                  lastSession={all[0]}
                  weekMinutes={weekMinutes}
                  minutesTarget={g?.weekly_active_minutes_target ?? 150}
                  onCreate={(body) => {
                    if (createPlan.phase === "failed" && createPlan.fieldErrors) createPlan.correct(body);
                    void createPlan.submit(body);
                  }}
                  planLocked={createPlan.editsLocked}
                  planPending={createPlan.unconfirmed}
                  planBusy={createPlan.busy}
                  plansSaved={plansSaved}
                  onPlanCancelled={createPlan.clear}
                  planStatus={<FormWriteError id={planErrorId} write={createPlan} onRetry={createPlan.retry}
                    onStartNewAfterReview={createPlan.startNewAfterReview} />}
                  onDeletePlan={(plan) => setPendingPlan(plan)}
                />
              )}

              {g && activeMember && (
                <WeeklyGoalCard
                  minutes={weekMinutes}
                  minutesTarget={g.weekly_active_minutes_target}
                  sessions={week.length}
                  sessionsTarget={g.weekly_sessions_target}
                  sets={weekSets}
                  setsTarget={g.weekly_sets_target}
                  action={
                    <WriteGate>
                      <ExerciseGoalDialog familyId={activeUnit.id} memberId={activeMember} goal={g} />
                    </WriteGate>
                  }
                />
              )}

              <RoutinesCard
                familyId={activeUnit.id}
                memberId={activeMember}
                day={day}
                priorSessions={prSessions}
                routines={viewRoutines}
                lastSession={all[0]}
                weekMinutes={weekMinutes}
                minutesTarget={g?.weekly_active_minutes_target ?? 150}
                onDeleteRoutine={(r) => setPendingRoutine(r)}
                onToggleShare={(id, shared) => toggleShare.mutate({ id, shared })}
              />

              {/* Copy-from-family only once a connection actually exists. */}
              {(connections.data ?? []).some((c) => c.status === "accepted") && (
                <WriteGate block>
                  <CopyFromFamilyCard
                    familyId={activeUnit.id}
                    connections={(connections.data ?? []).filter((c) => c.status === "accepted")}
                    locked={copyLocked}
                    busy={copyRoutine.busy}
                    onCopy={(connectionId, routineId) => {
                      if (copyLocked) return;
                      if (copyRoutine.phase === "failed") copyRoutine.clear();
                      setNextCopy({ connectionId, routineId });
                    }}
                  />
                  {copyRoutine.snapshot && (
                    <FormWriteError id={copyErrorId} write={copyRoutine} onRetry={copyRoutine.retry}
                      onStartNewAfterReview={copyRoutine.startNewAfterReview} />
                  )}
                </WriteGate>
              )}
            </aside>
          </div>
        </div>
      )}
    </div>
  );
}

// Activity-family tick colour for session-log rows (the design's coloured left bar).
const VIEW_TICK: Record<string, string> = {
  strength: "bg-primary",
  cardio: "bg-steel",
  classes: "bg-plum",
  sport: "bg-ochre",
};

// "Strength / resistance" → "Strength" — the log's subtitle uses the short family word.
const shortActivityLabel = (t: string) => activityLabel(t).split(" /")[0];

/**
 * The session log — the design's ruled single-line rows: a coloured activity tick,
 * a weekday eyebrow (short date once older than a week), the title · activity (· today),
 * and right-aligned tabular figures (duration · volume/distance · sets) with a PR badge.
 * Reverse-chron, capped with "Show more"; tapping a row jumps the day navigator.
 */
function RecentWorkoutsFeed({
  sessions,
  history,
  unitSystem,
  activeDay,
  onPick,
  title = "Recent workouts",
  initialVisible = 10,
}: {
  sessions: WorkoutSession[];
  history: WorkoutSession[]; // all-time, for prior-best PR counting
  unitSystem: UnitSystem;
  activeDay: string;
  onPick: (day: string) => void;
  title?: string;
  initialVisible?: number;
}) {
  useFormatPreferences();
  const [visible, setVisible] = useState(initialVisible);
  const sorted = useMemo(
    () => [...sessions].sort((a, b) => b.performed_on.localeCompare(a.performed_on)),
    [sessions],
  );
  // Memoized: sessionPrCount scans the full all-time history per row — recomputing it on
  // every page render (day clicks, range changes) causes visible jank on long histories.
  const shown = useMemo(() => sorted.slice(0, visible), [sorted, visible]);
  const prCounts = useMemo(
    () => new Map(shown.map((s) => [s.id, sessionPrCount(s, history)])),
    [shown, history],
  );
  if (sorted.length === 0) return null;
  const today = todayIso();
  const weekAgo = addDays(today, -6);
  return (
    <section aria-label={title} className="border-t border-border pt-5">
      <SectionLabel className="mb-1">{title}</SectionLabel>
      <div className="divide-y divide-border">
        {shown.map((s) => {
          const mins = sessionDurationMinutes(s);
          const vol = sessionVolume(s);
          const dist = s.has_route && s.total_distance_m != null ? s.total_distance_m : sessionDistanceM(s);
          const sets = countedSetCount(s);
          const prs = prCounts.get(s.id) ?? 0;
          const titleLine = [
            s.title || shortActivityLabel(s.activity_type),
            s.title ? shortActivityLabel(s.activity_type) : null,
            s.performed_on === today ? "today" : null,
          ]
            .filter(Boolean)
            .join(" · ");
          const figures = [
            mins > 0 ? formatDuration(sessionDurationSeconds(s)) : null,
            vol > 0
              ? `${Math.round(kgToDisplay(vol, unitSystem)).toLocaleString()} ${weightUnitLabel(unitSystem)}`
              : dist > 0
                ? formatDistance(dist)
                : null,
            sets > 0 ? `${sets} sets` : null,
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            <button
              type="button"
              key={s.id}
              onClick={() => onPick(s.performed_on)}
              aria-label={`Show ${s.title || activityLabel(s.activity_type)} · ${formatDate(s.performed_on)}`}
              className={cn(
                "flex min-h-[46px] w-full items-center gap-3 rounded-lg px-2 py-[9px] text-left transition-colors",
                s.performed_on === activeDay ? "bg-accent" : "hover:bg-muted/60",
              )}
            >
              <span
                aria-hidden
                className={cn(
                  "h-7 w-[3px] shrink-0 rounded-full",
                  VIEW_TICK[activityView(s.activity_type)] ?? "bg-primary",
                )}
              />
              <span className="w-11 shrink-0 text-[10.5px] font-bold uppercase tracking-[0.1em] text-ink-3">
                {s.performed_on >= weekAgo
                  ? formatDate(s.performed_on, { weekday: "short" })
                  : formatDate(s.performed_on, { month: "short", day: "numeric" })}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13.5px] font-semibold">{titleLine}</span>
                {figures && (
                  <span className="block truncate text-xs tabular-nums text-muted-foreground sm:hidden">
                    {figures}
                  </span>
                )}
              </span>
              {figures && (
                <span className="hidden shrink-0 text-[12.5px] tabular-nums text-muted-foreground sm:block">
                  {figures}
                </span>
              )}
              {prs > 0 && (
                <Badge variant="secondary" className="shrink-0 gap-1 font-normal tabular-nums">
                  <Trophy className="size-3" aria-hidden />
                  {prs} PR{prs === 1 ? "" : "s"}
                </Badge>
              )}
            </button>
          );
        })}
      </div>
      {sorted.length > visible && (
        <Button
          variant="ghost"
          size="sm"
          className="mt-1 w-full text-primary"
          onClick={() => setVisible((v) => v + 10)}
        >
          Show more
        </Button>
      )}
    </section>
  );
}

/**
 * (2) A borderless analytics tile — eyebrow label + body over a hairline top divider,
 * composed into the page's two-column analytics grid (a trailing odd tile spans both
 * columns). The grid replacement for a boxed SectionCard.
 */
function AnalyticsTile({
  label,
  action,
  children,
  bodyClassName,
}: {
  label: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  bodyClassName?: string;
}) {
  return (
    <section className="min-w-0 border-t border-border pb-3 pt-5 sm:odd:last:col-span-2">
      <div className="mb-3 flex items-center justify-between gap-3">
        <SectionLabel>{label}</SectionLabel>
        {action}
      </div>
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}

/** Training volume (Σ weight×reps) by primary muscle over the window — spot imbalances. */
function MuscleVolumeCard({
  sessions,
  catalog,
  days,
}: {
  sessions: WorkoutSession[];
  catalog: ExerciseCatalogItem[];
  days: number;
}) {
  const rows = useMemo(() => volumeByMuscle(sessions, catalog), [sessions, catalog]);
  if (rows.length === 0) return null;
  const max = rows[0].volume || 1;
  const label = (m: string) => m.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
  return (
    <AnalyticsTile label={`Volume by muscle · ${days}d`} bodyClassName="space-y-3">
      {rows.map((r) => (
        <div key={r.muscle}>
          <div className="mb-1 flex items-baseline justify-between">
            <span className="text-[12.5px] font-semibold">{label(r.muscle)}</span>
            <span className="text-[11.5px] tabular-nums text-ink-3">{Math.round(r.volume)}</span>
          </div>
          <div className="h-[7px] w-full overflow-hidden rounded-full bg-muted">
            <div className="h-full rounded-full bg-primary" style={{ width: `${(r.volume / max) * 100}%` }} />
          </div>
        </div>
      ))}
    </AnalyticsTile>
  );
}

const MUSCLE_TONE: Record<string, { bar: string; text: string; word: string }> = {
  low: { bar: "bg-ochre", text: "text-ochre", word: "below MEV" },
  optimal: { bar: "bg-sage", text: "text-sage", word: "optimal" },
  high: { bar: "bg-clay", text: "text-clay", word: "over MRV" },
  unknown: { bar: "bg-primary", text: "text-ink-3", word: "" },
};

const muscleLabel = (m: string) => m.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

/**
 * Weekly hard sets per muscle vs volume landmarks (MEV → MRV). A
 * bar per muscle, coloured by whether the week's sets are below maintenance (ochre), in the
 * productive range (sage), or past what's recoverable (clay); ticks mark each muscle's MEV
 * and MRV. Primary muscle scores 1 set, secondary ½. Client-side over the decrypted diary.
 */
function MuscleSetsCard({
  sessions,
  catalog,
  weekStart,
}: {
  sessions: WorkoutSession[];
  catalog: ExerciseCatalogItem[];
  weekStart: string;
}) {
  const rows = useMemo(
    () => setsByMuscle(sessions.filter((s) => s.performed_on >= weekStart), catalog),
    [sessions, catalog, weekStart],
  );
  if (rows.length === 0) return null;
  const scaleMax = Math.max(
    ...rows.map((r) => Math.max(r.sets, MUSCLE_LANDMARKS[r.muscle.toLowerCase()]?.mrv ?? r.sets)),
    12,
  );
  return (
    <SectionCard label="Weekly sets by muscle">
      {/* (4) Two columns when wide — body heat map left, per-muscle bars right. */}
      <div className="grid grid-cols-1 items-center gap-x-10 gap-y-5 md:grid-cols-[minmax(0,300px),minmax(0,1fr)]">
        <MuscleBodyMap sets={rows} />
        <div className="min-w-0 space-y-3">
          {rows.map((r) => {
            const st = muscleSetStatus(r.muscle, r.sets);
            const lm = MUSCLE_LANDMARKS[r.muscle.toLowerCase()];
            const t = MUSCLE_TONE[st];
            return (
              <div key={r.muscle}>
                <div className="mb-1 flex items-baseline justify-between gap-2">
                  <span className="text-[12.5px] font-semibold">{muscleLabel(r.muscle)}</span>
                  <span className="text-[11.5px] tabular-nums">
                    <span className={cn("font-semibold", t.text)}>{r.sets}</span>
                    <span className="text-ink-3"> sets{t.word ? ` · ${t.word}` : ""}</span>
                  </span>
                </div>
                <div
                  className="relative h-[8px] w-full overflow-hidden rounded-full bg-muted"
                  role="img"
                  aria-label={`${muscleLabel(r.muscle)}: ${r.sets} sets this week${
                    lm ? `, target ${lm.mev} to ${lm.mrv}, ${t.word || "no landmark"}` : ""
                  }`}
                >
                  <div
                    className={cn("h-full rounded-full", t.bar)}
                    style={{ width: `${Math.min(100, (r.sets / scaleMax) * 100)}%` }}
                  />
                  {lm && (
                    <>
                      <span
                        className="absolute top-0 h-full w-px bg-ink-1/45"
                        style={{ left: `${(lm.mev / scaleMax) * 100}%` }}
                      />
                      <span
                        className="absolute top-0 h-full w-px bg-ink-1/45"
                        style={{ left: `${(lm.mrv / scaleMax) * 100}%` }}
                      />
                    </>
                  )}
                </div>
              </div>
            );
          })}
          <p className="pt-1 text-[11px] leading-snug text-ink-3">
            Ticks mark each muscle's <strong>MEV</strong> (minimum sets to grow) and{" "}
            <strong>MRV</strong> (most you can recover from). Aim to sit between them.
          </p>
        </div>
      </div>
    </SectionCard>
  );
}

/**
 * Training-consistency heatmap (GitHub-style, one cell per day over the window) + current and
 * longest workout streaks. Spans all activity types (Overview). Cell intensity = sessions that
 * day. Client-side over `performed_on` dates.
 */
function TrainingCalendarCard({
  sessions,
  days,
  weeklyTarget,
}: {
  sessions: WorkoutSession[];
  days: number;
  weeklyTarget: number;
}) {
  useFormatPreferences();
  const { grid, streak, trained, weeksOnTarget } = useMemo(() => {
    const counts = new Map<string, number>();
    for (const s of sessions) counts.set(s.performed_on, (counts.get(s.performed_on) ?? 0) + 1);
    const end = todayIso();
    // whole weeks: pad the start back to a Monday so columns line up
    const span = Math.max(days, 28);
    let start = addDays(end, -(span - 1));
    start = startOfWeek(start);
    const cells: { date: string; count: number }[] = [];
    for (let d = start; d <= end; d = addDays(d, 1)) cells.push({ date: d, count: counts.get(d) ?? 0 });
    // chunk into weeks (columns) of 7 (Mon..Sun)
    const weeks: { date: string; count: number }[][] = [];
    for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
    return {
      grid: weeks,
      streak: workoutStreak(sessions, end),
      trained: trainingDays(sessions).size,
      weeksOnTarget: weeklyGoalStreak(sessions, weeklyTarget, end),
    };
  }, [sessions, days, weeklyTarget]);
  const scroller = useNewestInView<HTMLDivElement>(`${grid[0][0].date}/${trained > 0}`);
  if (trained === 0) return null;
  const months = gridMonthLabels(grid.map(wk => wk.map(c => c.date)), grid[0][0].date, todayIso());
  const shade = (c: number) =>
    c <= 0 ? "bg-muted" : c === 1 ? "bg-sage/45" : c === 2 ? "bg-sage/70" : "bg-sage";
  return (
    <AnalyticsTile label="Training calendar">
      {/* Headline consistency stat = consecutive weeks meeting the sessions goal;
          the day streak stays as a secondary line. */}
      <div className="grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-2">
        <Stat label="Weeks on target" value={`${weeksOnTarget}`} sub={`≥${weeklyTarget}/week`} />
        <Stat label="Day streak" value={`${streak.current}`} />
        <Stat label="Longest" value={`${streak.longest}`} />
        <Stat label="Days trained" value={`${trained}`} />
      </div>
      <div ref={scroller} className="mt-4 overflow-x-auto">
        <div className="mb-1 flex gap-[3px]" aria-hidden>
          {grid.map((wk, i) => (
            <span key={wk[0].date} className={cn("flex w-[11px] flex-none whitespace-nowrap text-[10px] leading-none text-ink-3", i >= grid.length - 2 && "justify-end")}>{months.get(i)}</span>
          ))}
        </div>
        <div className="flex gap-[3px]" aria-hidden>
          {grid.map((wk, i) => (
            <div key={i} className="flex flex-col gap-[3px]">
              {wk.map((c) => (
                <span
                  key={c.date}
                  className={cn("h-[11px] w-[11px] rounded-[2px]", shade(c.count))}
                  title={`${formatDate(c.date)}${c.count ? ` · ${c.count} workout${c.count > 1 ? "s" : ""}` : ""}`}
                />
              ))}
            </div>
          ))}
        </div>
      </div>
      <div className="mt-2 flex items-center gap-1.5 text-[10.5px] text-ink-3">
        <span>Less</span>
        <span className="h-[10px] w-[10px] rounded-[2px] bg-muted" />
        <span className="h-[10px] w-[10px] rounded-[2px] bg-sage/45" />
        <span className="h-[10px] w-[10px] rounded-[2px] bg-sage/70" />
        <span className="h-[10px] w-[10px] rounded-[2px] bg-sage" />
        <span>More</span>
      </div>
    </AnalyticsTile>
  );
}

/** Cardio personal-record board — biggest single distance / duration / elevation, fastest
 *  pace and biggest week, over the loaded window. Reads Tier-0 route summaries where present. */
function CardioPRCard({ sessions }: { sessions: WorkoutSession[] }) {
  const pr = useMemo(() => cardioPRs(sessions), [sessions]);
  if (sessions.length === 0 || pr.longestDistanceM <= 0) return null;
  // (3) Borderless stat tiles — tiny muted eyebrow, big serif numeral, no boxes-in-boxes.
  const tiles: { label: string; value: string }[] = [
    { label: "Longest", value: formatDistance(pr.longestDistanceM) },
    {
      label: "Fastest pace",
      value: pr.fastestPaceSecPerKm != null ? formatPace(1000, pr.fastestPaceSecPerKm) : "—",
    },
    { label: "Most climb", value: `${Math.round(pr.mostElevationM)} m` },
    { label: "Longest time", value: formatDuration(pr.longestDurationSec) },
    { label: "Biggest week", value: formatDistance(pr.biggestWeekM) },
  ];
  return (
    <AnalyticsTile label="Personal records">
      <div className="grid grid-cols-2 gap-x-6 gap-y-5">
        {tiles.map((t) => (
          <Stat key={t.label} label={t.label} value={t.value} />
        ))}
      </div>
    </AnalyticsTile>
  );
}

/** Activity-type breakdown (Sport & other view) — minutes + sessions per activity_type. Fills
 *  the previously analytics-free Sport view. */
function SportBreakdownCard({ sessions }: { sessions: WorkoutSession[] }) {
  const rows = useMemo(() => activityBreakdown(sessions), [sessions]);
  if (rows.length === 0) return null;
  const max = rows[0].minutes || 1;
  return (
    <AnalyticsTile label="By activity" bodyClassName="space-y-3">
      {rows.map((r) => (
        <div key={r.activity}>
          <div className="mb-1 flex items-baseline justify-between">
            <span className="text-[12.5px] font-semibold">{activityLabel(r.activity)}</span>
            <span className="text-[11.5px] tabular-nums text-ink-3">
              {Math.round(r.minutes)} min · {r.sessions}×
            </span>
          </div>
          <div className="h-[7px] w-full overflow-hidden rounded-full bg-muted">
            <div className="h-full rounded-full bg-primary" style={{ width: `${(r.minutes / max) * 100}%` }} />
          </div>
        </div>
      ))}
    </AnalyticsTile>
  );
}

function ExerciseProgressCard({ sessions }: { sessions: WorkoutSession[] }) {
  const formatContext = useFormatPreferences();
  const { user } = useAuth();
  const unitSystem: UnitSystem = user?.unit_system === "imperial" ? "imperial" : "metric";
  const unit = weightUnitLabel(unitSystem);
  const names = useMemo(() => exerciseNames(sessions), [sessions]);
  const [selected, setSelected] = useState("");
  const active = selected && names.includes(selected) ? selected : (names[0] ?? "");

  const progression = useMemo(
    () => (active ? exerciseProgression(sessions, active) : []),
    [sessions, active],
  );
  const prs = useMemo(() => (active ? exercisePRs(sessions, active) : null), [sessions, active]);

  // Map progression to the shape MeasurementChart renders (e1RM for lifts, else top reps).
  // Weight values are display-converted so the chart + its axis read in the user's unit.
  const chartData: Measurement[] = useMemo(
    () =>
      progression.map((p, i) => ({
        id: `prog-${i}`,
        member_id: "",
        metric_type: "other",
        custom_metric: active,
        unit: prs?.hasWeight ? unit : null,
        measured_at: civilNoonIso(p.date),
        value: prs?.hasWeight ? kgToDisplay(p.e1rm, unitSystem) : p.topReps,
        value2: null,
        notes: null,
        source: "manual",
        source_id: null,
        source_label: null,
      })),
    [progression, prs, active, unit, unitSystem, formatContext],
  );

  // Trend-delta chip: latest est-1RM (or top reps), tinted by change vs a month-scale
  // baseline — the shared, twin-pinned `progressTrendBaseline` rule.
  const latestPt = progression[progression.length - 1];
  const baselinePt = useMemo(() => progressTrendBaseline(progression), [progression]);
  const metricOf = (p: (typeof progression)[number]) => (prs?.hasWeight ? p.e1rm : p.topReps);
  const latestVal = latestPt
    ? Math.round(prs?.hasWeight ? kgToDisplay(metricOf(latestPt), unitSystem) : metricOf(latestPt))
    : 0;
  const trendUp = latestPt && baselinePt ? metricOf(latestPt) >= metricOf(baselinePt) : true;

  if (names.length === 0) return null;

  return (
    <SectionCard
      label="Exercise progress"
      action={
        // A native <select> is as wide as its longest option, and an exercise name can be 160
        // chars. `min-w-0` lets it shrink to the space the card header actually has — a
        // viewport-keyed max-width can't, because this card is far narrower than the viewport.
        <Select
          className="w-auto min-w-0 truncate"
          value={active}
          onChange={(e) => setSelected(e.target.value)}
          aria-label="Exercise to chart"
        >
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </Select>
      }
      bodyClassName="space-y-4"
    >
      {prs && (
        <div className="grid grid-cols-2 gap-3">
          {prs.hasWeight ? (
            <>
              <Stat
                label="Best weight"
                value={prs.bestWeight ? `${kgToDisplay(prs.bestWeight, unitSystem)} ${unit}` : "—"}
                sub={prs.bestWeight ? `×${prs.bestWeightReps}` : undefined}
              />
              <Stat
                label="Best e1RM"
                value={prs.bestE1RM ? `${kgToDisplay(prs.bestE1RM, unitSystem)} ${unit}` : "—"}
                sub="est."
              />
              <Stat
                label="Best volume"
                value={
                  prs.bestVolume
                    ? `${Math.round(kgToDisplay(prs.bestVolume, unitSystem)).toLocaleString()} ${unit}`
                    : "—"
                }
                sub="one session"
              />
              <Stat
                label="Best reps"
                value={prs.bestReps ? `${prs.bestReps}` : "—"}
                sub={prs.bestRepsWeight ? `@${kgToDisplay(prs.bestRepsWeight, unitSystem)} ${unit}` : undefined}
              />
            </>
          ) : (
            <>
              <Stat label="Best reps" value={prs.bestReps ? `${prs.bestReps}` : "—"} />
              <Stat
                label="Best volume"
                value={prs.bestVolume ? `${Math.round(prs.bestVolume).toLocaleString()}` : "—"}
                sub="one session"
              />
            </>
          )}
        </div>
      )}
      {chartData.length >= 2 ? (
        <figure className="w-full">
          <div className="mb-1 flex items-center justify-between gap-2">
            <figcaption className="text-sm text-muted-foreground">
              {prs?.hasWeight ? "Estimated 1RM" : "Top set reps"} over time
            </figcaption>
            <span
              className={cn(
                "inline-flex items-center gap-1 text-[12px] font-semibold",
                trendUp ? "text-sage" : "text-clay",
              )}
            >
              {trendUp ? (
                <TrendingUp className="size-3.5" />
              ) : (
                <TrendingDown className="size-3.5" />
              )}
              {latestVal}
              {prs?.hasWeight ? ` ${unit}` : ""}
            </span>
          </div>
          <MeasurementChart
        spokenTrend
            data={chartData}
            refLow={null}
            refHigh={null}
            yLabel={prs?.hasWeight ? `Est. 1RM (${unit})` : "Top set reps"}
          />
        </figure>
      ) : (
        <p className="py-2 text-center text-sm text-muted-foreground">
          Log this exercise on another day to see a progression trend.
        </p>
      )}
    </SectionCard>
  );
}

function RoutinesCard({
  familyId,
  memberId,
  day,
  priorSessions,
  routines,
  lastSession,
  weekMinutes,
  minutesTarget,
  onDeleteRoutine,
  onToggleShare,
}: {
  familyId: string;
  memberId: string;
  day: string;
  priorSessions: WorkoutSession[];
  routines: WorkoutRoutine[];
  lastSession?: WorkoutSession;
  weekMinutes?: number;
  minutesTarget?: number;
  onDeleteRoutine: (routine: WorkoutRoutine) => void;
  onToggleShare: (id: string, shared: boolean) => void;
}) {
  if (routines.length === 0 && !lastSession) return null;
  return (
    <SectionCard
      label="Routines"
      action={
        lastSession && (
          <WriteGate>
            <AddWorkoutDialog
              familyId={familyId}
              memberId={memberId}
              loggedOn={day}
              priorSessions={priorSessions}
              initialExercises={sessionToExercises(lastSession)}
              initialActivity={lastSession.activity_type}
              initialTitle={lastSession.title ?? undefined}
              weekMinutes={weekMinutes}
              weekMinutesTarget={minutesTarget}
              trigger={
                <Button variant="outline" size="sm">
                  <Repeat className="size-4" /> Repeat last
                </Button>
              }
            />
          </WriteGate>
        )
      }
      bodyClassName="space-y-1"
    >
      {routines.length === 0 ? (
        <p className="py-1 text-sm text-muted-foreground">
          No saved routines yet — log a workout and tap “Save as routine”.
        </p>
      ) : (
        routines.map((r) => (
          <div key={r.id} className="flex items-center justify-between gap-2 rounded-md px-2 py-1.5 hover:bg-muted">
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{r.name}</p>
              <p className="truncate text-xs text-muted-foreground">
                {activityLabel(r.activity_type)} · {r.exercises.length} exercise
                {r.exercises.length === 1 ? "" : "s"}
              </p>
            </div>
            <WriteGate block>
              <div className="flex shrink-0 items-center gap-1">
                <label
                  className="flex items-center gap-1.5 text-xs text-muted-foreground"
                  title="Let connected family copy this routine"
                >
                  <Switch
                    checked={r.shared}
                    onCheckedChange={(v) => onToggleShare(r.id, v)}
                    aria-label={`Share ${r.name} with connections`}
                  />
                  Share
                </label>
                <AddWorkoutDialog
                  familyId={familyId}
                  memberId={memberId}
                  loggedOn={day}
                  priorSessions={priorSessions}
                  initialExercises={routineToExercises(r)}
                  initialActivity={r.activity_type}
                  initialTitle={r.name}
                  fromRoutine={r}
                  weekMinutes={weekMinutes}
                  weekMinutesTarget={minutesTarget}
                  trigger={
                    <Button variant="ghost" size="sm">
                      Start
                    </Button>
                  }
                />
                {/* Edit the routine template itself — prefilled editor in routine-edit mode. */}
                <AddWorkoutDialog
                  familyId={familyId}
                  memberId={memberId}
                  loggedOn={day}
                  priorSessions={priorSessions}
                  routineEdit={r}
                  trigger={
                    <Button variant="ghost" size="icon" aria-label={`Edit routine ${r.name}`}>
                      <Pencil className="size-4" />
                    </Button>
                  }
                />
                <Button variant="ghost" size="icon" aria-label="Delete routine" onClick={() => onDeleteRoutine(r)}>
                  <Trash2 className="size-4" />
                </Button>
              </div>
            </WriteGate>
          </div>
        ))
      )}
    </SectionCard>
  );
}

function PlansCard({
  familyId,
  memberId,
  day,
  priorSessions,
  routines,
  plans,
  lastSession,
  weekMinutes,
  minutesTarget,
  onCreate,
  planLocked,
  planPending,
  planBusy,
  plansSaved,
  onPlanCancelled,
  planStatus,
  onDeletePlan,
}: {
  familyId: string;
  memberId: string;
  day: string;
  priorSessions: WorkoutSession[];
  routines: WorkoutRoutine[];
  plans: WorkoutPlan[];
  lastSession?: WorkoutSession;
  weekMinutes?: number;
  minutesTarget?: number;
  onCreate: (body: WorkoutPlanCreate) => void;
  planLocked: boolean;
  planPending: boolean;
  planBusy: boolean;
  plansSaved: number;
  onPlanCancelled: () => void;
  planStatus: ReactNode;
  onDeletePlan: (plan: WorkoutPlan) => void;
}) {
  const routineById = (id: string | null | undefined) =>
    id ? routines.find((r) => r.id === id) : undefined;
  // "Up next" = the day after the one whose routine matches your most recent session's
  // title (starting a routine titles the session after it). Falls back to day 1.
  const nextIndex = (plan: WorkoutPlan): number => {
    const pDays = plan.days ?? [];
    const lastTitle = lastSession?.title ?? null;
    if (!lastTitle || pDays.length === 0) return 0;
    const i = pDays.findIndex((d) => routineById(d.routine_id)?.name === lastTitle);
    return i >= 0 ? (i + 1) % pDays.length : 0;
  };

  if (plans.length === 0 && routines.length === 0) return null;

  return (
    <SectionCard
      label="Training plans"
      action={
        <WriteGate>
          <CreatePlanDialog routines={routines} onCreate={onCreate} locked={planLocked} pending={planPending} busy={planBusy}
            saved={plansSaved} onCancelled={onPlanCancelled} status={planStatus} />
        </WriteGate>
      }
      bodyClassName="space-y-3"
    >
      {plans.length === 0 ? (
        <p className="py-1 text-sm text-muted-foreground">
          No plans yet — build a multi-day program (Push/Pull/Legs, Upper/Lower) from your routines.
        </p>
      ) : (
        plans.map((plan) => {
          const upNext = nextIndex(plan);
          return (
            <div key={plan.id} className="rounded-lg border p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium">{plan.name}</p>
                  {plan.notes && (
                    <p className="truncate text-xs text-muted-foreground">{plan.notes}</p>
                  )}
                </div>
                <WriteGate>
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="Delete plan"
                    onClick={() => onDeletePlan(plan)}
                  >
                    <Trash2 className="size-4" />
                  </Button>
                </WriteGate>
              </div>
              <div className="mt-2 space-y-1">
                {(plan.days ?? []).map((d, i) => {
                  const r = routineById(d.routine_id);
                  return (
                    <div
                      key={i}
                      className={cn(
                        "flex items-center justify-between gap-2 rounded-md px-2 py-1.5",
                        i === upNext ? "bg-accent" : "hover:bg-muted",
                      )}
                    >
                      <div className="min-w-0">
                        <p className="flex items-center gap-1.5 truncate text-sm">
                          {d.label}
                          {i === upNext && (
                            <Badge variant="secondary" className="font-normal">
                              Up next
                            </Badge>
                          )}
                        </p>
                        <p className="truncate text-xs text-muted-foreground">
                          {r ? r.name : "Rest / no routine"}
                        </p>
                      </div>
                      {r && (
                        <WriteGate>
                          <AddWorkoutDialog
                            familyId={familyId}
                            memberId={memberId}
                            loggedOn={day}
                            priorSessions={priorSessions}
                            initialExercises={routineToExercises(r)}
                            initialActivity={r.activity_type}
                            initialTitle={r.name}
                            fromRoutine={r}
                            weekMinutes={weekMinutes}
                            weekMinutesTarget={minutesTarget}
                            trigger={
                              <Button variant={i === upNext ? "default" : "ghost"} size="sm">
                                Start
                              </Button>
                            }
                          />
                        </WriteGate>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })
      )}
    </SectionCard>
  );
}

function CreatePlanDialog({
  routines,
  onCreate,
  locked,
  pending,
  busy,
  saved,
  onCancelled,
  status,
}: {
  routines: WorkoutRoutine[];
  onCreate: (body: WorkoutPlanCreate) => void;
  /** The create is in flight or its outcome is unknown: the plan Retry resends stays as shown. */
  locked: boolean;
  /** An attempt may be stored: leaving needs confirmation. */
  pending: boolean;
  /** The send is in flight: the dialog cannot close until it answers (as the upload dialogs). */
  busy: boolean;
  /** Bumped by the host when a plan create is acknowledged: close and start clean. */
  saved: number;
  onCancelled: () => void;
  status: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const savedSeen = useRef(saved);
  useEffect(() => {
    if (saved === savedSeen.current) return;
    savedSeen.current = saved;
    reset();
    setOpen(false);
  }, [saved]);
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [days, setDays] = useState<{ label: string; routine_id: string | null }[]>([
    { label: "Day 1", routine_id: null },
  ]);

  const reset = () => {
    setName("");
    setNotes("");
    setDays([{ label: "Day 1", routine_id: null }]);
  };

  const submit = () => {
    const cleaned = days
      .map((d) => ({ label: d.label.trim(), routine_id: d.routine_id }))
      .filter((d) => d.label.length > 0);
    if (!name.trim() || cleaned.length === 0) return;
    onCreate({ name: name.trim(), notes: notes.trim() || null, days: cleaned });
  };

  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && busy) return;
        if (!o && pending) { setConfirmLeave(true); return; }
        if (!o) onCancelled();
        setOpen(o);
        if (o && !pending) reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" disabled={routines.length === 0}>
          <Plus className="size-4" /> New plan
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New training plan</DialogTitle>
          <DialogDescription>
            Name the program and add a day per session, each pointing at a saved routine.
          </DialogDescription>
        </DialogHeader>
        <fieldset disabled={locked} className="mt-4 min-w-0 space-y-3">
          <Input placeholder="Plan name (e.g. PPL)" value={name} onChange={(e) => setName(e.target.value)} />
          <Input placeholder="Notes (optional)" value={notes} onChange={(e) => setNotes(e.target.value)} />
          <div className="space-y-2">
            {days.map((d, i) => (
              <div key={i} className="flex items-center gap-2">
                <Input
                  className="w-28"
                  placeholder={`Day ${i + 1}`}
                  value={d.label}
                  onChange={(e) =>
                    setDays((prev) => prev.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))
                  }
                />
                <Select
                  className="flex-1"
                  value={d.routine_id ?? ""}
                  onChange={(e) =>
                    setDays((prev) =>
                      prev.map((x, j) => (j === i ? { ...x, routine_id: e.target.value || null } : x)),
                    )
                  }
                >
                  <option value="">Rest / no routine</option>
                  {routines.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name}
                    </option>
                  ))}
                </Select>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Remove day"
                  onClick={() => setDays((prev) => prev.filter((_, j) => j !== i))}
                  disabled={days.length === 1}
                >
                  <Trash2 className="size-4" />
                </Button>
              </div>
            ))}
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                setDays((prev) => [...prev, { label: `Day ${prev.length + 1}`, routine_id: null }])
              }
            >
              <Plus className="size-4" /> Add day
            </Button>
          </div>
          <Button className="w-full" onClick={submit} disabled={!name.trim() || locked}>
            Create plan
          </Button>
        </fieldset>
        {status}
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => { onCancelled(); reset(); setOpen(false); }} />
    </>
  );
}

function CopyFromFamilyCard({
  familyId,
  connections,
  locked,
  busy,
  onCopy,
}: {
  familyId: string;
  connections: Connection[];
  /** A copy is in flight or its outcome is unknown: Retry (the host's presenter) is the action. */
  locked: boolean;
  /** The frozen copy is on the wire: the button says so in text, so a screen reader announces it. */
  busy: boolean;
  onCopy: (connectionId: string, routineId: string) => void;
}) {
  return (
    <SectionCard label="Copy from family" bodyClassName="space-y-3">
      {connections.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Nothing to copy yet. Connect with family in Connections — when they share a routine, it
          shows up here to copy into your own.
        </p>
      ) : (
        connections.map((c) => (
          <ConnectionSharedRoutines key={c.id} familyId={familyId} connection={c} locked={locked} busy={busy} onCopy={onCopy} />
        ))
      )}
    </SectionCard>
  );
}

function ConnectionSharedRoutines({
  familyId,
  connection,
  locked,
  busy,
  onCopy,
}: {
  familyId: string;
  connection: Connection;
  locked: boolean;
  busy: boolean;
  onCopy: (connectionId: string, routineId: string) => void;
}) {
  const shared = useQuery({
    queryKey: ["shared-routines", familyId, connection.id],
    queryFn: () => api.listSharedRoutines(familyId, connection.id),
  });
  const routines = shared.data ?? [];
  return (
    <div>
      <p className="mb-1 text-xs font-medium text-muted-foreground">
        {connection.other_family_name}
      </p>
      {routines.length === 0 && (
        <p className="px-2 py-1.5 text-sm text-muted-foreground">
          {shared.isLoading ? "Loading…" : "No shared routines."}
        </p>
      )}
      <div className="space-y-1">
        {routines.map((r) => (
          <div
            key={r.id}
            className="flex items-center justify-between gap-2 rounded-md px-2 py-1.5 hover:bg-muted"
          >
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{r.name}</p>
              <p className="truncate text-xs text-muted-foreground">
                {activityLabel(r.activity_type)} · {r.exercises.length} exercise
                {r.exercises.length === 1 ? "" : "s"}
              </p>
            </div>
            <Button variant="ghost" size="sm" disabled={locked} onClick={() => onCopy(connection.id, r.id)}>
              {busy ? "Copying…" : "Copy"}
            </Button>
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * "From your wearables" — read-only context in the exercise hub, sourced from measurements a
 * watch / health app synced (source device|health_app), NOT manually logged. Gives the exercise
 * tab passive-activity signal (steps, active calories, heart rate) alongside logged workouts.
 * Renders nothing for a member with no wearable ever connected, so it stays out of the way.
 */
function WearablesCard({
  familyId,
  memberId,
  weekStart,
}: {
  familyId: string;
  memberId: string;
  weekStart: string;
}) {
  useFormatPreferences();
  const zone = effectiveTimeZone();
  const accountDate = todayIso();
  const weekWindow = useMemo(() => measurementFetchBounds({preset: "custom", start: weekStart, end: accountDate}, zone), [weekStart, accountDate, zone]);
  const measurements = useQuery({
    queryKey: ["measurements", familyId, memberId, "wearables", weekWindow.start, weekWindow.end, weekWindow.tz],
    queryFn: () => api.listMeasurements(familyId, { member_id: memberId, start: weekWindow.start, end: weekWindow.end, tz: weekWindow.tz }),
    enabled: !!familyId && !!memberId,
  });
  // Only readings that genuinely came off a device / health app — that's what "wearable" means here.
  const synced = useMemo(
    () =>
      (measurements.data ?? []).filter(
        (m) => m.source === "device" || m.source === "health_app",
      ),
    [measurements.data],
  );
  const week = useMemo(
    () => synced.filter(m => measurementContains(Date.parse(m.measured_at), weekWindow)),
    [synced, weekWindow],
  );

  if (!synced.length) return null; // no wearable connected → nothing to show

  const checked = week.flatMap((m) => { const row = measurementForComputation(m); return row ? [row] : []; });
  // One source per day: the phone and a cloud wearable both report the same steps.
  const dayOf = (m: Measurement) => isoDateInZone(Date.parse(m.measured_at), weekWindow.tz) ?? "";
  const stepsRows = countedInDayTotal(checked.filter((m) => m.metric_type === "steps"), dayOf);
  const steps = stepsRows.length ? stepsRows.reduce((s, m) => s + m.value, 0) : null;
  const calorieValues = countedInDayTotal(week.filter((m) => expendedEnergyKcal(m) != null), dayOf)
    .map((m) => expendedEnergyKcal(m) ?? 0);
  const calories = calorieValues.length ? calorieValues.reduce((s, v) => s + v, 0) : null;
  const hrRows = checked.filter((m) => m.metric_type === "heart_rate");
  const avgHr = hrRows.length ? Math.round(hrRows.reduce((s, m) => s + m.value, 0) / hrRows.length) : null;
  const relevant = week.filter((m) => m.metric_type === "steps" || m.metric_type === "heart_rate" || m.metric_type === "calories_burned" || (m.metric_type === "other" && m.custom_metric === "calories_burned"));
  const excluded = relevant.filter((m) => !measurementForComputation(m)).length;
  const otherEnergy = relevant.filter((m) => m.metric_type === "other" && measurementForComputation(m) && m.unit !== "kcal").length;
  const tiles: { label: string; value: string }[] = [];
  if (week.some((m) => m.metric_type === "steps")) tiles.push({ label: "Steps", value: steps != null ? Math.round(steps).toLocaleString() : "—" });
  if (week.some((m) => m.metric_type === "calories_burned" || (m.metric_type === "other" && m.custom_metric === "calories_burned"))) tiles.push({ label: "Active kcal", value: calories != null ? Math.round(calories).toLocaleString() : "—" });
  if (week.some((m) => m.metric_type === "heart_rate")) tiles.push({ label: "Avg heart rate", value: avgHr != null ? `${avgHr} bpm` : "—" });

  const lastSync = synced.reduce(
    (a, m) => (m.measured_at > a ? m.measured_at : a),
    synced[0].measured_at,
  );

  return (
    <AnalyticsTile label="From your wearables" bodyClassName="space-y-4">
      {tiles.length ? (
        <div className="grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-3">
          {tiles.map((t) => (
            <Stat key={t.label} label={t.label} value={t.value} />
          ))}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">No synced activity yet this week.</p>
      )}
      {excluded > 0 && <p className="text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      {otherEnergy > 0 && <p className="text-xs text-muted-foreground">{otherEnergy} reading{otherEnergy === 1 ? "" : "s"} in other units excluded from kcal calculations.</p>}
      <p className="text-[11px] text-muted-foreground">
        Synced from your connected devices · last sync {formatDate(lastSync)}
      </p>
    </AnalyticsTile>
  );
}

const ZONE_BAR: Record<number, string> = {
  1: "bg-steel",
  2: "bg-primary",
  3: "bg-sage",
  4: "bg-ochre",
  5: "bg-clay",
};

/** Heart-rate training zones — where the person's heart_rate readings sit across the five
 *  Karvonen zones. Needs a max HR (an explicit goal override, else 220−age); prompts to set
 *  one otherwise. HONESTY: only readings whose timestamp falls inside a logged session
 *  window (started_at..ended_at — live sessions and imported routes both stamp these) count
 *  as training zones; with none, the card stays but retitles "All-day heart rate". */
function HrZonesCard({
  familyId,
  memberId,
  goal,
  birthYear,
  sessions,
}: {
  familyId: string;
  memberId: string;
  goal: WorkoutGoal | undefined;
  birthYear: number | null;
  sessions: WorkoutSession[];
}) {
  const windows = useMemo(
    () =>
      sessions
        .filter((s) => s.started_at && s.ended_at)
        .map((s) => [s.started_at as string, s.ended_at as string] as const),
    [sessions],
  );
  const zone = effectiveTimeZone();
  const accountDate = todayIso();
  const dayWindow = useMemo(() => measurementFetchBounds({preset: "custom", start: accountDate, end: accountDate}, zone), [accountDate, zone]);
  const zoneStart = windows.length
    ? new Date(Math.min(...windows.map(([a]) => Date.parse(a)))).toISOString()
    : dayWindow.start;
  const zoneEnd = windows.length
    ? new Date(Math.max(...windows.map(([, b]) => Date.parse(b)))).toISOString()
    : dayWindow.end;
  const measurements = useQuery({
    queryKey: ["measurements", familyId, memberId, "hr-zones", zoneStart, zoneEnd, dayWindow.tz],
    queryFn: () => api.listMeasurements(familyId, { member_id: memberId, metric_type: "heart_rate", start: zoneStart, end: zoneEnd, tz: dayWindow.tz }),
    enabled: !!familyId && !!memberId,
  });
  const { hr, inSession, excluded, originalCount } = useMemo(() => {
    const rows = (measurements.data ?? []).filter((m) => m.metric_type === "heart_rate");
    const scoped = windows.length ? rows.filter((m) =>
      windows.some(([a, b]) => Date.parse(m.measured_at) >= Date.parse(a) && Date.parse(m.measured_at) < Date.parse(b)),
    ) : rows.filter(m => measurementContains(Date.parse(m.measured_at), dayWindow));
    const checked = scoped.flatMap((m) => { const row = measurementForComputation(m); return row ? [row] : []; });
    return { hr: checked.map((m) => m.value), inSession: windows.length > 0, excluded: scoped.length - checked.length, originalCount: scoped.length };
  }, [measurements.data, windows, dayWindow]);
  const maxHr = resolveMaxHr(goal?.max_hr_override, birthYear, Number(todayIso().slice(0, 4)));
  if (!hr.length) return originalCount ? <AnalyticsTile label={inSession ? "Heart-rate zones" : "All-day heart rate"}><p>Heart-rate zones unavailable.</p><p>{excluded} excluded from calculations — Unit needs review.</p></AnalyticsTile> : null;

  const cardLabel = inSession ? "Heart-rate zones" : "All-day heart rate";

  if (maxHr == null) {
    return (
      <AnalyticsTile label={cardLabel}>
        <p className="text-sm text-muted-foreground">
          Set your max heart rate (or a birth year) to see training zones — open{" "}
          <span className="font-medium">Set a goal</span> above to add it.
        </p>
      </AnalyticsTile>
    );
  }

  const bounds = hrZoneBounds(maxHr, goal?.resting_hr);
  const dist = zoneDistribution(hr, bounds);
  const total = dist.reduce((a, b) => a + b, 0) || 1;
  const summary = bounds
    .map((b, i) => `Zone ${b.zone} ${b.name} ${b.low}–${b.high} bpm: ${Math.round((dist[i] / total) * 100)}%`)
    .join("; ");

  return (
    <AnalyticsTile label={cardLabel} bodyClassName="space-y-2.5">
      {excluded > 0 && <p className="text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      <div role="img" aria-label={`${cardLabel} distribution. ${summary}`} className="space-y-2">
        {bounds.map((b, i) => {
          const pct = Math.round((dist[i] / total) * 100);
          return (
            <div key={b.zone} className="flex items-center gap-2">
              <span className="w-24 shrink-0 text-[11px] font-medium text-muted-foreground">
                Z{b.zone} · {b.name}
              </span>
              <div className="h-4 flex-1 overflow-hidden rounded bg-muted" aria-hidden>
                <div className={`h-full ${ZONE_BAR[b.zone]}`} style={{ width: `${pct}%` }} />
              </div>
              <span className="w-24 shrink-0 text-right text-[11px] tabular-nums text-muted-foreground">
                {b.low}–{b.high} · {pct}%
              </span>
            </div>
          );
        })}
      </div>
      <p className="text-[11px] text-muted-foreground">
        Across {total} {inSession ? "in-workout" : ""} heart-rate reading{total === 1 ? "" : "s"} ·
        max HR {maxHr} bpm{!inSession && " · today"}
        {goal?.resting_hr ? ` · resting ${goal.resting_hr} bpm (Karvonen)` : ""}
      </p>
      {!inSession && (
        <p className="text-[11px] text-muted-foreground">
          Use live sessions (or a watch workout import) to see training zones.
        </p>
      )}
    </AnalyticsTile>
  );
}

/** Class-attendance stats over the loaded window (Classes view): totals + who/where. Pure
 *  client-side over the decrypted class sessions. */
function ClassStatsCard({ sessions, weekStart }: { sessions: WorkoutSession[]; weekStart: string }) {
  const thisWeek = sessions.filter((s) => s.performed_on >= weekStart).length;
  const monthStart = todayIso().slice(0, 8) + "01";
  const thisMonth = sessions.filter((s) => s.performed_on >= monthStart).length;
  const topOf = (pick: (s: WorkoutSession) => string | null | undefined) => {
    const counts = new Map<string, number>();
    for (const s of sessions) {
      const v = pick(s)?.trim();
      if (v) counts.set(v, (counts.get(v) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
  };
  const topClass = topOf((s) => s.class_name);
  const topStudio = topOf((s) => s.studio);
  const topInstructor = topOf((s) => s.instructor);
  if (sessions.length === 0) return null;
  return (
    <AnalyticsTile label="Classes">
      <DividedList>
        <StatRow label="Classes logged" value={`${sessions.length}`} />
        <StatRow label="This week" value={`${thisWeek}`} />
        <StatRow label="This month" value={`${thisMonth}`} />
        {topClass && <StatRow label="Favourite class" value={`${topClass[0]} · ${topClass[1]}×`} />}
        {topStudio && <StatRow label="Top studio" value={`${topStudio[0]} · ${topStudio[1]}×`} />}
        {topInstructor && (
          <StatRow label="Top instructor" value={`${topInstructor[0]} · ${topInstructor[1]}×`} />
        )}
      </DividedList>
    </AnalyticsTile>
  );
}

/** Upcoming booked classes (Classes view). A booked class is a calendar event
 *  (event_type="class") so it gets reminders + weekly recurrence; tapping one opens the shared
 *  event dialog to mark it attended / cancel. "Book a class" reuses AddEventDialog. */
function UpcomingClassesCard({
  familyId,
  members,
  defaultMemberId,
  events,
  onOpen,
}: {
  familyId: string;
  members: Member[];
  defaultMemberId?: string;
  events: CalendarEvent[];
  onOpen: (e: CalendarEvent) => void;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const sorted = [...events].sort((a, b) => a.scheduled_for.localeCompare(b.scheduled_for));
  return (
    <SectionCard
      label="Upcoming classes"
      action={
        <WriteGate>
          <AddEventDialog
            familyId={familyId}
            members={members}
            defaultType="class"
            defaultMemberId={defaultMemberId}
            allowMultipleMembers
            onSaved={() => qc.invalidateQueries({ queryKey: ["events", familyId] })}
            trigger={
              <Button variant="outline" size="sm">
                <Plus className="size-4" /> Book a class
              </Button>
            }
          />
        </WriteGate>
      }
    >
      {sorted.length === 0 ? (
        <p className="py-3 text-sm text-muted-foreground">
          No classes booked. Use “Book a class” to schedule one — you’ll get a reminder, and it
          can repeat weekly.
        </p>
      ) : (
        <DividedList>
          {sorted.map((e) => (
            <ListRow
              key={e.id}
              title={e.title}
              subtitle={[formatDate(e.scheduled_for), e.location].filter(Boolean).join(" · ")}
              onClick={() => onOpen(e)}
            />
          ))}
        </DividedList>
      )}
    </SectionCard>
  );
}

/** A label/value row for a card's stat list — muted label left, serif-weight value right. */
function StatRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between py-[5px] text-[13px] font-medium">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-semibold tabular-nums">{value}</span>
    </div>
  );
}

/** (10) The one stat-tile shape — tiny tracked eyebrow over a big serif tabular numeral. */
function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="min-w-0">
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">{label}</p>
      <p className="mt-1.5 font-serif text-[24px] font-semibold leading-[1.1] tabular-nums [overflow-wrap:anywhere]">
        {value}
      </p>
      {sub && <p className="mt-1 text-[11px] text-muted-foreground">{sub}</p>}
    </div>
  );
}

function summarizeExercise(ex: WorkoutExercise, unitSystem: UnitSystem = "metric"): string {
  if (isStrength(ex.measurement_type)) {
    const counted = ex.sets.filter(isCountedSet);
    const top = counted.reduce(
      (best, s) => (s.weight && s.reps && estimate1RM(s.weight, s.reps) > best.e ? { e: estimate1RM(s.weight, s.reps), s } : best),
      { e: 0, s: null as null | (typeof counted)[number] },
    );
    const setsLabel = `${counted.length || ex.sets.length} set${(counted.length || ex.sets.length) === 1 ? "" : "s"}`;
    if (top.s)
      return `${setsLabel} · top ${kgToDisplay(top.s.weight as number, unitSystem)}${weightUnitLabel(unitSystem)} × ${top.s.reps}`;
    return setsLabel;
  }
  // cardio/duration
  const dist = ex.sets.reduce((t, s) => t + (s.distance_m ?? 0), 0);
  const secs = ex.sets.reduce((t, s) => t + (s.duration_seconds ?? 0), 0);
  const parts: string[] = [];
  if (dist > 0) parts.push(formatDistance(dist));
  if (secs > 0) parts.push(formatDuration(secs));
  return parts.join(" · ") || `${ex.sets.length} set${ex.sets.length === 1 ? "" : "s"}`;
}

export function SessionCard({
  s,
  familyId,
  memberId,
  priorSessions,
  routeFeatured = false,
  onDelete,
}: {
  s: WorkoutSession;
  familyId: string;
  memberId: string;
  priorSessions: WorkoutSession[];
  // This session's route is already featured by `Latest route` above — collapse the repeat
  // rather than render a second map and a second splits table for the same ride.
  routeFeatured?: boolean;
  onDelete: () => void;
}) {
  const { user } = useAuth();
  const unitSystem: UnitSystem = user?.unit_system === "imperial" ? "imperial" : "metric";
  const vol = sessionVolume(s);
  // Prefer the route's Tier-0 summary (moving time / distance) for GPS sessions.
  const dist = s.has_route && s.total_distance_m != null ? s.total_distance_m : sessionDistanceM(s);
  const secs = sessionDurationSeconds(s);
  const elapsedSeconds = sessionElapsedSeconds(s);
  const knownMoving = (s.moving_seconds != null && Number.isFinite(s.moving_seconds) && s.moving_seconds >= 0) || movingTimeLabel(s.source, s.duration_min) === "Moving";
  const timingLabel = knownMoving
    ? movingTimeLabel(s.source, s.duration_min)
    : "Duration";
  return (
    <SectionCard className="p-5 sm:p-6">
      {/* (6) Session header — the title owns its line (wraps, never truncates against the
          icons), the meta line sits under it, actions stay top-right. */}
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 flex-1 font-serif text-[21px] font-semibold leading-snug [overflow-wrap:anywhere]">
          {s.title || activityLabel(s.activity_type)}
        </p>
        <div className="flex shrink-0 items-center gap-0.5">
          <WriteGate>
            <AddWorkoutDialog
              familyId={familyId}
              memberId={memberId}
              loggedOn={s.performed_on}
              session={s}
              priorSessions={priorSessions.filter((p) => p.id !== s.id)}
              trigger={
                <Button variant="ghost" size="icon" className="size-8" aria-label="Edit workout">
                  <Pencil className="size-4" />
                </Button>
              }
            />
            <Button
              variant="ghost"
              size="icon"
              className="size-8"
              aria-label="Delete workout"
              onClick={onDelete}
            >
              <Trash2 className="size-4" />
            </Button>
          </WriteGate>
        </div>
      </div>
      <p className="mt-1.5 text-[13px] tabular-nums text-muted-foreground">
        {activityLabel(s.activity_type)}
        {secs > 0 || knownMoving
          ? ` · ${timingLabel}: ${secs === 0 ? "0s" : formatDuration(secs)}`
          : ""}
        {s.source === "strava" && elapsedSeconds > 0
          ? ` · Elapsed: ${formatDuration(elapsedSeconds)}`
          : ""}
        {dist > 0 ? ` · ${formatDistance(dist)}` : ""}
        {vol > 0
          ? ` · ${Math.round(kgToDisplay(vol, unitSystem)).toLocaleString()} ${weightUnitLabel(unitSystem)}`
          : ""}
      </p>
      {(s.studio || s.instructor) && (
        <p className="mt-0.5 truncate text-[13px] text-muted-foreground">
          {[s.studio, s.instructor && `with ${s.instructor}`].filter(Boolean).join(" · ")}
        </p>
      )}
      {s.exercises.length > 0 ? (
        <DividedList className="mt-4 border-t border-border">
          {s.exercises.map((ex, i) => (
            <div key={i} className="flex items-center justify-between gap-3 py-2.5 text-[13px]">
              <span className="truncate font-medium">{ex.name}</span>
              <span className="shrink-0 tabular-nums text-ink-3">
                {summarizeExercise(ex, unitSystem)}
              </span>
            </div>
          ))}
        </DividedList>
      ) : (
        !s.has_route && <p className="mt-3 text-sm text-muted-foreground">No exercises.</p>
      )}
      {s.has_route &&
        (routeFeatured ? (
          <div className="mt-3">
            <Disclosure label="Route detail — already shown under Latest route">
              <RouteCard familyId={familyId} session={s} />
            </Disclosure>
          </div>
        ) : (
          <RouteCard familyId={familyId} session={s} />
        ))}
      {s.notes && <p className="pt-2 text-xs italic text-muted-foreground">“{s.notes}”</p>}
    </SectionCard>
  );
}

function VolumeTrend({
  trend,
  days,
  weekly = false,
  rangeControl,
  title,
  caption = "Daily lifting volume (kg)",
  emptyText = "Log some strength workouts to see your volume trend.",
  unit = "kg",
}: {
  trend: { date: string; value: number }[]; // calendar-bucketed (every day/week, zeros included)
  days: number;
  weekly?: boolean; // buckets are Mon-based weeks (ranges over 60 days)
  rangeControl: React.ReactNode;
  // Defaults render a strength (volume) trend; cardio passes distance labels.
  title?: string;
  caption?: string;
  emptyText?: string;
  unit?: string;
}) {
  useFormatPreferences();
  const max = Math.max(...trend.map((t) => t.value), 1);
  const hasData = trend.some((t) => t.value > 0);
  const first = trend[0]?.date;
  const last = trend[trend.length - 1]?.date;
  const mid = trend[Math.floor(trend.length / 2)]?.date;
  const peak = trend.reduce((a, t) => (t.value > a.value ? t : a), trend[0] ?? { date: "", value: 0 });
  const active = trend.filter((t) => t.value > 0);
  const avg = active.length ? active.reduce((s, t) => s + t.value, 0) / active.length : 0;
  return (
    <SectionCard>
      {/* Custom header: on phone the range pills drop to their own full-width row instead of
          squeezing the label (SectionCard's one-line header can't wrap). */}
      <div className="mb-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
        <SectionLabel>{title ?? `Training volume · last ${days} days`}</SectionLabel>
        <div className="w-full min-w-0 sm:w-auto">{rangeControl}</div>
      </div>
      {hasData ? (
        <figure className="w-full">
          {/* The chart body carries role="img" + the text alternative — a <figure> with a
              <figcaption> may not take role="img" (ARIA in HTML), so it keeps its own role. */}
          <div
            role="img"
            aria-label={`${caption}, ${formatDate(first)} to ${formatDate(last)}. Peak ${peak.value.toLocaleString()} ${unit} ${
              weekly ? "in the week of" : "on"
            } ${formatDate(peak.date)}.`}
          >
            <div className="flex gap-2" aria-hidden>
              {/* Y axis — value ticks, unit on the top tick. */}
              <div className="flex h-40 shrink-0 flex-col justify-between text-right text-[10px] tabular-nums text-ink-3">
                <span>
                  {max.toLocaleString()} {unit}
                </span>
                <span>{(Math.round(max / 2)).toLocaleString()}</span>
                <span>0</span>
              </div>
              <div className="relative flex h-40 flex-1 items-end gap-1">
                {avg > 0 && (
                  <div
                    className="pointer-events-none absolute inset-x-0 border-t border-dashed border-clay/70"
                    style={{ bottom: `${(avg / max) * 100}%` }}
                    title={`Average ${Math.round(avg).toLocaleString()} ${unit}`}
                  />
                )}
                {trend.map((t) => (
                  <div
                    key={t.date}
                    // h-full is essential: the bar's percentage height needs a sized parent.
                    className="flex h-full flex-1 flex-col items-center justify-end gap-1"
                    title={`${t.value.toLocaleString()} ${unit} · ${weekly ? "week of " : ""}${formatDate(t.date)}`}
                  >
                    <div className="w-full rounded-t bg-primary/70 transition-all" style={{ height: `${(t.value / max) * 100}%` }} />
                  </div>
                ))}
              </div>
            </div>
            {/* X axis — date ticks (first / middle / last bucket). */}
            <div className="mt-1 flex justify-between pl-10 text-[10px] tabular-nums text-ink-3" aria-hidden>
              <span>{formatDate(first)}</span>
              {mid && mid !== first && mid !== last && <span>{formatDate(mid)}</span>}
              <span>{formatDate(last)}</span>
            </div>
          </div>
          <figcaption className="mt-2 text-center text-xs text-muted-foreground" aria-hidden>
            {caption} · by {weekly ? "week" : "day"}
          </figcaption>
        </figure>
      ) : (
        <p className="py-8 text-center text-sm text-muted-foreground">{emptyText}</p>
      )}
    </SectionCard>
  );
}
