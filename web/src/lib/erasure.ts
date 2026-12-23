// Twin: Android ui/ErasureStatus.kt ↔ iOS UI/ErasureStatus.swift — keep copy and polling in sync.
export const ERASURE_COPY = {
  deleting: "Deleting…",
  deleted: "Deleted",
  closed: "Your account is closed. Deletion finishes within minutes.",
  notReached: "Copies you downloaded, and emails already sent, aren't affected.",
  noOwnerLeft: "This family would be left without an owner. Read the warning, then confirm again.",
} as const;

/** Said before the only owner leaves a family where nobody else can become one yet. */
export function noOwnerWarning(family: string): string {
  return `${family} will have no owner once you leave, because nobody else in it can become one yet. Nobody will be able to delete it or make someone an owner. If you invited someone, ask them to confirm their email address first, then choose them as the new owner here.`;
}

export const ERASURE_POLL_MS = 3000;

// Twin: Android ui/StaysChooser.kt ↔ iOS UI/StaysChooser.swift — keep values and labels identical.
export const STAYS_OPTIONS = [
  { value: "everything", label: "Everything stays with the family" },
  { value: "placeholder", label: "Only my name stays" },
  { value: "placeholder_hereditary", label: "My name and hereditary conditions stay" },
  { value: "nothing", label: "Nothing stays — remove me completely" },
] as const;
export type Stays = (typeof STAYS_OPTIONS)[number]["value"];

export function erasureDone(status: string): boolean {
  return status === "completed";
}
