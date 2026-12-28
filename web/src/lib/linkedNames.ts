/** Stands in for the name of another family's person when it can't be read here, so a person is
 *  never a blank. `family` is absent when the server doesn't say which family it is.
 *  ↔ Android `ui/LinkedNames.kt`, iOS `Screens/LinkedNames.swift`. */
export function relativeName(name: string | null | undefined, family?: string | null): string {
  return name || `Relative from ${family || "another family"}`;
}

/** The same for one of this family's own people. */
export function ownRelativeName(name: string | null | undefined): string {
  return name || "Your relative";
}

/** Said in place of Confirm when an offered person can't be named. */
export function unreadableOfferNote(family: string): string {
  return `We can't show who this is, so you can't confirm it. Dismiss it and ask ${family} to send it again.`;
}

/** Under the picker, before an offer is sent. */
export function offerNote(family: string): string {
  return `${family} will see this person's name and birth year, and choose who it is in their family.`;
}
