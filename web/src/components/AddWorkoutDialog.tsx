import { DecimalInput } from "@/components/DecimalInput";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Calculator,
  Check,
  Dumbbell,
  Flame,
  Link2,
  Minimize2,
  MoreHorizontal,
  Plus,
  Search,
  Star,
  Timer,
  Trash2,
  Trophy,
  X,
} from "lucide-react";
import { createContext, useContext, useId, forwardRef, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import {
  clearWorkoutDraft,
  liveWorkoutOpen,
  loadWorkoutDraft,
  MinimizedWorkoutPill,
  playPrChime,
  playRestChime,
  playSetTick,
  prefersReducedMotion,
  saveWorkoutDraft,
  setLiveWorkoutOpen,
  useWakeLock,
  type WorkoutDraft,
  type WorkoutDraftExercise,
  type WorkoutDraftSet,
  type WorkoutInputField,
} from "@/components/LiveWorkoutShell";
import { WorkoutFinishSummary } from "@/components/WorkoutFinishSummary";
import { Button } from "@/components/ui/button";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ApiError, api, sessionEpoch } from "@/lib/api";
import { FormWriteError } from "@/components/FormWriteError";
import { PartialWriteRefusal, useFormWrite } from "@/lib/useFormWrite";

import { severityBadgeClass } from "@/lib/questionnaires";
import type {
  ExerciseCatalogItem,
  MeasurementType,
  SetType,
  WorkoutExercise,
  WorkoutRoutine,
  WorkoutSession,
  WorkoutSet,
} from "@/lib/types";
import { CatalogueScopeNote, CatalogueSearchNotice, useCatalogueSearch } from "@/lib/useCatalogueSearch";
import {
  ACTIVITY_LABELS,
  ACTIVITY_TYPES,
  activityView,
  displayToKg,
  emptySet,
  exercisePRs,
  formatMinSec,
  formatPaceIn,
  formatWeight,
  isStrength,
  kgToDisplay,
  LIVE_CLOCK_CHECK_SECONDS,
  liveWorkoutSeconds,
  MUSCLE_LANDMARKS,
  parseMinSec,
  plateBreakdown,
  progressionHint,
  type RecentExercise,
  recentExercises,
  sessionDurationInput,
  sessionElapsedSeconds,
  sessionSpanForSave,
  SET_FIELDS,
  SET_TYPE_LABELS,
  setPRBadges,
  type UnitSystem,
  usesReps,
  warmupLadder,
  weightUnitLabel,
  workoutSaveRequirement,
} from "@/lib/workouts";
import { DECIMAL_HINT, parseNumber, formatDecimalInput, cn, today as todayIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

/** A routine replacement whose copy is stored but whose original DossierMD refused to delete.
 * TWIN: Android `ROUTINE_CLEANUP_REFUSED` (ui/ExerciseScreen.kt) / iOS `routineCleanupRefused`. */
export const ROUTINE_CLEANUP_REFUSED = "The new copy was saved, but the original routine could not be removed.";
const WorkoutFieldHint = createContext("");
function invalidSetInput(field: WorkoutInputField, text: string): boolean {
  if (!text.trim()) return false;
  if (field === "duration_seconds") return parseMinSec(text) == null;
  const n = parseNumber(text);
  return n == null || n < 0 || ((field === "reps" || field === "rir") && !Number.isInteger(n));
}

const SET_TYPES: SetType[] = ["warmup", "working", "drop", "failure", "amrap"];

// Rotating left-edge palette + letter labels for superset groups.
const SUPERSET_EDGE = ["border-l-primary/60", "border-l-sage", "border-l-ochre", "border-l-steel"];

// --- device-local logger preferences (RPE-vs-RIR column, favourite exercises) -----------

type EffortPref = "rpe" | "rir";
const EFFORT_KEY = "dm.exercise.effort";

function getEffortPref(): EffortPref {
  if (typeof localStorage === "undefined") return "rpe";
  return localStorage.getItem(EFFORT_KEY) === "rir" ? "rir" : "rpe";
}

// Per family: a custom exercise belongs to the family that made it.
const favsKey = (familyId: string) => `dm.exercise.favs.${familyId}`;

function getFavExercises(familyId: string): RecentExercise[] {
  if (typeof localStorage === "undefined") return [];
  try {
    const v = JSON.parse(localStorage.getItem(favsKey(familyId)) ?? "[]");
    return Array.isArray(v) ? v.filter((x) => typeof x?.name === "string" && typeof x.measurement_type === "string") : [];
  } catch {
    return [];
  }
}

// Map a catalog item's category to a sensible default session activity type.
function defaultActivity(items: WorkoutExercise[]): string {
  const cardio = items.find((e) => e.measurement_type === "distance_duration" || e.measurement_type === "duration");
  return items.length && cardio && items.every((e) => e.measurement_type !== "weight_reps")
    ? "cardio"
    : "strength_training";
}

/** Full workout-session editor — add exercises from the catalog, log sets per exercise
 *  (fields adapt to each exercise's measurement type), with "previous" auto-fill from the
 *  member's last session of that exercise. Create or edit (`session` prop), edit a routine
 *  template (`routineEdit`), or resume a persisted live draft (`draft`). Live mode is a
 *  full-screen, non-scrim-dismissible surface with draft persistence + wake lock. */
export function AddWorkoutDialog({
  familyId: pageFamilyId,
  memberId: pageMemberId,
  loggedOn: pageLoggedOn,
  session,
  priorSessions: pagePriorSessions,
  initialExercises,
  initialActivity,
  initialTitle,
  live,
  routineEdit,
  fromRoutine,
  draft,
  open: openProp,
  onOpenChange: onOpenChangeProp,
  weekMinutes: pageWeekMinutes,
  weekMinutesTarget,
  trigger,
  onSaved,
}: {
  familyId: string;
  memberId: string;
  loggedOn: string;
  session?: WorkoutSession; // edit mode
  priorSessions?: WorkoutSession[]; // for "previous" auto-fill
  initialExercises?: WorkoutExercise[]; // prefill (start-from-routine / repeat-last)
  initialActivity?: string;
  initialTitle?: string;
  live?: boolean; // interactive session: runs a clock and stamps started/ended
  routineEdit?: WorkoutRoutine; // edit this routine template (no session is logged)
  fromRoutine?: WorkoutRoutine; // session started from a routine → offer "Update routine"
  draft?: WorkoutDraft; // resume a persisted live draft
  open?: boolean; // optional controlled open (resume flow)
  onOpenChange?: (open: boolean) => void;
  weekMinutes?: number; // this week's active minutes BEFORE this session (finish summary)
  weekMinutesTarget?: number;
  trigger?: ReactNode;
  onSaved?: () => void;
}) {
  const qc = useQueryClient();
  const hintId = useId();
  const { user } = useAuth();
  const unitSystem: UnitSystem = user?.unit_system === "imperial" ? "imperial" : "metric";
  const isControlled = openProp !== undefined;
  const [openU, setOpenU] = useState(false);
  const open = isControlled ? (openProp as boolean) : openU;
  const [minimized, setMinimized] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [summaryOpen, setSummaryOpen] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const liveMode = !!live && !routineEdit;
  // A live workout belongs to the person and day it was started for: the page can move to another
  // one while it is minimized, and that person's history is not this one's either.
  const pageOwner = { familyId: pageFamilyId, memberId: pageMemberId, loggedOn: pageLoggedOn };
  const [startedFor, setStartedFor] = useState(pageOwner);
  const { familyId, memberId, loggedOn } = liveMode && open ? startedFor : pageOwner;
  const samePage = familyId === pageFamilyId && memberId === pageMemberId && loggedOn === pageLoggedOn;
  const weekMinutes = samePage ? pageWeekMinutes : undefined;
  const priorSessions = memberId === pageMemberId ? pagePriorSessions : undefined;

  function closeDialog() {
    setMinimized(false);
    setSummaryOpen(false);
    if (!isControlled) setOpenU(false);
    onOpenChangeProp?.(false);
  }

  // Live session: when the dialog opens we stamp the start and tick an elapsed clock
  // (kept running while minimized so the pill's clock is live).
  const [startedAtMs, setStartedAtMs] = useState<number | null>(() =>
    liveMode ? (draft?.startedAtMs ?? Date.now()) : null,
  );
  // When a live workout was first finished, once its save was refused: the corrected one keeps that
  // end. TWIN: Android WorkoutEditorDialog / iOS WorkoutEditor.
  const [finishedAtMs, setFinishedAtMs] = useState<number | null>(draft?.finishedAtMs ?? null);
  const finishRef = useRef<number | null>(null);
  const [nowMs, setNowMs] = useState(0);
  useEffect(() => {
    if (!open || !liveMode || startedAtMs === null) return;
    setNowMs(Date.now());
    const t = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(t);
  }, [open, liveMode, startedAtMs]);
  useWakeLock(open && liveMode && !minimized);
  // Flag the running live session so the page's resume banner doesn't double-offer it.
  useEffect(() => {
    if (!open || !liveMode) return;
    setLiveWorkoutOpen(true);
    return () => setLiveWorkoutOpen(false);
  }, [open, liveMode]);

  // Retrospective "Log" mode marks every added/prefilled set done (you already did the
  // workout); live mode starts everything un-done and you tick as you go.
  const completeByDefault = !liveMode;
  const seedExercises = (): WorkoutExercise[] => {
    if (draft) return draft.exercises;
    if (session) return session.exercises;
    if (routineEdit) return routineToEditor(routineEdit);
    const base = initialExercises ?? [];
    return completeByDefault
      ? base.map((ex) => ({ ...ex, sets: ex.sets.map((s) => ({ ...s, completed: true })) }))
      : base;
  };

  const [activity, setActivity] = useState(
    draft?.activity ?? session?.activity_type ?? routineEdit?.activity_type ?? initialActivity ?? "strength_training",
  );
  const [title, setTitle] = useState(draft?.title ?? session?.title ?? routineEdit?.name ?? initialTitle ?? "");
  const [notes, setNotes] = useState(draft?.notes ?? session?.notes ?? "");
  // Attended-class metadata — surfaced only when the activity is a class (studio/instructor).
  const [studio, setStudio] = useState(draft?.studio ?? session?.studio ?? "");
  const [instructor, setInstructor] = useState(draft?.instructor ?? session?.instructor ?? "");
  const isClass = activityView(activity) === "classes";
  const [exercises, setExercises] = useState<WorkoutDraftExercise[]>(seedExercises);
  // Session duration ("27:35" mm:ss or plain minutes); live, the real length of a clock that ran on.
  // `openedDuration` is what it opened on: a refetch behind the dialog is not something typed here.
  const [openedDuration, setOpenedDuration] = useState(() => sessionDurationInput(session));
  const [durationText, setDurationText] = useState(openedDuration);
  const [query, setQuery] = useState("");
  // Custom-exercise config: shown after "Add …" — measurement type + muscle + save.
  const [customDraft, setCustomDraft] = useState<{
    name: string;
    measurementType: MeasurementType;
    muscle: string;
    save: boolean;
  } | null>(null);
  const [effortPref, setEffortPref] = useState<EffortPref>(getEffortPref);
  const [favs, setFavs] = useState<RecentExercise[]>(() => getFavExercises(familyId));
  const [dismissedHints, setDismissedHints] = useState<Set<string>>(new Set());
  // Rest timer: wall-clock end time so backgrounding/sleep never loses the countdown.
  const [rest, setRest] = useState<{ endAt: number; total: number } | null>(null);
  const [restNow, setRestNow] = useState(0);
  const [restFlash, setRestFlash] = useState(false);
  useEffect(() => {
    if (!rest) return;
    setRestNow(Date.now());
    const t = setInterval(() => setRestNow(Date.now()), 250);
    return () => clearInterval(t);
  }, [rest]);
  const restRemaining = rest ? Math.max(0, Math.ceil((rest.endAt - restNow) / 1000)) : null;
  useEffect(() => {
    if (rest && restRemaining === 0) {
      setRest(null);
      playRestChime();
      navigator.vibrate?.(200);
      setRestFlash(true);
    }
  }, [rest, restRemaining]);
  // The flash lifetime lives in its OWN effect: the zero-effect above also clears `rest`,
  // which re-runs it (and would cancel a timeout it scheduled) before the flash ends.
  useEffect(() => {
    if (!restFlash) return;
    const t = setTimeout(() => setRestFlash(false), 1600);
    return () => clearTimeout(t);
  }, [restFlash]);
  function startRest(seconds: number) {
    setRestNow(Date.now());
    setRest({ endAt: Date.now() + seconds * 1000, total: seconds });
  }

  const blockRefs = useRef<(HTMLDivElement | null)[]>([]);

  function setEffort(p: EffortPref) {
    setEffortPref(p);
    localStorage.setItem(EFFORT_KEY, p);
  }
  function toggleFav({ name, measurement_type, catalog_item_id }: RecentExercise) {
    setFavs((prev) => {
      const has = prev.some((f) => f.name.toLowerCase() === name.toLowerCase());
      const next = has
        ? prev.filter((f) => f.name.toLowerCase() !== name.toLowerCase())
        : [...prev, { name, measurement_type, catalog_item_id }];
      localStorage.setItem(favsKey(familyId), JSON.stringify(next));
      return next;
    });
  }
  const isFav = (name: string) => favs.some((f) => f.name.toLowerCase() === name.toLowerCase());

  // The last logged sets per exercise name (most recent prior session), for auto-fill.
  const lastByExercise = useMemo(() => {
    const map = new Map<string, WorkoutSet[]>();
    const sorted = [...(priorSessions ?? [])].sort((a, b) =>
      a.performed_on < b.performed_on ? 1 : -1,
    );
    for (const s of sorted) {
      for (const ex of s.exercises) {
        if (!map.has(ex.name)) map.set(ex.name, ex.sets);
      }
    }
    return map;
  }, [priorSessions]);

  const recents = useMemo(() => recentExercises(priorSessions ?? [], 8), [priorSessions]);

  const search = useCatalogueSearch<ExerciseCatalogItem>({
    queryKey: ["exercise-catalog", familyId],
    query,
    search: (text, signal) => api.searchExerciseCatalog(familyId, text, { signal }),
    enabled: open,
  });
  // Every create here (custom exercise, workout, routine save-as / replace) is one
  // frozen attempt of the canonical primitive with its own key: a lost answer keeps the details
  // locked with Retry, which resends the same key and bytes. The workout's attempt is
  // created by the summary's Done; its Retry is the presenter's.
  const ownerFor = (endpoint: string) => ({ epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint });
  // A LIVE workout outlives this dialog: its draft survives a reload, a closed tab or
  // Minimize-and-navigate, and Resume mounts a fresh editor from it — whose own attempt would
  // log a Finish-after-a-lost-response a second time. So its key comes from what the draft
  // restores: the member and the start instant (`wk-` + a 36-char id + 13 digits fits the
  // server's 64). Receipts are per account (`app/services/idempotency.py`), so a key built from
  // them answers only for this user. Twin of Android's `WorkoutDraftData.submissionKey`.
  const liveWorkoutKey = () => (liveMode && startedAtMs !== null ? `wk-${memberId}-${startedAtMs}` : null);

  // Today's readiness check-in — a chip when taken, a take-flow link otherwise.
  const readiness = useQuery({
    queryKey: ["assessments", familyId, memberId, "readiness_checkin"],
    queryFn: () =>
      api.listAssessments(familyId, { member_id: memberId, questionnaire_key: "readiness_checkin" }),
    enabled: open && !routineEdit && !session,
  });
  const todayReadiness = readiness.data?.find((a) => a.taken_on === todayIso());

  function reset() {
    setActivity(draft?.activity ?? session?.activity_type ?? routineEdit?.activity_type ?? initialActivity ?? "strength_training");
    setTitle(draft?.title ?? session?.title ?? routineEdit?.name ?? initialTitle ?? "");
    setNotes(draft?.notes ?? session?.notes ?? "");
    setStudio(draft?.studio ?? session?.studio ?? "");
    setInstructor(draft?.instructor ?? session?.instructor ?? "");
    setExercises(seedExercises());
    setOpenedDuration(sessionDurationInput(session));
    setDurationText(sessionDurationInput(session));
    setQuery("");
    setCustomDraft(null);
    setRest(null);
    setRestFlash(false);
    setSummaryOpen(false);
    setSaveError(false);
    clearWrites();
    setDismissedHints(new Set());
    setStartedAtMs(liveMode ? (draft?.startedAtMs ?? Date.now()) : null);
    setFinishedAtMs(draft?.finishedAtMs ?? null);
    ownsDraftRef.current = !!draft;
    setStartedFor(pageOwner);
    setFavs(getFavExercises(familyId));
  }

  // Whether this dialog wrote (or resumed) the persisted draft; it must not clear another's.
  const ownsDraftRef = useRef(!!draft);
  // Outside the strength view a live session's clock alone can be saved, so it is work to protect.
  // Once drafted it stays protected even when emptied, until it is saved or discarded.
  const dirty =
    exercises.length > 0 || (liveMode && (ownsDraftRef.current || activityView(activity) !== "strength"));

  // Draft persistence: every editor mutation while live serialises the state, so a
  // crash/reload resumes exactly where you were. Cleared on save or explicit discard.
  useEffect(() => {
    if (!open || !liveMode || !dirty) return;
    ownsDraftRef.current = true;
    saveWorkoutDraft({
      familyId,
      memberId,
      loggedOn,
      startedAtMs,
      finishedAtMs,
      activity,
      title,
      notes,
      studio,
      instructor,
      exercises,
      routineId: fromRoutine?.id ?? draft?.routineId ?? null,
      savedAt: Date.now(),
    });
  }, [open, liveMode, dirty, familyId, memberId, loggedOn, startedAtMs, finishedAtMs, activity, title, notes, studio, instructor, exercises, fromRoutine?.id, draft?.routineId]);

  function handleOpenChange(o: boolean) {
    if (o) {
      // The start button stays in reach of a minimized workout: it goes back to it.
      if (open && samePage) {
        setMinimized(false);
        return;
      }
      // One at a time, or the new one would take the unfinished one's draft.
      if (liveMode && (open || liveWorkoutOpen() || loadWorkoutDraft()?.familyId === pageFamilyId)) {
        toast.info("Finish or discard the workout in progress first.");
        return;
      }
      if (liveMode && loadWorkoutDraft()) {
        // Discarding is offered here too: this person may no longer be able to open that family.
        toast.info("You have an unfinished workout in another family. Switch to that family to finish it.", {
          action: { label: "Discard it", onClick: () => { if (!liveWorkoutOpen()) clearWorkoutDraft(); } },
          duration: 10_000,
        });
        return;
      }
      reset();
      if (!isControlled) setOpenU(true);
      onOpenChangeProp?.(true);
      return;
    }
    // A send on the wire cannot be abandoned; an unconfirmed create needs a deliberate leave.
    if (writeBusy) return;
    if (unresolved) {
      setConfirmLeave(true);
      return;
    }
    // Refused: nothing was stored. A live workout's draft stays for Resume, as after "Leave form";
    // a new workout logged afterwards has no draft, so closing would lose it.
    if (createWrites.some((w) => w.snapshot)) {
      if (!liveMode && logWrite.snapshot) {
        setConfirmDiscard(true);
        return;
      }
      clearWrites();
      closeDialog();
      return;
    }
    // Esc / ✕ / programmatic close while a live session is dirty → confirm, never lose work.
    if (liveMode && dirty) {
      setConfirmDiscard(true);
      return;
    }
    closeDialog();
  }

  function addExercise(item: RecentExercise) {
    const prev = lastByExercise.get(item.name);
    const sets: WorkoutSet[] = prev?.length
      ? prev.map((s) => ({ ...s, id: undefined, completed: completeByDefault }))
      : [{ ...emptySet(), completed: completeByDefault }];
    const newEx: WorkoutExercise = {
      catalog_item_id: item.catalog_item_id,
      name: item.name,
      measurement_type: item.measurement_type,
      superset_group: null,
      // A sensible default rest target for strength so the timer works out of the box;
      // cardio/duration exercises get none. Editable per exercise.
      rest_seconds: isStrength(item.measurement_type) ? 90 : null,
      note: null,
      sets,
    };
    setExercises((xs) => {
      const next = [...xs, newEx];
      if (xs.length === 0 && !routineEdit) setActivity(defaultActivity(next));
      return next;
    });
    setQuery("");
    setCustomDraft(null);
  }

  const createCustom = useFormWrite<{ name: string; measurement_type: MeasurementType; primary_muscles: string[] }, ExerciseCatalogItem>({
    owner: ownerFor("exercise-catalog"),
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createCustomExercise(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      qc.invalidateQueries({ queryKey: ["exercise-catalog", snapshot.owner.familyId] });
      addExercise({ ...ack.result, catalog_item_id: ack.result.id });
    },
  });

  function patchSet(ei: number, si: number, patch: Partial<WorkoutDraftSet>) {
    setExercises((xs) =>
      xs.map((ex, i) =>
        i !== ei ? ex : { ...ex, sets: ex.sets.map((s, j) => {
          if (j !== si) return s;
          // Explicit numeric adoption (previous set / completion) replaces those raw drafts.
          const inputs = { ...s.inputs };
          for (const key of Object.keys(patch)) delete inputs[key as WorkoutInputField];
          return { ...s, inputs, ...patch };
        }) },
      ),
    );
  }
  function setRestSeconds(ei: number, seconds: number | null) {
    setExercises((xs) => xs.map((ex, i) => (i !== ei ? ex : { ...ex, rest_seconds: seconds })));
  }

  // Toggle whether exercise `ei` is supersetted with the one above it. Joining grabs the
  // previous exercise's group (creating one if needed, on both); leaving clears just this one.
  function toggleSuperset(ei: number) {
    setExercises((xs) => {
      if (xs[ei].superset_group != null) {
        return xs.map((ex, i) => (i === ei ? { ...ex, superset_group: null } : ex));
      }
      const prevGroup = xs[ei - 1]?.superset_group;
      const group = prevGroup ?? Math.max(0, ...xs.map((e) => e.superset_group ?? 0)) + 1;
      return xs.map((ex, i) => {
        if (i === ei) return { ...ex, superset_group: group };
        if (i === ei - 1 && prevGroup == null) return { ...ex, superset_group: group };
        return ex;
      });
    });
  }
  function addSet(ei: number) {
    setExercises((xs) =>
      xs.map((ex, i) => {
        if (i !== ei) return ex;
        const last = ex.sets[ex.sets.length - 1];
        const seed = last
          ? { ...last, id: undefined, completed: completeByDefault, set_type: "working" as SetType }
          : { ...emptySet(), completed: completeByDefault };
        return { ...ex, sets: [...ex.sets, seed] };
      }),
    );
  }
  // Insert the warm-up ladder above the working sets — bar×10, 40%×8, 60%×5, 80%×3.
  function addWarmups(ei: number, workingKg: number) {
    const ladder = warmupLadder(workingKg, unitSystem);
    if (ladder.length === 0) return;
    setExercises((xs) =>
      xs.map((ex, i) =>
        i !== ei
          ? ex
          : {
              ...ex,
              sets: [
                ...ladder.map((w) => ({
                  ...emptySet("warmup"),
                  completed: false,
                  weight: w.weightKg,
                  reps: w.reps,
                })),
                ...ex.sets,
              ],
            },
      ),
    );
  }
  function removeSet(ei: number, si: number) {
    setExercises((xs) =>
      xs.map((ex, i) => (i !== ei ? ex : { ...ex, sets: ex.sets.filter((_, j) => j !== si) })),
    );
  }
  function removeExercise(ei: number) {
    setExercises((xs) => xs.filter((_, i) => i !== ei));
  }

  // Set-completion chain: tick sound (+ PR chime), then — unless it's a drop
  // set — either auto-scroll to the superset partner (rest only after the group's last
  // member) or start the set-type-aware rest timer (warmup 60 s, else the exercise's
  // rest_seconds, default 150 s).
  function handleSetCompleted(ei: number, s: WorkoutSet) {
    playSetTick();
    navigator.vibrate?.(30);
    const ex = exercises[ei];
    const prior = exercisePRs(priorSessions ?? [], ex.name);
    if (setPRBadges(s, prior).length > 0) playPrChime();
    if (s.set_type === "drop") return; // a drop set continues straight on — no rest
    if (ex.superset_group != null) {
      const members = exercises
        .map((e, i) => (e.superset_group === ex.superset_group ? i : -1))
        .filter((i) => i >= 0);
      const pos = members.indexOf(ei);
      if (pos >= 0 && pos < members.length - 1) {
        blockRefs.current[members[pos + 1]]?.scrollIntoView({
          behavior: prefersReducedMotion() ? "auto" : "smooth",
          block: "start",
        });
        return; // rest only after the group's last member
      }
    }
    const secs = s.set_type === "warmup" ? 60 : (ex.rest_seconds ?? 150);
    if (secs > 0) startRest(secs);
  }

  const durationSeconds = parseMinSec(durationText);
  const invalidDuration = !liveMode && !routineEdit && durationText.trim() !== "" && durationSeconds == null;
  const invalidDraft = invalidDuration || exercises.some((ex) => ex.sets.some((s) =>
    Object.entries(s.inputs ?? {}).some(([field, text]) => invalidSetInput(field as WorkoutInputField, text)),
  ));
  const durationTyped = durationText !== openedDuration;
  const durationMin = session && !durationTyped
    ? (session.duration_min ?? null)
    : !liveMode && durationSeconds != null && durationSeconds > 0
      ? durationSeconds / 60
      : null;
  const clockSeconds = (atMs: number) => (startedAtMs !== null ? Math.max(0, (atMs - startedAtMs) / 1000) : 0);

  const buildSessionBody = (atMs = Date.now()) => ({
    member_id: memberId,
    performed_on: session?.performed_on ?? loggedOn,
    activity_type: activity,
    // Live session → record how long it ran; editing carries the recorded span
    // through, ended where a typed duration puts it (the PUT is a full replace — an absent
    // key would wipe it).
    ...sessionSpanForSave(liveMode, startedAtMs, session, liveMode
      ? liveWorkoutSeconds(clockSeconds(atMs), durationText)
      : durationTyped ? durationSeconds : null),
    title: title.trim() || null,
    notes: notes.trim() || null,
    // Retrospective logs can state how long the workout took (Tier-1 payload key).
    duration_min: durationMin,
    // For a class, the name IS the class name; carry studio/instructor too.
    class_name: isClass ? title.trim() || null : null,
    studio: isClass ? studio.trim() || null : null,
    instructor: isClass ? instructor.trim() || null : null,
    exercises: exercises.map((ex) => ({
      catalog_item_id: ex.catalog_item_id,
      name: ex.name,
      measurement_type: ex.measurement_type,
      superset_group: ex.superset_group,
      rest_seconds: ex.rest_seconds,
      note: ex.note,
      sets: ex.sets.map((s) => ({
        set_type: s.set_type,
        completed: s.completed,
        weight: s.weight,
        reps: s.reps,
        distance_m: s.distance_m,
        duration_seconds: s.duration_seconds,
        rpe: s.rpe,
        rir: s.rir,
        note: s.note,
      })),
    })),
  });
  const afterSaved = () => {
    qc.invalidateQueries({ queryKey: ["workouts", familyId, memberId] });
    if (liveMode && ownsDraftRef.current) clearWorkoutDraft();
    closeDialog();
    onSaved?.();
  };

  // Editing an existing workout is an absolute PUT (no create key); only logging creates.
  const save = useMutation({
    mutationFn: () => {
      if (invalidDraft) throw new Error("Correct the highlighted numbers before saving.");
      return api.updateWorkout(familyId, (session as WorkoutSession).id, buildSessionBody());
    },
    onMutate: () => setSaveError(false),
    onSuccess: () => {
      toast.success("Workout updated");
      afterSaved();
    },
    // SAVE FAILURE: keep the editor open with all state intact.
    onError: () => setSaveError(true),
  });
  const logWrite = useFormWrite<ReturnType<typeof buildSessionBody>, unknown>({
    owner: ownerFor("workout-sessions"),
    send: async (snapshot) => {
      const { owner, body } = snapshot;
      // A live workout is logged under the key its draft restores. A replay means an earlier Finish
      // was stored and its answer lost: the draft may have been resumed and trained on since, so the
      // stored session is replaced with this one. One deleted in the meantime is logged again, under
      // a key made from its id so that every Retry walks the same steps.
      const live = snapshot.key === liveWorkoutKey();
      let key = snapshot.key;
      for (let round = 0; ; round++) {
        const saved = await api.logWorkout(owner.familyId, body, { idempotencyKey: key });
        if (!live || !("idempotent_replay" in saved && saved.idempotent_replay === true)) break;
        try {
          await api.updateWorkout(owner.familyId, saved.id, body);
          break;
        } catch (error) {
          // Each further round needs another stored session that was deleted since.
          if (!(error instanceof ApiError && error.isApiResponse && error.status === 404) || round === 4) throw error;
        }
        key = `${snapshot.key}-${saved.id.slice(0, 8)}`;
      }
      return { outcome: "confirmed", result: null };
    },
    onAcknowledged: () => {
      toast.success("Workout logged");
      afterSaved();
    },
  });
  // Only a refusal: after a lost first answer the draft may be trained on, and ends later.
  const logRefused = logWrite.phase === "failed";
  useEffect(() => {
    if (liveMode && logRefused) setFinishedAtMs(finishRef.current);
  }, [liveMode, logRefused]);
  /** The summary's Done: freeze the body once. A live workout's attempt carries its draft key. */
  function logWorkout() {
    if (invalidDraft) return;
    // Read the clock afresh: the summary may have stayed open while the computer slept.
    const atMs = finishedAtMs ?? Date.now();
    if (liveMode && liveWorkoutSeconds(clockSeconds(atMs), durationText) === null) {
      setNowMs(atMs);
      return;
    }
    const body = buildSessionBody(atMs);
    const live = liveWorkoutKey();
    const owner = ownerFor("workout-sessions");
    finishRef.current = atMs;
    void logWrite.submit(body, live ? { owner, body, key: live, capturedAtMs: Date.now(), capturedMonoMs: performance.now() } : undefined);
  }

  // Save the current exercises as a reusable routine (Tier-0 template; set numbers become
  // targets). Uses the workout name as the routine name.
  const routineExercisesBody = () =>
    exercises.map((ex) => ({
      catalog_item_id: ex.catalog_item_id,
      name: ex.name,
      measurement_type: ex.measurement_type,
      superset_group: ex.superset_group,
      rest_seconds: ex.rest_seconds,
      sets: ex.sets.map((s) => ({
        set_type: s.set_type,
        weight: s.weight,
        reps: s.reps,
        distance_m: s.distance_m,
        duration_seconds: s.duration_seconds,
      })),
    }));
  type RoutineBody = Record<string, unknown>;
  // Its own attempt and key: a lost "Save as routine" answer never re-logs the workout.
  const saveRoutine = useFormWrite<RoutineBody, unknown>({
    owner: ownerFor("workout-routines"),
    send: async (snapshot) => {
      await api.createRoutine(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key });
      return { outcome: "confirmed", result: null };
    },
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["routines", snapshot.owner.familyId] });
      toast.success("Saved as a routine");
    },
  });

  // Update an existing routine to the current exercises. The routines API's PATCH
  // carries only name/shared, so a full edit is a replace: create the new copy FIRST, then
  // delete the old (never lose the template on failure). The routine id changes — a plan
  // day pointing at the old id degrades to "Rest / no routine" until re-picked. The create is
  // keyed, so Retry after a lost answer replays the same copy before deleting the old one; an
  // old routine that is already gone (404) has been replaced.
  const targetRoutine = routineEdit ?? fromRoutine;
  const replaceRoutine = useFormWrite<{ target: string; body: RoutineBody }, unknown>({
    owner: ownerFor(`workout-routines/${targetRoutine?.id ?? ""}/replace`),
    send: async (snapshot) => {
      await api.createRoutine(snapshot.owner.familyId, snapshot.body.body, { idempotencyKey: snapshot.key });
      try {
        await api.deleteRoutine(snapshot.owner.familyId, snapshot.body.target);
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return { outcome: "confirmed", result: null };
        // The copy is stored; only the delete was refused. A refusal (a 409 included) must not
        // spend the key, or Retry could do nothing; and the editor must stay locked, or a change
        // would only replay the stored copy under the same key. Retry replays the copy and
        // deletes the original. TWIN: Android ROUTINE_CLEANUP_REFUSED / iOS routineCleanupRefused.
        if (error instanceof ApiError && error.isApiResponse && [400, 403, 409, 422, 429].includes(error.status)) {
          throw new PartialWriteRefusal(ROUTINE_CLEANUP_REFUSED);
        }
        throw error;
      }
      return { outcome: "confirmed", result: null };
    },
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["routines", snapshot.owner.familyId] });
      toast.success(`Routine "${(targetRoutine as WorkoutRoutine).name}" updated`);
      if (routineEdit) closeDialog();
    },
  });
  function submitRoutineReplace() {
    const target = targetRoutine as WorkoutRoutine;
    void replaceRoutine.submit({ target: target.id, body: {
      name: routineEdit ? title.trim() || target.name : target.name,
      activity_type: activity,
      member_id: target.member_id,
      notes: target.notes,
      shared: target.shared,
      exercises: routineExercisesBody(),
    } });
  }
  const createWrites = [createCustom, logWrite, saveRoutine, replaceRoutine];
  function clearWrites() {
    for (const w of createWrites) w.clear();
  }
  // An unresolved create keeps the editor's details locked so what Retry resends is what is shown.
  const editorLocked = logWrite.editsLocked || saveRoutine.editsLocked || replaceRoutine.editsLocked;
  const unresolved = createWrites.some((w) => w.unconfirmed);
  const writeBusy = createWrites.some((w) => w.busy);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const routineErrorId = useId();
  const replaceErrorId = useId();
  const logErrorId = useId();
  const customErrorId = useId();
  const requirementId = useId();
  const elapsed = startedAtMs !== null ? Math.max(0, Math.floor(((finishedAtMs ?? nowMs) - startedAtMs) / 1000)) : 0;
  const setCounts = exercises.map((ex) => ex.sets.length);
  const saveRequirement = invalidDraft
    ? "Correct the highlighted numbers before saving."
    : workoutSaveRequirement(
        activity,
        // An edit carries a recorded span through, which is the duration when the field is empty.
        // A route's length is its own moving time, even a zero one: nothing can be typed for it.
        liveMode ? elapsed : session?.moving_seconds != null ? 1
          : (session && !durationText.trim() ? sessionElapsedSeconds(session) : durationSeconds),
        setCounts,
        !!routineEdit,
      );
  const canSave = saveRequirement === null;
  // The routine buttons beside a workout save its exercises, which a duration cannot stand in for.
  const canSaveRoutine = !invalidDraft && workoutSaveRequirement(activity, null, setCounts, true) === null;
  // Superset letter per group id (A, B, …) in first-appearance order.
  const groupLetters = useMemo(() => {
    const m = new Map<number, number>();
    for (const ex of exercises) {
      if (ex.superset_group != null && !m.has(ex.superset_group)) m.set(ex.superset_group, m.size);
    }
    return m;
  }, [exercises]);

  return (
    <WorkoutFieldHint.Provider value={hintId}>
      <Dialog open={open && !minimized} onOpenChange={handleOpenChange}>
        {!isControlled && (
          <DialogTrigger asChild>
            {trigger ?? (
              <Button>
                <Plus /> Log workout
              </Button>
            )}
          </DialogTrigger>
        )}
        <DialogContent
          className={cn(
            "max-h-[90vh] overflow-y-auto sm:max-w-2xl",
            // Live session = a FULL-SCREEN surface — never a floating modal.
            liveMode &&
              "left-0 top-0 h-dvh max-h-dvh w-full max-w-none translate-x-0 translate-y-0 rounded-none sm:max-w-none",
          )}
          // Non-scrim-dismissible while live: clicks outside never close/dismiss.
          onPointerDownOutside={liveMode ? (e) => e.preventDefault() : undefined}
          onInteractOutside={liveMode ? (e) => e.preventDefault() : undefined}
        >
          {/* One readable column. Live mode is a full-SCREEN surface but the form is not:
              unconstrained, every field stretched the whole window — and DialogContent is a grid,
              whose auto rows stretch across a fixed `h-dvh`, opening ~350px of vertical voids
              between the blocks. A flex column packs them from the top instead. */}
          <div className={cn("flex flex-col gap-4", liveMode && "mx-auto w-full max-w-[720px]")}>
            <DialogHeader>
              <DialogTitle className="flex items-center justify-between gap-2 pr-8">
                <span>
                  {routineEdit
                    ? "Edit routine"
                    : session
                      ? "Edit workout"
                      : liveMode
                        ? "Workout in progress"
                        : "Log a workout"}
                </span>
                {liveMode && startedAtMs !== null && (
                  <span className="flex items-center gap-1.5">
                    {/* The elapsed clock is what a full-screen live session is FOR — read at
                        arm's length between sets, not 13px in a corner. */}
                    <span
                      className="flex items-center gap-1.5 text-2xl font-semibold tabular-nums text-primary"
                      role="timer"
                      aria-live="off"
                    >
                      <Timer className="size-5" aria-hidden />
                      {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}
                    </span>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label="Minimize workout"
                      onClick={() => setMinimized(true)}
                    >
                      <Minimize2 className="size-4" />
                    </Button>
                  </span>
                )}
              </DialogTitle>
              <DialogDescription>
                {routineEdit
                  ? "Change the routine's exercises and target sets, then update it."
                  : liveMode
                    ? "Tick each set as you finish it — the rest timer starts automatically between sets."
                    : "Add exercises and log your sets. Strength and cardio both work — the fields adapt."}
              </DialogDescription>
            </DialogHeader>

            {summaryOpen ? (
              <WorkoutFinishSummary
                exercises={exercises}
                live={liveMode}
                startedAtMs={startedAtMs}
                finishedAtMs={finishedAtMs}
                durationMin={durationMin}
                realLength={liveMode && elapsed > LIVE_CLOCK_CHECK_SECONDS ? {
                  clockSeconds: elapsed,
                  text: durationText,
                  onChange: setDurationText,
                } : undefined}
                unitSystem={unitSystem}
                priorSessions={priorSessions}
                weekMinutesBefore={weekMinutes}
                weekMinutesTarget={weekMinutesTarget}
                saving={logWrite.editsLocked}
                writeError={<FormWriteError id={logErrorId} write={logWrite} onRetry={logWrite.retry}
                  onStartNewAfterReview={logWrite.startNewAfterReview} />}
                onBack={() => setSummaryOpen(false)}
                onDone={logWorkout}
              />
            ) : (
              <>
                {/* An unresolved workout/routine create keeps the editor's details as Retry resends them. */}
                <fieldset disabled={editorLocked} className="contents">
                {/* Logger header row: readiness check-in + the RPE/RIR column preference. */}
                {!routineEdit && (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    {!session ? (
                      todayReadiness ? (
                        <span
                          className={cn(
                            "inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium",
                            severityBadgeClass(todayReadiness.severity),
                          )}
                        >
                          Readiness: {todayReadiness.interpretation ?? `${todayReadiness.score}/${todayReadiness.max_score}`}
                        </span>
                      ) : (
                        <Link
                          to={`/assessments/${memberId}?take=readiness_checkin`}
                          className="text-xs font-medium text-primary hover:underline"
                        >
                          How ready are you today? Take the 30-second check-in
                        </Link>
                      )
                    ) : (
                      <span />
                    )}
                    <div
                      className="flex items-center gap-0.5 rounded-md border p-0.5 text-xs"
                      role="group"
                      aria-label="Effort column preference"
                    >
                      {(["rpe", "rir"] as const).map((p) => (
                        <button
                          key={p}
                          type="button"
                          aria-pressed={effortPref === p}
                          onClick={() => setEffort(p)}
                          className={cn(
                            "rounded px-1.5 py-0.5 font-medium",
                            effortPref === p ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-muted",
                          )}
                        >
                          {p.toUpperCase()}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div className="space-y-4">
                  <div className="grid grid-cols-2 gap-3">
                    <Field
                      label={routineEdit ? "Routine name" : isClass ? "Class name" : "Workout name"}
                      htmlFor="wk-title"
                    >
                      <Input
                        id="wk-title"
                        value={title}
                        onChange={(e) => setTitle(e.target.value)}
                        placeholder={isClass ? "e.g. Vinyasa flow, Spin" : "e.g. Push day, Morning run"}
                      />
                    </Field>
                    <Field label="Type" htmlFor="wk-type">
                      <Select id="wk-type" value={activity} onChange={(e) => setActivity(e.target.value)}>
                        {ACTIVITY_TYPES.map((t) => (
                          <option key={t} value={t}>
                            {ACTIVITY_LABELS[t]}
                          </option>
                        ))}
                      </Select>
                    </Field>
                  </div>

                  {/* Live mode times itself, and a route's moving time is always the one shown. */}
                  {!liveMode && !routineEdit && session?.moving_seconds == null && (
                    <Field label="Duration (mm:ss or minutes, optional)" htmlFor="wk-duration">
                      <Input
                        id="wk-duration"
                        type="text"
                        aria-invalid={invalidDuration || undefined}
                        aria-describedby={invalidDuration ? `${hintId}-duration-error` : undefined}
                        value={durationText}
                        onChange={(e) => setDurationText(e.target.value)}
                        placeholder="e.g. 45 or 45:30"
                        className="sm:max-w-[12rem]"
                      />
                    </Field>
                  )}

                  {invalidDuration && <p id={`${hintId}-duration-error`} role="alert">Enter minutes or a duration such as 2:29.</p>}
                  <p id={hintId} className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>

                  {/* Class metadata — only for classes-family activities. */}
                  {isClass && !routineEdit && (
                    <div className="grid grid-cols-2 gap-3">
                      <Field label="Studio (optional)" htmlFor="wk-studio">
                        <Input
                          id="wk-studio"
                          value={studio}
                          onChange={(e) => setStudio(e.target.value)}
                          placeholder="e.g. CorePower"
                        />
                      </Field>
                      <Field label="Instructor (optional)" htmlFor="wk-instructor">
                        <Input
                          id="wk-instructor"
                          value={instructor}
                          onChange={(e) => setInstructor(e.target.value)}
                          placeholder="e.g. Alex"
                        />
                      </Field>
                    </div>
                  )}

                  {/* Exercise blocks */}
                  {exercises.map((ex, ei) => (
                    <ExerciseBlock
                      key={ei}
                      ref={(el) => {
                        blockRefs.current[ei] = el;
                      }}
                      ex={ex}
                      previous={lastByExercise.get(ex.name)}
                      priorSessions={priorSessions}
                      unitSystem={unitSystem}
                      live={liveMode}
                      effortPref={effortPref}
                      hintDismissed={dismissedHints.has(ex.name)}
                      onDismissHint={() => setDismissedHints((s) => new Set(s).add(ex.name))}
                      onPatchSet={(si, p) => patchSet(ei, si, p)}
                      onAddSet={() => addSet(ei)}
                      onAddWarmups={(kg) => addWarmups(ei, kg)}
                      onRemoveSet={(si) => removeSet(ei, si)}
                      onRemove={() => removeExercise(ei)}
                      onSetRest={(s) => setRestSeconds(ei, s)}
                      canSuperset={ei > 0}
                      supersetLetter={
                        ex.superset_group != null && groupLetters.has(ex.superset_group)
                          ? String.fromCharCode(65 + (groupLetters.get(ex.superset_group) as number))
                          : null
                      }
                      supersetEdge={
                        ex.superset_group != null
                          ? SUPERSET_EDGE[(groupLetters.get(ex.superset_group) ?? 0) % SUPERSET_EDGE.length]
                          : null
                      }
                      onToggleSuperset={() => toggleSuperset(ei)}
                      onCompleted={(s) => handleSetCompleted(ei, s)}
                    />
                  ))}

                  {/* Add-exercise search + favourites/recents shelves */}
                  <div className="rounded-lg border p-3">
                    <div className="relative">
                      <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                      <Input
                        className="pl-8"
                        value={query}
                        onChange={(e) => {
                          setQuery(e.target.value);
                          setCustomDraft(null);
                        }}
                        placeholder="Search exercises to add…"
                        aria-label="Search exercises to add"
                      />
                    </div>
                    {!query.trim() && (favs.length > 0 || recents.length > 0) && (
                      <div className="mt-2 space-y-0.5">
                        {favs.length > 0 && (
                          <p className="px-2 pt-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                            Favourites
                          </p>
                        )}
                        {favs.map((f) => (
                          <PickerRow
                            key={`fav-${f.name}`}
                            name={f.name}
                            fav
                            onAdd={() => addExercise(f)}
                            onToggleFav={() => toggleFav(f)}
                          />
                        ))}
                        {recents.filter((r) => !isFav(r.name)).length > 0 && (
                          <p className="px-2 pt-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                            Recent
                          </p>
                        )}
                        {recents
                          .filter((r) => !isFav(r.name))
                          .map((r) => (
                            <PickerRow
                              key={`rec-${r.name}`}
                              name={r.name}
                              fav={false}
                              onAdd={() => addExercise(r)}
                              onToggleFav={() => toggleFav(r)}
                            />
                          ))}
                      </div>
                    )}
                    {query.trim() && (
                      <div className="mt-2 max-h-56 space-y-0.5 overflow-y-auto">
                        <CatalogueSearchNotice search={search} />
                        {search.items.map((item) => (
                          <div key={item.id} className="flex items-center gap-0.5">
                            <button
                              type="button"
                              onClick={() => addExercise({ ...item, catalog_item_id: item.id })}
                              className="flex min-w-0 flex-1 items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted"
                            >
                              <span className="truncate">{item.name}</span>
                              <span className="shrink-0 text-xs text-muted-foreground">
                                {item.category}
                                {item.equipment ? ` · ${item.equipment}` : ""}
                              </span>
                            </button>
                            <FavStar fav={isFav(item.name)} name={item.name} onToggle={() => toggleFav({ ...item, catalog_item_id: item.id })} />
                          </div>
                        ))}
                        <CatalogueScopeNote search={search} />
                        {/* Free-text fallback → the custom-exercise config. Only once the
                            catalogue has ANSWERED the text now typed: while it cannot be reached
                            (or has not answered yet) the typed name would become an uncoded
                            duplicate of a catalogue exercise it simply could not show. */}
                        {customDraft || search.status !== "ok" ? null : (
                          <button
                            type="button"
                            onClick={() =>
                              setCustomDraft({
                                name: query.trim(),
                                measurementType: "weight_reps",
                                muscle: "",
                                save: true,
                              })
                            }
                            className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-primary hover:bg-muted"
                          >
                            <Plus className="size-4" /> Add “{query.trim()}” as a custom exercise
                          </button>
                        )}
                        {customDraft && (
                          <CustomExercisePanel
                            draft={customDraft}
                            saving={createCustom.busy}
                            locked={createCustom.editsLocked}
                            errorId={customErrorId}
                            status={createCustom.snapshot ? <FormWriteError id={customErrorId} write={createCustom} onRetry={createCustom.retry}
                              onStartNewAfterReview={createCustom.startNewAfterReview} /> : null}
                            onChange={setCustomDraft}
                            onAdd={() => {
                              if (customDraft.save) {
                                void createCustom.submit({
                                  name: customDraft.name,
                                  measurement_type: customDraft.measurementType,
                                  primary_muscles: customDraft.muscle ? [customDraft.muscle] : [],
                                });
                              } else {
                                addExercise({
                                  name: customDraft.name,
                                  measurement_type: customDraft.measurementType,
                                  catalog_item_id: null,
                                });
                              }
                            }}
                          />
                        )}
                      </div>
                    )}
                  </div>

                  {!routineEdit && (
                    <Field label="Notes" htmlFor="wk-notes">
                      <Input id="wk-notes" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Optional" />
                    </Field>
                  )}
                </div>

                {/* Rest timer — pinned to the bottom so it never scrolls away. */}
                {(restRemaining !== null || restFlash) && (
                  <div
                    className={cn(
                      "sticky bottom-0 z-10 mt-2 flex items-center justify-between gap-2 border-t bg-background py-2",
                      // The bleed exists to reach the DIALOG edges; in live mode the parent is the
                      // centred 720px column, where it would render as a strip floating mid-screen.
                      // Bleed to the edges everywhere EXCEPT where the live column's
                      // max-width actually narrows it — below md the column IS the screen,
                      // and a sticky action bar inset by 24px on a phone reads as broken.
                      liveMode ? "-mx-6 px-6 md:mx-0 md:px-0" : "-mx-6 px-6",
                      restFlash && "bg-primary/15",
                      restFlash && !prefersReducedMotion() && "animate-pulse",
                    )}
                  >
                    <span className="flex items-center gap-2 text-sm font-medium tabular-nums" role="timer" aria-live="off">
                      <Timer className="size-4 text-primary" />
                      {restFlash
                        ? "Rest done — next set"
                        : `Rest ${Math.floor((restRemaining as number) / 60)}:${String((restRemaining as number) % 60).padStart(2, "0")}`}
                    </span>
                    {!restFlash && (
                      <div className="flex gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => setRest((r) => (r ? { ...r, endAt: r.endAt + 30_000 } : r))}
                        >
                          +30s
                        </Button>
                        <Button variant="outline" size="sm" onClick={() => setRest(null)}>
                          Skip
                        </Button>
                      </div>
                    )}
                  </div>
                )}
                </fieldset>

                <div className="mt-4 flex flex-wrap justify-end gap-2">
                  {routineEdit ? (
                    <>
                      <Button variant="outline" disabled={writeBusy} onClick={() => handleOpenChange(false)}>
                        Cancel
                      </Button>
                      <Button
                        aria-describedby={`${replaceErrorId} ${requirementId}`}
                        disabled={!canSaveRoutine || !title.trim() || replaceRoutine.editsLocked}
                        onClick={submitRoutineReplace}
                      >
                        {replaceRoutine.busy ? <Spinner /> : <Check />} Update routine
                      </Button>
                    </>
                  ) : (
                    <>
                      {!session && fromRoutine && (
                        <Button
                          variant="outline"
                          aria-describedby={replaceErrorId}
                          disabled={!canSaveRoutine || replaceRoutine.editsLocked}
                          title={`Replace "${fromRoutine.name}" with these exercises`}
                          onClick={submitRoutineReplace}
                        >
                          {replaceRoutine.busy ? <Spinner /> : null} Update routine “{fromRoutine.name}”
                        </Button>
                      )}
                      {!session && (
                        <Button
                          variant="outline"
                          aria-describedby={routineErrorId}
                          disabled={!canSaveRoutine || !title.trim() || saveRoutine.editsLocked}
                          title={!title.trim() ? "Name the workout first" : "Save these exercises as a reusable routine"}
                          onClick={() => void saveRoutine.submit({
                            name: title.trim(),
                            activity_type: activity,
                            member_id: memberId,
                            exercises: routineExercisesBody(),
                          })}
                        >
                          {saveRoutine.busy ? <Spinner /> : null} Save as {fromRoutine ? "new " : ""}routine
                        </Button>
                      )}
                      <Button variant="outline" disabled={writeBusy} onClick={() => handleOpenChange(false)}>
                        Cancel
                      </Button>
                      {session ? (
                        <Button aria-describedby={requirementId} disabled={!canSave || save.isPending} onClick={() => save.mutate()}>
                          {save.isPending ? <Spinner /> : <Check />} Save changes
                        </Button>
                      ) : (
                        // Finish/Log → summary sheet first; "Done" there performs the save.
                        <Button aria-describedby={requirementId} disabled={!canSave} onClick={() => setSummaryOpen(true)}>
                          <Check /> {liveMode ? "Finish workout" : "Log workout"}
                        </Button>
                      )}
                    </>
                  )}
                </div>
                {saveRequirement && (
                  <p id={requirementId} className="mt-2 text-right text-sm text-muted-foreground">{saveRequirement}</p>
                )}
                {saveRoutine.snapshot && <FormWriteError id={routineErrorId} write={saveRoutine} onRetry={saveRoutine.retry}
                  onStartNewAfterReview={saveRoutine.startNewAfterReview} />}
                {replaceRoutine.snapshot && <FormWriteError id={replaceErrorId} write={replaceRoutine} onRetry={replaceRoutine.retry}
                  onStartNewAfterReview={replaceRoutine.startNewAfterReview} />}
                {saveError && !summaryOpen && (
                  <p role="alert" className="mt-2 text-right text-sm text-destructive">
                    The workout could not be saved — your entries are kept. Try again.
                  </p>
                )}
              </>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Collapsed live session → floating pill with the running clock. */}
      {open && minimized && (
        <MinimizedWorkoutPill startedAtMs={startedAtMs} nowMs={finishedAtMs ?? nowMs} onOpen={() => setMinimized(false)} />
      )}

      <ConfirmDialog
        open={confirmDiscard}
        onOpenChange={setConfirmDiscard}
        title="Discard this workout?"
        description="This workout will be lost. Keep training to pick up where you left off."
        confirmLabel="Discard workout"
        cancelLabel="Keep training"
        destructive
        onConfirm={() => {
          if (ownsDraftRef.current) clearWorkoutDraft();
          setConfirmDiscard(false);
          closeDialog();
        }}
      />
      {/* A live workout's draft (and its key) survives this leave; Resume replays the same key. */}
      <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => {
          clearWrites();
          closeDialog();
        }} />
    </WorkoutFieldHint.Provider>
  );
}

/** A routine template opened for editing — targets become editable set rows. */
function routineToEditor(r: WorkoutRoutine): WorkoutExercise[] {
  return r.exercises.map((ex) => ({
    catalog_item_id: ex.catalog_item_id,
    name: ex.name,
    measurement_type: ex.measurement_type,
    superset_group: ex.superset_group,
    rest_seconds: ex.rest_seconds,
    note: null,
    sets: ex.sets.map((s) => ({
      set_type: s.set_type,
      completed: false,
      weight: s.weight ?? null,
      reps: s.reps ?? null,
      distance_m: s.distance_m ?? null,
      duration_seconds: s.duration_seconds ?? null,
      rpe: null,
      rir: null,
      note: null,
    })),
  }));
}

function FavStar({ fav, name, onToggle }: { fav: boolean; name: string; onToggle: () => void }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={fav ? `Remove ${name} from favourites` : `Add ${name} to favourites`}
      aria-pressed={fav}
      className={cn(
        "flex size-8 shrink-0 items-center justify-center rounded-md transition-colors",
        fav ? "text-ochre" : "text-muted-foreground hover:text-foreground",
      )}
    >
      <Star className={cn("size-4", fav && "fill-current")} />
    </button>
  );
}

/** A favourites/recents shelf row in the exercise picker. */
function PickerRow({
  name,
  fav,
  onAdd,
  onToggleFav,
}: {
  name: string;
  fav: boolean;
  onAdd: () => void;
  onToggleFav: () => void;
}) {
  return (
    <div className="flex items-center gap-0.5">
      <button
        type="button"
        onClick={onAdd}
        className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted"
      >
        <Dumbbell className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
        <span className="truncate">{name}</span>
      </button>
      <FavStar fav={fav} name={name} onToggle={onToggleFav} />
    </div>
  );
}

const ExerciseBlock = forwardRef<
  HTMLDivElement,
  {
    ex: WorkoutDraftExercise;
    previous?: WorkoutSet[];
    priorSessions?: WorkoutSession[];
    unitSystem: UnitSystem;
    live: boolean;
    effortPref: EffortPref;
    hintDismissed: boolean;
    onDismissHint: () => void;
    onPatchSet: (si: number, patch: Partial<WorkoutDraftSet>) => void;
    onAddSet: () => void;
    onAddWarmups: (workingKg: number) => void;
    onRemoveSet: (si: number) => void;
    onRemove: () => void;
    onSetRest: (seconds: number | null) => void;
    canSuperset: boolean;
    supersetLetter: string | null;
    supersetEdge: string | null;
    onToggleSuperset: () => void;
    onCompleted: (s: WorkoutSet) => void;
  }
>(function ExerciseBlock(
  {
    ex,
    previous,
    priorSessions,
    unitSystem,
    live,
    effortPref,
    hintDismissed,
    onDismissHint,
    onPatchSet,
    onAddSet,
    onAddWarmups,
    onRemoveSet,
    onRemove,
    onSetRest,
    canSuperset,
    supersetLetter,
    supersetEdge,
    onToggleSuperset,
    onCompleted,
  },
  ref,
) {
  const fields = SET_FIELDS[ex.measurement_type];
  const strength = isStrength(ex.measurement_type);
  // All-time PRs for this exercise over prior sessions — drives the quiet in-set PR badge.
  const priorPRs = useMemo(() => exercisePRs(priorSessions ?? [], ex.name), [priorSessions, ex.name]);
  // Double-progression suggestion over the LAST session's working sets.
  const hint = useMemo(
    () => (ex.measurement_type === "weight_reps" ? progressionHint(previous ?? [], unitSystem) : null),
    [ex.measurement_type, previous, unitSystem],
  );
  // Warm-up ladder target: the first working set's weight, else last time's.
  const workingKg =
    ex.sets.find((s) => s.set_type === "working" && s.weight)?.weight ??
    previous?.find((s) => s.set_type === "working" && s.weight)?.weight ??
    0;
  const hasWarmups = ex.sets.some((s) => s.set_type === "warmup");
  // One-tap complete: adopt the greyed "previous" values for any field left blank.
  function completeSet(si: number, s: WorkoutDraftSet) {
    const willComplete = !s.completed;
    const patch: Partial<WorkoutSet> = { completed: willComplete };
    if (willComplete) {
      const prev = previous?.[si];
      for (const f of fields) {
        if (s[f] == null && !s.inputs?.[f as WorkoutInputField]?.trim() && prev?.[f] != null) {
          (patch as Record<string, unknown>)[f] = prev[f];
        }
      }
    }
    onPatchSet(si, patch);
    if (willComplete) onCompleted({ ...s, ...patch } as WorkoutSet);
  }
  return (
    <div
      ref={ref}
      className={cn("scroll-mt-2 rounded-lg border p-3", supersetEdge && `border-l-4 ${supersetEdge}`)}
    >
      {canSuperset && (
        <button
          type="button"
          onClick={onToggleSuperset}
          className={cn(
            "mb-1.5 inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs",
            supersetLetter != null
              ? "bg-primary/10 text-primary"
              : "text-muted-foreground hover:bg-muted",
          )}
        >
          <Link2 className="size-3" />
          {supersetLetter != null ? `Superset ${supersetLetter}` : "Superset with above"}
        </button>
      )}
      {!canSuperset && supersetLetter != null && (
        <span className="mb-1.5 inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
          <Link2 className="size-3" /> Superset {supersetLetter}
        </span>
      )}
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <Dumbbell className="size-4 shrink-0 text-muted-foreground" />
          <span className="truncate font-medium">{ex.name}</span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {/* Per-exercise rest target — auto-starts the timer when a set is completed. */}
          <span className="flex items-center gap-1 text-xs text-muted-foreground" title="Rest between sets (seconds)">
            <Timer className="size-3.5" />
            <input
              type="number"
              min="0"
              step="15"
              value={ex.rest_seconds ?? ""}
              placeholder="rest"
              onChange={(e) => onSetRest(e.target.value === "" ? null : Number(e.target.value))}
              className="h-7 w-12 rounded border bg-transparent px-1 text-center text-xs"
              aria-label="Rest seconds"
            />
            s
          </span>
          <Button variant="ghost" size="icon" aria-label="Remove exercise" onClick={onRemove}>
            <Trash2 className="size-4" />
          </Button>
        </div>
      </div>
      {/* Dismissible double-progression chip. */}
      {hint && !hintDismissed && (
        <p className="mb-2 flex items-center justify-between gap-2 rounded-md bg-sage-tint px-2 py-1 text-xs text-sage">
          <span>
            Last time {hint.sets}×{hint.minReps} @ {formatWeight(hint.lastWeightKg, unitSystem)} —{" "}
            {hint.kind === "add_weight"
              ? `try ${formatWeight(hint.newWeightKg, unitSystem)}`
              : "try adding a rep to your last set"}
          </span>
          <button
            type="button"
            aria-label="Dismiss suggestion"
            onClick={onDismissHint}
            className="shrink-0 rounded p-0.5 hover:bg-muted"
          >
            <X className="size-3" />
          </button>
        </p>
      )}
      <div className="space-y-1.5">
        {ex.sets.map((s, si) => (
          <SetRow
            key={si}
            s={s}
            prev={previous?.[si]}
            fields={fields}
            strength={strength}
            unitSystem={unitSystem}
            live={live}
            effortPref={effortPref}
            prBadges={s.completed ? setPRBadges(s, priorPRs) : []}
            onPatch={(p) => onPatchSet(si, p)}
            onComplete={() => completeSet(si, s)}
            onRemove={() => onRemoveSet(si)}
          />
        ))}
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-1">
        <Button variant="ghost" size="sm" onClick={onAddSet}>
          <Plus className="size-4" /> Add set
        </Button>
        {strength && !hasWarmups && workingKg > 0 && (
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            title={`Warm-up ladder toward ${formatWeight(workingKg, unitSystem)}: bar, 40%, 60%, 80%`}
            onClick={() => onAddWarmups(workingKg)}
          >
            <Flame className="size-4" /> Add warm-up sets
          </Button>
        )}
      </div>
      {usesReps(ex.measurement_type) && previous && previous.length > 0 && (
        <p className="mt-1 text-xs text-muted-foreground">Greyed values = your last time</p>
      )}
    </div>
  );
});

/** One set row: [type][ghost prev][core fields][✓] with the effort column (RPE or RIR
 *  by preference) inline on ≥sm screens and everything secondary behind the … expander.
 *  Live mode grows the controls to ≥44 px touch targets. */
function SetRow({
  s,
  prev,
  fields,
  strength,
  unitSystem,
  live,
  effortPref,
  prBadges,
  onPatch,
  onComplete,
  onRemove,
}: {
  s: WorkoutDraftSet;
  prev?: WorkoutSet;
  fields: (keyof WorkoutSet)[];
  strength: boolean;
  unitSystem: UnitSystem;
  live: boolean;
  effortPref: EffortPref;
  prBadges: string[];
  onPatch: (patch: Partial<WorkoutDraftSet>) => void;
  onComplete: () => void;
  onRemove: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [optionsMounted, setOptionsMounted] = useState(false);
  const ctl = live ? "h-11" : "h-8";
  const unit = weightUnitLabel(unitSystem);
  // Adopt-ghost: one tap fills the whole row from last time's matching set.
  const ghostLabel = prev ? prevSummary(prev, fields, unitSystem) : null;
  function adoptPrev() {
    if (!prev) return;
    const patch: Partial<WorkoutSet> = {};
    for (const f of fields) if (prev[f] != null) (patch as Record<string, unknown>)[f] = prev[f];
    onPatch(patch);
  }
  function patchInput(field: WorkoutInputField, raw: string, value: number | null) {
    onPatch({
      ...(!invalidSetInput(field, raw) ? { [field]: value } : {}),
      inputs: { ...s.inputs, [field]: raw },
    });
  }
  const effortInput = (kind: EffortPref) => (
    <SetNumber
      placeholder={kind.toUpperCase()}
      value={s[kind]}
      text={s.inputs?.[kind]}
      onChange={(v, raw) => patchInput(kind, raw, v)}
      label={kind.toUpperCase()}
      step={kind === "rpe" ? "0.5" : "1"}
      className={ctl}
    />
  );
  const showEffort = fields.includes("reps") || fields.includes("weight");
  return (
    <div>
      <div className="flex items-center gap-1.5">
        <Select
          className={cn("w-[5.5rem] shrink-0 px-1.5 text-xs", ctl)}
          value={s.set_type}
          onChange={(e) => onPatch({ set_type: e.target.value as SetType })}
          aria-label="Set type"
        >
          {SET_TYPES.map((t) => (
            <option key={t} value={t}>
              {SET_TYPE_LABELS[t]}
            </option>
          ))}
        </Select>
        {ghostLabel && (
          <button
            type="button"
            onClick={adoptPrev}
            aria-label={`Use last time's values (${ghostLabel})`}
            title="Tap to use last time's values"
            className={cn(
              "hidden shrink-0 items-center rounded-md px-1.5 text-[11px] tabular-nums text-muted-foreground hover:bg-muted min-[420px]:flex",
              ctl,
            )}
          >
            {ghostLabel}
          </button>
        )}
        {fields.includes("weight") && (
          <SetNumber
            placeholder={prev?.weight != null ? formatDecimalInput(kgToDisplay(prev.weight, unitSystem)) : unit}
            value={s.weight == null ? null : kgToDisplay(s.weight, unitSystem)}
            text={s.inputs?.weight}
            onChange={(v, raw) => patchInput("weight", raw, v == null ? null : displayToKg(v, unitSystem))}
            label={unit}
            step={unitSystem === "imperial" ? "0.5" : "0.25"}
            className={ctl}
          />
        )}
        {fields.includes("reps") && (
          <SetNumber
            placeholder={prev?.reps != null ? String(prev.reps) : "reps"}
            value={s.reps}
            text={s.inputs?.reps}
            onChange={(v, raw) => patchInput("reps", raw, v)}
            label="reps"
            className={ctl}
          />
        )}
        {fields.includes("distance_m") && (
          <SetNumber
            placeholder={prev?.distance_m ? formatDecimalInput(prev.distance_m / 1000) : "km"}
            value={s.distance_m == null ? null : s.distance_m / 1000}
            text={s.inputs?.distance_m}
            onChange={(v, raw) => patchInput("distance_m", raw, v == null ? null : v * 1000)}
            label="km"
            step="0.01"
            className={ctl}
          />
        )}
        {fields.includes("duration_seconds") && (
          <MinSecInput
            placeholder={prev?.duration_seconds ? formatMinSec(prev.duration_seconds) : "mm:ss"}
            seconds={s.duration_seconds}
            text={s.inputs?.duration_seconds}
            onChange={(v, raw) => patchInput("duration_seconds", raw, v)}
            className={ctl}
          />
        )}
        {/* Effort column (preference) + plate calc + delete inline on ≥sm; expander on mobile. */}
        {showEffort && <span className="hidden sm:block sm:flex-1">{effortInput(effortPref)}</span>}
        {/* Cardio/duration rows have no effort column, and every numeric field is capped at 6rem —
            without a grower the trailing controls detach from the row's right edge on ≥sm. */}
        {!showEffort && <span className="hidden sm:block sm:flex-1" aria-hidden />}
        {strength && (
          <span className="hidden sm:flex">
            <PlatePopover weightKg={s.weight ?? prev?.weight ?? null} unitSystem={unitSystem} size={ctl} />
          </span>
        )}
        {prBadges.length > 0 && (
          <span
            title={prBadges.join(" · ")}
            className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-ochre-tint px-1.5 py-0.5 text-[10px] font-semibold text-ochre"
          >
            <Trophy className="size-3" aria-hidden /> PR
          </span>
        )}
        <button
          type="button"
          onClick={onComplete}
          aria-label={s.completed ? "Mark incomplete" : "Mark complete"}
          className={cn(
            "flex shrink-0 items-center justify-center rounded-md border transition-colors",
            live ? "size-11" : "size-8",
            s.completed ? "border-primary bg-primary text-primary-foreground" : "text-muted-foreground",
          )}
        >
          <Check className="size-4" />
        </button>
        <button
          type="button"
          onClick={() => { setOptionsMounted(true); setExpanded((v) => !v); }}
          aria-label={expanded ? "Hide set options" : "More set options"}
          aria-expanded={expanded}
          className={cn(
            "flex shrink-0 items-center justify-center rounded-md border text-muted-foreground transition-colors hover:text-foreground",
            live ? "size-11" : "size-8",
          )}
        >
          <MoreHorizontal className="size-4" />
        </button>
        <span className="hidden sm:inline-flex">
          <Button variant="ghost" size="icon" aria-label="Remove set" onClick={onRemove}>
            <Trash2 className="size-4" />
          </Button>
        </span>
      </div>
      {/* Live pace preview for distance+duration sets. */}
      {fields.includes("distance_m") && s.distance_m != null && s.duration_seconds != null && s.distance_m > 0 && s.duration_seconds > 0 && (
        <p className="mt-0.5 pl-[5.9rem] text-[11px] tabular-nums text-muted-foreground">
          Pace {formatPaceIn(s.distance_m, s.duration_seconds, unitSystem)}
        </p>
      )}
      {optionsMounted && (
        <div hidden={!expanded} className={cn("mt-1 flex-wrap items-center gap-1.5 rounded-md bg-muted/40 p-1.5", expanded ? "flex" : "hidden")}>
          {showEffort && (
            <>
              {/* The non-preferred effort scale always lives here; the preferred one joins on mobile. */}
              <span className="flex-1 sm:hidden">{effortInput(effortPref)}</span>
              <span className="flex-1">{effortInput(effortPref === "rpe" ? "rir" : "rpe")}</span>
            </>
          )}
          {strength && (
            <span className="sm:hidden">
              <PlatePopover weightKg={s.weight ?? prev?.weight ?? null} unitSystem={unitSystem} size={ctl} />
            </span>
          )}
          {ghostLabel && (
            <Button variant="ghost" size="sm" className="min-[420px]:hidden" onClick={adoptPrev}>
              Use last time ({ghostLabel})
            </Button>
          )}
          <span className="sm:hidden">
            <Button variant="ghost" size="icon" aria-label="Remove set" onClick={onRemove}>
              <Trash2 className="size-4" />
            </Button>
          </span>
        </div>
      )}
    </div>
  );
}

/** Compact last-time summary for the ghost chip, per measurement type. */
function prevSummary(prev: WorkoutSet, fields: (keyof WorkoutSet)[], unitSystem: UnitSystem): string | null {
  if (fields.includes("weight") && prev.weight != null) {
    return `${kgToDisplay(prev.weight, unitSystem)}×${prev.reps ?? "?"}`;
  }
  if (fields.includes("distance_m") && (prev.distance_m != null || prev.duration_seconds != null)) {
    const parts: string[] = [];
    if (prev.distance_m) parts.push(`${Math.round((prev.distance_m / 1000) * 100) / 100} km`);
    if (prev.duration_seconds) parts.push(formatMinSec(prev.duration_seconds));
    return parts.join(" ");
  }
  if (fields.includes("duration_seconds") && prev.duration_seconds != null) {
    return formatMinSec(prev.duration_seconds);
  }
  if (fields.includes("reps") && prev.reps != null) return `×${prev.reps}`;
  return null;
}

/** One numeric set field (weight / reps / RPE). Capped at 6rem — these hold three characters,
 *  and un-capped `flex-1` gave each a ~340px box on a wide window; `flex-1` stays so they still
 *  SHRINK to fit a narrow phone row. */
function SetNumber({ value, text = value == null ? "" : formatDecimalInput(value), onChange, placeholder, label, step, className }: {
  value: number | null;
  text?: string;
  onChange: (v: number | null, raw: string) => void;
  placeholder?: string;
  label: string;
  step?: string;
  className?: string;
}) {
  const integer = label === "reps" || label === "RIR";
  const parsed = parseNumber(text);
  const invalid = text.trim() !== "" && (parsed == null || parsed < 0 || (integer && !Number.isInteger(parsed)));
  const hintId = useContext(WorkoutFieldHint);
  function change(raw: string) {
    onChange(parseNumber(raw), raw);
  }
  return (
    <div className="relative max-w-[6rem] flex-1">
      {integer ? <Input type="number" step={step ?? "1"} min="0" value={text}
        className={cn("px-2 text-sm", className ?? "h-8")} placeholder={placeholder}
        aria-label={label} aria-invalid={invalid || undefined} onChange={(e) => change(e.target.value)} /> :
        <DecimalInput compact label={label} value={text} onChange={change} placeholder={placeholder}
          showHint={false} hintId={hintId} error={invalid ? "Enter a number of zero or more." : undefined}
          className={cn("px-2 text-sm", className ?? "h-8")} />}
    </div>
  );
}

/** Compound durations retain raw text across blur, retry and parent rerenders. */
function MinSecInput({ seconds, text = formatMinSec(seconds), onChange, placeholder, className }: {
  seconds: number | null;
  text?: string;
  onChange: (v: number | null, raw: string) => void;
  placeholder?: string;
  className?: string;
}) {
  const invalid = text.trim() !== "" && parseMinSec(text) == null;
  const errorId = useId();
  return (
    <div className="relative max-w-[6rem] flex-1">
      <Input type="text" className={cn("px-2 text-sm tabular-nums", className ?? "h-8")}
        placeholder={placeholder ?? "mm:ss"} value={text}
        onChange={(e) => {
          const raw = e.target.value;
          onChange(parseMinSec(raw), raw);
        }}
        aria-invalid={invalid || undefined} aria-describedby={invalid ? errorId : undefined}
        aria-label="Duration (mm:ss or minutes)" />
      {invalid && <p id={errorId} role="alert" className="text-xs text-destructive">Enter minutes or mm:ss.</p>}
    </div>
  );
}

/** Tap-to-open barbell plate breakdown for the entered (or greyed "previous") weight —
 *  what to load on EACH side, in the user's unit system (20 kg / 45 lb bar). Math from
 *  `plateBreakdown` (workouts.ts). */
function PlatePopover({
  weightKg,
  unitSystem,
  size,
}: {
  weightKg: number | null;
  unitSystem: UnitSystem;
  size?: string;
}) {
  const kg = weightKg ?? 0;
  const { unit, bar, perSide, remainder } = plateBreakdown(kg, unitSystem);
  const display = kg > 0 ? formatWeight(kg, unitSystem) : null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label="Barbell plate calculator"
          className={cn(
            "flex shrink-0 items-center justify-center rounded-md border text-muted-foreground transition-colors hover:text-foreground",
            size === "h-11" ? "size-11" : "size-8",
          )}
        >
          <Calculator className="size-4" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-52 p-3 text-sm">
        <p className="mb-1.5 font-medium">
          Per side · {display ?? "enter weight"}{" "}
          <span className="font-normal text-muted-foreground">
            ({bar} {unit} bar)
          </span>
        </p>
        {kgToDisplay(kg, unitSystem) <= bar ? (
          <p className="text-xs text-muted-foreground">Just the bar — no plates.</p>
        ) : perSide.length > 0 ? (
          <ul className="space-y-0.5">
            {perSide.map((p) => (
              <li key={p.plate} className="flex justify-between tabular-nums">
                <span>
                  {p.plate} {unit}
                </span>
                <span className="text-muted-foreground">× {p.count}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-muted-foreground">No standard plates fit.</p>
        )}
        {remainder > 0.01 && (
          <p className="mt-1.5 text-xs text-ochre">
            +{Math.round(remainder * 100) / 100} {unit}/side not loadable with standard plates.
          </p>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

const CUSTOM_TYPES: { mt: MeasurementType; label: string }[] = [
  { mt: "weight_reps", label: "Weight × reps" },
  { mt: "reps_only", label: "Reps" },
  { mt: "duration", label: "Duration" },
  { mt: "distance_duration", label: "Distance + duration" },
];

/** Custom-exercise config: measurement type + optional primary muscle + save-to-catalog. */
function CustomExercisePanel({
  draft,
  saving,
  locked,
  errorId,
  status,
  onChange,
  onAdd,
}: {
  draft: { name: string; measurementType: MeasurementType; muscle: string; save: boolean };
  saving: boolean;
  /** Its create is in flight or unresolved: the details Retry resends stay as shown. */
  locked: boolean;
  errorId: string;
  status: ReactNode;
  onChange: (d: { name: string; measurementType: MeasurementType; muscle: string; save: boolean }) => void;
  onAdd: () => void;
}) {
  const muscleLabel = (m: string) => m.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
  return (
    <div className="mt-1 space-y-2.5 rounded-md border bg-muted/30 p-2.5">
      <fieldset disabled={locked} aria-describedby={errorId} className="min-w-0 space-y-2.5">
      <p className="text-sm font-medium">New exercise: “{draft.name}”</p>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="How is it measured?">
        {CUSTOM_TYPES.map((t) => (
          <button
            key={t.mt}
            type="button"
            aria-pressed={draft.measurementType === t.mt}
            onClick={() => onChange({ ...draft, measurementType: t.mt })}
            className={cn(
              "rounded-full border px-2.5 py-1 text-xs font-medium",
              draft.measurementType === t.mt
                ? "border-primary bg-primary/10 text-primary"
                : "text-muted-foreground hover:bg-muted",
            )}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Select
          className="h-8 w-auto text-xs"
          value={draft.muscle}
          onChange={(e) => onChange({ ...draft, muscle: e.target.value })}
          aria-label="Primary muscle (optional)"
        >
          <option value="">Primary muscle (optional)</option>
          {Object.keys(MUSCLE_LANDMARKS).map((m) => (
            <option key={m} value={m}>
              {muscleLabel(m)}
            </option>
          ))}
        </Select>
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Switch
            checked={draft.save}
            onCheckedChange={(v) => onChange({ ...draft, save: v })}
            aria-label="Save to my exercises"
          />
          Save to my exercises
        </label>
        <Button size="sm" disabled={locked} onClick={onAdd}>
          {saving ? <Spinner /> : <Plus className="size-4" />} Add
        </Button>
      </div>
      </fieldset>
      {status}
    </div>
  );
}
