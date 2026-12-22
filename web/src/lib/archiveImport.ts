/**
 * What an archive import left out as impossible, or null when nothing was: dates (a future
 * birth, a death before birth) and relationships that contradict the family tree.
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
  return parts.length ? `Left out ${parts.join(" and ")}.` : null;
}
