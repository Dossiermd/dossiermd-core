// Civil-date keyboard twin: Android ui/DateGrid.kt ↔ iOS UI/DateGrid.swift.
// Viewer imports this implementation; never resolve a civil date through a timezone.
export type DateGridLayout = "month" | "heatmap";
export const DATE_GRID_KEYS = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"];

export function dateGridFallback(date: string, start: string, end: string): string {
  return date < start ? start : date > end ? end : date;
}

export function dateGridMove(date: string, key: string, layout: DateGridLayout, visibleStart: string, visibleEnd: string, weekStartsOn: number): string {
  const d = new Date(`${date}T12:00:00Z`);
  const iso = () => d.toISOString().slice(0, 10);
  if (key === "PageUp" || key === "PageDown") {
    const day = d.getUTCDate();
    d.setUTCDate(1);
    d.setUTCMonth(d.getUTCMonth() + (key === "PageUp" ? -1 : 1));
    const last = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate();
    d.setUTCDate(Math.min(day, last));
    // A month-page destination is inside its own 42-date grid, not the old month's bounds.
    return layout === "month" ? iso() : dateGridFallback(iso(), visibleStart, visibleEnd);
  }
  const weekday = (d.getUTCDay() - weekStartsOn + 7) % 7;
  const steps: Record<string, number> = {
    ArrowLeft: layout === "month" ? -1 : -7,
    ArrowRight: layout === "month" ? 1 : 7,
    ArrowUp: layout === "month" ? -7 : -1,
    ArrowDown: layout === "month" ? 7 : 1,
    Home: -weekday, End: 6 - weekday,
  };
  d.setUTCDate(d.getUTCDate() + (steps[key] ?? 0));
  return dateGridFallback(iso(), visibleStart, visibleEnd);
}
