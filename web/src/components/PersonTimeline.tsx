import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Bandage,
  CalendarClock,
  FileText,
  FlaskConical,
  HeartPulse,
  type LucideIcon,
  Pill,
  Stethoscope,
  Zap,
} from "lucide-react";
import { useMemo, useState } from "react";
import { PollReadError } from "@/components/PollReadError";
import { DicomSeriesViewer } from "@/components/DicomSeriesViewer";
import { DocumentViewer } from "@/components/DocumentViewer";
import { EventDetailDialog } from "@/components/EventDetailDialog";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { Dot, IconTile, SectionCard, type Tone } from "@/components/ui/section";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import {
  type EpisodeItem,
  episodeDay,
  episodeDuration,
  episodeKindLabel,
} from "@/lib/episodes";
import { useFeatureFlags, useFeatureFlagState } from "@/lib/featureFlags";
import { allKnown, readState, sectionReadError } from "@/lib/readState";
import { isReminderEvent } from "@/lib/schedule";
import { RECORD_COPY, recordDateGroup, recordDateLabel, recordStatus, recordVocabulary, type RecordDateGroup } from "@/lib/records";
import { cn, formatDate, listOf } from "@/lib/utils";
import type {
  CalendarEvent,
  DocumentCollection,
  DocumentMeta,
  MedicalRecord,
} from "@/lib/types";

type Cat =
  | "diagnosis"
  | "medication"
  | "allergy"
  | "incident"
  | "episode"
  | "test"
  | "appointment"
  | "document"
  | "other";

// What a timeline item links to, with the source object for the viewer/dialog.
type Ref =
  | { type: "record"; record: MedicalRecord }
  | { type: "event"; event: CalendarEvent }
  | { type: "lab" }
  | { type: "episode"; episode: EpisodeItem }
  | { type: "document"; doc: DocumentMeta }
  | { type: "collection"; collection: DocumentCollection };

interface CatMeta {
  key: Cat;
  label: string; // plural — filter chip
  category: string; // singular — meta line
  tone: Tone;
  Icon: LucideIcon;
}

const CATS: CatMeta[] = [
  { key: "diagnosis", label: "Diagnoses", category: "Condition", tone: "clay", Icon: HeartPulse },
  { key: "medication", label: "Medications", category: "Medication", tone: "plum", Icon: Pill },
  { key: "allergy", label: "Allergies", category: "Allergy", tone: "ochre", Icon: AlertTriangle },
  { key: "incident", label: "Incidents", category: "Incident", tone: "clay", Icon: Bandage },
  { key: "episode", label: "Episodes", category: "Episode", tone: "sage", Icon: Zap },
  { key: "test", label: "Tests", category: "Test", tone: "steel", Icon: FlaskConical },
  { key: "appointment", label: "Appointments", category: "Appointment", tone: "teal", Icon: Stethoscope },
  { key: "document", label: "Documents", category: "Document", tone: "muted", Icon: FileText },
  { key: "other", label: "Other", category: "Other", tone: "muted", Icon: CalendarClock },
];
const CAT = Object.fromEntries(CATS.map((c) => [c.key, c])) as Record<Cat, CatMeta>;

// Category colour for the meta line's "· Category" word (matches the icon tile tone).
const TONE_TEXT: Record<Tone, string> = {
  teal: "text-primary",
  sage: "text-sage",
  clay: "text-clay",
  ochre: "text-ochre",
  plum: "text-plum",
  steel: "text-steel",
  muted: "text-muted-foreground",
};

interface Item {
  id: string;
  date: string; // YYYY-MM-DD grouping/sort key ("" for a year-only or undated record)
  displayDate?: string; // original instant when an upload date supplies the visible date
  approx?: boolean; // date is a best guess ("~")
  /** A record known only to its year, or undated: listed apart, never given a day. */
  dateGroup?: RecordDateGroup;
  cat: Cat;
  /** The meta-line word, when the category's own word would mislead (a note is not "Other"). */
  category?: string;
  title: string;
  outcome?: string; // event resolution (Completed/Cancelled/Missed)
  ref: Ref;
}

function recordCat(t: string): Cat {
  if (t === "condition") return "diagnosis";
  if (t === "medication") return "medication";
  if (t === "allergy" || t === "intolerance") return "allergy";
  if (t === "incident") return "incident";
  return "other";
}

// A calendar event's timeline category by its type. Reminder events are filtered out
// before this (see the events loop); tests/screenings group with tests, the rest are
// clinical appointments.
function eventCat(t: string): Cat {
  if (t === "test" || t === "screening") return "test";
  return "appointment";
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

export function PersonTimeline({
  familyId,
  memberId,
  memberName,
  horizontal = false,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  /** Lay the timeline out as a single horizontally-scrolling strip of cards (profile page)
   *  instead of the vertical year-grouped spine (the dedicated Medical history page). */
  horizontal?: boolean;
}) {
  const formatContext = useFormatPreferences();
  const [active, setActive] = useState<Set<Cat>>(new Set(CATS.map((c) => c.key)));
  const [selRecord, setSelRecord] = useState<MedicalRecord | null>(null);
  const [selEvent, setSelEvent] = useState<CalendarEvent | null>(null);
  // The in-app DICOM series viewer is gateable (plan-tiered on hosted).
  const flag = useFeatureFlags();
  const { status } = useFeatureFlagState();

  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, memberId],
    queryFn: ({ signal }) => api.listRecords(familyId, { member_id: memberId }, signal),
    enabled: !!familyId && !!memberId,
  });
  const events = useQuery({
    // A lifetime timeline: pass a far-past start so historical events (older than the events
    // endpoint's default recent window) are included, not just the last year.
    queryKey: ["events", familyId, memberId, "timeline"],
    queryFn: () => api.listEvents(familyId, { member_id: memberId, start: "1900-01-01" }),
    enabled: !!familyId && !!memberId,
  });
  const labs = useFeatureQuery(["labs"], {
    queryKey: ["lab-panels", familyId, memberId],
    queryFn: ({ signal }) => historyWindow((page) => api.listLabPanels(familyId, memberId, page), signal),
    select: (history) => history.items,
    enabled: !!familyId && !!memberId,
  });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, memberId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId, { member_id: memberId, ungrouped: true }, signal),
    enabled: !!familyId && !!memberId,
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId, memberId],
    queryFn: ({ signal }) => api.listCollections(familyId, { member_id: memberId }, signal),
    enabled: !!familyId && !!memberId,
  });
  // Symptom/illness episodes (a week of flu, a migraine) are dated history too — gated by
  // the same "episodes" flag as the nav entry, so a disabled feature isn't even fetched.
  const episodes = useQuery({
    queryKey: ["episodes", familyId, memberId],
    queryFn: ({ signal }) => historyWindow((page) => api.listEpisodes(familyId, { member_id: memberId }, page), signal),
    select: (history) => history.items,
    enabled: !!familyId && !!memberId && flag("episodes"),
  });

  // A failed or unresolved source prevents an empty-history claim. A resolved-disabled
  // source is excluded: it never fetches, so it cannot keep the timeline "Checking".
  // Twins: Android/iOS MedicalHistoryScreen source accounting; viewer Timeline has no live reads.
  const include = (key: string) => status !== "resolved" || flag(key);
  const sources = [
    { query: records, name: "records" },
    { query: events, name: "appointments" },
    ...(include("labs") ? [{ query: labs, name: "test results" }] : []),
    ...(include("documents") ? [{ query: documents, name: "documents" }, { query: collections, name: "scan studies" }] : []),
    ...(include("episodes") ? [{ query: episodes, name: "episodes" }] : []),
  ];
  const reads = sources.map((s) => readState<unknown>(s.query));
  const settled = allKnown(...reads);
  const failed = sources.filter((_, i) => reads[i].state === "unavailable");
  const failedNames = failed.map((s) => s.name);
  const failedList = listOf(failedNames);

  const items = useMemo<Item[]>(() => {
    const out: Item[] = [];
    // TWIN: viewer components/Timeline.tsx. Sort/group by the same account day as the label.
    const displayDay = (value: string) => formatDate(value,
      { year: "numeric", month: "2-digit", day: "2-digit" }, { ...formatContext, dateOrder: "ymd" });
    for (const r of records.data ?? []) {
      const group = recordDateGroup(r);
      const cat = recordCat(r.record_type);
      out.push({
        id: `r${r.id}`,
        date: group.kind === "day" ? group.date : "",
        approx: r.occurred_on_approximate,
        dateGroup: group.kind === "day" ? undefined : group,
        cat,
        // Notes, procedures, visits… read as themselves, never "Other".
        category: cat === "other" ? recordVocabulary(r.record_type).statusFallback : undefined,
        outcome: r.record_type === "procedure" && recordStatus(r) !== "Procedure" ? recordStatus(r) : undefined,
        title: r.title,
        ref: { type: "record", record: r },
      });
    }
    for (const e of events.data ?? []) {
      // Recurring self-log nudges (supplement doses, measurement/sleep/cycle/check-in/
      // assessment reminders — e.g. "Take Vitamin C") are a living schedule, not medical
      // history — they belong in the Reminders tab, never the history timeline.
      if (isReminderEvent(e.event_type)) continue;
      out.push({
        id: `e${e.id}`,
        date: e.scheduled_for,
        cat: eventCat(e.event_type),
        title: e.title,
        outcome: e.status && e.status !== "scheduled" ? cap(e.status) : undefined,
        ref: { type: "event", event: e },
      });
    }
    for (const p of labs.data ?? []) {
      out.push({
        id: `l${p.id}`,
        date: p.collected_on,
        cat: "test",
        title: p.panel_name,
        ref: { type: "lab" },
      });
    }
    for (const d of documents.data ?? []) {
      out.push({
        id: `d${d.id}`,
        date: displayDay(d.document_date ?? d.created_at),
        displayDate: d.document_date ?? d.created_at,
        cat: "document",
        title: d.display_name ?? d.filename,
        ref: { type: "document", doc: d },
      });
    }
    // A scan study counts as one timeline entry, not one per slice.
    for (const c of collections.data ?? []) {
      out.push({
        id: `c${c.id}`,
        date: displayDay(c.collection_date ?? c.created_at),
        displayDate: c.collection_date ?? c.created_at,
        cat: "document",
        title: c.name,
        ref: { type: "collection", collection: c },
      });
    }
    for (const e of episodes.data ?? []) {
      out.push({
        id: `p${e.id}`,
        date: episodeDay(e),
        cat: "episode",
        title: episodeKindLabel(e.kind),
        outcome: episodeDuration(e),
        ref: { type: "episode", episode: e },
      });
    }
    // Newest first; a stable sort keeps the input order of entries that tie (year-only/undated).
    return out.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
  }, [records.data, events.data, labs.data, documents.data, collections.data, episodes.data, formatContext]);

  const present = new Set(items.map((i) => i.cat));
  const shown = items.filter((i) => active.has(i.cat));
  const toggle = (c: Cat) =>
    setActive((prev) => {
      const next = new Set(prev);
      if (next.has(c)) next.delete(c);
      else next.add(c);
      return next;
    });

  // Group the (newest-first) entries by calendar year, preserving order so years
  // descend and entries within a year stay newest-first. A record known only to its year is a
  // labelled sibling list inside that year (input order, no day invented, no claim about how it
  // sits among the year's dated entries); undated records are their own "Date unknown" group.
  const { years, unknown } = useMemo(() => {
    const map = new Map<string, { dated: Item[]; yearOnly: Item[] }>();
    const undated: Item[] = [];
    const bucket = (y: string) => {
      let found = map.get(y);
      if (!found) map.set(y, (found = { dated: [], yearOnly: [] }));
      return found;
    };
    for (const i of shown) {
      if (!i.dateGroup) bucket(i.date.slice(0, 4)).dated.push(i);
      else if (i.dateGroup.kind === "year") bucket(String(i.dateGroup.year).padStart(4, "0")).yearOnly.push(i);
      else undated.push(i);
    }
    const sorted = Array.from(map.entries()).sort(([a], [b]) => (a < b ? 1 : a > b ? -1 : 0));
    return { years: sorted, unknown: undated };
  }, [shown]);
  // The strip shows the same order: each year's dated entries, then its year-only ones; undated last.
  const ordered = useMemo(
    () => [...years.flatMap(([, g]) => [...g.dated, ...g.yearOnly]), ...unknown],
    [years, unknown],
  );

  // The clickable text of one entry (title + colored "date · Category" meta line);
  // wrapped by its viewer/dialog trigger below.
  const entryText = (i: Item) => {
    const meta = CAT[i.cat];
    return (
      <>
        <p className="truncate text-[14.5px] font-semibold" title={i.title}>
          {i.title}
        </p>
        <p className="mt-0.5 truncate text-[11.5px] font-medium text-muted-foreground">
          {i.dateGroup && i.ref.type === "record"
            ? recordDateLabel(i.ref.record)
            : <>{i.approx ? "~" : ""}{formatDate(i.displayDate ?? i.date, { year: "numeric", month: "short", day: "numeric" })}</>}
          {" "}·{" "}
          <span className={TONE_TEXT[meta.tone]}>{i.category ?? meta.category}</span>
          {i.outcome ? ` · ${i.outcome}` : ""}
        </p>
      </>
    );
  };

  // Each item links to its resource: records/events open a detail dialog,
  // documents/collections open their viewer, labs jump to the Lab results card.
  const textCls = "block w-full rounded-md text-left transition-colors hover:opacity-80";
  const renderEntry = (i: Item) => {
    const ref = i.ref;
    if (ref.type === "record")
      return (
        <button type="button" className={textCls} onClick={() => setSelRecord(ref.record)}>
          {entryText(i)}
        </button>
      );
    if (ref.type === "event")
      return (
        <button type="button" className={textCls} onClick={() => setSelEvent(ref.event)}>
          {entryText(i)}
        </button>
      );
    if (ref.type === "document")
      return (
        <DocumentViewer
          familyId={familyId}
          doc={ref.doc}
          trigger={
            <button type="button" className={textCls}>
              {entryText(i)}
            </button>
          }
        />
      );
    // No episode detail dialog — the entry opens the member's Episodes diary.
    if (ref.type === "episode")
      return (
        <Link to={`/episodes/${ref.episode.member_id}`} className={textCls}>
          {entryText(i)}
        </Link>
      );
    if (ref.type === "collection")
      return flag("imaging_viewer") ? (
        <DicomSeriesViewer
          familyId={familyId}
          collectionId={ref.collection.id}
          name={ref.collection.name}
          trigger={
            <button type="button" className={textCls}>
              {entryText(i)}
            </button>
          }
        />
      ) : (
        // Viewer gated — the entry opens the collection page instead.
        <Link to={`/collections/${ref.collection.id}`} className={textCls}>
          {entryText(i)}
        </Link>
      );
    return (
      <button
        type="button"
        className={textCls}
        onClick={() =>
          document
            .getElementById("person-lab-results")
            ?.scrollIntoView({ behavior: "smooth", block: "center" })
        }
      >
        {entryText(i)}
      </button>
    );
  };

  // One year's (or one group's) entries on the vertical spine.
  const spine = (entries: Item[]) => (
    <div className="relative pl-[34px]">
      <span className="absolute bottom-1.5 left-[11px] top-1.5 w-0.5 bg-border" />
      {entries.map((i) => {
        const meta = CAT[i.cat];
        return (
          <div key={i.id} className="relative pb-[18px]">
            <IconTile
              tone={meta.tone}
              size={24}
              className="absolute -left-[34px] top-0 z-10 rounded-full ring-[3px] ring-card [&_svg]:!size-[14px]"
            >
              <meta.Icon />
            </IconTile>
            {renderEntry(i)}
          </div>
        );
      })}
    </div>
  );

  return (
    <>
      <SectionCard label={horizontal ? "Timeline" : undefined}>
        {failed.length > 0 && (
          // Above whatever did load, so a partial timeline says which parts it is missing.
          <div className="mb-4">
            <PollReadError
              message={sectionReadError(`this person's ${failedList}`)}
              onRetry={() => failed.forEach((s) => void s.query.refetch())}
              checking={false}
            />
          </div>
        )}
        {items.length === 0 ? (
          settled.state === "known" ? (
            <p className="py-4 text-center text-sm text-muted-foreground">
              Nothing dated yet. Records, tests, appointments, episodes, and documents with a date
              appear here.
            </p>
          ) : settled.state === "pending" ? (
            <p className="py-4 text-center text-sm text-muted-foreground">
              Checking this person&apos;s history…
            </p>
          ) : null // the notice above already says what is missing
        ) : (
          <>
            <div className="mb-5 flex flex-wrap gap-1.5">
              {CATS.filter((c) => present.has(c.key)).map((c) => {
                const on = active.has(c.key);
                return (
                  <button
                    key={c.key}
                    type="button"
                    onClick={() => toggle(c.key)}
                    aria-pressed={on}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors",
                      on ? "bg-accent text-accent-foreground" : "text-muted-foreground opacity-70",
                    )}
                  >
                    <Dot tone={c.tone} /> {c.label}
                  </button>
                );
              })}
            </div>

            {shown.length === 0 ? (
              <p className="py-4 text-center text-sm text-muted-foreground">
                All filters disabled — tap a category above to show the timeline.
              </p>
            ) : horizontal ? (
              // Profile page: one horizontally-scrolling strip of entry cards (newest first).
              <div className="-mx-1 flex gap-3 overflow-x-auto px-1 pb-2">
                {ordered.map((i) => {
                  const meta = CAT[i.cat];
                  return (
                    <div
                      key={i.id}
                      className="flex w-[210px] shrink-0 flex-col gap-2 rounded-lg border bg-card p-3"
                    >
                      <IconTile
                        tone={meta.tone}
                        size={28}
                        className="rounded-full [&_svg]:!size-[15px]"
                      >
                        <meta.Icon />
                      </IconTile>
                      {renderEntry(i)}
                    </div>
                  );
                })}
              </div>
            ) : (
              // Year-grouped spine. Each year is a <section> whose header is sticky at the
              // top of the viewport (below the h-16 AppShell header), so the year label
              // stays visible while its entries scroll past it — makes the timeline
              // scannable by year instead of the years disappearing inline.
              <div className="space-y-4">
                {years.map(([year, group]) => (
                  <section key={year} aria-label={`Entries from ${year}`}>
                    <div className="sticky top-16 z-10 -mx-1 mb-3 border-b border-border/60 bg-card/95 px-1 py-2 backdrop-blur">
                      <h3 className="font-serif text-lg font-semibold tracking-tight text-foreground">
                        {year}
                      </h3>
                    </div>
                    {group.dated.length > 0 && spine(group.dated)}
                    {group.yearOnly.length > 0 && (
                      <div aria-label={`${RECORD_COPY.precisionYear}: ${year}`} role="group">
                        <p className="mb-2 text-[11.5px] font-semibold text-muted-foreground">{RECORD_COPY.precisionYear}</p>
                        {spine(group.yearOnly)}
                      </div>
                    )}
                  </section>
                ))}
                {unknown.length > 0 && (
                  <section aria-label={RECORD_COPY.yearGroupUnknown}>
                    <div className="sticky top-16 z-10 -mx-1 mb-3 border-b border-border/60 bg-card/95 px-1 py-2 backdrop-blur">
                      <h3 className="font-serif text-lg font-semibold tracking-tight text-foreground">
                        {RECORD_COPY.yearGroupUnknown}
                      </h3>
                    </div>
                    {spine(unknown)}
                  </section>
                )}
              </div>
            )}
          </>
        )}
      </SectionCard>

      <RecordDetailDialog
        familyId={familyId}
        record={selRecord}
        onOpenChange={(o) => !o && setSelRecord(null)}
      />
      <EventDetailDialog
        familyId={familyId}
        event={selEvent}
        memberName={memberName}
        onOpenChange={(o) => !o && setSelEvent(null)}
      />
    </>
  );
}
