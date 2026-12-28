import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Target, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { measurementForComputation, metricValueOrNull } from "@/lib/units";
import { normaliseKg } from "@/lib/schedule";
import type { Measurement, Member, MetricRange, WeightGoal } from "@/lib/types";
import { parseNumber, formatDecimalInput, formatDate, today } from "@/lib/utils";

// NHS/CDC guidance: sustainable loss is ~0.5–1 kg per week. The card flags a pace
// outside that band; it never suggests one above it.
const SAFE_KG_PER_WEEK = { low: 0.5, high: 1 };
// ≈ energy in 1 kg of body fat — the standard rule-of-thumb for a daily budget hint.
const KCAL_PER_KG = 7700;

function kg(value: number, unit: string): number | null {
  return normaliseKg(value, unit);
}

/**
 * Body-weight goal for the Measurements page's weight view (adults only — the caller
 * age-gates, the server enforces). Progress start→now→target, pace vs the safe
 * 0.5–1 kg/week band, and a daily calorie-budget hint that points at the Nutrition
 * goal. The chart's target line is MetricRange.target — kept in sync on save.
 * TWIN (Android): a recorded follow-up.
 */
export function WeightGoalCard({
  familyId,
  member,
  series,
  seriesUnit,
}: {
  familyId: string;
  member: Member;
  series: Measurement[];
  seriesUnit: string;
}) {
  const qc = useQueryClient();
  const [editOpen, setEditOpen] = useState(false);
  const goalQ = useQuery({
    queryKey: ["weight-goal", familyId, member.id],
    queryFn: () => api.getWeightGoal(familyId, member.id),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteWeightGoal(familyId, member.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["weight-goal", familyId, member.id] }),
    onError: () => toast.error("Could not remove the goal."),
  });

  // The series arrives unsorted — pick the genuinely newest reading.
  const latest = series.reduce<Measurement | null>(
    (best, m) => (!best || m.measured_at > best.measured_at ? m : best),
    null,
  );
  const checkedLatest = latest ? measurementForComputation(latest) : null;
  const latestKg = checkedLatest?.value ?? null;
  const excluded = series.filter((m) => !measurementForComputation(m)).length;
  const goal = goalQ.data ?? null;

  // Never prompt to start a new weight goal for a deceased family member (existing historical goals stay readable).
  if (member.is_deceased && !goal) return null;

  return (
    <SectionCard
      label="Weight goal"
      action={
        goal && (
          <WriteGate>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Remove weight goal"
              onClick={() => remove.mutate()}
            >
              <Trash2 className="size-4" />
            </Button>
          </WriteGate>
        )
      }
    >
      {goal ? (
        <GoalProgress goal={goal} latestKg={latestKg} onEdit={() => setEditOpen(true)} />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground">
            Set a target weight — progress, a sustainable pace, and a daily calorie hint,
            with the target drawn on the chart.
          </p>
          <WriteGate>
            <Button variant="outline" onClick={() => setEditOpen(true)} disabled={!latestKg}>
              <Target className="mr-2 size-4" /> Set a goal
            </Button>
          </WriteGate>
        </div>
      )}
      {excluded > 0 && <p className="mt-2 text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      <GoalDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        familyId={familyId}
        memberId={member.id}
        existing={goal}
        latest={latest && checkedLatest ? { value: latest.value, unit: latest.unit ?? seriesUnit } : null}
      />
    </SectionCard>
  );
}

function GoalProgress({
  goal,
  latestKg,
  onEdit,
}: {
  goal: WeightGoal;
  latestKg: number | null;
  onEdit: () => void;
}) {
  useFormatPreferences();
  const displayUnit = goal.unit === "lb" ? "lb" : "kg";
  const targetKg = kg(goal.target_value, goal.unit);
  if(targetKg===null) return null;
  const startKg = goal.start_value != null ? kg(goal.start_value, goal.unit) : null;
  const toDisplay = (vKg: number) =>
    displayUnit === "lb" ? (metricValueOrNull("weight", vKg, "kg", "lb") ?? vKg) : vKg;
  const targetShown = toDisplay(targetKg);
  const startShown = startKg != null ? toDisplay(startKg) : null;
  const latestShown = latestKg != null ? toDisplay(latestKg) : null;
  const gaining = startKg != null && targetKg > startKg;
  const total = startKg != null ? Math.abs(targetKg - startKg) : null;
  const done =
    startKg != null && latestKg != null
      ? gaining
        ? latestKg - startKg
        : startKg - latestKg
      : null;
  const pct =
    total && total > 0 && done != null ? Math.max(0, Math.min(100, (done / total) * 100)) : null;
  const remainingKg = latestKg != null ? Math.abs(targetKg - latestKg) : null;
  const remainingShown = remainingKg != null ? toDisplay(remainingKg) : null;

  // Pace vs the target date (when one is set).
  let paceLine: string | null = null;
  let paceWarn = false;
  if (goal.target_date && remainingKg != null && remainingKg > 0.1) {
    const days = Math.ceil(
      (Date.parse(`${goal.target_date}T00:00`) - Date.parse(`${today()}T00:00`)) / 86_400_000,
    );
    if (days > 0) {
      const perWeekKg = (remainingKg / days) * 7;
      const perWeekShown = toDisplay(perWeekKg);
      paceWarn = perWeekKg > SAFE_KG_PER_WEEK.high;
      paceLine = `${perWeekShown.toFixed(1)} ${displayUnit}/week needed to hit ${formatDate(goal.target_date)}`;
      const kcalPerDay = Math.round((remainingKg * KCAL_PER_KG) / days);
      paceLine += ` · ≈${kcalPerDay} kcal/day ${gaining ? "above" : "below"} maintenance`;
    } else {
      paceLine = `Target date ${formatDate(goal.target_date)} has passed — adjust the goal?`;
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
        <p>
          <span className="font-semibold tabular-nums">
            {latestShown != null ? latestShown.toFixed(1) : "—"} {displayUnit}
          </span>{" "}
          <span className="text-muted-foreground">
            → {targetShown.toFixed(1)} {displayUnit}
            {remainingKg != null && remainingKg > 0.1 && remainingShown != null
              ? ` (${remainingShown.toFixed(1)} ${displayUnit} to go)`
              : remainingKg != null ? " — goal reached 🎉" : ""}
          </span>
        </p>
        <WriteGate>
          <Button type="button" variant="link" size="sm" className="h-auto min-h-[44px] px-1 text-xs font-semibold" onClick={onEdit}>
            Edit goal
          </Button>
        </WriteGate>
      </div>
      {pct != null && (
        <div
          role="progressbar"
          aria-valuenow={Math.round(pct)}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-label="Progress toward weight goal"
          className="h-2 overflow-hidden rounded-full bg-muted"
        >
          <div className="h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
        </div>
      )}
      {startShown != null && (
        <p className="text-xs text-muted-foreground">
          Started at {startShown.toFixed(1)} {displayUnit}
          {goal.start_date ? ` on ${formatDate(goal.start_date)}` : ""}
          {pct != null ? ` · ${Math.round(pct)}% there` : ""}
        </p>
      )}
      {paceLine && (
        <p className={paceWarn ? "text-xs font-medium text-destructive" : "text-xs text-muted-foreground"}>
          {paceLine}
          {paceWarn &&
            (displayUnit === "lb"
              ? " — faster than the sustainable 1–2 lb/week; consider a later date. Steady beats fast."
              : " — faster than the sustainable 0.5–1 kg/week; consider a later date. Steady beats fast.")}
        </p>
      )}
    </div>
  );
}

function GoalDialog({
  open,
  onOpenChange,
  familyId,
  memberId,
  existing,
  latest,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  familyId: string;
  memberId: string;
  existing: WeightGoal | null;
  latest: { value: number; unit: string } | null;
}) {
  const qc = useQueryClient();
  const [target, setTarget] = useState("");
  const [unit, setUnit] = useState<"kg" | "lb">("kg");
  const [targetDate, setTargetDate] = useState("");

  // Load the current goal into the form each time the dialog opens (blanks when
  // creating). The dialog is opened programmatically by the parent, so sync on the
  // rising edge of `open` rather than in onOpenChange.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open && !wasOpen.current) {
      setTarget(existing ? formatDecimalInput(existing.target_value) : "");
      setUnit(existing?.unit ?? "kg");
      setTargetDate(existing?.target_date ?? "");
    }
    wasOpen.current = open;
  }, [open, existing]);

  const targetValue = parseNumber(target);
  const save = useMutation({
    mutationFn: async () => {
      if (targetValue == null || targetValue <= 0) throw new Error("Enter a positive target weight.");
      // Keep start_value in `unit` so GoalProgress never double-converts lb values.
      const startValue =
        existing?.start_value != null
          ? (metricValueOrNull("weight", existing.start_value, existing.unit, unit) ?? existing.start_value)
          : latest
            ? metricValueOrNull("weight", latest.value, latest.unit, unit)
            : null;
      const goal = await api.putWeightGoal(familyId, memberId, {
        target_value: targetValue!,
        unit,
        // The journey starts from today's latest reading (kept on edits so progress
        // doesn't reset when the target moves).
        start_value: startValue,
        start_date: existing?.start_date ?? today(),
        target_date: targetDate || null,
        active: true,
      });
      // Preserve any existing personal weight low/high bounds (converted to `unit`) while updating target.
      const cachedRanges = qc.getQueryData<MetricRange[]>(["metric-ranges", familyId, memberId])
        ?? qc.getQueryData<MetricRange[]>(["metric-ranges", familyId]);
      const existingRange = cachedRanges?.find(
        (r) => r.member_id === memberId && r.metric_type === "weight" && !r.custom_metric,
      );
      const preservedLow =
        existingRange?.low != null
          ? (metricValueOrNull("weight", existingRange.low, existingRange.unit ?? unit, unit) ?? existingRange.low)
          : null;
      const preservedHigh =
        existingRange?.high != null
          ? (metricValueOrNull("weight", existingRange.high, existingRange.unit ?? unit, unit) ?? existingRange.high)
          : null;
      // One target concept: the chart's reference line is MetricRange.target.
      await api.setMetricRange(familyId, {
        member_id: memberId,
        metric_type: "weight",
        custom_metric: null,
        unit,
        low: preservedLow,
        high: preservedHigh,
        target: targetValue!,
      });
      return goal;
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["weight-goal", familyId, memberId] });
      void qc.invalidateQueries({ queryKey: ["metric-ranges", familyId] });
      void qc.invalidateQueries({ queryKey: ["measurements", familyId] });
      onOpenChange(false);
    },
    onError: (err) =>
      toast.error(err instanceof Error ? err.message : "Could not save the goal."),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Weight goal</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (targetValue != null && targetValue > 0) save.mutate();
          }}
        >
          <div className="flex gap-2">
            <DecimalInput label="Target weight" id="wg-target" value={target} onChange={(raw) => setTarget(raw)} error={target.trim() && (targetValue == null || targetValue <= 0) ? "Enter a positive target weight." : undefined} className="w-28" />
            <Field label="Unit" htmlFor="wg-unit">
              <Select
                id="wg-unit"
                className="w-20"
                value={unit}
                onChange={(e) => setUnit(e.target.value as "kg" | "lb")}
              >
                <option value="kg">kg</option>
                <option value="lb">lb</option>
              </Select>
            </Field>
          </div>
          <Field
            label="Target date (optional)"
            htmlFor="wg-date"
            hint="Used only to show the pace needed. A sustainable pace is about 0.5–1 kg per week — steady beats fast."
          >
            <Input
              id="wg-date"
              type="date"
              min={today()}
              value={targetDate}
              onChange={(e) => setTargetDate(e.target.value)}
            />
          </Field>
          <Button
            type="submit"
            className="w-full"
            disabled={targetValue == null || targetValue <= 0 || save.isPending}
          >
            Save goal
          </Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
