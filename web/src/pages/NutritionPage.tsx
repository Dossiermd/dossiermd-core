import { useRef, useEffect } from "react";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { measurementFetchBounds, measurementContains } from "@/lib/timeRange";
import { DecimalInput } from "@/components/DecimalInput";
import { parseNumber } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Cookie,
  LineChart,
  Plus,
  Salad,
  Sunrise,
  Trash2,
  Undo2,
  UtensilsCrossed,
} from "lucide-react";
import { Link } from "react-router-dom";
import { type ReactNode, useMemo, useState, useId } from "react";
import { toast } from "sonner";
import { alreadyDeleted } from "@/lib/deleteFailure";
import { createOutcomeUnknown } from "@/lib/idempotency";
import { AddFoodDialog } from "@/components/AddFoodDialog";
import { MacroBar } from "@/components/MacroBar";
import { NutrientsCard } from "@/components/NutrientsCard";
import { editableGoal, NutritionGoalDialog, TargetsReadError } from "@/components/NutritionGoalDialog";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { PageVerdict, type VerdictTone } from "@/components/PageVerdict";
import { FoodEntryRow } from "@/components/FoodEntryRow";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { FormattedDateInput, Input } from "@/components/ui/input";
import { IconTile, SectionCard, type Tone } from "@/components/ui/section";
import { FormError } from "@/components/ui/form-error";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { useMemberRoute } from "@/lib/memberRoute";
import { useShouldShowSetup } from "@/lib/onboarding";
import { CLOCK_AHEAD, dayLogSender, refusedAsFuture } from "@/lib/readingClock";
import { awaitOwnRefresh, ownWrite } from "@/lib/realtime";
import {
  ESTIMATED_SHARE_FLOOR,
  MEALS,
  WATER_VISUAL_REFERENCE_ML,
  estimatedShare,
  estimatedShareLine,
  formatMass,
  formatWater,
  hydrationMeasuredAt,
  hydrationDailyMl,
  hydrationMl,
  expendedDailyKcal,
  expendedEnergyKcal,
  isHydration,
  mealLabel,
  mealsFor,
  sumNutrients,
  waterFromDisplay,
  waterQuickAdds,
  waterUnit,
} from "@/lib/nutrition";
import type { FoodEntry, Meal, NutritionGoal, Nutrients, NutritionUnits } from "@/lib/types";
import { cn, effectiveTimeZone, formatDate, today as todayIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

function addDays(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() + n);
  const pad = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Per-meal icon + accent tone for the meal cards (one place, reused per card). Custom meal
 *  slots (any name) fall back to a generic tile. */
const MEAL_ICON: Record<string, { icon: ReactNode; tone: Tone }> = {
  breakfast: { icon: <Sunrise />, tone: "ochre" },
  lunch: { icon: <Salad />, tone: "sage" },
  dinner: { icon: <UtensilsCrossed />, tone: "steel" },
  snack: { icon: <Cookie />, tone: "plum" },
};
const mealIcon = (m: string): { icon: ReactNode; tone: Tone } =>
  MEAL_ICON[m] ?? { icon: <UtensilsCrossed />, tone: "steel" };

/** Days with food logged inside the 7-day verdict window before the band will state a pattern.
 *  Under three days an "average" is one or two meals wearing a trend's clothes, so the verdict
 *  stays `neutral` and says why instead. */
const VERDICT_MIN_DAYS = 3;

interface NutritionVerdict {
  tone: VerdictTone;
  eyebrow: string;
  headline: string;
  detail: string;
  metrics: { label: string; value: string; hint?: string }[];
}

/**
 * The page's headline finding, as one sentence — see `components/PageVerdict`. Nutrition
 * otherwise opens with a ring, three bars, a chart and forty nutrient rows and leaves the
 * interpreting to the reader.
 *
 * **Window: the seven days ending on the last COMPLETE day.** A verdict about a partly-logged
 * today would read "well under target" every morning, so when today is the viewed day it is
 * excluded from the pattern (its running total is stated separately, and always labelled "so
 * far"); when an earlier day is being browsed that day is finished, so it closes the window.
 * The eyebrow always names which of the two the sentence is about.
 *
 * **It states, it doesn't advise.** Every comparison is against the person's OWN targets, in
 * the register of the page's own footer ("general population guidance, not personalised
 * nutrition or medical advice") — no verbs telling anyone what to eat. With no calorie target,
 * or fewer than {@link VERDICT_MIN_DAYS} logged days, the tone is `neutral` and the headline
 * says so rather than dressing thin data as a finding.
 *
 * Local to this page deliberately: `lib/nutrition.ts` is a binding Android twin, and this is
 * presentation over totals the page already computes.
 */
function nutritionVerdictBase(
  entries: FoodEntry[],
  day: string,
  goal: NutritionGoal | undefined,
  units: NutritionUnits,
): NutritionVerdict {
  const isToday = day === todayIso();
  const windowEnd = isToday ? addDays(day, -1) : day;
  const windowDates = Array.from({ length: 7 }, (_, i) => addDays(windowEnd, -(6 - i)));
  const eyebrow = isToday
    ? "Last 7 days"
    : `7 days to ${formatDate(windowEnd, { month: "short", day: "numeric" })}`;
  const windowLabel = isToday ? "the last 7 days" : "that week";

  const byDay = new Map<string, Nutrients[]>();
  for (const e of entries) {
    const list = byDay.get(e.logged_on);
    if (list) list.push(e.nutrients);
    else byDay.set(e.logged_on, [e.nutrients]);
  }
  // Only days with food actually count — a day with no entries is a gap in the diary, not a
  // zero-calorie day, and averaging over it would invent under-eating.
  const logged = windowDates
    .map((date) => sumNutrients(byDay.get(date) ?? []))
    .filter((n) => n.calories > 0);
  const n = logged.length;
  const mean = (pick: (x: Nutrients) => number) =>
    n ? Math.round(logged.reduce((s, x) => s + pick(x), 0) / n) : 0;
  const avgCal = mean((x) => x.calories);
  const avgProtein = mean((x) => x.protein_g);
  const daysLogged = { label: "Days logged", value: `${n} / 7` };

  // --- too little of the week to read ---------------------------------------
  if (n < VERDICT_MIN_DAYS) {
    const viewedCal = Math.round(sumNutrients(byDay.get(day) ?? []).calories);
    if (viewedCal > 0) {
      // Something IS logged on the day being viewed. Say that — an "nothing logged" verdict
      // sitting above a summary card showing 320 kcal reads as a bug.
      return {
        tone: "neutral",
        eyebrow: isToday ? "Today so far" : formatDate(day, { month: "short", day: "numeric" }),
        headline: `${viewedCal.toLocaleString()} kcal logged ${isToday ? "so far today" : "that day"} — too few days for a weekly read.`,
        detail: `${n} of the 7 days before it have food logged; ${VERDICT_MIN_DAYS} or more gives a daily average worth reading.`,
        metrics: [
          {
            label: isToday ? "Today so far" : "This day",
            value: viewedCal.toLocaleString(),
            hint: "kcal",
          },
          daysLogged,
        ],
      };
    }
    if (n === 0 && windowDates.some((date) => byDay.has(date))) {
      return {
        tone: "neutral",
        eyebrow,
        headline: `Food was logged without calories in ${windowLabel}.`,
        detail: "Add calories to see a daily average.",
        metrics: [],
      };
    }
    return {
      tone: "neutral",
      eyebrow,
      headline:
        n === 0
          ? `Nothing logged in ${windowLabel}.`
          : `Only ${n} day${n === 1 ? "" : "s"} logged in ${windowLabel} — not enough for a pattern yet.`,
      detail: `${VERDICT_MIN_DAYS} days or more of food gives a daily average worth reading.`,
      metrics: n > 0 ? [{ label: "Daily average", value: avgCal.toLocaleString(), hint: "kcal" }, daysLogged] : [],
    };
  }

  const calTarget = goal?.calorie_target ?? 0;
  const proteinTarget = goal?.protein_g ?? 0;
  const metrics = [
    { label: "Daily average", value: avgCal.toLocaleString(), hint: "kcal" },
    {
      label: "Protein",
      value: formatMass(avgProtein, units),
      ...(proteinTarget > 0 ? { hint: `/ ${formatMass(proteinTarget, units)}` } : {}),
    },
    daysLogged,
  ];
  const basis = `Across the ${n} of 7 days with food logged`;

  // --- data, but nothing to compare it against ------------------------------
  if (calTarget <= 0) {
    return {
      tone: "neutral",
      eyebrow,
      headline: `No calorie target set — averaging ${avgCal.toLocaleString()} kcal a day.`,
      detail: `${basis}. Set your daily targets and this line will say how the week compares to them.`,
      metrics,
    };
  }

  // --- energy first: it's the biggest signal and what the ring is about ------
  const ratio = avgCal / calTarget;
  if (ratio < 0.9 || ratio > 1.1) {
    const under = ratio < 1;
    const far = under ? ratio < 0.75 : ratio > 1.25;
    const overDays = logged.filter((x) => x.calories > calTarget).length;
    return {
      tone: far ? "attention" : "watch",
      eyebrow,
      headline: `${far ? "Well" : "Running"} ${under ? "under" : "over"} target — averaging ${avgCal.toLocaleString()} kcal a day against your ${calTarget.toLocaleString()}.`,
      detail: under
        ? `${basis}. A day that's only part-logged pulls the average down.`
        : `${basis}; ${overDays} of them came in above ${calTarget.toLocaleString()} kcal.`,
      metrics,
    };
  }

  // --- energy's fine: the macro people most often miss ----------------------
  if (proteinTarget > 0 && avgProtein < proteinTarget * 0.9) {
    const shortDays = logged.filter((x) => x.protein_g < proteinTarget * 0.9).length;
    return {
      tone: "watch",
      eyebrow,
      headline: `Protein's running short — averaging ${formatMass(avgProtein, units)} a day against your ${formatMass(proteinTarget, units)} target.`,
      detail: `Calories sat within 10% of your ${calTarget.toLocaleString()} kcal target; protein came up short on ${shortDays} of the ${n} days you logged.`,
      metrics,
    };
  }

  return {
    tone: "good",
    eyebrow,
    headline:
      proteinTarget > 0
        ? `On target — averaging ${avgCal.toLocaleString()} kcal a day, protein on track.`
        : `On target — averaging ${avgCal.toLocaleString()} kcal a day.`,
    detail: `${basis}, within 10% of your ${calTarget.toLocaleString()} kcal target.`,
    metrics,
  };
}

/**
 * The verdict, plus a caveat when much of the window was ESTIMATED rather than measured or
 * looked up.
 *
 * This sentence is the loudest reading of the week on the page, so an average built largely
 * out of photo guesses has to say so — otherwise the one line a person actually reads is the
 * one that hides how soft the number is. Appended here rather than inside each of the six
 * branches, so no future branch can forget it.
 */
function nutritionVerdict(
  entries: FoodEntry[],
  day: string,
  goal: NutritionGoal | undefined,
  units: NutritionUnits,
): NutritionVerdict {
  const verdict = nutritionVerdictBase(entries, day, goal, units);
  const isToday = day === todayIso();
  const windowEnd = isToday ? addDays(day, -1) : day;
  const windowDates = new Set(Array.from({ length: 7 }, (_, i) => addDays(windowEnd, -(6 - i))));
  const share = estimatedShare(entries.filter((e) => windowDates.has(e.logged_on)));
  if (share < ESTIMATED_SHARE_FLOOR) return verdict;
  return {
    ...verdict,
    detail: `${verdict.detail} About ${Math.round(share * 100)}% of those calories were estimated from a photo or a description rather than measured, so read the average as a rough one.`,
  };
}

export function NutritionPage() {
  const formatContext = useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;
  const [day, setDay] = useState(todayIso());

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId!),
    enabled: !!familyId,
  });
  // Food units follow the family setting (Settings → Food & nutrition units).
  const units: NutritionUnits = usage.data?.nutrition_units ?? "metric";
  const selfId = members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/nutrition", selfId });
  const member = members.data?.find((m) => m.id === activeMember);

  // Window ending on the selected day powers the verdict band's fixed 7-day pattern window
  // (ending on the last COMPLETE day) plus the viewed day itself — 8 days total. Multi-day
  // analysis beyond this window now lives at /nutrition/trends.
  const windowStart = addDays(day, -7);
  const entriesKey = ["nutrition", familyId, activeMember, windowStart, day];
  const readEntries = (page: Parameters<typeof api.listFoodEntries>[4]) => api.listFoodEntries(familyId!, activeMember, windowStart, day, page);
  const entries = useQuery({
    queryKey: entriesKey,
    queryFn: ({ signal }) => historyWindow(readEntries, signal),
    enabled: !!familyId && !!activeMember,
  });

  const goal = useQuery({
    queryKey: ["nutrition-goal", familyId, activeMember],
    queryFn: () => api.getNutritionGoal(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });

  // A complete day of expenditure, separate from decimated chart caches.
  const accountZone = effectiveTimeZone();
  const calorieWindow = useMemo(() => measurementFetchBounds({preset: "custom", start: day, end: day}, accountZone), [day, accountZone]);
  const measurements = useQuery({
    queryKey: ["measurements", familyId, activeMember, "energy", day, calorieWindow.tz],
    queryFn: () => api.listMeasurements(familyId!, { member_id: activeMember, start: calorieWindow.start, end: calorieWindow.end, tz: calorieWindow.tz }),
    enabled: !!familyId && !!activeMember,
  });

  const del = useMutation({
    mutationFn: (id: string) => api.deleteFood(familyId!, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["nutrition", familyId, activeMember] });
      toast.success("Removed");
    },
    onError: () => toast.error("Could not remove."),
  });

  const dayEntries = useMemo(
    () => (entries.data?.items ?? []).filter((e) => e.logged_on === day),
    [entries.data, day],
  );
  const dayTotal = useMemo(() => sumNutrients(dayEntries.map((e) => e.nutrients)), [dayEntries]);

  // Calories expended on `day` = that day's total of synced calories_burned readings (which
  // already include resting metabolism). null when nothing has been synced for the day.
  const expendedDay = useMemo(() => {
    const rows = (measurements.data ?? []).filter(
      (m) =>
        (m.metric_type === "calories_burned" || (m.metric_type === "other" && m.custom_metric === "calories_burned")) &&
        measurementContains(Date.parse(m.measured_at), calorieWindow),
    );
    return expendedDailyKcal(rows);
  }, [measurements.data, calorieWindow]);

  const excludedEnergy = (measurements.data ?? []).filter((m) => (m.metric_type === "calories_burned" || (m.metric_type === "other" && m.custom_metric === "calories_burned")) && measurementContains(Date.parse(m.measured_at), calorieWindow) && expendedEnergyKcal(m) == null).length;

  // The one-sentence finding the page leads with (see nutritionVerdict for the window rules).
  const verdict = useMemo(
    () => nutritionVerdict(entries.data?.items ?? [], day, goal.data, units),
    [entries.data, day, goal.data, units, formatContext],
  );

  // First-run setup: the diary is empty and no goals have been set. The primary CTA opens the
  // goal dialog (also fixing the gap where goals were unreachable until one already existed).
  const nutEmpty = entries.isSuccess && entries.data.complete && entries.data.items.length === 0;
  const nutFirstRun = useShouldShowSetup("nutrition", nutEmpty);

  if (!activeUnit) return <LoadingScreen />;

  const g = goal.data;
  const editable = editableGoal(goal);
  const calTarget = g?.calorie_target ?? 2000;
  const meals = mealsFor(g);
  // Show configured slots plus any meal that already has entries (so removing a slot never
  // hides logged food).
  const dayMeals = Array.from(new Set([...meals, ...dayEntries.map((e) => e.meal)]));

  return (
    <div className="">
      <PageHeader
        title="Nutrition"
        actions={
          <WriteGate>
            {activeMember && (
              <MealsDialog key={`meals:${activeMember}`} familyId={activeUnit.id} memberId={activeMember} goal={editable} />
            )}
            {activeMember && (
              <NutritionGoalDialog key={`targets:${activeMember}`} familyId={activeUnit.id} memberId={activeMember} goal={editable} units={units} />
            )}
            {activeMember && (
              <AddFoodDialog familyId={activeUnit.id} memberId={activeMember} loggedOn={day} units={units} meals={meals} />
            )}
          </WriteGate>
        }
      />

      {goal.isError && (
        <div className="mb-6">
          <TargetsReadError query={goal} defaultsShown={!nutFirstRun} />
        </div>
      )}

      {activeMember && (
        <PageSetup
          pageKey="nutrition"
          icon={<UtensilsCrossed />}
          title="Set your daily goals"
          description="Set your calorie and macro targets, then log meals against them — your day fills in with rings and trends like the preview behind this."
          sample="rings"
          empty={nutEmpty}
          action={(markDone) => (
            <NutritionGoalDialog
              key={activeMember}
              familyId={activeUnit.id}
              memberId={activeMember}
              goal={editable}
              units={units}
              onSaved={markDone}
              trigger={<Button>Set your daily goals</Button>}
            />
          )}
        />
      )}

      {!nutFirstRun && (
      <>
      {/* The verdict — what this page is telling you, before any of the instruments. Held back
          until the diary AND the targets have loaded, so it never states a finding it's about
          to retract. */}
      {activeMember && !entries.isLoading && !goal.isLoading && (
        <PageVerdict
          className="mb-6"
          tone={verdict.tone}
          eyebrow={verdict.eyebrow}
          headline={verdict.headline}
          detail={verdict.detail}
          metrics={verdict.metrics}
        />
      )}

      {/* Day navigation — one compact pill: chevrons with the date picker built into the
          centre label (tap the date to jump to an exact day). */}
      <div className="mb-6 flex justify-center">
        <div className="inline-flex items-center gap-1 rounded-full border border-border bg-card p-1 shadow-card">
          <Button
            variant="ghost"
            size="icon"
            className="size-8 rounded-full"
            aria-label="Previous day"
            onClick={() => setDay(addDays(day, -1))}
          >
            <ChevronLeft />
          </Button>
          <div className="flex min-w-[170px] items-center justify-center text-center text-[12px] font-semibold">
            {day === todayIso() && <span aria-hidden>Today ·</span>}
            <FormattedDateInput
              max={todayIso()}
              value={day}
              onChange={(e) => e.target.value && setDay(e.target.value)}
              aria-label="Jump to date"
              faceClassName="block px-1"
            />
          </div>
          <Button
            variant="ghost"
            size="icon"
            className="size-8 rounded-full"
            aria-label="Next day"
            disabled={day >= todayIso()}
            onClick={() => setDay(addDays(day, 1))}
          >
            <ChevronRight />
          </Button>
          {day !== todayIso() && (
            <Button
              variant="ghost"
              size="sm"
              className="h-8 rounded-full px-3 text-[12px] font-semibold text-primary"
              onClick={() => setDay(todayIso())}
            >
              Today
            </Button>
          )}
        </div>
      </div>

      {entries.isLoading ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : entries.data && !entries.data.complete ? (
        // Day totals and the week's verdict need every entry in the window.
        <div>
          <HistoryTotalsUnavailable />
          <HistoryContinuation queryKey={entriesKey} history={entries.data} read={readEntries} />
        </div>
      ) : (
        <>
        <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
          {/* Left: the day's calorie/macro summary (with balance) + the trend. */}
          <div className="flex flex-col gap-4">
            <DailySummary
              total={dayTotal}
              calTarget={calTarget}
              goal={g ?? null}
              expended={expendedDay}
              expenditureUnavailable={expendedDay == null && excludedEnergy > 0}
              units={units}
              dayEntries={dayEntries}
            />
            {excludedEnergy > 0 && <p className="text-xs text-muted-foreground">{excludedEnergy} excluded from kcal calculations — other units or readings need review.</p>}
            <WaterCard
              familyId={activeUnit.id}
              memberId={activeMember}
              day={day}
              units={units}
              targetMl={g?.water_target_ml ?? 2000}
            />
          </div>

          {/* Right: meals grouped for the day. */}
          <div className="flex flex-col gap-4">
            {dayMeals.map((meal) => (
              <MealCard
                key={meal}
                meal={meal}
                entries={dayEntries.filter((e) => e.meal === meal)}
                familyId={activeUnit.id}
                memberId={activeMember}
                day={day}
                units={units}
                meals={meals}
                onDelete={(id) => del.mutate(id)}
              />
            ))}
            {dayEntries.length === 0 && (
              <BlurredPreview
                icon={<UtensilsCrossed />}
                title="Nothing logged for this day"
                description="Add a food to any meal — it appears here, and your calorie ring and macro breakdown update automatically."
                sample="list"
              />
            )}
          </div>
        </div>
        {/* Micronutrients (vitamins & minerals) vs your reference intake, including the
            contribution from supplements — a common micronutrient source. */}
        {member && (
          <div className="mt-4">
            <NutrientsCard
              familyId={activeUnit.id}
              member={member}
              day={day}
              zone={formatContext.timezone}
              units={units}
            />
          </div>
        )}
        </>
      )}
      </>
      )}
    </div>
  );
}

/** Customise a person's meal slots — for people who don't do the default 3 meals + snack
 *  (a baby's feeds, intermittent fasting, grazing). Saves onto the per-member NutritionGoal;
 *  removing a slot never hides already-logged food (the diary still shows those meals). */
export function MealsDialog({
  familyId,
  memberId,
  goal,
}: {
  familyId: string;
  memberId: string;
  /** From `editableGoal`; the editor can't be opened while it is undefined. */
  goal: NutritionGoal | undefined;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [slots, setSlots] = useState<string[]>(mealsFor(goal));
  // The goal the dialog opened on: a re-read that fails while it is open must not block its save.
  const [openedOn, setOpenedOn] = useState(goal);
  const saved = goal ?? openedOn;
  const move = (i: number, d: -1 | 1) =>
    setSlots((p) => {
      const j = i + d;
      if (j < 0 || j >= p.length) return p;
      const n = [...p];
      [n[i], n[j]] = [n[j], n[i]];
      return n;
    });

  const save = useMutation({
    mutationFn: (base: NutritionGoal) =>
      api.setNutritionGoal(familyId, memberId, {
        calorie_target: base.calorie_target,
        protein_g: base.protein_g,
        carbs_g: base.carbs_g,
        fat_g: base.fat_g,
        water_target_ml: base.water_target_ml,
        dri_preset: base.dri_preset,
        nutrient_targets: base.nutrient_targets,
        meals: slots.map((s) => s.trim()).filter(Boolean),
      }),
    onSuccess: (stored) => {
      qc.setQueryData(["nutrition-goal", familyId, memberId], stored);
      qc.invalidateQueries({ queryKey: ["nutrition-goal", familyId, memberId] });
      toast.success("Meals updated");
      setOpen(false);
    },
  });

  const valid = slots.filter((s) => s.trim()).length > 0;
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (save.isPending) return;
        setOpen(o);
        save.reset();
        if (o) {
          setSlots(mealsFor(goal));
          setOpenedOn(goal);
        }
      }}
    >
      <DialogTrigger asChild disabled={!goal}>
        <Button variant="outline">
          <UtensilsCrossed /> Meals
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Meals</DialogTitle>
          <DialogDescription>
            Customise your meal slots for how you actually eat — add, rename, remove or reorder
            them (e.g. a baby's feeds, or two meals a day).
          </DialogDescription>
        </DialogHeader>
        <div className="mt-3 space-y-2">
          {slots.map((s, i) => (
            <div key={i} className="flex items-center gap-1.5">
              <Input
                value={s}
                onChange={(e) => setSlots((p) => p.map((x, j) => (j === i ? e.target.value : x)))}
                placeholder="Meal name"
                aria-label={`Meal ${i + 1} name`}
              />
              <Button variant="ghost" size="icon" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}>
                <ChevronUp />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Move down"
                disabled={i === slots.length - 1}
                onClick={() => move(i, 1)}
              >
                <ChevronDown />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Remove meal"
                disabled={slots.length <= 1}
                onClick={() => setSlots((p) => p.filter((_, j) => j !== i))}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
          <div className="flex items-center justify-between pt-1">
            <Button variant="outline" size="sm" onClick={() => setSlots((p) => [...p, ""])}>
              <Plus /> Add meal
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setSlots(MEALS)}>
              Reset to default
            </Button>
          </div>
        </div>
        <FormError message={save.error && (save.error instanceof ApiError ? save.error.message : "Could not save the meals. Try again.")} />
        <Button className="mt-4 w-full" disabled={!saved || !valid || save.isPending} onClick={() => saved && save.mutate(saved)}>
          {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
          Save meals
        </Button>
      </DialogContent>
    </Dialog>
  );
}

/** A tapered tumbler that fills bottom-up to `fraction` (0–1): a gradient body, a wavy
 *  surface, drifting bubbles, a rounded base and a glass shine. Pure dependency-free SVG,
 *  theme-friendly, with a text alternative for screen readers. */
function GlassOfWater({ fraction }: { fraction: number }) {
  const f = Math.max(0, Math.min(1, fraction));
  const pct = Math.round(f * 100);
  const topY = 6;
  const botY = 82;
  // Tapered tumbler with a rounded base (rim wider than the foot).
  const glass = "M13 6 L51 6 L46 76 Q45.5 82 39.5 82 L24.5 82 Q18.5 82 18 76 Z";
  const waterY = topY + (1 - f) * (botY - topY);
  const col = botY - waterY; // depth of the water column
  const wave = `M0 ${waterY} Q16 ${waterY - 2.6} 32 ${waterY} T64 ${waterY} V84 H0 Z`;
  return (
    <svg viewBox="0 0 64 88" className="h-24 w-[76px] shrink-0" role="img" aria-label={`Glass of water ${pct}% full`}>
      <defs>
        <clipPath id="glass-clip">
          <path d={glass} />
        </clipPath>
        <linearGradient id="water-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#7dd3fc" />
          <stop offset="100%" stopColor="#0284c7" />
        </linearGradient>
      </defs>
      <g clipPath="url(#glass-clip)">
        {/* faint tint of the empty glass so it reads as glassware even when empty */}
        <rect x="0" y="0" width="64" height="88" className="fill-sky-100/50 dark:fill-sky-950/40" />
        {f > 0.01 && (
          <>
            <path d={wave} fill="url(#water-grad)" />
            {/* surface highlight */}
            <path
              d={`M0 ${waterY} Q16 ${waterY - 2.6} 32 ${waterY} T64 ${waterY}`}
              fill="none"
              stroke="#e0f2fe"
              strokeWidth="1.4"
              opacity="0.85"
            />
            {/* bubbles rising through the water column */}
            <circle cx="27" cy={waterY + col * 0.35} r="1.7" fill="#e0f2fe" opacity="0.75" />
            <circle cx="35" cy={waterY + col * 0.6} r="1.1" fill="#e0f2fe" opacity="0.6" />
            <circle cx="30" cy={waterY + col * 0.8} r="0.9" fill="#bae6fd" opacity="0.7" />
          </>
        )}
        {/* vertical glass shine */}
        <rect x="18" y="11" width="3.5" height="62" rx="1.75" className="fill-white/25" />
      </g>
      <path d={glass} className="fill-none stroke-sky-500/60" strokeWidth="2.2" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

/**
 * Water logging — hydration inside Nutrition (NOT a tab). Logs ordinary measurements
 * (metric "other", custom series "hydration" — the same canonical name the Apple Health /
 * Health Connect importers use), so the series charts as daily totals on Measurements. This
 * card sums the viewed day, shows a filling glass toward the daily target, and quick / custom
 * / undo logging. Amounts respect the family's nutrition_units (ml / fl oz). Hydration history
 * lives on /nutrition/trends.
 */
export function WaterCard({
  familyId,
  memberId,
  day,
  units,
  targetMl,
}: {
  familyId: string;
  memberId: string;
  day: string;
  units: NutritionUnits;
  targetMl: number;
}) {
  const qc = useQueryClient();
  const [custom, setCustom] = useState("");
  // One day only — the week history moved to /nutrition/trends. This series is deliberately
  // un-downsampled, so narrowing the window to the viewed day is a real saving, not cosmetic
  // (roughly 7x fewer readings decrypted vs the old 7-day fetch).
  const zone = effectiveTimeZone();
  const waterWindow = useMemo(() => measurementFetchBounds({preset: "custom", start: day, end: day}, zone), [day, zone]);
  const waterKey = ["measurements", familyId, memberId, "water", day, waterWindow.tz];
  const readings = useQuery({
    queryKey: waterKey,
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: memberId,
        metric_type: "other",
        start: waterWindow.start,
        end: waterWindow.end,
        tz: waterWindow.tz,
      }),
    enabled: !!familyId && !!memberId,
  });
  const hydration = (readings.data ?? []).filter(isHydration).filter((m) => measurementContains(Date.parse(m.measured_at), waterWindow));
  const mlValues = hydration.map(hydrationMl).filter((v): v is number => v != null);
  const dayMl = hydrationDailyMl(hydration) ?? 0;
  const excluded = hydration.length - mlValues.length;
  const pendingReadings = hydration.filter((m) => (m.canonical_status == null || m.canonical_status === "pending")).length;
  const unavailable = hydration.length > 0 && mlValues.length === 0;
  // With no target (0 = "no goal"), the glass still fills against a soft reference so it stays
  // a useful "how much today" gauge — but the % / progress bar / target line stay hidden.
  const fillRef = targetMl > 0 ? targetMl : WATER_VISUAL_REFERENCE_ML;
  const fraction = dayMl / fillRef;
  const pct = targetMl > 0 ? Math.round((dayMl / targetMl) * 100) : null;

  // Both writes go through ownWrite: it refreshes every measurement view once and absorbs the
  // server's echo (rapid taps expect one echo per tap). Each stays pending until the
  // day's list is fresh, as before: Undo picks the last drink from it.
  const logErrorId = useId();
  const [refreshing, setRefreshing] = useState(false);
    const writeOwner = { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "measurements" };
  const currentWriteOwner = useRef(writeOwner); currentWriteOwner.current = writeOwner;
  const writeMounted = useRef(true);
  useEffect(() => { writeMounted.current = true; return () => { writeMounted.current = false; }; }, []);
  const isCurrent = (submitted: typeof writeOwner) => {
    const current = currentWriteOwner.current;
    return writeMounted.current && submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId && submitted.subjectId === current.subjectId;
  };
  // A drink whose removal went unanswered: trying again sends the same one, because the refreshed
  // list may already be without it and the next newest is a drink the person meant to keep.
  // One per person and day, because the card stays mounted while either changes.
  const unconfirmedUndo = useRef(new Map<string, string>());
  const undoScope = JSON.stringify(waterKey);
  const [sendDayLog] = useState(dayLogSender);
const log = useFormWrite<{ payload: Parameters<typeof api.createMeasurement>[1]; input: number; scope: string }, Awaited<ReturnType<typeof api.createMeasurement>>>({
    owner: writeOwner,
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await ownWrite(qc, owner.familyId, "measurements", () => sendDayLog(body.payload, key, (sent) => api.createMeasurement(owner.familyId, sent, { idempotencyKey: key })), (created) => !("idempotent_replay" in created && created.idempotent_replay === true), () => isCurrent(owner)) }),
    failureMessage: (failure) => (refusedAsFuture(failure) ? CLOCK_AHEAD : null),
    onAcknowledged: async (_ack, { body }) => {
      setCustom("");
      unconfirmedUndo.current.delete(body.scope); // Undo now means this drink.
      // The acknowledged glass is retired, but the buttons wait for the day's fresh list:
      // Undo removes the last drink in it.
      setRefreshing(true);
      try { await awaitOwnRefresh(qc, waterKey); } finally { setRefreshing(false); }
    },
  });
  const pending = log.busy || refreshing;

  function submitLog(ml: number) {
    const capturedBody: { payload: Parameters<typeof api.createMeasurement>[1]; input: number; scope: string } = { payload: {
            member_id: memberId,
            metric_type: "other",
            custom_metric: "hydration",
            unit: "ml",
            value: Math.round(ml),
            // Midday-UTC of the viewed day, clamped to now so a morning log is never "in the future".
            measured_at: hydrationMeasuredAt(day),
            source: "manual",
          }, input: ml, scope: undoScope };
    log.correct(capturedBody);
    void log.submit(capturedBody);
  }
  const undo = useMutation({
    mutationFn: async ({ id }: { scope: string; id: string }) => {
      await ownWrite(qc, familyId, "measurements", () => api.deleteMeasurement(familyId, id));
    },
    onSuccess: (_done, { scope }) => {
      unconfirmedUndo.current.delete(scope);
      return awaitOwnRefresh(qc, waterKey);
    },
    onError: (error, { scope, id }) => {
      // Includes a proxy's own 404, 409 or 408 page: DossierMD may have removed the drink anyway.
      const unknown = createOutcomeUnknown(error) || (error as { status?: number }).status === 408;
      // A later refusal says nothing about the request that went unanswered: keep its drink.
      if (unknown) unconfirmedUndo.current.set(scope, id);
      if (alreadyDeleted(error)) {
        unconfirmedUndo.current.delete(scope);
        toast.info("That drink was already removed.");
      } else toast.error(unknown
        ? "DossierMD didn't answer, so the last drink may already be removed. You can safely try again."
        : "Could not undo the last drink. Try again.");
      return qc.invalidateQueries({ queryKey: ["measurements", familyId] });
    },
  });
  const undoLast = () => {
    // Otherwise the most recently logged drink for the viewed day.
    const id = unconfirmedUndo.current.get(undoScope)
      ?? [...hydration].sort((a, b) => b.measured_at.localeCompare(a.measured_at))[0]?.id;
    if (id) undo.mutate({ scope: undoScope, id });
  };

  const parsedCustom = parseNumber(custom);
  const customError = custom.trim() && (parsedCustom === null || parsedCustom <= 0)
    ? "Enter a positive amount." : undefined;
  const addCustom = () => {
    const v = parsedCustom;
    if (v === null || v <= 0 || pending) return;
    submitLog(waterFromDisplay(v, units));
  };

  const anyToday = dayMl > 0;
  return (
    <SectionCard
      label="Water"
      action={
        <Link
          to={`/measurements?member=${memberId}&metric=other:hydration`}
          className="inline-flex items-center gap-1 text-[12px] font-semibold text-muted-foreground hover:text-foreground"
        >
          <LineChart className="size-3.5" /> Trend
        </Link>
      }
    >
      <div className="flex items-center gap-4">
        <GlassOfWater fraction={fraction} />
        <div className="min-w-0 flex-1">
          <p className="text-2xl font-semibold tabular-nums">
            {unavailable ? "—" : formatWater(dayMl, units)}
            {targetMl > 0 && (
              <span className="text-base font-normal text-muted-foreground">
                {" "}
                / {formatWater(targetMl, units)}
              </span>
            )}
          </p>
          <p className="text-xs text-muted-foreground">
            {unavailable ? "Water total unavailable for ml." : pct != null
              ? `${pct}% of your daily target`
              : anyToday
                ? "logged today · no target set"
                : "No water logged this day"}
          </p>
          {!unavailable && targetMl > 0 && (
            <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="h-full rounded-full bg-sky-400 transition-all"
                style={{ width: `${Math.min(100, Math.round(fraction * 100))}%` }}
              />
            </div>
          )}
        </div>
      </div>

      {excluded > 0 && <p className="mt-2 text-xs text-muted-foreground">{excluded} excluded from calculations for ml — other units or readings need review.</p>}
      {pendingReadings > 0 && <p className="text-xs text-muted-foreground">{pendingReadings} pending reading{pendingReadings === 1 ? "" : "s"} — awaiting refresh.</p>}
      <WriteGate block>
        <fieldset disabled={log.editsLocked} aria-describedby={logErrorId} className="mb-2 mt-4 space-y-4">
          <div className="flex flex-wrap gap-2">
            {waterQuickAdds(units).map((q) => (
              <Button
                key={q.label}
                variant="outline"
                size="sm"
                disabled={pending}
                onClick={() => submitLog(q.ml)}
              >
                {q.label}
              </Button>
            ))}
          </div>
          <DecimalInput
            label={`Custom amount in ${waterUnit(units)}`}
            className="w-24" placeholder={waterUnit(units)} value={custom}
            onChange={setCustom} error={customError}
            onKeyDown={(e) => e.key === "Enter" && addCustom()}
            action={<>
              <Button
                variant="outline"
                size="sm"
                disabled={pending || parsedCustom === null || parsedCustom <= 0}
                onClick={addCustom}
                aria-label="Add custom amount"
              >
                <Plus /> Add
              </Button>
              {anyToday && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={undo.isPending}
                  onClick={undoLast}
                  aria-label="Undo last drink"
                >
                  <Undo2 /> Undo last
                </Button>
              )}
            </>}
          />
        </fieldset>
        <FormWriteError id={logErrorId} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
      </WriteGate>
    </SectionCard>
  );
}

/**
 * Calories in (food) vs out (synced energy expenditure) vs net — the balance footer of the
 * daily summary card.
 *
 * Expenditure requires a connected tracker, so "nothing synced" is the COMMON case, and the
 * row used to render "Intake 1,200 · Expended — · Net —": two of its three figures dead. Empty
 * placeholders in a summary read as a broken card. We show intake alone and, in the space the
 * pair occupied, one quiet line naming where the missing number comes from — dropping them
 * silently would leave the whole balance feature undiscoverable to exactly the people who
 * don't have it yet, whereas this is a tap from turning it on.
 */
function CalorieBalance({ intake, expended, unavailable }: { intake: number; expended: number | null; unavailable: boolean }) {
  const inK = Math.round(intake);
  if (expended == null) {
    return (
      <div className="mt-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-border pt-4">
        <div>
          <p className="font-serif text-[19px] font-semibold tabular-nums text-sage">{inK}</p>
          <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">Intake (kcal)</p>
        </div>
        {unavailable ? <p className="text-xs text-muted-foreground">Expenditure unavailable for kcal.</p> : <Link
          to="/integrations"
          className="text-[11.5px] font-medium text-muted-foreground underline underline-offset-2 hover:text-foreground"
        >
          Connect a tracker to see calories burned
        </Link>}
      </div>
    );
  }
  const outK = Math.round(expended);
  const net = inK - outK;
  return (
    <div className="mt-4 flex border-t border-border pt-4 text-center">
      <div className="flex-1">
        <p className="font-serif text-[19px] font-semibold tabular-nums text-sage">{inK}</p>
        <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">Intake</p>
      </div>
      <div className="flex-1 border-x border-border">
        <p className="font-serif text-[19px] font-semibold tabular-nums text-primary">{outK}</p>
        <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">Expended</p>
      </div>
      <div className="flex-1">
        <p
          className={cn(
            "font-serif text-[19px] font-semibold tabular-nums",
            net > 0 ? "text-ochre" : "text-sage",
          )}
        >
          {net > 0 ? "+" : ""}
          {net}
        </p>
        <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">Net (kcal)</p>
      </div>
    </div>
  );
}

function DailySummary({
  total,
  calTarget,
  goal,
  expended,
  expenditureUnavailable,
  units,
  dayEntries,
}: {
  total: Nutrients;
  calTarget: number;
  goal: { protein_g: number; carbs_g: number; fat_g: number } | null;
  expended: number | null;
  expenditureUnavailable: boolean;
  units: NutritionUnits;
  dayEntries: FoodEntry[];
}) {
  const consumed = Math.round(total.calories);
  const remaining = calTarget - consumed;
  const pct = calTarget > 0 ? Math.min(1, consumed / calTarget) : 0;
  const r = 52;
  const circ = 2 * Math.PI * r;

  return (
    <SectionCard>
      <div className="flex flex-col items-center gap-5 sm:flex-row">
        {/* Calorie ring */}
        <div className="relative shrink-0">
          <svg width="128" height="128" viewBox="0 0 140 140" className="-rotate-90">
            <circle cx="70" cy="70" r={r} fill="none" strokeWidth="12" className="stroke-muted" />
            <circle
              cx="70"
              cy="70"
              r={r}
              fill="none"
              strokeWidth="12"
              strokeLinecap="round"
              strokeDasharray={circ}
              strokeDashoffset={circ * (1 - pct)}
              className={cn(remaining < 0 ? "stroke-destructive" : "stroke-primary")}
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center px-2">
            {(() => {
              const valStr = String(Math.abs(remaining));
              // Shrink the figure as it lengthens so it never spills past the ring (caps at
              // 30px for ≤3 chars, scales down for longer / large calorie counts).
              const fontPx = Math.min(30, Math.floor(108 / Math.max(1, valStr.length)));
              return (
                <span
                  className="font-serif font-semibold leading-none tabular-nums"
                  style={{ fontSize: fontPx }}
                >
                  {valStr}
                </span>
              );
            })()}
            <span className="mt-1 text-[11px] font-medium text-ink-3">
              kcal {remaining < 0 ? "over" : "left"}
            </span>
          </div>
        </div>

        <div className="w-full flex-1 space-y-2.5">
          <div className="flex items-baseline justify-between">
            <span className="text-[12px] font-medium text-muted-foreground">Consumed</span>
            <span className="text-sm font-semibold tabular-nums">
              {consumed}
              <span className="font-medium text-ink-3"> / {calTarget} kcal</span>
            </span>
          </div>
          <MacroBar label="Protein" value={total.protein_g} target={goal?.protein_g ?? 0} color="bg-primary" system={units} />
          <MacroBar label="Carbs" value={total.carbs_g} target={goal?.carbs_g ?? 0} color="bg-sage" system={units} />
          <MacroBar label="Fat" value={total.fat_g} target={goal?.fat_g ?? 0} color="bg-ochre" system={units} />
          <div className="flex flex-wrap gap-x-4 gap-y-1 pt-1 text-[11px] text-muted-foreground">
            <span>Fiber {formatMass(total.fiber_g, units)}</span>
            <span>Sugar {formatMass(total.sugar_g, units)}</span>
            <span>Sodium {Math.round(total.sodium_mg)}mg</span>
            <span>Sat. fat {formatMass(total.saturated_fat_g, units)}</span>
          </div>
          {estimatedShareLine(estimatedShare(dayEntries)) && (
            // Text, not a bar: a reader needs to know how much of this day was guessed
            // before they read anything else on the page as a measurement.
            <p className="text-[11px] text-muted-foreground">
              {estimatedShareLine(estimatedShare(dayEntries))}
            </p>
          )}
        </div>
      </div>

      <CalorieBalance intake={total.calories} expended={expended} unavailable={expenditureUnavailable} />
    </SectionCard>
  );
}

function MealCard({
  meal,
  entries,
  familyId,
  memberId,
  day,
  units,
  meals,
  onDelete,
}: {
  meal: Meal;
  entries: FoodEntry[];
  familyId: string;
  memberId: string;
  day: string;
  units: NutritionUnits;
  meals: Meal[];
  onDelete: (id: string) => void;
}) {
  const total = sumNutrients(entries.map((e) => e.nutrients));
  const { icon, tone } = mealIcon(meal);
  return (
    <SectionCard>
      <div className="flex items-center gap-2.5">
        <IconTile tone={tone} size={32}>
          {icon}
        </IconTile>
        <p className="flex-1 text-sm font-semibold">{mealLabel(meal)}</p>
        <span className="text-[13px] font-semibold tabular-nums text-muted-foreground">
          {Math.round(total.calories)} kcal
        </span>
        <WriteGate>
          <AddFoodDialog
            familyId={familyId}
            memberId={memberId}
            loggedOn={day}
            defaultMeal={meal}
            lockMeal
            units={units}
            meals={meals}
            trigger={
              <Button variant="ghost" size="sm" aria-label={`Add to ${mealLabel(meal)}`}>
                <Plus /> Add
              </Button>
            }
          />
        </WriteGate>
      </div>
      {entries.length > 0 && (
        <div className="mt-1.5">
          {entries.map((e) => (
            <FoodEntryRow
              key={e.id}
              familyId={familyId}
              entry={e}
              units={units}
              onDelete={onDelete}
            />
          ))}
        </div>
      )}
    </SectionCard>
  );
}

