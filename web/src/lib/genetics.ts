// Shared genetics presentation helpers. TWIN: Android `ui/GeneticsScreen.kt`
// (CLASSIFICATIONS / ZYGOSITIES / classificationTone). Genetics data is Tier-2 by
// default and never leaves the owner's device except via their own portable archive.

/** ACMG 5-tier classification suggestions (free text is still allowed). */
export const CLASSIFICATIONS = [
  "Pathogenic",
  "Likely pathogenic",
  "Uncertain significance",
  "Likely benign",
  "Benign",
];

export const ZYGOSITIES = ["Heterozygous", "Homozygous", "Hemizygous", "Compound heterozygous"];

/** Tone for a classification chip — pathogenic reads as concern, benign as reassuring.
 *  Matching on a lowercased prefix so free-text variants still colour sensibly. */
export function classificationTone(classification: string | null | undefined): string {
  const c = (classification ?? "").toLowerCase();
  if (c.startsWith("pathogenic")) return "text-red-600 dark:text-red-400 bg-red-500/10";
  if (c.startsWith("likely pathogenic")) return "text-amber-600 dark:text-amber-400 bg-amber-500/10";
  if (c.includes("uncertain")) return "text-muted-foreground bg-muted";
  if (c.includes("benign")) return "text-green-600 dark:text-green-400 bg-green-500/10";
  return "text-muted-foreground bg-muted";
}
