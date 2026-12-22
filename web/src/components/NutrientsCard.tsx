import { useQuery } from "@tanstack/react-query";
import { Salad } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { NutrientAssessment, type UpperLimitMap } from "@/components/NutrientAssessment";
import { NutrientGrid } from "@/components/NutrientGrid";
import { NutrientSources } from "@/components/NutrientSources";
import { editableGoal, NutritionGoalDialog, TargetsReadError } from "@/components/NutritionGoalDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { EmptyState } from "@/components/ui/feedback";
import { Segmented } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { DRI_PRESETS, effectiveTargets, resolvePreset } from "@/lib/dri";
import {
  emptyNutrients,
  formatNutrientValue,
  type IntakeEvidence,
  MICRONUTRIENT_KEYS,
  NUTRIENT_COPY,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  type NutritionSource,
  nutrientIntake,
  type ReferenceContext,
  TRACKED_NUTRIENT_KEYS,
  upperLimitMessage,
} from "@/lib/nutrition";
import { getNutrientView, type NutrientView, setNutrientView } from "@/lib/prefs";
import type { Member, NutritionUnits, Nutrients } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";

/**
 * One person's selected day: food, supplement doses actually recorded that day, and the
 * regimen's PLANNED doses — three separate quantities. Recorded supplement amounts are
 * estimated from acknowledged intakes and the current label (`nutrientIntake`); planned doses
 * come only from the dose schedule (`plannedDoses`) and are never added to what was recorded.
 * Reference upper limits are owned by `NutrientAssessment`, independent of the goal targets.
 * Twins: Android `ui/NutrientsCard.kt`, iOS `Screens/NutrientsCard.swift`.
 */
export function NutrientsCard({
  familyId,
  member,
  day,
  zone,
  units,
  view: viewProp,
}: {
  familyId: string;
  member: Member;
  day: string;
  /** The account time zone (IANA): a timestamped dose belongs to its day in this zone. */
  zone: string;
  units: NutritionUnits;
  /** Overrides the stored device preference — e.g. PersonPage pins "list" because a 15-tile
   *  grid is too dense in the profile layout. Omit to follow the user's Cards/List toggle. */
  view?: NutrientView;
}) {
  const { user } = useAuth();
  // Show food only, supplement intake only, or both (default combined).
  const [source, setSource] = useState<NutritionSource>("combined");
  const [storedView, setStoredView] = useState<NutrientView>(getNutrientView);
  const [showPlanned, setShowPlanned] = useState(false);
  // React to the preference being changed elsewhere (another tab, or another instance of
  // this card's own toggle).
  useEffect(() => {
    const sync = () => setStoredView(getNutrientView());
    window.addEventListener("mm-prefs", sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener("mm-prefs", sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  const view = viewProp ?? storedView;

  const foods = useQuery({
    // member id at index 2 (before the "day" discriminator) so food-entry mutations that
    // invalidate ["nutrition", familyId, memberId] prefix-match this query and refresh it.
    queryKey: ["nutrition", familyId, member.id, "day", day],
    queryFn: ({ signal }) => historyWindow((page) => api.listFoodEntries(familyId, member.id, day, day, page), signal),
    enabled: !!familyId && !!member.id,
  });
  // Stopped items too: a dose recorded on a stopped regimen still counts as recorded.
  const supplements = useQuery({
    queryKey: ["supplements", familyId, member.id, "all"],
    queryFn: () => api.listSupplements(familyId, { member_id: member.id, include_inactive: true }),
    enabled: !!familyId && !!member.id,
  });
  const intakes = useQuery({
    // Under the ["supplements", familyId] prefix that dose logs and live updates invalidate.
    queryKey: ["supplements", familyId, member.id, "intakes", "account-day", day, zone],
    queryFn: () =>
      api.listSupplementIntakes(familyId, {
        member_id: member.id,
        start: day,
        end: day,
        day_timezone: zone,
      }),
    enabled: !!familyId && !!member.id,
  });
  const goal = useQuery({
    queryKey: ["nutrition-goal", familyId, member.id],
    queryFn: () => api.getNutritionGoal(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });

  // A private item and its doses are dropped BEFORE the reducer unless the person shown is the
  // signed-in user (the regimen overlay's rule), so neither amounts, unquantified counts nor
  // completeness reveal it. An intentional exclusion is not a read failure. Only rows for a
  // KNOWN visible item reach the reducer: without a successful regimen read no row is passed,
  // and a row for an item the regimen read does not know (a stale list, a new private item)
  // makes the day incomplete instead of counting as "could not be quantified".
  const evidence = useMemo<IntakeEvidence>(() => {
    const visible = (supplements.data ?? []).filter((s) => member.is_self || !s.exclude_from_processing);
    const visibleIds = new Set(visible.map((s) => s.id));
    const knownIds = new Set((supplements.data ?? []).map((s) => s.id));
    let complete = foods.isSuccess && foods.data.complete && supplements.isSuccess && intakes.isSuccess;
    const rows = supplements.isSuccess ? (intakes.data ?? []).filter((r) => {
      if (!knownIds.has(r.supplement_id)) complete = false;
      return visibleIds.has(r.supplement_id);
    }) : [];
    return nutrientIntake(day, zone, foods.data?.items ?? [], visible, rows, complete);
  }, [day, zone, member.is_self, foods.data, foods.isSuccess, supplements.data,
    supplements.isSuccess, intakes.data, intakes.isSuccess]);

  const context = useMemo<ReferenceContext>(
    () => ({ as_of: day, birth_date: member.birth_date, birth_year: member.birth_year, population: "unknown" }),
    [day, member.birth_date, member.birth_year],
  );

  const targets = effectiveTargets(goal.data, user?.country);
  const preset = resolvePreset(goal.data, user?.country);

  // The amounts shown for the active source toggle; the toggle never changes the caution map.
  const values = useMemo(() => {
    const out = emptyNutrients();
    for (const k of TRACKED_NUTRIENT_KEYS) {
      const food = evidence.food[k] ?? 0;
      const supp = evidence.recorded_supplements[k] ?? 0;
      out[k] = source === "food" ? food : source === "supplements" ? supp : food + supp;
    }
    return out;
  }, [evidence, source]);

  // "Declared" = the displayed scope reported a non-zero amount — what tells `nutrientStatus`
  // apart "0 logged" from "no data known for this nutrient".
  const declared = (k: keyof Nutrients) =>
    (source !== "supplements" && (evidence.food[k] ?? 0) > 0) ||
    (source !== "food" && (evidence.recorded_supplements[k] ?? 0) > 0);

  const plannedKeys = MICRONUTRIENT_KEYS.filter((k) => (evidence.planned_supplements[k] ?? 0) > 0);
  const hasRecorded = Object.keys(evidence.recorded_supplements).length > 0;
  const isEmpty =
    (foods.data?.items.length ?? 0) === 0 && !hasRecorded && plannedKeys.length === 0 &&
    evidence.unquantified_doses === 0;
  const readFailed = foods.isError || supplements.isError || intakes.isError;

  if (foods.isLoading || supplements.isLoading || intakes.isLoading) {
    return null;
  }

  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between gap-2 space-y-0 max-sm:flex-wrap">
        <CardTitle className="flex items-center gap-2">
          <Salad className="size-4 text-muted-foreground" /> Nutrients
        </CardTitle>
        <div className="flex items-center gap-2 max-sm:flex-wrap">
          {viewProp == null && (
            <Segmented
              size="sm"
              options={[
                { value: "cards", label: "Cards" },
                { value: "list", label: "List" },
              ]}
              value={view}
              onChange={(v) => {
                setStoredView(v);
                setNutrientView(v);
              }}
            />
          )}
          <WriteGate>
            {/* One shared editor — opens on the micronutrients tab of the Targets dialog. */}
            <NutritionGoalDialog
              key={member.id}
              familyId={familyId}
              memberId={member.id}
              goal={editableGoal(goal)}
              units={units}
              defaultTab="micros"
              trigger={
                <Button variant="outline" size="sm">
                  Targets
                </Button>
              }
            />
          </WriteGate>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <h3 className="text-sm font-semibold">{NUTRIENT_COPY.recorded}</h3>
        {/* Food / Supplements / Combined — combined by default. */}
        <div className="max-w-full overflow-x-auto">
          <Segmented
            size="sm"
            options={[
              { value: "combined", label: "Combined" },
              { value: "food", label: "Food" },
              { value: "supplements", label: "Supplements" },
            ]}
            value={source}
            onChange={setSource}
          />
        </div>
        <TargetsReadError query={goal} />
        {readFailed && <p className="text-xs text-muted-foreground">{NUTRIENT_COPY.incompleteRead}</p>}

        {isEmpty ? (
          <EmptyState
            icon={<Salad />}
            title="Nothing logged for this day"
            description="Log food or add nutrient amounts to a supplement — your daily nutrient breakdown fills in here."
          />
        ) : (
          <NutrientAssessment
            key={`${user?.id ?? ""}:${familyId}:${member.id}`}
            identityKey={`${user?.id ?? ""}:${familyId}:${member.id}`}
            evidence={evidence}
            context={context}
            scope="recorded"
          >
            {(upperLimits: UpperLimitMap, planned: UpperLimitMap) => (
              <>
                <p className="text-xs text-muted-foreground">
                  {source === "combined"
                    ? "Food + recorded supplement doses"
                    : source === "food"
                      ? "Food only"
                      : "Recorded supplement doses only"}{" "}
                  vs your daily target. Reference: {DRI_PRESETS.find((p) => p.value === preset)?.label}.
                </p>
                {hasRecorded && (
                  <p className="text-xs text-muted-foreground">{NUTRIENT_COPY.recordedEstimate}</p>
                )}
                {evidence.unquantified_doses > 0 && (
                  <p className="text-xs text-muted-foreground">{NUTRIENT_COPY.incompleteDoses}</p>
                )}
                <NutrientGrid
                  view={view}
                  values={values}
                  targets={targets}
                  declared={declared}
                  upperLimits={upperLimits}
                />
                <NutrientSources
                  familyId={familyId}
                  values={values}
                  targets={targets}
                  declared={declared}
                  upperLimits={upperLimits}
                />
                {(plannedKeys.length > 0 || !evidence.planned_complete) && (
                  <div className="border-t border-border pt-3 text-sm">
                    <button
                      type="button"
                      className="font-semibold"
                      aria-expanded={showPlanned}
                      onClick={() => setShowPlanned((v) => !v)}
                    >
                      {NUTRIENT_COPY.planned}
                    </button>
                    {showPlanned && (
                      <ul className="mt-2 space-y-1 text-[13px]">
                        {plannedKeys.map((k) => (
                          <li key={k}>
                            {NUTRIENT_LABELS[k]}: {formatNutrientValue(evidence.planned_supplements[k] ?? 0)}{" "}
                            {NUTRIENT_UNITS[k]}
                            {planned[k]?.status === "above" && (
                              <span className="block text-amber-800 dark:text-amber-300">
                                {upperLimitMessage(planned[k])}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </>
            )}
          </NutrientAssessment>
        )}
        <MedicalDisclaimer>
          Reference intakes are general population guidance, not personalised nutrition or
          medical advice. Ask a clinician or dietitian about your own targets.
        </MedicalDisclaimer>
      </CardContent>
    </Card>
  );
}
