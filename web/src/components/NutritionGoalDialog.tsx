import { type UseQueryResult, useMutation, useQueryClient } from "@tanstack/react-query";
import { Target } from "lucide-react";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, ApiError } from "@/lib/api";
import { DRI_PRESETS, type DriPreset, presetValue, resolvePreset } from "@/lib/dri";
import {
  MICRONUTRIENT_KEYS,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  SECONDARY_MACRO_KEYS,
  waterFromDisplay,
  waterToDisplay,
  waterUnit,
} from "@/lib/nutrition";
import type { NutritionGoal, NutritionUnits } from "@/lib/types";
import { formatDecimalInput, parseNumber } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

/** The saved goal an editor may open on. Saving replaces the whole record, so a goal that was not
 *  read, or whose last re-read failed, is not one: its old values would overwrite newer ones.
 *  TWIN: Android `RetainedRead.current`. */
export const editableGoal = (query: UseQueryResult<NutritionGoal>) => (query.isError ? undefined : query.data);

/** Says why the target and meal editors are shut after a failed goal read, with a retry.
 *  TWIN: Android `TargetsReadError` (ui/NutrientsCard.kt). */
export function TargetsReadError({ query, defaultsShown = true }: {
  query: UseQueryResult<NutritionGoal>;
  defaultsShown?: boolean;
}) {
  if (!query.isError) return null;
  return (
    <PollReadError
      message={query.data ? "Using your last saved targets."
        : `Couldn't load your targets.${defaultsShown ? " The defaults are shown." : ""}`}
      onRetry={() => void query.refetch()}
      checking={query.isFetching}
    />
  );
}

/**
 * Edit a person's daily nutrition **targets** — calories + macros on one tab, and (for those who
 * don't align with general population guidance) a per-nutrient micronutrient override tab that
 * builds on a chosen DRI preset. One dialog, reused by the Nutrition page and the NutrientsCard.
 */
export function NutritionGoalDialog({
  familyId,
  memberId,
  goal,
  trigger,
  defaultTab = "macros",
  units = "metric",
  onSaved,
}: {
  familyId: string;
  memberId: string;
  /** From `editableGoal`; the editor can't be opened while it is undefined. */
  goal: NutritionGoal | undefined;
  trigger?: ReactNode;
  defaultTab?: "macros" | "micros";
  /** Food/water unit system — the water target is shown/entered in ml or fl oz. */
  units?: NutritionUnits;
  /** Called after targets are saved — lets a first-run setup flow mark itself done. */
  onSaved?: () => void;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [cal, setCal] = useState("");
  const [protein, setProtein] = useState("");
  const [carbs, setCarbs] = useState("");
  const [fat, setFat] = useState("");
  const [water, setWater] = useState("");
  const [preset, setPreset] = useState<DriPreset>("us");
  // Per-nutrient overrides being edited (string inputs); "" = fall back to the preset.
  const [edits, setEdits] = useState<Record<string, string>>({});

  // Load the current goal into the form each time the dialog opens.
  const sync = () => {
    if (!goal) return;
    setCal(String(goal.calorie_target));
    setProtein(String(goal.protein_g));
    setCarbs(String(goal.carbs_g));
    setFat(String(goal.fat_g));
    setWater(formatDecimalInput(waterToDisplay(goal.water_target_ml, units)));
    setPreset(resolvePreset(goal, user?.country));
    const o: Record<string, string> = {};
    for (const [k, v] of Object.entries(goal?.nutrient_targets ?? {})) o[k] = formatDecimalInput(v);
    setEdits(o);
  };

  const decimalError = (raw: string, value: number | null): string | undefined =>
    raw.trim() && value === null ? "Enter a number using a dot or comma."
      : value !== null && value < 0 ? "Enter zero or a positive number." : undefined;
  const parsedTargets = Object.fromEntries([...SECONDARY_MACRO_KEYS, ...MICRONUTRIENT_KEYS]
    .map((k) => [k, parseNumber(edits[k] ?? "")]));
  const parsedWater = water.trim() ? parseNumber(water) : 0;
  // Integer feedback twins: Android NutritionScreen.kt / iOS NutritionDialogs.swift NumberField; bounds stay local.
  const integerError = (raw: string) => raw.trim() && (!/^\d+$/.test(raw) || !Number.isSafeInteger(Number(raw)))
    ? "Enter a whole number, zero or greater." : undefined;
  const invalid = !!decimalError(water, parsedWater) || [cal, protein, carbs, fat].some(integerError)
    || Object.entries(parsedTargets).some(([key, value]) => decimalError(edits[key] ?? "", value));

  const save = useMutation({
    mutationFn: (body: Parameters<typeof api.setNutritionGoal>[2]) => api.setNutritionGoal(familyId, memberId, body),
    onSuccess: (stored) => {
      // The next edit starts from what was just stored, even if the re-read fails.
      qc.setQueryData(["nutrition-goal", familyId, memberId], stored);
      qc.invalidateQueries({ queryKey: ["nutrition-goal", familyId, memberId] });
      toast.success("Targets updated");
      setOpen(false);
      onSaved?.();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save."),
  });

  // % of calories from each macro (4/4/9), as a sanity hint.
  const macroCals = (Number(protein) || 0) * 4 + (Number(carbs) || 0) * 4 + (Number(fat) || 0) * 9;

  // Render a function, not a nested component: each keystroke keeps the same input focused.
  const nutrientRows = (keys: (keyof typeof NUTRIENT_LABELS)[]) => (
    <div className="space-y-2">
      {keys.map((k) => (
        <DecimalInput key={k} label={`${NUTRIENT_LABELS[k]} target (${NUTRIENT_UNITS[k]})`} aria-label={`${NUTRIENT_LABELS[k]} target`} value={edits[k] ?? ""}
          placeholder={presetValue(preset, k) == null ? "" : formatDecimalInput(presetValue(preset, k)!)}
          onChange={(raw) => setEdits((p) => ({ ...p, [k]: raw }))}
          error={decimalError(edits[k] ?? "", parsedTargets[k])} />
      ))}
    </div>
  );
  const submit = () => {
    if (invalid || parsedWater === null || save.isPending) return;
    const nutrient_targets: Record<string, number> = {};
    for (const [key, value] of Object.entries(parsedTargets)) if (value !== null) nutrient_targets[key] = value;
    save.mutate({ calorie_target: Number(cal) || 0, protein_g: Number(protein) || 0,
      carbs_g: Number(carbs) || 0, fat_g: Number(fat) || 0,
      water_target_ml: waterFromDisplay(parsedWater, units), dri_preset: preset, nutrient_targets });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (o) sync();
      }}
    >
      <DialogTrigger asChild disabled={!goal}>
        {trigger ?? (
          <Button variant="outline">
            <Target /> Targets
          </Button>
        )}
      </DialogTrigger>
      <DialogContent className="max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Daily nutrition targets</DialogTitle>
          <DialogDescription>
            Calories and macros, plus per-nutrient micronutrient targets for anyone who doesn't
            align with general guidance.
          </DialogDescription>
        </DialogHeader>
        <Tabs defaultValue={defaultTab} className="mt-4">
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="macros">Calories &amp; macros</TabsTrigger>
            <TabsTrigger value="micros">Micronutrients</TabsTrigger>
          </TabsList>

          <TabsContent value="macros" className="mt-4 space-y-4">
            <Field label="Calorie target (kcal)" htmlFor="ng-cal">
              <Input id="ng-cal" aria-invalid={!!integerError(cal)} aria-describedby={integerError(cal) ? "ng-integer-error" : undefined} type="number" min={0} value={cal} onChange={(e) => setCal(e.target.value)} />
            </Field>
            <div className="grid grid-cols-3 gap-3">
              <Field label="Protein (g)" htmlFor="ng-p">
                <Input id="ng-p" aria-invalid={!!integerError(protein)} aria-describedby={integerError(protein) ? "ng-integer-error" : undefined} type="number" min={0} value={protein} onChange={(e) => setProtein(e.target.value)} />
              </Field>
              <Field label="Carbs (g)" htmlFor="ng-c">
                <Input id="ng-c" aria-invalid={!!integerError(carbs)} aria-describedby={integerError(carbs) ? "ng-integer-error" : undefined} type="number" min={0} value={carbs} onChange={(e) => setCarbs(e.target.value)} />
              </Field>
              <Field label="Fat (g)" htmlFor="ng-f">
                <Input id="ng-f" aria-invalid={!!integerError(fat)} aria-describedby={integerError(fat) ? "ng-integer-error" : undefined} type="number" min={0} value={fat} onChange={(e) => setFat(e.target.value)} />
              </Field>
            </div>
            <p className="text-xs text-muted-foreground">Macros add up to ~{Math.round(macroCals)} kcal.</p>
            {[cal, protein, carbs, fat].some(integerError) && <p id="ng-integer-error" role="alert" className="text-xs text-destructive">Enter a whole number, zero or greater.</p>}
            <DecimalInput label={`Water target (${waterUnit(units)})`} id="ng-water" value={water}
              onChange={setWater} error={decimalError(water, parsedWater)} />
            <p className="text-xs text-muted-foreground">
              Your daily hydration goal — the Water card fills a glass toward it. Set 0 for no target.
            </p>
          </TabsContent>

          <TabsContent value="micros" className="mt-4 space-y-4">
            <Field label="Reference standard" htmlFor="ng-preset">
              <Select id="ng-preset" value={preset} onChange={(e) => setPreset(e.target.value as DriPreset)}>
                {DRI_PRESETS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </Select>
            </Field>
            <p className="text-xs text-muted-foreground">
              These start from the chosen standard — override any value for this person; leave a
              field blank to keep the standard. General guidance, not personalised advice.
            </p>
            <div>
              <p className="mb-2 text-[12px] font-semibold text-muted-foreground">Macronutrient detail</p>
              {nutrientRows(SECONDARY_MACRO_KEYS)}
            </div>
            <div>
              <p className="mb-2 text-[12px] font-semibold text-muted-foreground">Vitamins &amp; minerals</p>
              {nutrientRows(MICRONUTRIENT_KEYS)}
            </div>
          </TabsContent>
        </Tabs>

        <Button className="mt-5 w-full" onClick={submit} disabled={save.isPending || invalid}>
          {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
          Save targets
        </Button>
      </DialogContent>
    </Dialog>
  );
}
