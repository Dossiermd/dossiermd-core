// Finish-summary sheet: shown between tapping Finish/Log and the actual save —
// duration, exercises, completed sets, volume (unit-aware) or distance, PRs earned, and the
// weekly ring before→after. One "Done" button saves + closes; a failed save keeps the state
// and the canonical create presenter (`writeError`) shows the outcome with Retry of the same
// frozen attempt. Android twin: the finish summary in `ui/ExerciseScreen.kt`.

import { useId, useMemo, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import type { WorkoutExercise, WorkoutSession } from "@/lib/types";
import {
  exercisePRs,
  exerciseVolume,
  formatDistance,
  formatDuration,
  isCountedSet,
  kgToDisplay,
  liveWorkoutSeconds,
  REAL_LENGTH_ERROR,
  realLengthPrompt,
  setPRBadges,
  type UnitSystem,
  weightUnitLabel,
} from "@/lib/workouts";

export function WorkoutFinishSummary({
  exercises,
  live,
  startedAtMs,
  finishedAtMs,
  durationMin,
  realLength,
  unitSystem,
  priorSessions,
  weekMinutesBefore,
  weekMinutesTarget,
  saving,
  writeError,
  onBack,
  onDone,
}: {
  exercises: WorkoutExercise[];
  live: boolean;
  startedAtMs: number | null;
  /** A refused live workout's first finish; its clock no longer runs. */
  finishedAtMs?: number | null;
  durationMin: number | null; // retrospective logged duration (minutes)
  /** Set when a live clock ran on: the real length must be entered before Done. */
  realLength?: { clockSeconds: number; text: string; onChange: (text: string) => void };
  unitSystem: UnitSystem;
  priorSessions?: WorkoutSession[];
  weekMinutesBefore?: number;
  weekMinutesTarget?: number;
  /** True while the save is in flight or its outcome is unresolved (Retry lives in writeError). */
  saving: boolean;
  /** The canonical create presenter (FormWriteError) for the save Done starts. */
  writeError?: ReactNode;
  onBack: () => void;
  onDone: () => void;
}) {
  const lengthId = useId();
  const lengthSeconds = realLength ? liveWorkoutSeconds(realLength.clockSeconds, realLength.text) : null;
  const lengthMissing = !!realLength && lengthSeconds === null;
  const lengthInvalid = lengthMissing && realLength.text.trim() !== "";
  const seconds = useMemo(() => {
    if (realLength) return lengthSeconds ?? 0;
    if (live && startedAtMs != null) return Math.max(0, ((finishedAtMs ?? Date.now()) - startedAtMs) / 1000);
    if (durationMin != null && Number.isFinite(durationMin * 60) && durationMin > 0) return durationMin * 60;
    let secs = 0;
    for (const ex of exercises) {
      for (const s of ex.sets) if (s.completed && s.duration_seconds != null && Number.isFinite(s.duration_seconds) && s.duration_seconds > 0) secs += s.duration_seconds;
    }
    return secs;
  }, [realLength, lengthSeconds, live, startedAtMs, finishedAtMs, durationMin, exercises]);

  const minutes = seconds / 60;
  const completedSets = exercises.reduce((t, ex) => t + ex.sets.filter(isCountedSet).length, 0);
  const volumeKg = exercises.reduce((t, ex) => t + exerciseVolume(ex), 0);
  const distanceM = exercises.reduce(
    (t, ex) => t + ex.sets.reduce((d, s) => d + (s.completed ? (s.distance_m ?? 0) : 0), 0),
    0,
  );

  // PRs earned this session, vs each exercise's PRIOR bests (never self-referential).
  const prCount = useMemo(() => {
    let n = 0;
    for (const ex of exercises) {
      const prior = exercisePRs(priorSessions ?? [], ex.name);
      for (const s of ex.sets) n += setPRBadges(s, prior).length;
    }
    return n;
  }, [exercises, priorSessions]);

  // Borderless stat tiles — tiny muted eyebrow over a big serif numeral (the page's one
  // stat shape); the PR tile carries the only accent.
  const tiles: { label: string; value: string; accent?: boolean }[] = [
    ...(minutes > 0 ? [{ label: "Duration", value: formatDuration(seconds) }] : []),
    { label: "Exercises", value: `${exercises.length}` },
    { label: "Completed sets", value: `${completedSets}` },
    ...(volumeKg > 0
      ? [
          {
            label: "Volume",
            value: `${Math.round(kgToDisplay(volumeKg, unitSystem)).toLocaleString()} ${weightUnitLabel(unitSystem)}`,
          },
        ]
      : []),
    ...(distanceM > 0 ? [{ label: "Distance", value: formatDistance(distanceM) }] : []),
    ...(prCount > 0 ? [{ label: "PRs earned", value: `${prCount}`, accent: true }] : []),
  ];

  const weekAfter = weekMinutesBefore != null ? weekMinutesBefore + minutes : null;

  return (
    <div className="space-y-5">
      {realLength && (
        <div className="space-y-3">
          <p id={`${lengthId}-prompt`} className="text-sm">{realLengthPrompt(realLength.clockSeconds)}</p>
          <Field label="Workout length (h:mm or minutes)" htmlFor={lengthId}>
            <Input
              id={lengthId}
              type="text"
              value={realLength.text}
              disabled={saving}
              aria-invalid={lengthInvalid || undefined}
              aria-describedby={`${lengthId}-prompt${lengthInvalid ? ` ${lengthId}-error` : ""}`}
              onChange={(e) => realLength.onChange(e.target.value)}
              placeholder="e.g. 45 or 1:15"
              className="sm:max-w-[12rem]"
            />
          </Field>
          {lengthInvalid && (
            <p id={`${lengthId}-error`} role="alert" className="text-sm text-destructive">{REAL_LENGTH_ERROR}</p>
          )}
        </div>
      )}
      <div className="grid grid-cols-2 gap-x-6 gap-y-5 border-t border-border pt-4 sm:grid-cols-3">
        {tiles.map((t) => (
          <div key={t.label} className="min-w-0">
            <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
              {t.label}
            </p>
            <p
              className={
                "mt-1.5 truncate font-serif text-[24px] font-semibold leading-none tabular-nums" +
                (t.accent ? " text-primary" : "")
              }
            >
              {t.value}
            </p>
          </div>
        ))}
      </div>

      {weekAfter != null && weekMinutesTarget != null && minutes > 0 && (
        <p className="text-sm text-muted-foreground">
          Week:{" "}
          <span className="font-semibold tabular-nums text-foreground">
            {Math.round(weekMinutesBefore!)} → {Math.round(weekAfter)}
          </span>{" "}
          of {weekMinutesTarget} min
        </p>
      )}

      {writeError}

      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={onBack} disabled={saving}>
          Back
        </Button>
        <Button onClick={onDone} disabled={saving || lengthMissing}>
          {saving ? <Spinner /> : null} Done
        </Button>
      </div>
    </div>
  );
}
