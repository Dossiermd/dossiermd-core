import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import type { UpperLimitMap } from "@/components/NutrientAssessment";
import { SectionLabel } from "@/components/ui/section";
import { api } from "@/lib/api";
import {
  formatNutrientValue,
  lowNutrients,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  nutrientGap,
  type NutrientTargets,
} from "@/lib/nutrition";
import type { Nutrients } from "@/lib/types";

/**
 * "Where to find it" — the gap between intake and reference intake, and where that nutrient
 * is commonly found.
 *
 * Deliberately NOT called "what should I eat": the compliance policy keeps this product's
 * framing informational, never directive. Everything here states what IS, not what to do.
 *
 * A subsection of the Nutrients card — a hairline + label, matching how the card's own
 * caption and `NutrientGrid` already sit directly in its `CardContent` — rather than a
 * nested card. Carries no disclaimer of its own: `NutrientsCard` already renders one
 * immediately below this, covering the whole card.
 */
export function NutrientSources({
  familyId,
  values,
  targets,
  declared,
  upperLimits = {},
}: {
  familyId: string;
  values: Nutrients;
  targets: NutrientTargets;
  declared: (k: keyof Nutrients) => boolean;
  /** The card's combined recorded upper-limit map (`NutrientAssessment`): a nutrient already
   *  above its reference upper limit is never offered as "to go", whatever the goal says. */
  upperLimits?: UpperLimitMap;
}) {
  const low = useMemo(
    () => lowNutrients(values, targets, declared).filter((k) => upperLimits[k]?.status !== "above"),
    [values, targets, declared, upperLimits],
  );
  const [focus, setFocus] = useState<keyof Nutrients | null>(null);

  if (low.length === 0) return null;

  return (
    <div className="border-t border-border pt-4">
      <SectionLabel className="mb-1">Where to find it</SectionLabel>
      <p className="text-sm">
        You're low on {low.length} {low.length === 1 ? "nutrient" : "nutrients"}
      </p>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {low.map((k) => (
          <button
            key={k}
            type="button"
            onClick={() => setFocus(focus === k ? null : k)}
            aria-pressed={focus === k}
            className="rounded-full border border-border px-2.5 py-1 text-xs font-semibold"
          >
            {NUTRIENT_LABELS[k]}
            <span className="ml-1 font-normal text-muted-foreground">
              {formatNutrientValue(nutrientGap(k, values[k] ?? 0, targets[k]))} {NUTRIENT_UNITS[k]} to go
            </span>
          </button>
        ))}
      </div>
      {/* A focus the same render filtered out (an upper-limit caution) is retired with it. */}
      {focus && low.includes(focus) && <FoodSources familyId={familyId} nutrient={focus} />}
    </div>
  );
}

/** Foods commonly high in one nutrient. Renders NOTHING when the catalog has no USDA data —
 *  an empty list here is the normal state until an operator runs `import-usda`, and an empty
 *  promise would be worse than no section at all. */
function FoodSources({ familyId, nutrient }: { familyId: string; nutrient: keyof Nutrients }) {
  const q = useQuery({
    queryKey: ["nutrient-sources", familyId, nutrient],
    queryFn: () => api.nutrientSources(familyId, nutrient),
    enabled: !!familyId,
  });
  const rows = q.data ?? [];
  if (q.isLoading || rows.length === 0) return null;
  return (
    <div className="mt-3">
      <p className="text-[12px] font-semibold text-muted-foreground">
        Foods commonly high in {NUTRIENT_LABELS[nutrient].toLowerCase()}
      </p>
      <ul className="mt-1 space-y-0.5">
        {rows.map((r) => (
          <li key={r.name} className="flex justify-between gap-3 text-[13px]">
            <span className="truncate">{r.name}</span>
            <span className="shrink-0 tabular-nums text-muted-foreground">
              {formatNutrientValue(r.per_100g)} {NUTRIENT_UNITS[nutrient]} / 100 g
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
