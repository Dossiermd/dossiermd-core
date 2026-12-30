// Who writes the assistant's answers, in plain words, the questions it suggests, and which
// sources to list under an answer.
// TWIN, byte-identical copy and the same names: Android ui/AssistantScreen.kt ↔ iOS
// Screens/AssistantScreen.swift. Pinned by AssistantPage.test.tsx ↔ AssistantDisclosureTest.kt ↔
// AssistantDisclosureTests.swift.

export const AI_ANSWER_DISCLOSURE =
  "Answers are written by an AI model and can be wrong. Check anything important against your records or with a clinician.";

/** Shown only while a generative chat provider is answering: never in extractive (excerpt-only)
 *  mode, never while the AI service is unreachable (answers then fall back to excerpts), and not
 *  before the status has been read. */
export function showsAiDisclosure(
  status: { reachable: boolean; chat_provider: string } | null | undefined,
): boolean {
  return !!status && status.reachable && status.chat_provider !== "" && status.chat_provider !== "extractive";
}

/** Shown whenever no model writes the answers: a normal way to run, so never worded as a fault. */
export const NO_AI_MODEL_NOTE = "Answers quote your records directly. No AI model is used.";

/** The one line that says who writes the answers, or null while that isn't known. */
export function answerSourceNote(
  status: { configured: boolean; reachable: boolean; chat_provider: string } | null | undefined,
): string | null {
  if (!status) return null;
  if (showsAiDisclosure(status)) return AI_ANSWER_DISCLOSURE;
  return status.configured && !status.reachable ? null : NO_AI_MODEL_NOTE;
}

/** Each one is answered well with and without a model (server app/rag/excerpts.py). The phones
 *  offer the first four on an empty conversation. */
export const ASSISTANT_QUESTIONS: readonly string[] = [
  "Summarise my recent lab results",
  "What medications am I taking?",
  "What allergies are on record?",
  "Which vaccinations are on record?",
  "Which results were outside their reference range?",
  "What conditions are on record?",
  "What are my latest measurements?",
  "Which supplements am I taking?",
  "How have I been sleeping?",
];

/** The next questions offered after an answer: the first three not asked yet. */
export function followUpQuestions(asked: readonly string[]): string[] {
  return ASSISTANT_QUESTIONS.filter((q) => !asked.includes(q)).slice(0, 3);
}

/** The sources to list under an answer: not the ones it already shows as a heading. A document
 *  stays, because its chip opens the file. */
export function sourcesToList<T extends { kind: string; source: string }>(
  content: string,
  citations: readonly T[] | undefined,
): T[] {
  return (citations ?? []).filter((c) => c.kind === "document" || !content.includes(`**${c.source}**`));
}
