import { Check } from "lucide-react";
import { useContext, useEffect, useRef, useState } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import { formatDecimalInput, parseNumber, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, useReportDirty } from "./contexts";
import type { FollowUpProps } from "./followUps";

type FieldKey = "calories" | "weight" | "workouts" | "steps" | "sleep";
const KEYS: FieldKey[] = ["calories", "weight", "workouts", "steps", "sleep"];

/** Targets that belong to a page you can switch off. TWIN: Android `TargetField.flag` / iOS `TargetField.flag`. */
const FIELD_FLAG: Partial<Record<FieldKey, string>> = { calories: "nutrition", workouts: "exercise", sleep: "sleep" };

const CHILD_WEIGHT_NOTE = "Weight goals aren't offered for children, so this one was skipped.";

const isWhole = (raw: string) => /^\d+$/.test(raw.trim());

/** Optional daily/weekly targets for the signed-in user's own profile. Blank fields send nothing;
 *  the filled ones save as independent requests, so one refusal never undoes the others. Each
 *  write is an idempotent PUT/PATCH, so Save can simply be pressed again for the fields that
 *  failed. */
export function TargetsStep({ familyId, self, onDone }: FollowUpProps) {
  const { user } = useAuth();
  const flag = useFeatureFlags();
  const addRecap = useContext(StarterRecapContext);
  const weightUnit = user?.unit_system === "imperial" ? "lb" : "kg";
  const [raw, setRaw] = useState<Record<FieldKey, string>>({ calories: "", weight: "", workouts: "", steps: "", sleep: "" });
  // Fields already saved (or deliberately skipped) are locked; the rest can be edited and retried.
  const [settled, setSettled] = useState<Partial<Record<FieldKey, true>>>({});
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [notes, setNotes] = useState<Partial<Record<FieldKey, string>>>({});
  const [pending, setPending] = useState(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const set = (k: FieldKey) => (v: string) => setRaw((p) => ({ ...p, [k]: v }));

  // Parsed values; `null` = blank (send nothing), a string = what is wrong with it.
  const checks: Record<FieldKey, { value: number | null; problem?: string }> = {
    calories: whole(raw.calories, 1, 20000, "Enter a whole number of calories, up to 20000."),
    weight: (() => {
      if (!raw.weight.trim()) return { value: null };
      const n = parseNumber(raw.weight);
      return n !== null && n > 0 && n <= 1100 ? { value: n } : { value: null, problem: "Enter a weight above zero." };
    })(),
    workouts: whole(raw.workouts, 1, 21, "Enter a whole number from 1 to 21."),
    steps: whole(raw.steps, 1, 100000, "Enter a whole number of steps, up to 100000."),
    sleep: (() => {
      if (!raw.sleep.trim()) return { value: null };
      const n = parseNumber(raw.sleep);
      return n !== null && n >= 4 && n <= 14 ? { value: n } : { value: null, problem: "Enter a number between 4 and 14 hours." };
    })(),
  };
  const open = KEYS.filter((k) => !settled[k] && raw[k].trim() !== "");
  const problems = open.some((k) => checks[k].problem);
  useReportDirty(open.length > 0);

  async function write(k: FieldKey, value: number): Promise<void> {
    const memberId = self.id;
    // The metric-range PUT replaces the whole row, so keep a band the person already set (in the
    // same unit) and change only the target: a Replay must not erase a range they own.
    const setTarget = async (metric: "weight" | "steps", unit: string, target: number) => {
      const cur = (await api.listMetricRanges(familyId, memberId)).find(
        (r) => r.member_id === memberId && r.metric_type === metric && !r.custom_metric,
      );
      const keep = cur != null && (cur.unit ?? unit) === unit;
      await api.setMetricRange(familyId, {
        member_id: memberId, metric_type: metric, custom_metric: null, unit, target,
        low: keep ? cur.low ?? null : null, high: keep ? cur.high ?? null : null,
        value2_low: keep ? cur.value2_low ?? null : null, value2_high: keep ? cur.value2_high ?? null : null,
      });
    };
    switch (k) {
      case "calories": {
        // The PUT replaces the whole goal, so start from the current one (defaults when unset).
        const g = await api.getNutritionGoal(familyId, memberId);
        await api.setNutritionGoal(familyId, memberId, {
          calorie_target: value, protein_g: g.protein_g, carbs_g: g.carbs_g, fat_g: g.fat_g,
          water_target_ml: g.water_target_ml, dri_preset: g.dri_preset, nutrient_targets: g.nutrient_targets,
        });
        return;
      }
      case "weight": {
        // The PUT replaces the whole goal: keep an existing goal's start and date (as WeightGoalCard does).
        const g = await api.getWeightGoal(familyId, memberId);
        await api.putWeightGoal(familyId, memberId, {
          target_value: value, unit: weightUnit, start_value: g?.start_value ?? null,
          start_date: g?.start_date ?? today(), target_date: g?.target_date ?? null, active: true,
        });
        // One target concept: the chart's reference line is MetricRange.target (as the weight-goal dialog does).
        await setTarget("weight", weightUnit, value);
        return;
      }
      case "workouts": {
        const g = await api.getWorkoutGoal(familyId, memberId);
        await api.setWorkoutGoal(familyId, memberId, {
          weekly_sessions_target: value, weekly_active_minutes_target: g.weekly_active_minutes_target,
          weekly_sets_target: g.weekly_sets_target, weekly_distance_m_target: g.weekly_distance_m_target,
          max_hr_override: g.max_hr_override, resting_hr: g.resting_hr,
        });
        return;
      }
      case "steps":
        await setTarget("steps", "steps", value);
        return;
      case "sleep":
        await api.updateMember(familyId, memberId, { sleep_target_min: Math.round(value * 60) });
        return;
    }
  }

  const recapOf = (k: FieldKey, value: number) => {
    const label: Record<FieldKey, string> = {
      calories: `Daily calories: ${value} kcal`,
      weight: `Weight goal: ${formatDecimalInput(value)} ${weightUnit}`,
      workouts: `Workouts per week: ${value}`,
      steps: `Daily steps: ${value}`,
      sleep: `Sleep target: ${formatDecimalInput(value)} hours`,
    };
    const href: Record<FieldKey, string> = {
      calories: "/nutrition", weight: `/measurements/${self.id}`, workouts: "/exercise", steps: `/measurements/${self.id}`, sleep: "/sleep",
    };
    return { kind: "target" as const, id: k, label: label[k], href: href[k] };
  };

  async function save() {
    if (pending || problems || open.length === 0) return;
    setPending(true);
    setErrors({});
    const results = await Promise.allSettled(open.map((k) => write(k, checks[k].value!)));
    if (!mounted.current) return;
    const nextSettled: Partial<Record<FieldKey, true>> = { ...settled };
    const nextErrors: Partial<Record<FieldKey, string>> = {};
    const nextNotes: Partial<Record<FieldKey, string>> = { ...notes };
    results.forEach((r, i) => {
      const k = open[i];
      if (r.status === "fulfilled") {
        nextSettled[k] = true;
        addRecap(recapOf(k, checks[k].value!));
      } else if (k === "weight" && r.reason instanceof ApiError && r.reason.status === 422) {
        // Not offered for under-adults: say so plainly and carry on.
        nextSettled[k] = true;
        nextNotes[k] = CHILD_WEIGHT_NOTE;
      } else {
        nextErrors[k] = r.reason instanceof ApiError ? r.reason.message : "Couldn't save this one. Try again.";
      }
    });
    setSettled(nextSettled);
    setErrors(nextErrors);
    setNotes(nextNotes);
    setPending(false);
    if (Object.keys(nextErrors).length === 0) onDone();
  }

  // A page switched off meanwhile never takes away a field that was already used.
  const shows = (k: FieldKey) => !FIELD_FLAG[k] || flag(FIELD_FLAG[k]) || raw[k] !== "";
  const lock = (k: FieldKey) => pending || !!settled[k];
  const status = (k: FieldKey) => (
    <>
      {settled[k] && !notes[k] && <p role="status" className="text-xs text-muted-foreground">Saved.</p>}
      {notes[k] && <p role="status" className="text-xs text-muted-foreground">{notes[k]}</p>}
      {errors[k] && <p role="alert" className="text-xs text-destructive">{errors[k]}</p>}
    </>
  );
  const wholeField = (k: FieldKey, label: string, hint?: string) => (
    <div className="space-y-1">
      <Field label={label} htmlFor={`ob-t-${k}`} hint={hint} error={checks[k].problem}>
        <Input id={`ob-t-${k}`} inputMode="numeric" value={raw[k]} disabled={lock(k)} onChange={(e) => set(k)(e.target.value)} />
      </Field>
      {status(k)}
    </div>
  );
  const decimal = (k: FieldKey, label: string) => (
    <div className="space-y-1">
      <DecimalInput label={label} id={`ob-t-${k}`} value={raw[k]} disabled={lock(k)} onChange={set(k)} error={checks[k].problem} />
      {status(k)}
    </div>
  );

  return (
    <div className="w-full space-y-3 text-left">
      <p className="text-sm text-muted-foreground">Fill in only the ones you want. Leave the rest blank.</p>
      {shows("calories") && wholeField("calories", "Daily calories (kcal)")}
      {decimal("weight", `Body weight goal (${weightUnit})`)}
      {shows("workouts") && wholeField("workouts", "Workouts per week")}
      {wholeField("steps", "Daily steps")}
      {shows("sleep") && decimal("sleep", "Sleep target (hours a night)")}
      <Button className="w-full" onClick={() => void save()} disabled={pending || problems || open.length === 0}>
        {pending ? <Spinner className="size-4 text-primary-foreground" /> : <Check />} Save
      </Button>
    </div>
  );
}

/** A blank field sends nothing; otherwise a whole number in [min, max] or the problem text. */
function whole(raw: string, min: number, max: number, problem: string): { value: number | null; problem?: string } {
  if (!raw.trim()) return { value: null };
  const n = Number(raw);
  return isWhole(raw) && n >= min && n <= max ? { value: n } : { value: null, problem };
}
