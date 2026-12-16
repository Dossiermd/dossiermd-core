// Shared allergy/intolerance helpers — one source for the Allergies page and the
// person-page Allergies card (so severity colours/labels never diverge). Twin: Android
// `ui/Allergies.kt` (keep severity ranks/labels in sync).
import {
  AlertTriangle,
  Bean,
  Bug,
  Cat,
  Citrus,
  Egg,
  Fish,
  Flower,
  type LucideIcon,
  Milk,
  Nut,
  Pill,
  Wheat,
  Wind,
} from "lucide-react";
import type { Tone } from "@/components/ui/section";
import type { MedicalRecord } from "@/lib/types";

export const ALLERGY_SEVERITY: Record<
  string,
  { label: string; shortLabel: string; variant: "secondary" | "warning" | "destructive" }
> = {
  mild: { label: "Mild", shortLabel: "Mild", variant: "secondary" },
  moderate: { label: "Moderate", shortLabel: "Moderate", variant: "warning" },
  severe: { label: "Severe", shortLabel: "Severe", variant: "destructive" },
  "life-threatening": {
    label: "Life-threatening",
    shortLabel: "Life-threat.",
    variant: "destructive",
  },
};

// Temporal pattern of an allergen — seasonal (pollen in spring), perennial (year-round dust
// mite), or episodic (flares on exposure). Stored in the record's encrypted `details.pattern`.
// Twin: Android `ui/Allergies.kt` PATTERN_LABELS — keep the keys identical.
export const ALLERGY_PATTERNS: { value: string; label: string }[] = [
  { value: "", label: "Not specified" },
  { value: "seasonal", label: "Seasonal" },
  { value: "perennial", label: "Perennial (year-round)" },
  { value: "episodic", label: "Episodic" },
];
export const allergyPatternLabel = (p?: string): string =>
  ALLERGY_PATTERNS.find((x) => x.value === p)?.label ?? p ?? "";

export const isAllergyEmergency = (sev?: string): boolean =>
  sev === "severe" || sev === "life-threatening";

export const isAllergyRecord = (r: MedicalRecord): boolean =>
  r.record_type === "allergy" || r.record_type === "intolerance";

// Sort key: emergencies first, then by descending severity.
export const allergySeverityRank = (r: MedicalRecord): number => {
  const s = r.details?.severity;
  if (s === "life-threatening") return 3;
  if (s === "severe") return 2;
  if (s === "moderate") return 1;
  return 0;
};

// Icon-tile tone: emergencies clay, intolerances muted, plain allergies ochre.
export const allergyTone = (r: MedicalRecord): Tone =>
  isAllergyEmergency(r.details?.severity)
    ? "clay"
    : r.record_type === "intolerance"
      ? "muted"
      : "ochre";

// Contextual icon by allergen — the design colour/icon-codes each reaction (a fork for
// foods, a pill for drugs, a flower for pollen…) instead of a generic warning glyph.
const ALLERGEN_ICONS: { match: RegExp; icon: LucideIcon }[] = [
  { match: /peanut|tree ?nut|almond|cashew|walnut|hazelnut|pecan|pistachio|\bnut/i, icon: Nut },
  { match: /shellfish|shrimp|prawn|crab|lobster|mollus|oyster|clam|scallop|fish|salmon|tuna|cod|anchov/i, icon: Fish },
  { match: /milk|lactose|dairy|cheese|whey|casein/i, icon: Milk },
  { match: /egg/i, icon: Egg },
  { match: /wheat|gluten|grain|barley|rye|cereal|oat/i, icon: Wheat },
  { match: /penicillin|amoxicillin|antibiotic|aspirin|ibuprofen|sulfa|codeine|morphine|drug|medic|nsaid/i, icon: Pill },
  { match: /pollen|grass|hay ?fever|ragweed|flower|tree/i, icon: Flower },
  { match: /bee|wasp|hornet|insect|sting|bug|mite/i, icon: Bug },
  { match: /\bcat\b|\bdog\b|animal|dander|\bpet\b|\bfur\b/i, icon: Cat },
  { match: /dust|mold|mould|latex|smoke|chemical|fragrance|perfume/i, icon: Wind },
  { match: /citrus|orange|lemon|strawberr|kiwi|banana|mango|fruit/i, icon: Citrus },
  { match: /soy|legume|bean|lentil|\bpea\b/i, icon: Bean },
];

export const allergenIcon = (r: MedicalRecord): LucideIcon => {
  const text = `${r.title ?? ""} ${r.details?.reaction ?? ""}`;
  for (const { match, icon } of ALLERGEN_ICONS) {
    if (match.test(text)) return icon;
  }
  return AlertTriangle;
};
