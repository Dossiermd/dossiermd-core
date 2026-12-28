import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Newborn — feeds, pumping and nappies, one card per day.
 *
 * Everything is the app's (`@/lib/newborn`: `newbornDayKey`, `newbornDaySummary`,
 * `newbornEntryLine`, `minutesSinceLastFeed`, `feedGapLabel`), so a day totals identically.
 *
 * `minutesSinceLastFeed` takes "now" as a parameter and is fed the EXPORT date here: "3 h
 * since the last feed" is only ever true for a moment, and an archive that recomputed it
 * against the reader's clock would announce a gap of years. The gap is shown per day, from
 * the last feed of that day to the end of it — the number a parent reading back actually
 * wants.
 */
import {
  feedGapLabel,
  minutesSinceLastFeed,
  newbornDayKey,
  newbornDaySummary,
  newbornEntryLine,
  type NewbornLogItem,
} from "@/lib/newborn";
import { dayStartMs } from "@/lib/timeRange";
import { addDaysIso, formatDate, formatTime } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Milk } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

export function Newborn() {
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("newborn_logs", memberId);
  const days = useMemo(() => groupByDay(rows), [rows]);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Newborn"
        subtitle="Feeds, pumping and nappies as they were logged — one card per day, newest first."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Milk />}
          loading="Loading the log…"
          title="No newborn log in this archive"
          description="Feeds and nappies logged in the app appear here with each day's totals."
        />
      ) : (
        <div className="space-y-4">
          {days.map((day) => (
            <DayCard
              key={day.key}
              day={day}
              who={showMember ? name(day.entries[0].member_id) : null}
            />
          ))}
        </div>
      )}
    </div>
  );
}

interface Day {
  key: string;
  entries: NewbornLogItem[];
}

function DayCard({ day, who }: { day: Day; who: string | null }) {
  useFormatPreferences();
  const summary = newbornDaySummary(day.entries);
  // The end of the logged day is the honest anchor for "how long since the last feed" in a
  // snapshot — never the reader's own clock.
  const endOfDay = new Date(dayStartMs(addDaysIso(day.key, 1)) - 1000);
  const gap = lastFeedGap(day.entries, endOfDay);
  const id = `newborn-${day.key}`;
  return (
    <section aria-labelledby={id}>
      <Card className="p-4">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 id={id} className="font-semibold">
            {formatDate(day.key)}
          </h2>
          {who && <span className="text-xs text-muted-foreground">{who}</span>}
          <span className="text-sm text-muted-foreground">
            {summary.feeds} feed{summary.feeds === 1 ? "" : "s"}
            {summary.bottleMl > 0 ? ` · ${summary.bottleMl} ml bottle` : ""}
            {summary.nursingMinutes > 0 ? ` · ${summary.nursingMinutes} m nursing` : ""}
            {summary.pumpedMl > 0 ? ` · ${summary.pumpedMl} ml pumped` : ""}
            {summary.diapers > 0
              ? ` · ${summary.diapers} nappy change${summary.diapers === 1 ? "" : "s"}`
              : ""}
          </span>
        </div>
        {gap != null && (
          <p className="mt-1 text-xs text-ink-3">
            Last feed of the day started {feedGapLabel(gap)} the end of it.
          </p>
        )}
        <ul className="mt-3 space-y-1.5">
          {day.entries.map((entry) => (
            <li key={entry.id} className="flex gap-3 text-sm">
              <span className="w-14 shrink-0 tabular-nums text-muted-foreground">
                {formatTime(entry.started_at)}
              </span>
              <span className="min-w-0">
                {newbornEntryLine(entry)}
                {entry.notes && (
                  <span className="block text-xs text-muted-foreground">{entry.notes}</span>
                )}
              </span>
            </li>
          ))}
        </ul>
      </Card>
    </section>
  );
}

// --- helpers -------------------------------------------------------------------------

/** Days newest first; entries within a day oldest first, the order a parent reads them in. */
function groupByDay(rows: NewbornLogItem[]): Day[] {
  const byDay = new Map<string, NewbornLogItem[]>();
  for (const row of rows) {
    const key = newbornDayKey(row.started_at);
    const list = byDay.get(key);
    if (list) list.push(row);
    else byDay.set(key, [row]);
  }
  return [...byDay.entries()]
    .map(([key, entries]) => ({
      key,
      entries: [...entries].sort((a, b) => a.started_at.localeCompare(b.started_at)),
    }))
    .sort((a, b) => b.key.localeCompare(a.key));
}

/** Minutes from the day's last feed to the end of that day — the app's own helper, given the
 *  archive's anchor instead of `new Date()`. */
function lastFeedGap(entries: NewbornLogItem[], at: Date): number | null {
  const minutes = minutesSinceLastFeed(entries, at);
  return minutes != null && minutes >= 0 ? minutes : null;
}
