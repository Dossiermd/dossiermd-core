import type { AgpSlot } from "@/lib/types";

/** Shown in place of the daily glucose pattern. TWIN: Android ui/AgpChart.kt ↔ iOS UI/AgpChart.swift. */
export const AGP_NOT_ENOUGH =
  "Not enough readings across the day to show a daily pattern. This view works best with frequent readings " +
  "over several days. Your recorded readings are shown in the chart above.";

/**
 * The slots the daily glucose pattern may draw, in slot order, or null when the readings cover too
 * little of the day to show one. A slot is usable with at least 3 readings on at least 3 different
 * days; usable slots must fill half the day, with 3 in a row somewhere. A missing count or percentile
 * makes its slot unusable. These say how much of the day was recorded; they are not a clinical standard.
 * TWIN: Android ui/AgpChart.kt ↔ iOS UI/AgpChart.swift `agpPattern`; vectors in
 * tests/fixtures/measurement_summary_policy_v1.json "agp.coverage".
 */
export function agpPattern(profile: AgpSlot[], slots = 48): AgpSlot[] | null {
  const usable = profile
    .filter((p) => p.n >= 3 && (p.days_observed ?? 0) >= 3 && [p.p5, p.p25, p.p50, p.p75, p.p95].every((v) => v != null))
    .sort((a, b) => a.slot - b.slot);
  const threeInARow = usable.some((p, i) => usable[i + 2]?.slot === p.slot + 2);
  return usable.length * 2 >= slots && threeInARow ? usable : null;
}
