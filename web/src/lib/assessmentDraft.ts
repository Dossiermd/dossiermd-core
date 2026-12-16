// In-progress questionnaire drafts.
//
// The take dialog renders its body only while open, so all state unmounted with it: six of
// GAD-7's seven items answered, then a stray Escape, and reopening showed zero retained.
// PHQ-15 is fifteen items and STEADI twelve — several minutes of considered answering about
// depression, drinking and drug use, thrown away silently.
//
// **sessionStorage, never localStorage.** A half-answered PHQ-9 is Tier-1-grade content: it
// must not outlive the tab, sync anywhere, or sit on disk after the user walks away. It is a
// convenience against accidental dismissal, not a saved record.

import { browserSession } from "./browserSession";
import type { QuestionnaireDef } from "@/lib/types";

export type AssessmentDraft = {
  answers: Record<string, number>;
  countRaw: Record<string, string>;
  takenOn: string;
  notes: string;
};

export const ASSESSMENT_DRAFT_PREFIX = "dm-assessment-draft";

/** One draft per person per instrument, so two people's PHQ-9s never collide. */
export function draftKey(memberId: string, questionnaireKey: string): string {
  return `${ASSESSMENT_DRAFT_PREFIX}:${memberId}:${questionnaireKey}`;
}

/** Storage can throw (Safari private mode, disabled site data) — a draft is a convenience,
 *  so every path degrades to "no draft" rather than breaking the form. */
function store(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function saveDraft(
  memberId: string,
  questionnaireKey: string,
  draft: AssessmentDraft,
  owner: number,
): void {
  if (owner !== browserSession.identity()) return;
  // Nothing answered = nothing worth restoring; clear instead of storing an empty shell.
  if (Object.keys(draft.answers).length === 0) {
    clearDraft(memberId, questionnaireKey);
    return;
  }
  try {
    store()?.setItem(draftKey(memberId, questionnaireKey), JSON.stringify(draft));
  } catch {
    /* quota or disabled storage — the form still works, just without resume */
  }
}

export function clearDraft(memberId: string, questionnaireKey: string): void {
  try {
    store()?.removeItem(draftKey(memberId, questionnaireKey));
  } catch {
    /* ignore */
  }
}

/**
 * Read a draft back, discarding anything that no longer matches the instrument — a catalog
 * edit (a renamed question id, a narrowed option set) must never resurrect an answer that
 * would now score differently, or fail server validation on submit.
 */
export function loadDraft(
  memberId: string,
  questionnaireKey: string,
  def: QuestionnaireDef,
): AssessmentDraft | null {
  let raw: string | null = null;
  try {
    raw = store()?.getItem(draftKey(memberId, questionnaireKey)) ?? null;
  } catch {
    return null;
  }
  if (!raw) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    clearDraft(memberId, questionnaireKey);
    return null;
  }
  const d = parsed as Partial<AssessmentDraft> | null;
  if (!d || typeof d !== "object" || typeof d.answers !== "object" || d.answers === null) {
    clearDraft(memberId, questionnaireKey);
    return null;
  }

  const byId = new Map(def.questions.map((q) => [q.id, q]));
  const answers: Record<string, number> = {};
  for (const [qid, value] of Object.entries(d.answers)) {
    const q = byId.get(qid);
    if (!q || typeof value !== "number" || !Number.isInteger(value)) continue;
    if (q.input === "count") {
      if (value >= q.count_min && value <= q.count_max) answers[qid] = value;
    } else if (q.options.some((o) => o.value === value)) {
      answers[qid] = value;
    }
  }
  if (Object.keys(answers).length === 0) {
    clearDraft(memberId, questionnaireKey);
    return null;
  }
  return {
    answers,
    countRaw: typeof d.countRaw === "object" && d.countRaw ? (d.countRaw as Record<string, string>) : {},
    takenOn: typeof d.takenOn === "string" ? d.takenOn : "",
    notes: typeof d.notes === "string" ? d.notes : "",
  };
}
