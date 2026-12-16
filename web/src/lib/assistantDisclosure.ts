// The plain-words disclosure that the assistant's answers are machine-generated.
// TWIN, byte-identical: Android ui/AssistantScreen.kt `AI_ANSWER_DISCLOSURE` /
// `showsAiDisclosure` ↔ iOS Screens/AssistantScreen.swift `AI_ANSWER_DISCLOSURE` /
// `showsAiDisclosure`. Pinned by AssistantPage.test.tsx ↔ AssistantDisclosureTest.kt.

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
