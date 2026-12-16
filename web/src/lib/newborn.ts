// Shared newborn care-log helpers. TWIN: keep in lockstep with Android
// `ui/NewbornScreen.kt` (NEWBORN_KINDS + newbornKindLabel + day summary + feed gap).
// The details (side, volume, nappy type) are Tier-1 by design — day totals and the
// gap-since-last-feed are computed client-side over the decrypted list.

export interface NewbornLogItem {
  id: string;
  member_id: string;
  kind: string; // nursing | bottle | pump | diaper
  started_at: string;
  ended_at: string | null;
  side: string | null; // left | right | both
  volume_ml: number | null;
  diaper: string | null; // wet | dirty | both
  notes: string | null;
}

export const NEWBORN_KINDS: { value: string; label: string }[] = [
  { value: "nursing", label: "Nursing" },
  { value: "bottle", label: "Bottle" },
  { value: "pump", label: "Pumping" },
  { value: "diaper", label: "Nappy" },
];

const KIND_LABEL = Object.fromEntries(NEWBORN_KINDS.map((k) => [k.value, k.label]));

export function newbornKindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export const SIDE_LABEL: Record<string, string> = {
  left: "Left",
  right: "Right",
  both: "Both sides",
};

export const DIAPER_LABEL: Record<string, string> = {
  wet: "Wet",
  dirty: "Dirty",
  both: "Wet + dirty",
};

/** Local YYYY-MM-DD key for a timestamp — day grouping follows the DEVICE day,
 *  matching how a parent thinks about "today's feeds". */
export function newbornDayKey(iso: string): string {
  const d = new Date(iso);
  const m = `${d.getMonth() + 1}`.padStart(2, "0");
  const day = `${d.getDate()}`.padStart(2, "0");
  return `${d.getFullYear()}-${m}-${day}`;
}

/** One line per entry, e.g. "Nursing · Left · 25 m" / "Bottle · 90 ml" / "Nappy · Wet". */
export function newbornEntryLine(e: NewbornLogItem): string {
  const parts: string[] = [newbornKindLabel(e.kind)];
  if (e.side) parts.push(SIDE_LABEL[e.side] ?? e.side);
  if (e.volume_ml != null) parts.push(`${Math.round(e.volume_ml)} ml`);
  if (e.diaper) parts.push(DIAPER_LABEL[e.diaper] ?? e.diaper);
  if (e.ended_at) {
    const mins = Math.round(
      (new Date(e.ended_at).getTime() - new Date(e.started_at).getTime()) / 60_000,
    );
    if (mins > 0) parts.push(`${mins} m`);
  } else if (e.kind === "nursing" || e.kind === "pump") {
    parts.push("running");
  }
  return parts.join(" · ");
}

export interface NewbornDaySummary {
  feeds: number; // nursing + bottle entries
  bottleMl: number; // total bottle volume
  pumpedMl: number; // total pumped volume
  nursingMinutes: number; // total completed nursing time
  diapers: number;
}

/** Totals for the entries of ONE day (caller pre-filters by newbornDayKey). */
export function newbornDaySummary(entries: NewbornLogItem[]): NewbornDaySummary {
  const summary: NewbornDaySummary = {
    feeds: 0,
    bottleMl: 0,
    pumpedMl: 0,
    nursingMinutes: 0,
    diapers: 0,
  };
  for (const e of entries) {
    if (e.kind === "nursing" || e.kind === "bottle") summary.feeds += 1;
    if (e.kind === "bottle" && e.volume_ml != null) summary.bottleMl += e.volume_ml;
    if (e.kind === "pump" && e.volume_ml != null) summary.pumpedMl += e.volume_ml;
    if (e.kind === "nursing" && e.ended_at) {
      const mins = (new Date(e.ended_at).getTime() - new Date(e.started_at).getTime()) / 60_000;
      if (mins > 0) summary.nursingMinutes += mins;
    }
    if (e.kind === "diaper") summary.diapers += 1;
  }
  summary.nursingMinutes = Math.round(summary.nursingMinutes);
  summary.bottleMl = Math.round(summary.bottleMl);
  summary.pumpedMl = Math.round(summary.pumpedMl);
  return summary;
}

/** Minutes since the last FEED (nursing/bottle) started, or null with no feeds yet.
 *  The anchor is the feed START — "fed every 3 hours" counts from the start of a feed. */
export function minutesSinceLastFeed(entries: NewbornLogItem[], now: Date): number | null {
  let latest: number | null = null;
  for (const e of entries) {
    if (e.kind !== "nursing" && e.kind !== "bottle") continue;
    const t = new Date(e.started_at).getTime();
    if (t <= now.getTime() && (latest === null || t > latest)) latest = t;
  }
  if (latest === null) return null;
  return Math.floor((now.getTime() - latest) / 60_000);
}

/** "2 h 15 m ago" formatting for the feed-gap headline. */
export function feedGapLabel(minutes: number): string {
  if (minutes < 60) return `${minutes} m ago`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} m ago` : `${h} h ago`;
}
