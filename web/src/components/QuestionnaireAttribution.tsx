/** Twin: Android ui/QuestionnaireAttribution.kt ↔ iOS UI/QuestionnaireAttribution.swift. */
export function QuestionnaireAttribution({ attribution }: { attribution?: string | null }) {
  return attribution?.trim() ? (
    <p className="text-xs text-muted-foreground">Source: {attribution}</p>
  ) : null;
}
