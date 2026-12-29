// Trigger / pattern-finder client types + presentation helpers.
//
// The analysis + check-in DTOs are aliased to the generated OpenAPI schemas so they can't
// drift; the condition-pack CATALOG is a plain-dict endpoint (no generated schema), so its
// shape is hand-declared here to mirror app/services/condition_pack_catalog.py.
//
// The engine (odds ratios, FDR, tiers) is authoritative server-side — this file holds only
// presentation (tier tone/label/copy). TWIN: keep in lockstep with Android ui/Triggers.kt.
import { seriesLabel } from "@/lib/schedule";
import type { Schemas } from "@/lib/schema";

export type TriggerFinding = Schemas["TriggerFindingOut"];
export type TriggerAnalysis = Schemas["TriggerAnalysisOut"];
export type DailyCheckin = Schemas["DailyCheckinOut"];
export type DailyCheckinCreate = Schemas["DailyCheckinCreate"];
export type StandTest = Schemas["StandTestOut"];
export type StandTestCreate = Schemas["StandTestCreate"];
export type OrthostaticSummary = Schemas["OrthostaticSummaryOut"];

export interface PackFeature {
  key: string;
  label: string;
  source: string;
  kind: "continuous" | "binary";
  direction: "low" | "high" | "present";
  metric: string | null;
  percentile: number | null;
}
export interface PackCheckinField {
  key: string;
  label: string;
  kind: "scale" | "toggle";
}
export interface ConditionPack {
  key: string;
  label: string;
  symptom_kinds: string[];
  checkin_fields: PackCheckinField[];
  features: PackFeature[];
  lag_days: number[];
  min_attacks: number;
  analysis_mode: string;
  disclaimer: string;
}
export interface ConditionPackCatalog {
  packs: ConditionPack[];
}

export type TriggerTier = "strong" | "possible" | "none" | "insufficient";

export const TIER_LABEL: Record<TriggerTier, string> = {
  strong: "Strong pattern",
  possible: "Possible pattern",
  none: "No pattern",
  insufficient: "Not enough data",
};

/** Tailwind classes for a tier badge. Neutral/informational, never alarmist. */
export function tierBadgeClass(tier: string): string {
  switch (tier) {
    case "strong":
      return "bg-ochre-tint text-ochre";
    case "possible":
      return "bg-steel-tint text-steel";
    case "insufficient":
      return "bg-muted text-muted-foreground";
    default:
      return "bg-muted text-muted-foreground";
  }
}

/** "associated with" phrasing for a finding — never "causes". Accepts any finding shape that
 *  carries the effect size + label (the engine DTO and the physician-report subset alike). */
export function associationPhrase(f: Pick<TriggerFinding, "odds_ratio" | "label">): string {
  if (f.odds_ratio == null) return "Not enough data yet";
  const dir = f.odds_ratio >= 1 ? "more" : "less";
  const times = f.odds_ratio >= 1 ? f.odds_ratio : 1 / f.odds_ratio;
  return `Attacks were ${times.toFixed(1)}× ${dir} likely after ${f.label.toLowerCase()}`;
}

/** Names the metrics left out of an analysis for having too many readings; null for none.
 *  TWIN: Android ui/Triggers.kt ↔ iOS UI/Triggers.swift `tooManyReadings`. */
export function tooManyReadings(metrics: string[] | null | undefined): string | null {
  if (!metrics?.length) return null;
  const names = metrics.map(seriesLabel);
  const list = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `${list} had too many readings to include in this analysis.`;
}

/** Findings worth showing prominently (a real or suggestive association). */
export function isNotable(tier: string): boolean {
  return tier === "strong" || tier === "possible";
}
