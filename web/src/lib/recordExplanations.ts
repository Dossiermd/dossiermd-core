import type { Schemas } from "@/lib/schema";

export type ExplanationSourceRef = Schemas["SourceRef"];
export type ExplanationState = Schemas["ExplanationOut"]["state"];
export type ExplanationReason = Schemas["ExplanationReason"];

// Twins: Android RecordExplanation source owners and iOS explanationReadFlags.
export function explanationReadFlags(source: ExplanationSourceRef | null): string[] {
  return ["record_explanations", ...(source?.kind === "document" ? ["documents"] : source?.kind === "lab_panel" ? ["labs"] : [])];
}

const TERMINAL_STATES = new Set<ExplanationState>([
  "ready",
  "basic",
  "historical",
  "stale",
  "failed",
]);

const REASON_COPY: Record<ExplanationReason, string> = {
  excluded_from_processing: "This source is marked private and cannot be processed.",
  no_readable_text: "No readable text is available for this source.",
  selection_required: "Choose at least one readable passage from the primary record.",
  source_changed: "The source changed after this explanation was saved.",
  provider_unavailable: "This saved explanation is temporarily unavailable. You can reread it or view basic details.",
  invalid_model_output: "The explanation could not be completed safely.",
  model_context_limit: "The selected content is too long. Choose fewer passages and try again.",
  cancelled: "The explanation was cancelled because the source or access changed.",
};

function sourceKey(source: ExplanationSourceRef): string {
  return `${source.kind}:${source.id}`;
}

export function recordExplanationKey(
  familyId: string,
  primary: ExplanationSourceRef,
  related: ExplanationSourceRef[],
  blockIds: string[],
  comparison = false,
): readonly string[] {
  return [
    "record-explanations",
    familyId,
    sourceKey(primary),
    ...(comparison ? ["comparison"] : []),
    ...related.map(sourceKey).sort(),
    ...[...blockIds].sort(),
  ];
}

export function hasPrimarySelection(selected: string[], primaryBlockIds: string[]): boolean {
  const primary = new Set(primaryBlockIds);
  return selected.some((id) => primary.has(id));
}

export function pollInterval(
  state: ExplanationState,
  elapsedMs: number,
  visible: boolean,
  online: boolean,
): 2_000 | 10_000 | false {
  if (!visible || !online || TERMINAL_STATES.has(state)) return false;
  return elapsedMs >= 30_000 ? 10_000 : 2_000;
}

export function explanationReasonCopy(reason: ExplanationReason | null | undefined): string {
  return reason ? REASON_COPY[reason] : "This explanation is unavailable.";
}

export function isExplanationSourceResource(resource: string): boolean {
  return ["records", "documents", "lab-panels", "supplements"].includes(resource);
}
