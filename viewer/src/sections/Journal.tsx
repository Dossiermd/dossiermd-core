import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Journal — the diary, in the reader's own words.
 *
 * The mood scale, its colour ramp and the "what affects your mood" statistics are the app's
 * (`@/lib/journal`), imported so the archive tells the same story the app did. Entries render
 * as `whitespace-pre-wrap` PLAIN TEXT: a journal is what someone wrote, not markup, and the
 * viewer's build firewall forbids the markdown/sanitiser packages anyway — the right answer
 * either way.
 *
 * `streakDays` is the one app helper this page does NOT use. It counts back from TODAY, and
 * "your current streak" of an archive exported two years ago is zero — a number that says
 * nothing true. The longest run IN THE ARCHIVE is the honest offline statistic, computed from
 * the same `addDaysIso` walk (re-exported by `@/lib/journal`), and labelled as such.
 *
 * The insight math is min-n guarded in the library itself (`moodInsights`, minN = 3 rated days
 * on both sides) — the guard is the point: a two-day pattern is not a pattern.
 */
import { StatCard } from "@/components/StatCard";
import {
  addDaysIso,
  averageMood,
  moodColor,
  moodEmoji,
  moodInsights,
  moodLabel,
  unreadableNote,
  type EntryFactors,
} from "@/lib/journal";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { NotebookPen } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type JournalRow = DatasetRows["journal_entries"];
type RecordRow = DatasetRows["records"];

export function Journal() {
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("journal_entries", memberId);
  // Linked conditions are a FACTOR kind, so the insight table can say "on days you mentioned
  // your asthma" rather than printing a record id.
  const { rows: records } = useMemberRows("records", memberId);

  const entries = useMemo(
    () => [...rows].sort((a, b) => b.entry_date.localeCompare(a.entry_date)),
    [rows],
  );
  const average = useMemo(() => averageMood(entries.map((e) => e.mood)), [entries]);
  const longest = useMemo(() => longestRun(entries.map((e) => e.entry_date)), [entries]);
  const insights = useMemo(() => moodInsights(toFactors(entries, records)), [entries, records]);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Journal"
        subtitle="Everything written in the app, newest first. Nothing here has ever been shared, reported or indexed."
      />
      {entries.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<NotebookPen />}
          loading="Loading entries…"
          title="No journal entries in this archive"
          description="Entries written in the app appear here in full, exactly as they were typed."
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="journal-summary">
            <h2 id="journal-summary" className="sr-only">
              Journal at a glance
            </h2>
            <div className="grid grid-cols-3 gap-3">
              <StatCard label="Entries" value={String(entries.length)} />
              <StatCard
                label="Average mood"
                value={average != null ? `${average.toFixed(1)}/5` : "—"}
              />
              <StatCard label="Longest run" value={`${longest} day${longest === 1 ? "" : "s"}`} />
            </div>
          </section>

          {insights.length > 0 && (
            <section aria-labelledby="journal-insights">
              <h2
                id="journal-insights"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                What went with a better or worse day
              </h2>
              <div className="mt-3">
                <Table>
                  <THead>
                    <TR>
                      <TH>Factor</TH>
                      <TH align="right">Days</TH>
                      <TH align="right">Mood with</TH>
                      <TH align="right">Without</TH>
                      <TH align="right">Difference</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {insights.map((impact) => (
                      <TR key={impact.key}>
                        <TD>{impact.label}</TD>
                        <TD align="right" className="tabular-nums">
                          {impact.daysWith}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {impact.avgWith.toFixed(1)}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {impact.avgWithout.toFixed(1)}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {impact.delta > 0 ? "+" : ""}
                          {impact.delta.toFixed(1)}
                        </TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </div>
              <p className="mt-2 text-xs text-ink-3">
                A plain comparison of the days that mention a thing against the days that
                don&rsquo;t — shown only where there are enough of both. It is not a cause.
              </p>
            </section>
          )}

          <section aria-labelledby="journal-entries">
            <h2
              id="journal-entries"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Entries
            </h2>
            <div className="mt-3 space-y-3">
              {entries.map((entry) => (
                <Entry
                  key={entry.id}
                  entry={entry}
                  who={showMember ? name(entry.member_id) : null}
                  records={records}
                />
              ))}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

function Entry({
  entry,
  who,
  records,
}: {
  entry: JournalRow;
  who: string | null;
  records: RecordRow[];
}) {
  useFormatPreferences();
  const emoji = moodEmoji(entry.mood);
  const label = moodLabel(entry.mood);
  const colour = moodColor(entry.mood);
  const linked = (entry.record_ids ?? [])
    .map((id) => records.find((r) => r.id === id)?.title)
    .filter((title): title is string => !!title);
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        {/* The swatch repeats the mood the words already give, so it is decorative. */}
        {colour && (
          <span
            aria-hidden
            className="size-2.5 shrink-0 rounded-full"
            style={{ backgroundColor: colour }}
          />
        )}
        <span className="font-semibold">{formatDate(entry.entry_date)}</span>
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
        {label && (
          <span className="text-sm text-muted-foreground">
            {/* The emoji is announced by the label beside it, never on its own. */}
            <span aria-hidden>{emoji} </span>
            {label}
          </span>
        )}
      </div>
      {entry.unreadable ? (
        <p className="mt-2 text-xs italic text-muted-foreground">{unreadableNote(entry)}</p>
      ) : entry.text ? (
        <p className="mt-2 whitespace-pre-wrap text-sm">{entry.text}</p>
      ) : entry.encrypted_text ? (
        <p className="mt-2 text-xs italic text-muted-foreground">
          Personal diary prose is sealed with the author&rsquo;s journal key; only their devices can open it.
        </p>
      ) : null}
      {(entry.tags ?? []).length > 0 && (
        <p className="mt-2 text-xs text-ink-3">{(entry.tags ?? []).join(" · ")}</p>
      )}
      {linked.length > 0 && (
        <p className="mt-1 text-xs text-ink-3">About: {linked.join(", ")}</p>
      )}
    </Card>
  );
}

// --- helpers -------------------------------------------------------------------------

/** Each rated day reduced to the factors it carries — free tags plus the conditions it
 *  links to, resolved to their titles here (the library takes labels, not ids). */
function toFactors(entries: JournalRow[], records: RecordRow[]): EntryFactors[] {
  const titles = new Map(records.map((r) => [r.id, r.title]));
  return entries.map((entry) => ({
    mood: entry.mood ?? null,
    factors: [
      ...(entry.tags ?? []).map((tag) => ({ key: `tag:${tag}`, label: tag, kind: "tag" as const })),
      ...(entry.record_ids ?? [])
        .filter((id) => titles.has(id))
        .map((id) => ({
          key: `condition:${id}`,
          label: titles.get(id) as string,
          kind: "condition" as const,
        })),
    ],
  }));
}

/** The longest run of consecutive written days in the archive — the offline counterpart of
 *  the app's "current streak", which only means something while the app is live. */
function longestRun(dates: string[]): number {
  const days = new Set(dates);
  let longest = 0;
  for (const day of [...days].sort()) {
    // Count a run only from its first day, so the walk stays linear.
    if (days.has(addDaysIso(day, -1))) continue;
    let run = 0;
    let cursor = day;
    while (days.has(cursor)) {
      run += 1;
      cursor = addDaysIso(cursor, 1);
    }
    if (run > longest) longest = run;
  }
  return longest;
}
