import { Info } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** The canonical one-liner. Keep the wording identical to the Android twin. */
export const MEDICAL_DISCLAIMER_TEXT =
  "Informational only — not medical advice or a diagnosis. Talk to a healthcare professional about any medical decision.";

/**
 * Inline "informational, not medical advice" notice — ONE shared component reused on every
 * interpretive surface (lab flags, BP/BMI categories, hereditary risk, analytics, goals, the
 * physician report, assessments). Never hand-roll a disclaimer line; render this so the wording
 * and a11y stay consistent. Pass children to override the default copy for a surface-specific
 * note (e.g. the labs' `LAB_DISCLAIMER`). Twin of the Android
 * `MedicalDisclaimer` composable (`ui/Common.kt`).
 */
export function MedicalDisclaimer({
  children,
  className,
}: {
  children?: ReactNode;
  className?: string;
}) {
  return (
    <p
      role="note"
      className={cn("mt-2 flex items-start gap-1.5 text-xs text-muted-foreground", className)}
    >
      <Info aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span className="min-w-0">{children ?? MEDICAL_DISCLAIMER_TEXT}</span>
    </p>
  );
}
