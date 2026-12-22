// Which readings make up a day's total of a cumulative metric (steps, calories, …).
//
// A phone and a cloud wearable both report the same walk, so adding every reading counts it
// twice (ADR-0076). For one person, series and day the total takes ONE automatic source: a
// cloud connection that reported the day (several: the first label alphabetically), else the
// phone's merged total (`health_app` with no writer named), else every other automatic reading
// added up. Readings a person entered themselves are always added on top. Only day TOTALS leave
// readings out: counts, latest values and lists still see every one.
//
// TWIN: app/services/day_total_sources.py ↔ Android ui/DayTotals.kt ↔ iOS UI/DayTotals.swift,
// all on tests/fixtures/day_total_sources_v1.json. The offline viewer imports this file.

export interface Sourced {
  source?: string | null;
  source_app?: string | null;
}

/** The label each cloud connector stamps as `source_app`. */
export const CLOUD_LABELS: readonly string[] = ["Dexcom", "Fitbit", "Oura", "Polar", "Strava", "Withings"];
export const TYPED_SOURCES: readonly string[] = ["assistant", "home_test", "manual", "voice"];

/** The automatic source a reading belongs to, best first in string order; null = typed in. */
function rank({ source, source_app }: Sourced): string | null {
  if (source != null && TYPED_SOURCES.includes(source)) return null;
  if (source === "device" && source_app != null && CLOUD_LABELS.includes(source_app)) return `0${source_app}`;
  if (source === "health_app" && !source_app) return "1";
  return "2";
}

/** The readings that make up each day's total, in their given order. Pass one series' readings,
 *  only those with a usable value; `dayOf` names the day. */
export function countedInDayTotal<T extends Sourced>(readings: readonly T[], dayOf: (reading: T) => string): T[] {
  const best = new Map<string, string>();
  const ranked = readings.map((reading) => ({ reading, day: dayOf(reading), rank: rank(reading) }));
  for (const { day, rank } of ranked) {
    const current = best.get(day);
    if (rank !== null && (current === undefined || rank < current)) best.set(day, rank);
  }
  return ranked.filter(({ day, rank }) => rank === null || rank === best.get(day)).map(({ reading }) => reading);
}
