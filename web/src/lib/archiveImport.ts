/**
 * What an archive import changed, or null when nothing was: impossible dates (a future birth, a
 * death before birth) and relationships that contradict the family tree are left out, a schedule
 * can have an unknown time zone or be unreadable, and a copy's duplicate reminders stay off.
 * TWIN: Android `ui/Screens.kt` ↔ iOS `Screens/DataExportScreen.swift` `importLeftOut`.
 */
export function importLeftOut(counts: Record<string, number>): string | null {
  const dates = counts.life_dates_skipped ?? 0;
  const relationships = counts.relationships_skipped ?? 0;
  const parts: string[] = [];
  if (dates > 0) parts.push(dates === 1 ? "1 impossible date" : `${dates} impossible dates`);
  if (relationships > 0)
    parts.push(
      relationships === 1
        ? "1 relationship that contradicts the family tree"
        : `${relationships} relationships that contradict the family tree`,
    );
  const sentences = parts.length ? [`Left out ${parts.join(" and ")}.`] : [];
  const zones = counts.schedule_zones_dropped ?? 0;
  const unreadable = counts.schedules_unreadable ?? 0;
  const off = counts.duplicate_reminders_off ?? 0;
  if (zones > 0)
    sentences.push(
      zones === 1
        ? "1 medication or supplement schedule had an unknown time zone. Check its reminder times."
        : `${zones} medication or supplement schedules had an unknown time zone. Check their reminder times.`,
    );
  if (unreadable > 0)
    sentences.push(
      unreadable === 1
        ? "1 medication or supplement schedule couldn't be read. Set its times and reminders again."
        : `${unreadable} medication or supplement schedules couldn't be read. Set their times and reminders again.`,
    );
  if (off > 0)
    sentences.push(
      off === 1
        ? "Reminders are off for 1 copied medication or supplement, because this family already gets the same ones."
        : `Reminders are off for ${off} copied medications or supplements, because this family already gets the same ones.`,
    );
  return sentences.length ? sentences.join(" ") : null;
}

/** Counts in an import's result that say what was left out or changed, not what was added. */
const NOT_ITEMS = new Set([
  "life_dates_skipped",
  "relationships_skipped",
  "schedule_zones_dropped",
  "schedules_unreadable",
  "duplicate_reminders_off",
  "record_document_links_dropped",
  "meal_photos_dropped_malware",
  "record_explanations_skipped_no_file",
]);

/**
 * A finished background import in one line: how many items it added, then what it left out.
 * TWIN: Android `ui/Screens.kt` ↔ iOS `Screens/DataExportScreen.swift` `importSummary`.
 */
export function importSummary(counts: Record<string, number>): string {
  const items = Object.entries(counts).reduce((sum, [key, n]) => (NOT_ITEMS.has(key) ? sum : sum + n), 0);
  const added = `Imported ${items} ${items === 1 ? "item" : "items"}`;
  const leftOut = importLeftOut(counts);
  return leftOut ? `${added}. ${leftOut}` : added;
}
