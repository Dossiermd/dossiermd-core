import { useFeatureQuery } from "@/lib/useFeatureQuery";
import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import {
  VAULT_LOCKED_EVENT,
  isTnoCustodyActive,
  mustSealOwnJournal,
  requireClientJournalCiphertext,
} from "@/lib/vaultCustody";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { useFormatPreferences } from "@/lib/formatPreferences";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  AlarmClock,
  Moon,
  NotebookPen,
  Search,
  Sparkles,
  Stethoscope,
  TrendingDown,
  TrendingUp,
  Trash2,
  X,
} from "lucide-react";
import { useId, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { JournalVisibilityCard } from "@/components/JournalVisibilityCard";
import { PageHeader } from "@/components/PageHeader";
import { ReadSection } from "@/components/ReadSection";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, ListRow, SectionCard, Segmented } from "@/components/ui/section";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { api, ApiError, sessionEpoch, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { eventTimeLabel, eventTimezone } from "@/lib/eventActions";
import { clinicalTextError } from "@/lib/clinicalText";
import { currentRead } from "@/lib/readState";
import {
  addDaysIso,
  averageMood,
  canReadJournal,
  canSetJournalVisibility,
  draftKey,
  draftWorthRestoring,
  isJournalConflict,
  JOURNAL_CONFLICT_COPY,
  JOURNAL_UNREADABLE_COPY,
  SEALED_PROSE_NOTE,
  isJournalAuthor,
  sealedAsWritten,
  sealedProseNote,
  unreadableNote,
  type JournalDraft,
  type StoredJournalDraft,
  type EntryFactors,
  FACTOR_SUGGESTIONS,
  moodColor,
  moodEmoji,
  moodInsights,
  MOODS,
  promptForDate,
  streakDays,
} from "@/lib/journal";
import type { JournalVisibility } from "@/lib/journal";
import { useUnitRole } from "@/lib/roles";
import { useMemberRoute } from "@/lib/memberRoute";
import { eligibleAsleepMinutes, shortNightThreshold } from "@/lib/sleep";
import type { CalendarEvent, JournalEntry, MedicalRecord, SleepEntry } from "@/lib/types";
import { cn, formatDate, localDaysAgo, today } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/**
 * The page blurb. States what is actually true: private to you and
 * never in any egress — NOT "nobody can read it", because the family recovery phrase can
 * still restore a backup containing it. The bug this replaced was copy that overclaimed.
 */
const JOURNAL_BLURB =
  "Private to you — it never appears in reports, shares, or the assistant.";
const SHARED_JOURNAL_BLURB =
  "Shared with your family — it never appears in reports, shares, or the assistant.";

const HISTORY_WINDOWS: { key: string; label: string; days: number | null }[] = [
  { key: "90d", label: "3 mo", days: 90 },
  { key: "1y", label: "1 yr", days: 365 },
  { key: "all", label: "All", days: null },
];

/** Entries per request. History is paged with the `before` cursor rather than fetched whole. */
const JOURNAL_PAGE_SIZE = 200;
/**
 * "All" is a decade, not literally all time. The server 422s a span past its own
 * MAX_WINDOW_DAYS (3660, `app/services/journal.py`) because an unbounded window decrypts
 * every entry the person has ever written in one request — this used to send 1900-01-01.
 * Keep the two numbers in step.
 */
const ALL_WINDOW_DAYS = 3650;

/** Title-case a raw record_type (e.g. `lab_result` → "Lab result") for the condition chip
 *  badge — avoids a third copy of the record-type label map. */
const typeLabel = (t: string): string => {
  const s = t.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/**
 * Daily journal — a PRIVATE diary (text + mood + tags + linked conditions), one entry per
 * person per day. Entries never appear in physician reports, shares, or the assistant index,
 * and all analytics here are computed ON-DEVICE and never leave the app. The "remind me
 * daily" nudge is a recurring `journal` calendar event on the decoupled self-log model.
 * TWIN (Android `ui/JournalScreen.kt`, iOS `Screens/JournalScreen.swift`): shared logic in
 * `web/src/lib/journal.ts`.
 */
export function JournalPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id ?? "";

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/journal", selfId });
  const { canEdit } = useUnitRole();
  const activeMemberObj = useMemo(
    () => members.data?.find((m) => m.id === activeMember) ?? null,
    [members.data, activeMember],
  );
  // A journal is private to its author. Mirror the server's
  // rules here so the UI hides what the API would refuse, instead of walking into a 403.
  // The server stays authoritative — this is presentation, not enforcement.
  const mayRead = canReadJournal(activeMemberObj, user?.id, canEdit);
  const mayShare = canSetJournalVisibility(activeMemberObj, user?.id, canEdit);
  // Someone else's journal that they share: the server takes no writes from us.
  const readsOnly = Boolean(activeMemberObj?.user_id && activeMemberObj.user_id !== user?.id);

  // The person's records — used both to offer conditions to link and to resolve a linked
  // record id back to its (decrypted) title for display/filtering.
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, activeMember],
    queryFn: ({ signal }) => api.listRecords(familyId, { member_id: activeMember }, signal),
    enabled: !!familyId && !!activeMember,
  });
  const recordsById = useMemo(
    () => new Map((records.data ?? []).map((r) => [r.id, r])),
    [records.data],
  );
  const recordName = (id: string): string => recordsById.get(id)?.title ?? "Linked condition";

  // Browse window (extends how far back the "Recent entries" list reaches). Always fetch
  // ≥90 days so the streak/heatmap/insights are unaffected by this choice.
  const [historyKey, setHistoryKey] = useState("90d");
  const histStart = useMemo(() => {
    const days = HISTORY_WINDOWS.find((w) => w.key === historyKey)?.days ?? ALL_WINDOW_DAYS;
    return localDaysAgo(Math.max(days, 90));
  }, [historyKey]);

  const entries = useInfiniteQuery({
    // A prefix invalidation of ["journal", familyId, activeMember] still matches this key.
    queryKey: ["journal", familyId, activeMember, histStart],
    queryFn: ({ pageParam }) =>
      api.listJournalEntries(familyId, activeMember, {
        start: histStart,
        before: pageParam,
        limit: JOURNAL_PAGE_SIZE,
      }),
    initialPageParam: undefined as string | undefined,
    // A short page means we reached the end of the window; otherwise walk older than the
    // oldest row we hold. Keyset, not offset — entries can be added while you page.
    getNextPageParam: (last) =>
      last.length < JOURNAL_PAGE_SIZE ? undefined : last[last.length - 1]?.entry_date,
    // Don't ask for a journal we know the server refuses (private or sealed — the page shows
    // that state instead), so wait until the people list has settled. An UNKNOWN person (the
    // members read failed, a stale route id) still fetches and lets the server decide: a
    // disabled query would leave a blank editor that could save over the real entry for the day.
    enabled: !!familyId && !!activeMember && !members.isPending && (!activeMemberObj || mayRead),
  });
  const loadedEntries = useMemo(() => entries.data?.pages.flat() ?? [], [entries.data]);

  // The same window of nights, so "what affects your mood" can test a SHORT NIGHT alongside
  // the tags and conditions the person entered by hand. Everything stays on-device: sleep is
  // Tier-1 and the journal's analytics never leave the app.
  const nights = useQuery({
    queryKey: ["sleep", familyId, activeMember, "journal", histStart],
    queryFn: () => api.listSleep(familyId, activeMember, { start: histStart }),
    enabled: !!familyId && !!activeMember,
  });

  // Browse controls: free-text search + one-tap tag/condition filter, over decrypted entries.
  const [search, setSearch] = useState("");
  const [tagFilter, setTagFilter] = useState<string | null>(null);
  const [condFilter, setCondFilter] = useState<string | null>(null); // a record id
  const [expandedId, setExpandedId] = useState<string | null>(null);

  // Distinct prior tags, most-used first — reused for editor suggestions + browse-filter chips.
  const knownTags = useMemo(() => {
    const counts = new Map<string, number>();
    for (const e of loadedEntries) for (const t of e.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([t]) => t);
  }, [loadedEntries]);
  // Editor tag suggestions: the person's own tags first, then curated factors not yet used.
  const tagSuggestions = useMemo(
    () => [...new Set([...knownTags, ...FACTOR_SUGGESTIONS])],
    [knownTags],
  );

  const q = search.trim().toLowerCase();
  const visibleEntries = useMemo(
    () =>
      loadedEntries.filter((e) => {
        if (tagFilter && !e.tags.includes(tagFilter)) return false;
        if (condFilter && !e.record_ids.includes(condFilter)) return false;
        if (
          q &&
          !(
            e.text.toLowerCase().includes(q) ||
            e.tags.some((t) => t.toLowerCase().includes(q)) ||
            e.record_ids.some((id) => recordName(id).toLowerCase().includes(q))
          )
        )
          return false;
        return true;
      }),
    [loadedEntries, tagFilter, condFilter, q, recordsById],
  );

  const todayIso = today();
  const [editDate, setEditDate] = useState(todayIso);
  const [editorPending, setEditorPending] = useState(false);

  // A save is a PUT upsert that REPLACES the day's entry, and the editor only asks "replace
  // it?" when it knows the day already has one. So the day must actually have been read before
  // Save is allowed: while the entries are still loading, or for a day older than what
  // has loaded (older than the window, or than the pages fetched so far), `existing` used to be
  // null and a Save silently overwrote the stored entry. Pages are keyset-ordered newest-first,
  // so everything from the oldest loaded day up to today is known; a full window is known once
  // there is no next page.
  const oldestLoaded = loadedEntries[loadedEntries.length - 1]?.entry_date;
  const windowHasDay =
    entries.isSuccess &&
    editDate >= histStart &&
    (!entries.hasNextPage || (oldestLoaded !== undefined && editDate >= oldestLoaded));
  // A day the window does not hold is read on its own before it can be saved.
  const dayRead = useQuery({
    queryKey: ["journal", familyId, activeMember, "day", editDate],
    queryFn: () =>
      api.listJournalEntries(familyId, activeMember, { start: editDate, end: editDate, limit: 1 }),
    enabled: !!familyId && !!activeMember && entries.isSuccess && !windowHasDay,
  });
  // Our own save leaves what is loaded stale until the refresh it starts has landed: until then
  // the pages may not hold the entry just written, so a day read from them is not known yet.
  // Coming back to that day early otherwise offered a blank editor whose Save replaced it.
  const [refreshesAfterSave, setRefreshesAfterSave] = useState(0);
  const dayKnown = refreshesAfterSave === 0 && (windowHasDay || dayRead.isSuccess);
  const storedEntry = windowHasDay
    ? (loadedEntries.find((e) => e.entry_date === editDate) ?? null)
    : (dayRead.data?.[0] ?? null);

  // After saving, the editor clears to a blank compose box: we suppress reloading the
  // just-saved day back into the form until the user navigates to another day.
  const [justSavedDate, setJustSavedDate] = useState<string | null>(null);
  const editing = editDate === justSavedDate ? null : storedEntry;
  // The editor remounts per person and day, so each context rescues its own draft. Never per
  // entry: an entry arriving in a read (or another device's newer one) must not remount it and
  // take the words being typed. An unresolved save pins the mount.
  const editorContext = `${activeMember}-${editDate}`;
  const pinnedEditor = useRef(editorContext);
  if (!editorPending) pinnedEditor.current = editorContext;
  const editorMount = pinnedEditor.current;
  const selectDate = (d: string) => {
    if (editorPending) return;
    setJustSavedDate(null);
    setEditDate(d);
  };
  const rereadJournal = () => {
    setRefreshesAfterSave((n) => n + 1);
    void qc
      .invalidateQueries({ queryKey: ["journal", familyId, activeMember] })
      .finally(() => setRefreshesAfterSave((n) => n - 1));
  };
  // The entry the person is asked about: the version they saw, whatever a refetch brings meanwhile.
  const [confirmDel, setConfirmDel] = useState<JournalEntry | null>(null);
  // The day changed since: `confirmDel` is now the newer entry, shown inside the confirmation.
  const [delChanged, setDelChanged] = useState(false);

  const del = useMutation({
    mutationFn: async (entry: JournalEntry) => {
      try {
        await api.deleteJournalEntry(familyId, entry);
      } catch (err) {
        if (!isJournalConflict(err)) throw err;
        // Nothing was deleted. Show what the day holds now and ask again. When this read fails the
        // confirmation keeps the old version, so another try is refused and reads again.
        const day = entry.entry_date;
        const rows = await api
          .listJournalEntries(familyId, activeMember, { start: day, end: day, limit: 1 })
          .catch(() => null);
        const now = rows?.find((e) => e.id === entry.id);
        if (rows && !now) throw new ApiError(404, "", undefined, true);
        if (now) {
          setConfirmDel(now);
          setDelChanged(true);
        }
        throw err;
      }
    },
    onSuccess: () => setConfirmDel(null),
    onSettled: (_done, error) => { if (deleteLanded(error) || isJournalConflict(error)) void qc.invalidateQueries({ queryKey: ["journal", familyId, activeMember] }); },
  });

  const logged = useMemo(
    () => new Set(loadedEntries.map((e) => e.entry_date)),
    [loadedEntries],
  );
  const moodByDate = useMemo(
    () => new Map(loadedEntries.map((e) => [e.entry_date, e.mood])),
    [loadedEntries],
  );
  const streak = streakDays(logged, todayIso);

  if (!activeUnit || members.isLoading) return <LoadingScreen />;

  // Nothing names whose journal this is (no person in the URL or the header) and the people
  // list failed, so every read below is off. Say so — otherwise the editor sat on "Checking
  // what's saved…" and the list said "Nothing yet" for ever.
  if (!activeMember && members.isError) {
    return (
      <div className="mx-auto max-w-[1040px]">
        <PageHeader title="Journal" description={JOURNAL_BLURB} />
        <SectionCard label="Journal">
          <div className="space-y-2">
            <p role="alert" className="text-sm text-muted-foreground">
              Couldn&rsquo;t load the people in this family, so the journal can&rsquo;t open yet.
              Your entries are still saved.
            </p>
            <Button
              variant="outline"
              size="sm"
              disabled={members.isFetching}
              onClick={() => members.refetch()}
            >
              Try again
            </Button>
          </div>
        </SectionCard>
      </div>
    );
  }

  // Someone else's private diary. Say so plainly — never render it as "nothing here yet",
  // which would read as "they haven't written anything" rather than "this isn't yours".
  // A SEALED journal (its author's login is no longer linked here) is closed to everyone,
  // caregivers included — say that instead, so nobody expects to be offered it later.
  if (activeMemberObj && !mayRead) {
    return (
      <div className="mx-auto max-w-[1040px]">
        <PageHeader title="Journal" description={JOURNAL_BLURB} />
        <SectionCard label="Private">
          <p className="text-sm text-muted-foreground">
            {activeMemberObj.journal_sealed ? (
              `${activeMemberObj.display_name} no longer has a login here, so their journal stays private to them — nobody in this family can open it. If they rejoin with the same account, it's theirs again.`
            ) : (
              <>
                {activeMemberObj.display_name}&rsquo;s journal is private to them. Only they can
                choose to share it with the family.
              </>
            )}
          </p>
        </SectionCard>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[1040px]">
      <PageHeader
        title="Journal"
        description={activeMemberObj?.journal_visibility === "family" ? SHARED_JOURNAL_BLURB : JOURNAL_BLURB}
      />

      <div className="grid gap-4 lg:grid-cols-[1.4fr_1fr]">
        <div className="flex flex-col gap-4">
          {/* A failed read must never produce a WRITE: a blank editor would upsert over the
              real stored entry for this day. Withhold it until we know what's there. */}
          {readsOnly ? null : entries.isError && !entries.data && !editorPending ? (
            <SectionCard label="Today's entry">
              <p className="text-sm text-muted-foreground">
                Editing is paused until today&rsquo;s entry loads, so a blank page can&rsquo;t
                overwrite what you already wrote.
              </p>
            </SectionCard>
          ) : (
          <EntryEditor
            key={`${sessionEpoch()}:${familyId}:${editorMount}`}
            onPending={setEditorPending}
            familyId={familyId}
            memberId={activeMember}
            sealAuthorUserId={
              user?.id && (!activeMemberObj || activeMemberObj.user_id === user.id)
                ? user.id
                : null
            }
            requireSealed={
              isTnoCustodyActive() ||
              Boolean(
                editing?.encrypted_text ||
                  storedEntry?.encrypted_text ||
                  loadedEntries.some((e) => Boolean(e.encrypted_text)),
              )
            }
            date={editDate}
            onDateChange={selectDate}
            existing={editing}
            stored={storedEntry}
            dayRead={
              dayKnown ? "ready" : (dayRead.isError || entries.isError) && !refreshesAfterSave ? "failed" : "loading"
            }
            onRetryDayRead={() => (entries.isError ? entries.refetch() : dayRead.refetch())}
            tagSuggestions={tagSuggestions}
            records={records.data ?? []}
            onSaved={() => {
              setJustSavedDate(editDate);
              rereadJournal();
            }}
            onStale={rereadJournal}
          />
          )}

          <SectionCard
            label="Recent entries"
            action={
              <Segmented
                size="sm"
                options={HISTORY_WINDOWS.map((w) => ({ value: w.key, label: w.label }))}
                value={historyKey}
                onChange={setHistoryKey}
              />
            }
          >
            {entries.isError ? (
              // NEVER fall through to the empty state on a failed read: "your diary
              // is empty" is a lie that also invites saving a blank editor over the real entry.
              <div className="space-y-2">
                <p className="text-sm text-muted-foreground">
                  Couldn&rsquo;t load your entries. They&rsquo;re still saved — this is a
                  connection problem, not lost writing.
                </p>
                <Button variant="outline" size="sm" onClick={() => entries.refetch()}>
                  Try again
                </Button>
              </div>
            ) : entries.isLoading ? (
              // "Nothing yet" is a claim about what is stored, so it waits for the read to land.
              // The read now starts only once the people list has settled (private/sealed
              // journals are never requested), so without this the empty copy showed over a
              // read still in flight — while Save was, rightly, still off.
              <p role="status" className="text-sm text-muted-foreground">
                Loading your entries…
              </p>
            ) : loadedEntries.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                Nothing yet — how was today? Even one line, a mood, or a tag counts.
              </p>
            ) : (
              <div className="space-y-3">
                <div className="relative">
                  <Search
                    className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                    aria-hidden
                  />
                  <Input
                    aria-label="Search journal entries"
                    className="pl-8"
                    placeholder="Search text, tags, or conditions…"
                    value={search}
                    onChange={(ev) => setSearch(ev.target.value)}
                  />
                </div>
                {(tagFilter || condFilter || knownTags.length > 0) && (
                  <div className="flex flex-wrap items-center gap-1">
                    {tagFilter && (
                      <FilterPill label={`#${tagFilter}`} onClear={() => setTagFilter(null)} />
                    )}
                    {condFilter && (
                      <FilterPill
                        label={recordName(condFilter)}
                        icon
                        onClear={() => setCondFilter(null)}
                      />
                    )}
                    {knownTags
                      .filter((t) => t !== tagFilter)
                      .slice(0, 8)
                      .map((t) => (
                        <button
                          key={t}
                          type="button"
                          onClick={() => setTagFilter(t)}
                          className="rounded-full border border-border bg-card px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:text-foreground"
                        >
                          #{t}
                        </button>
                      ))}
                  </div>
                )}

                {visibleEntries.length === 0 ? (
                  <p className="text-sm text-muted-foreground">No entries match your search.</p>
                ) : (
                  <DividedList>
                    {visibleEntries.map((e) => {
                      const expanded = expandedId === e.id;
                      return (
                        <ListRow
                          key={e.id}
                          title={
                            <button
                              type="button"
                              onClick={() => setExpandedId(expanded ? null : e.id)}
                              className="text-left hover:underline"
                              aria-expanded={expanded}
                            >
                              {formatDate(e.entry_date)}
                              {moodEmoji(e.mood) && <span className="ml-1.5">{moodEmoji(e.mood)}</span>}
                            </button>
                          }
                          subtitle={
                            <>
                              {e.unreadable ? (
                                <span className="italic text-muted-foreground">{unreadableNote(e)}</span>
                              ) : e.text ? (
                                <span className={cn("whitespace-pre-wrap", !expanded && "line-clamp-2")}>
                                  {e.text}
                                </span>
                              ) : e.encrypted_text ? (
                                <span className="whitespace-normal italic text-muted-foreground">
                                  {sealedProseNote(e, user?.id)}
                                </span>
                              ) : null}
                              {(e.tags.length > 0 || e.record_ids.length > 0) && (
                                <span className="mt-1 flex flex-wrap gap-1">
                                  {e.record_ids.map((id) => (
                                    <button
                                      key={id}
                                      type="button"
                                      onClick={() => setCondFilter(id)}
                                      aria-label={`Filter by condition ${recordName(id)}`}
                                    >
                                      <Badge variant="secondary" className="gap-1 font-normal">
                                        <Stethoscope className="size-3" aria-hidden />
                                        {recordName(id)}
                                      </Badge>
                                    </button>
                                  ))}
                                  {e.tags.map((t) => (
                                    <button
                                      key={t}
                                      type="button"
                                      onClick={() => setTagFilter(t)}
                                      aria-label={`Filter by tag ${t}`}
                                    >
                                      <Badge variant="outline" className="font-normal">
                                        #{t}
                                      </Badge>
                                    </button>
                                  ))}
                                </span>
                              )}
                            </>
                          }
                          trailing={readsOnly ? undefined : (
                            <span className="flex shrink-0 items-center gap-1">
                              <WriteGate>
                                <Button variant="ghost" size="sm" onClick={() => selectDate(e.entry_date)}>
                                  Edit
                                </Button>
                                {e.unreadable !== "locked" && (
                                  <Button
                                    variant="ghost"
                                    size="icon"
                                    aria-label={`Delete entry for ${formatDate(e.entry_date)}`}
                                    onClick={() => { setDelChanged(false); setConfirmDel(e); }}
                                  >
                                    <Trash2 className="size-4" />
                                  </Button>
                                )}
                              </WriteGate>
                            </span>
                          )}
                        />
                      );
                    })}
                  </DividedList>
                )}
                {/* History is paged, so older entries are fetched on demand rather than
                    decrypting a decade in one request. */}
                {entries.hasNextPage && (
                  <div className="pt-1">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={entries.isFetchingNextPage}
                      onClick={() => entries.fetchNextPage()}
                    >
                      {entries.isFetchingNextPage && <Spinner className="size-4" />}
                      Load older entries
                    </Button>
                  </div>
                )}
              </div>
            )}
          </SectionCard>
        </div>

        <div className="flex flex-col gap-4">
          <SectionCard label="Consistency">
            {logged.size === 0 ? (
              <p className="text-sm text-muted-foreground">
                {readsOnly ? "Nothing written yet." : "Write today's entry to start your streak."}
              </p>
            ) : (
              <p className="text-sm">
                <span className="font-serif text-[26px] font-semibold tabular-nums">{streak}</span>{" "}
                <span className="text-muted-foreground">day{streak === 1 ? "" : "s"} in a row</span>
              </p>
            )}
            <MoodCalendar
              logged={logged}
              moodByDate={moodByDate}
              todayIso={todayIso}
              onPick={readsOnly ? undefined : selectDate}
            />
          </SectionCard>
          {loadedEntries.length > 0 && (
            <MoodInsightsCard
              entries={loadedEntries}
              recordName={recordName}
              nights={nights.data ?? []}
            />
          )}
          {mayShare && activeMemberObj && (
            <JournalVisibilityCard
              key={`${sessionEpoch()}:${familyId}:${activeMember}`}
              familyId={familyId}
              memberId={activeMember}
              value={(activeMemberObj.journal_visibility as JournalVisibility) ?? "private"}
              unitName={activeUnit.name}
              authorUserId={isJournalAuthor(activeMemberObj, user?.id) ? (user?.id ?? null) : null}
              entries={loadedEntries}
            />
          )}
          <WriteGate>
            <JournalReminderCard familyId={familyId} memberId={activeMember} />
          </WriteGate>
        </div>
      </div>

      <ConfirmDialog
        open={confirmDel !== null}
        onOpenChange={(o) => { if (!o) { setConfirmDel(null); del.reset(); } }}
        error={deleteFailure(del.error, "Could not delete the entry. Try again.")}
        destructive
        title={confirmDel ? `Delete the entry for ${formatDate(confirmDel.entry_date)}?` : ""}
        description="This permanently deletes that day's journal entry."
        confirmLabel="Delete"
        loading={del.isPending}
        confirmDisabled={confirmDel?.unreadable === "locked"}
        onConfirm={() => {
          if (confirmDel) del.mutate(confirmDel);
        }}
      >
        {confirmDel && delChanged && <SavedEntry saved={confirmDel} records={records.data ?? []} />}
      </ConfirmDialog>
    </div>
  );
}

function FilterPill({
  label,
  onClear,
  icon,
}: {
  label: string;
  onClear: () => void;
  icon?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClear}
      className="inline-flex items-center gap-1 rounded-full border border-primary/40 bg-accent px-2 py-0.5 text-xs font-medium"
    >
      {icon && <Stethoscope className="size-3" aria-hidden />}
      {label}
      <X className="size-3" aria-hidden />
      <span className="sr-only">Clear filter</span>
    </button>
  );
}

const entryDraft = (entry: JournalEntry | null): JournalDraft => ({
  text: entry?.text ?? "",
  mood: entry?.mood ?? null,
  tags: entry?.tags ?? [],
  conditions: entry?.record_ids ?? [],
  sealed: entry?.sealed_elsewhere && entry.text ? entry.encrypted_text : null,
});

/** The revision of the saved entry as the person has seen it: null when none is saved, or while
 *  its sealed text is still locked, so words typed before the unlock never replace it unseen. A
 *  damaged entry has its own notice and its own question before a save replaces it. */
const seenRevision = (entry: JournalEntry | null): string | null => {
  if (!entry?.updated_at || (entry.encrypted_text && !entry.text) || entry.unreadable === "locked") return null;
  return entry.unreadable === "damaged" ? DAMAGED_REVISION + entry.updated_at : entry.updated_at;
};
const DAMAGED_REVISION = "damaged:";
/** `seenRevision` as the server knows it. */
const sentRevision = (seen: string | null) =>
  seen?.startsWith(DAMAGED_REVISION) ? seen.slice(DAMAGED_REVISION.length) : seen;

function EntryEditor({
  familyId,
  memberId,
  sealAuthorUserId,
  requireSealed,
  date,
  onDateChange,
  existing,
  stored,
  dayRead,
  onRetryDayRead,
  tagSuggestions,
  records,
  onSaved,
  onStale,
  onPending,
}: {
  familyId: string;
  memberId: string;
  sealAuthorUserId: string | null;
  requireSealed: boolean;
  date: string;
  onDateChange: (d: string) => void;
  /** The entry loaded into the form — null right after a save, when the editor clears. */
  existing: JournalEntry | null;
  /** What the day actually holds. A save replaces it, so it decides the "Replace?" confirm:
   *  the cleared editor after a save is still writing over the entry just saved. */
  stored: JournalEntry | null;
  /** Whether what is stored for `date` is known yet. Save stays off until it is "ready": a
   *  save REPLACES the day's entry, so it must never be made blind. */
  dayRead: "loading" | "failed" | "ready";
  onRetryDayRead: () => void;
  tagSuggestions: string[];
  records: MedicalRecord[];
  onSaved: () => void;
  /** The server refused a save over a version this editor has not seen: read the day again. */
  onStale: () => void;
  onPending: (pending: boolean) => void;
}) {
  useFormatPreferences();
  const userId = useAuth().user?.id ?? "";
  const sealedEntryLocked = Boolean(
    (existing?.encrypted_text && !existing.text) || (stored?.encrypted_text && !stored.text),
  );
  const damaged = stored?.unreadable === "damaged";
  const dayLocked = sealedEntryLocked || stored?.unreadable === "locked";
  // The entry the form was filled from, and its revision (`base`, below). Both stay put while the
  // person types: a refetch of a newer entry must not lend its revision to words written before
  // it. An undefined `base` means our own save whose answer named no revision, so the next read
  // supplies it.
  const [savedDraft, setSavedDraft] = useState<JournalDraft>(() => entryDraft(existing));

  // Rescue a draft the user typed but never saved. The editor is remounted (keyed) by
  // date/person, so this runs once per editing context; reading storage lazily in the
  // initialiser means the very first render already shows the rescued text.
  const key = draftKey(userId, memberId, date);
  const [rescued] = useState<StoredJournalDraft | null>(() => {
    try {
      const raw = window.localStorage.getItem(key);
      if (!raw) return null;
      const parsed = JSON.parse(raw) as StoredJournalDraft;
      return draftWorthRestoring(parsed, savedDraft) ? parsed : null;
    } catch {
      return null; // corrupt/unavailable storage must never break the editor
    }
  });
  const [restored, setRestored] = useState(!!rescued);
  const [base, setBase] = useState<string | null | undefined>(
    rescued ? (rescued.base ?? null) : seenRevision(stored),
  );

  // What the form was last filled with. Its seal goes back while the words are unchanged.
  const filled = useRef<JournalDraft>(rescued ?? savedDraft);
  const [text, setText] = useState(rescued?.text ?? existing?.text ?? "");
  const [mood, setMood] = useState<number | null>(rescued?.mood ?? existing?.mood ?? null);
  const [tags, setTags] = useState<string[]>(rescued?.tags ?? existing?.tags ?? []);
  const [conditions, setConditions] = useState<string[]>(
    rescued?.conditions ?? existing?.record_ids ?? [],
  );
  // The version the "Replace?" question was asked about (undefined: not asked). A newer one, or a
  // damaged one that opens after all, takes the question away.
  const [askedOver, setAskedOver] = useState<string | null>();

  const hasContent = !!text.trim() || mood !== null || tags.length > 0 || conditions.length > 0;
  const draft: JournalDraft = useMemo(
    () => ({ text, mood, tags, conditions }),
    [text, mood, tags, conditions],
  );
  const dirty = draftWorthRestoring(draft, savedDraft);

  const forgetDraft = () => {
    try {
      window.localStorage.removeItem(key);
    } catch {
      /* storage may be unavailable; nothing to clean up then */
    }
  };

  /** Fill the form (and what it is compared with) from `content`, started from `revision`. */
  const seed = (content: JournalDraft, revision: string | null | undefined) => {
    filled.current = content;
    setSavedDraft(content);
    setBase(revision);
    setText(content.text);
    setMood(content.mood);
    setTags(content.tags);
    setConditions(content.conditions);
    setRestored(false);
    forgetDraft();
  };

  // The session ending VOIDS the draft this editor still holds in memory. Sign-out unmounts the
  // editor, but a request-level 401 only clears the tokens — nothing nulls `user`, so the editor
  // stays mounted and its next keystroke would re-persist exactly what `clearLocalPHI` just
  // removed. Mirrors [draftVoided] in components/LiveWorkoutShell.tsx.
  const voided = useRef(false);
  useEffect(() => {
    const onCleared = () => {
      voided.current = true;
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, onCleared);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, onCleared);
  }, []);

  const persist = () => {
    if (voided.current) return; // the session this draft belongs to has ended
    window.localStorage.setItem(key, JSON.stringify({ ...draft, sealed: sealedAsWritten(text, [filled.current, savedDraft]), base: base ?? null } satisfies StoredJournalDraft));
  };

  // Persist while typing (debounced) so a crash, a refresh or a mis-tap can't take the words.
  useEffect(() => {
    if (!dirty) {
      forgetDraft();
      return;
    }
    const t = setTimeout(() => {
      try {
        persist();
      } catch {
        /* quota/private mode — the in-memory editor still works */
      }
    }, 500);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, dirty, draft, base]);

  // Leaving the editor inside the half second still keeps the last words.
  const persistUnsaved = useRef<(() => void) | null>(null);
  persistUnsaved.current = dirty ? persist : null;
  useEffect(
    () => () => {
      try {
        persistUnsaved.current?.();
      } catch {
        /* as above */
      }
    },
    [],
  );

  // A full-page navigation (refresh, close, external link) gets the browser's own prompt.
  // In-app navigation is covered by the draft being restored when you come back.
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const saveErrorId = useId();
  const refused = useRef(false);
  const [resend, setResend] = useState(false);
  const save = useFormWrite<Parameters<typeof api.putJournalEntry>[1], Awaited<ReturnType<typeof api.putJournalEntry>>>({
    owner: { epoch: sessionEpoch(), userId, familyId: familyId ?? "", subjectId: memberId, endpoint: "journal-entries" },
    send: async ({ owner, body, key }) => {
      let wireBody = body;
      const cleanText = body.text.trim();
      // The author's own journal: always sealed for a session the OPAQUE flow opened
      // (`mustSealOwnJournal`), and whenever the day or its neighbours already hold sealed prose.
      // With no key here the save is refused below (the "Unlock your vault" message); the prose
      // is never sent as plain `text` instead.
      const mustSeal =
        cleanText.length > 0 &&
        !body.encrypted_text &&
        Boolean(sealAuthorUserId) &&
        (requireSealed || (await mustSealOwnJournal(sealAuthorUserId)));
      if (mustSeal && sealAuthorUserId) {
        const sealed = await requireClientJournalCiphertext(
          sealAuthorUserId,
          body.entry_date,
          cleanText,
          { familyId: owner.familyId, memberId: body.member_id },
        );
        wireBody = { ...body, text: "", encrypted_text: sealed };
      }
      try {
        return {
          outcome: "confirmed",
          result: await api.putJournalEntry(owner.familyId, wireBody, { idempotencyKey: key }),
        };
      } catch (err) {
        refused.current = isJournalConflict(err);
        throw err;
      }
    },
    correctable: isJournalConflict,
    onAcknowledged: (ack) => {
      const wasUpdate = !!stored;
      persistUnsaved.current = null;
      // The cleared editor writes over what was just saved. A replayed key answers without the
      // entry, so the refresh supplies its revision.
      seed(
        entryDraft(null),
        ack.outcome === "confirmed" && "entry_date" in ack.result ? ack.result.updated_at : undefined,
      );
      setResend(false);
      onSaved();
      toast.success(wasUpdate ? "Entry updated" : "Entry saved");
    },
  });

  // The page pins this editor's mount while an attempt is unresolved (see JournalPage).
  useEffect(() => { onPending(save.snapshot !== null); }, [onPending, save.snapshot]);
  useEffect(() => () => onPending(false), [onPending]);

  // A refused save stored nothing, so the attempt ends here: the text stays, and the day is read
  // again to show what it holds now.
  const settle = async (attempt: Promise<void>) => {
    await attempt;
    if (!refused.current) return;
    refused.current = false;
    save.clear();
    setResend(true);
    onStale();
  };

  // What the day holds has landed or changed. An untouched form follows it; typed words stay, and
  // when they were started from another version the notice below asks what to do.
  const revision = seenRevision(stored);
  const settled = dayRead === "ready" && save.snapshot === null;
  useEffect(() => {
    if (!settled) return;
    const saved = entryDraft(existing);
    if (!dirty || !draftWorthRestoring(draft, saved)) seed(saved, revision);
    else if (base === undefined || base === revision || (base && revision === DAMAGED_REVISION + base)) {
      setSavedDraft(saved);
      setBase(revision);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled, stored?.id, revision, existing?.id, existing?.text]);
  const moved = settled && dirty && !dayLocked && base !== undefined && base !== revision;
  const useSaved = () => {
    seed(entryDraft(stored), revision);
    setResend(false);
  };
  const keepMine = () => {
    setSavedDraft(entryDraft(stored));
    setBase(revision);
    setResend(false);
    // The save that was refused goes out again, now over the version just shown. One that can't be
    // shown needs the person's word first.
    if (resend && damaged) setAskedOver(revision);
    else if (resend) submitSave(revision);
  };

  // 16 KiB of UTF-8 (the 10,000-character cap still allows 20 KB of emoji).
  const [textError, setTextError] = useState<string | null>(null);
  function submitSave(replaces = base ?? null) {
    if (dayLocked) return;
    const tooLong = clinicalTextError(text.trim());
    setTextError(tooLong);
    if (tooLong) return;
    const capturedBody = (() => { 
      const sealed = sealedAsWritten(text, [filled.current, savedDraft]);
      return {
        member_id: memberId,
        entry_date: date,
        text: sealed ? "" : text.trim(),
        ...(sealed ? { encrypted_text: sealed } : {}),
        mood,
        tags,
        record_ids: conditions,
        expected_updated_at: sentRevision(replaces),
        // Only the confirmation leads here for a damaged entry.
        ...(damaged ? { replace_unreadable: true } : {}),
      };
    })();
    save.correct(capturedBody);
    void settle(save.submit(capturedBody));
  }

  return (
    <SectionCard
      label={
        existing
          ? `Editing ${formatDate(date)}`
          : date === today()
            ? "Today's entry"
            : `New entry · ${formatDate(date)}`
      }
      action={
        <Input
          type="date"
          aria-label="Entry date"
          disabled={save.editsLocked}
          className="w-40"
          max={today()}
          value={date}
          onChange={(e) => e.target.value && onDateChange(e.target.value)}
        />
      }
    >
      <WriteGate
        fallback={
          <p className="text-sm text-muted-foreground">
            You have view-only access — journal entries can be read but not written.
          </p>
        }
      >
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!hasContent || dayRead !== "ready" || moved || dayLocked) return;
            if (stored) setAskedOver(revision);
            else submitSave();
          }}
        >
          <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-3">
          {sealedEntryLocked && (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm">
              <span className="text-muted-foreground">
                This day&rsquo;s private diary notes are sealed. Unlock your vault before editing so existing notes aren&rsquo;t overwritten.
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  window.dispatchEvent(
                    new CustomEvent(VAULT_LOCKED_EVENT, { detail: { code: "vault_locked" } }),
                  );
                }}
              >
                Unlock vault
              </Button>
            </div>
          )}
          {stored?.unreadable && !moved && (
            <p role="alert" className="rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
              {unreadableNote(stored)}
            </p>
          )}
          {/* Say so when we put words back, and offer a one-tap way out — silently swapping
              in old text would be its own surprise. */}
          {moved && (
            <JournalConflict
              saved={stored}
              refused={resend}
              records={records}
              onKeepMine={keepMine}
              onUseSaved={useSaved}
            />
          )}
          {/* Refused, yet the day reads the same as before: say so rather than nothing. */}
          {resend && settled && dirty && !moved && (
            <p role="alert" className="text-sm text-destructive">{JOURNAL_CONFLICT_COPY.refused}</p>
          )}
          {restored && !moved && (
            <div className="flex items-center justify-between gap-3 rounded-md border border-primary/40 bg-accent px-3 py-2 text-sm">
              <span>{JOURNAL_CONFLICT_COPY.restored}</span>
              {/* type="button": inside the form a plain button submits, and the submit
                  after the reset asked to replace the stored entry with itself. */}
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => seed(savedDraft, base)}
              >
                {JOURNAL_CONFLICT_COPY.discardDraft}
              </Button>
            </div>
          )}
          {/* A gentle, health-aware prompt to soften the blank page (zero AI). */}
          {!existing && !text && !restored && (
            <p className="text-sm italic text-muted-foreground">{promptForDate(date)}</p>
          )}
          <textarea
            aria-label="Journal entry"
            className="min-h-32 w-full rounded-md border bg-background px-3 py-2 text-sm"
            placeholder="How was today? Symptoms, sleep, stress, wins — anything worth remembering."
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={10_000}
            aria-invalid={textError ? true : undefined}
          />
          {textError && <p role="alert" className="text-xs text-destructive">{textError}</p>}
          <div>
            <p className="mb-1 text-xs font-medium text-muted-foreground">Mood</p>
            <div role="radiogroup" aria-label="Mood" className="flex flex-wrap gap-1.5">
              {MOODS.map((m) => (
                <button
                  key={m.value}
                  type="button"
                  role="radio"
                  aria-checked={mood === m.value}
                  aria-label={m.label}
                  title={m.label}
                  onClick={() => setMood(mood === m.value ? null : m.value)}
                  className={cn(
                    "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-sm transition-colors",
                    mood === m.value
                      ? "border-primary/40 bg-accent"
                      : "border-border bg-card opacity-70 hover:opacity-100",
                  )}
                >
                  <span className="text-lg">{m.emoji}</span>
                  <span className="text-xs text-muted-foreground">{m.label}</span>
                </button>
              ))}
            </div>
          </div>
          <TagField value={tags} onChange={setTags} suggestions={tagSuggestions} />
          <ConditionPicker records={records} value={conditions} onChange={setConditions} />
          {dayRead === "loading" && (
            <p role="status" className="text-sm text-muted-foreground">
              Checking what&rsquo;s saved for {formatDate(date)}…
            </p>
          )}
          {dayRead === "failed" && (
            <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted-foreground">
                Couldn&rsquo;t check what&rsquo;s saved for {formatDate(date)}, so saving is
                paused — a save would replace it.
              </span>
              <Button type="button" variant="outline" size="sm" onClick={onRetryDayRead}>
                Try again
              </Button>
            </div>
          )}
          <Button type="submit" disabled={!hasContent || dayRead !== "ready" || moved || dayLocked || save.busy}>
            {save.busy && <Spinner className="size-4 text-primary-foreground" />}
            <NotebookPen /> {existing ? "Update entry" : "Save entry"}
          </Button>
          </fieldset>
          <FormWriteError id={saveErrorId} write={save} onRetry={() => settle(save.retry())} onStartNewAfterReview={save.startNewAfterReview} />
        </form>
      </WriteGate>

      <ConfirmDialog
        open={askedOver !== undefined && askedOver === revision && !moved}
        onOpenChange={(o) => !o && setAskedOver(undefined)}
        destructive
        title={damaged ? JOURNAL_UNREADABLE_COPY.replaceTitle : `Replace the entry for ${formatDate(date)}?`}
        description={
          damaged
            ? JOURNAL_UNREADABLE_COPY.replaceBody
            : "You already have a saved journal entry for this day. Saving replaces it — the previous text, mood, tags, and conditions are lost."
        }
        confirmLabel={JOURNAL_UNREADABLE_COPY.replaceConfirm}
        loading={save.busy}
        onConfirm={() => {
          setAskedOver(undefined);
          submitSave();
        }}
      />
    </SectionCard>
  );
}

/** The day's saved entry is not the one the typed words started from: show it beside them (they
 *  stay in the form below) and let the person choose. TWIN: Android / iOS `JournalConflictNotice`. */
function JournalConflict({
  saved,
  refused,
  records,
  onKeepMine,
  onUseSaved,
}: {
  saved: JournalEntry | null;
  refused: boolean;
  records: MedicalRecord[];
  onKeepMine: () => void;
  onUseSaved: () => void;
}) {
  const copy = JOURNAL_CONFLICT_COPY;
  return (
    <div role="alert" className="space-y-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm">
      <p>{!saved ? copy.deleted : refused ? copy.refused : copy.changed}</p>
      {saved && <SavedEntry saved={saved} records={records} />}
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" onClick={onKeepMine}>
          {copy.keepMine}
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={onUseSaved}>
          {saved && !saved.unreadable ? copy.useSaved : copy.discardMine}
        </Button>
      </div>
    </div>
  );
}

/** What the day holds now, beside the question it raises. */
function SavedEntry({ saved, records }: { saved: JournalEntry; records: MedicalRecord[] }) {
  const mood = MOODS.find((m) => m.value === saved.mood)?.label;
  const linked = saved.record_ids.map((id) => records.find((r) => r.id === id)?.title ?? "Linked condition");
  const text = unreadableNote(saved) ?? (saved.text || (saved.encrypted_text ? SEALED_PROSE_NOTE : null));
  return (
    <div className="space-y-1 text-sm">
      <p className="text-xs font-medium text-muted-foreground">{JOURNAL_CONFLICT_COPY.savedHeading}</p>
      {text && <p className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words">{text}</p>}
      <p className="text-xs text-muted-foreground">
        {[mood, ...saved.tags.map((t) => `#${t}`), ...linked].filter(Boolean).join(" · ")}
      </p>
    </div>
  );
}

const MAX_TAG_LEN = 40; // backend cap
const MAX_TAGS = 10; //   backend cap

/**
 * Chip-based tag editor. Reuse of prior tags + curated factors is the point: `suggestions`
 * render as one-tap add buttons so tags stay canonical instead of drifting into near-dupes.
 * Type + Enter/comma adds a new one; Backspace on an empty field removes the last chip.
 */
function TagField({
  value,
  onChange,
  suggestions,
}: {
  value: string[];
  onChange: (tags: string[]) => void;
  suggestions: string[];
}) {
  const [draft, setDraft] = useState("");

  const add = (raw: string) => {
    const t = raw.trim().slice(0, MAX_TAG_LEN);
    if (!t || value.includes(t) || value.length >= MAX_TAGS) return;
    onChange([...value, t]);
    setDraft("");
  };
  const remove = (t: string) => onChange(value.filter((x) => x !== t));

  const unused = suggestions.filter((t) => !value.includes(t)).slice(0, 12);

  return (
    <Field label="Tags" htmlFor="jr-tags" hint="Factors, symptoms, activities — reuse suggestions below.">
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-1 rounded-md border bg-background px-1.5 py-1">
          {value.map((t) => (
            <span
              key={t}
              className="inline-flex items-center gap-1 rounded-full bg-accent px-2 py-0.5 text-xs font-medium"
            >
              #{t}
              <button
                type="button"
                onClick={() => remove(t)}
                aria-label={`Remove tag ${t}`}
                className="text-muted-foreground hover:text-foreground"
              >
                <X className="size-3" />
              </button>
            </span>
          ))}
          <input
            id="jr-tags"
            className="min-w-[5rem] flex-1 bg-transparent px-1 py-0.5 text-sm outline-none"
            value={draft}
            placeholder={value.length >= MAX_TAGS ? "Max tags" : value.length ? "" : "headache"}
            disabled={value.length >= MAX_TAGS}
            maxLength={MAX_TAG_LEN}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === ",") {
                e.preventDefault();
                add(draft);
              } else if (e.key === "Backspace" && !draft && value.length) {
                remove(value[value.length - 1]);
              }
            }}
            onBlur={() => draft.trim() && add(draft)}
          />
        </div>
        {unused.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {unused.map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => add(t)}
                className="rounded-full border border-dashed border-border px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:border-solid hover:text-foreground"
              >
                +{t}
              </button>
            ))}
          </div>
        )}
      </div>
    </Field>
  );
}

const MAX_CONDITIONS = 20; // backend cap

/**
 * Link the person's own conditions/records to an entry (stored inside the encrypted payload,
 * never a cleartext join). Searchable over their decrypted records; selected shown as chips.
 * This is the seed for the mood↔condition insights and a future condition-hub reverse view.
 */
function ConditionPicker({
  records,
  value,
  onChange,
}: {
  records: MedicalRecord[];
  value: string[];
  onChange: (ids: string[]) => void;
}) {
  const [q, setQ] = useState("");
  const query = q.trim().toLowerCase();
  const results = query
    ? records.filter((r) => !value.includes(r.id) && r.title.toLowerCase().includes(query)).slice(0, 8)
    : [];
  const add = (id: string) => {
    if (value.includes(id) || value.length >= MAX_CONDITIONS) return;
    onChange([...value, id]);
    setQ("");
  };

  return (
    <Field
      label="Conditions"
      htmlFor="jr-conditions"
      hint="Link this entry to a condition to track how it's affecting you over time."
    >
      <div className="space-y-1.5">
        {value.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {value.map((id) => {
              const rec = records.find((r) => r.id === id);
              return (
                <span
                  key={id}
                  className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5 text-xs font-medium text-secondary-foreground"
                >
                  <Stethoscope className="size-3" aria-hidden />
                  {rec?.title ?? "Linked condition"}
                  <button
                    type="button"
                    onClick={() => onChange(value.filter((x) => x !== id))}
                    aria-label={`Unlink ${rec?.title ?? "condition"}`}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                </span>
              );
            })}
          </div>
        )}
        {records.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            No conditions recorded for this person yet — add one in Medical history to link it here.
          </p>
        ) : (
          <div className="relative">
            <Input
              id="jr-conditions"
              value={q}
              placeholder={value.length >= MAX_CONDITIONS ? "Max linked" : "Search conditions…"}
              disabled={value.length >= MAX_CONDITIONS}
              autoComplete="off"
              onChange={(e) => setQ(e.target.value)}
            />
            {results.length > 0 && (
              <ul
                role="listbox"
                className="absolute z-50 mt-1 max-h-60 w-full overflow-auto rounded-lg border bg-card py-1 text-card-foreground shadow-lg"
              >
                {results.map((r) => (
                  <li
                    key={r.id}
                    role="option"
                    aria-selected={false}
                    onMouseDown={(e) => {
                      e.preventDefault();
                      add(r.id);
                    }}
                    className="flex cursor-pointer items-center justify-between gap-3 px-3 py-1.5 text-sm hover:bg-accent hover:text-accent-foreground"
                  >
                    <span className="truncate">{r.title}</span>
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {typeLabel(r.record_type)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </Field>
  );
}

/**
 * "What affects your mood" — on-device analytics over the loaded entries: average mood, a
 * trend sparkline, and (once there's enough data) the factors/conditions that go with your
 * brighter and harder days. Purely local; never leaves the app.
 */
function MoodInsightsCard({
  entries,
  recordName,
  nights,
}: {
  entries: JournalEntry[];
  recordName: (id: string) => string;
  /** The same window of sleep, for the derived short-night factor. */
  nights: SleepEntry[];
}) {
  const rated = entries.filter((e) => e.mood != null);
  const avg = averageMood(entries.map((e) => e.mood));
  // Trend: oldest→newest rated moods (entries arrive newest-first).
  const trend = [...rated].reverse().map((e) => ({ date: e.entry_date, mood: e.mood as number }));

  const impacts = useMemo(() => {
    // A night counts as "short" against THIS person's own 25th percentile — the same
    // dichotomisation the server-side trigger finder uses — so the comparison is against
    // their normal, not a population number. Null until there are enough nights to have one.
    const shortBelow = shortNightThreshold(nights);
    const shortNights = new Set(
      shortBelow == null
        ? []
        : nights.filter((n) => eligibleAsleepMinutes(n) != null && eligibleAsleepMinutes(n)! < shortBelow).map((n) => n.night_of),
    );
    const annotated: EntryFactors[] = entries.map((e) => ({
      mood: e.mood,
      factors: [
        ...e.tags.map((t) => ({ key: `tag:${t}`, label: t, kind: "tag" as const })),
        ...e.record_ids.map((id) => ({ key: `cond:${id}`, label: recordName(id), kind: "condition" as const })),
        // `night_of` is the morning you woke, so it's the night BEFORE this journal day.
        ...(shortNights.has(e.entry_date)
          ? [{ key: "sleep:short", label: "A short night's sleep", kind: "derived" as const }]
          : []),
      ],
    }));
    return moodInsights(annotated).filter((i) => Math.abs(i.delta) >= 0.25);
  }, [entries, recordName, nights]);

  const brighter = impacts.filter((i) => i.delta > 0).slice(0, 4);
  const harder = impacts.filter((i) => i.delta < 0).slice(0, 4);

  if (rated.length === 0) return null;

  return (
    <SectionCard
      label={
        <span className="flex items-center gap-1.5">
          <Sparkles className="size-4 text-primary" aria-hidden /> Mood insights
        </span>
      }
    >
      <div className="flex flex-wrap items-center gap-4">
        {avg != null && (
          <div className="flex items-center gap-2">
            <span className="text-2xl" aria-hidden>
              {moodEmoji(Math.round(avg))}
            </span>
            <div>
              <p className="font-serif text-xl font-semibold tabular-nums leading-none">
                {avg.toFixed(1)}
                <span className="ml-0.5 text-sm font-normal text-muted-foreground">/5</span>
              </p>
              <p className="text-xs text-muted-foreground">avg over {rated.length} rated day{rated.length === 1 ? "" : "s"}</p>
            </div>
          </div>
        )}
        {trend.length >= 2 && <MoodSparkline points={trend} />}
      </div>

      {brighter.length === 0 && harder.length === 0 ? (
        <p className="mt-3 text-xs text-muted-foreground">
          Keep logging your mood alongside tags and conditions — once a factor shows up on a few
          rated days, its effect on your mood appears here.
        </p>
      ) : (
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {brighter.length > 0 && (
            <ImpactList title="Brighter days" tone="up" impacts={brighter} />
          )}
          {harder.length > 0 && <ImpactList title="Harder days" tone="down" impacts={harder} />}
        </div>
      )}
    </SectionCard>
  );
}

function ImpactList({
  title,
  tone,
  impacts,
}: {
  title: string;
  tone: "up" | "down";
  impacts: ReturnType<typeof moodInsights>;
}) {
  const Icon = tone === "up" ? TrendingUp : TrendingDown;
  return (
    <div>
      <p
        className={cn(
          "mb-1.5 flex items-center gap-1 text-xs font-semibold",
          tone === "up" ? "text-success" : "text-destructive",
        )}
      >
        <Icon className="size-3.5" aria-hidden /> {title}
      </p>
      <ul className="space-y-1">
        {impacts.map((i) => (
          <li key={i.key} className="flex items-center justify-between gap-2 text-sm">
            <span className="flex min-w-0 items-center gap-1">
              {i.kind === "condition" && <Stethoscope className="size-3 shrink-0 text-muted-foreground" aria-hidden />}
              {/* A derived factor wasn't tagged by hand — mark it so it reads as something
                  the app worked out, not something the person typed. */}
              {i.kind === "derived" && <Moon className="size-3 shrink-0 text-muted-foreground" aria-hidden />}
              <span className="truncate">{i.kind === "tag" ? `#${i.label}` : i.label}</span>
            </span>
            <span className="shrink-0 text-xs text-muted-foreground">
              {moodEmoji(Math.round(i.avgWith))} {i.avgWith.toFixed(1)} · {i.daysWith}d
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** A tiny dependency-free mood trend line (1–5). Decorative-but-described for a11y. */
function MoodSparkline({ points }: { points: { date: string; mood: number }[] }) {
  const w = 140;
  const h = 40;
  const pad = 4;
  const n = points.length;
  const x = (i: number) => pad + (i / Math.max(1, n - 1)) * (w - 2 * pad);
  const y = (m: number) => pad + (1 - (m - 1) / 4) * (h - 2 * pad); // mood 1..5 → bottom..top
  const path = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.mood).toFixed(1)}`).join(" ");
  const last = points[n - 1];
  return (
    <svg
      width={w}
      height={h}
      viewBox={`0 0 ${w} ${h}`}
      role="img"
      aria-label={`Mood trend over ${n} rated days, most recent ${last.mood} of 5`}
      className="text-primary"
    >
      <path d={path} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={x(n - 1)} cy={y(last.mood)} r="2.5" fill={moodColor(last.mood) ?? "currentColor"} />
    </svg>
  );
}

const MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** The last ~13 weeks as a GitHub-style week-column heatmap, coloured by that day's MOOD
 *  (Daylio idiom): rough→great ramp, a neutral swatch for a logged day with no rating.
 *  Clicking a day loads it into the editor, when there is one. */
function MoodCalendar({
  logged,
  moodByDate,
  todayIso,
  onPick,
}: {
  logged: Set<string>;
  moodByDate: Map<string, number | null>;
  todayIso: string;
  onPick?: (iso: string) => void;
}) {
  useFormatPreferences();
  const days: string[] = [];
  for (let i = 90; i >= 0; i--) days.push(addDaysIso(todayIso, -i));
  const firstDow = new Date(`${days[0]}T00:00:00`).getDay();
  const cells: (string | null)[] = [...Array(firstDow).fill(null), ...days];
  const weeks: (string | null)[][] = [];
  for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
  const count = days.reduce((n, d) => n + (logged.has(d) ? 1 : 0), 0);
  const monthOf = (week: (string | null)[]): string => {
    const first = week.find(Boolean);
    if (!first) return "";
    const dt = new Date(`${first}T00:00:00`);
    return dt.getDate() <= 7 ? MONTH_ABBR[dt.getMonth()] : "";
  };

  return (
    <div className="mt-3">
      <div className="overflow-x-auto">
        <div className="flex gap-1 text-[10px] text-muted-foreground">
          {weeks.map((week, wi) => (
            <div key={wi} className="w-3 text-center">
              {monthOf(week)}
            </div>
          ))}
        </div>
        <div className="mt-1 flex gap-1" aria-label={`Days journalled in the last 13 weeks: ${count}`}>
          {weeks.map((week, wi) => (
            <div key={wi} className="flex flex-col gap-1">
              {week.map((iso, di) => {
                if (iso === null) return <div key={di} className="size-3" aria-hidden />;
                const isLogged = logged.has(iso);
                const color = isLogged ? moodColor(moodByDate.get(iso) ?? null) : null;
                return (
                  <button
                    key={iso}
                    type="button"
                    title={`${formatDate(iso)}${isLogged ? " — journalled" : onPick ? " — tap to write" : ""}`}
                    aria-label={`${formatDate(iso)}${isLogged ? ", journalled" : ", not journalled"}`}
                    disabled={!onPick}
                    onClick={() => onPick?.(iso)}
                    style={color ? { backgroundColor: color } : undefined}
                    className={cn(
                      "size-3 rounded-[3px] transition-colors",
                      !isLogged && "bg-muted hover:bg-muted-foreground/30",
                      isLogged && color == null && "bg-primary/50",
                      iso === todayIso && "ring-1 ring-foreground/60 ring-offset-1",
                    )}
                  />
                );
              })}
            </div>
          ))}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
        <span>Mood:</span>
        {MOODS.map((m) => (
          <span key={m.value} className="inline-flex items-center gap-1" title={m.label}>
            <span className="size-3 rounded-[3px]" style={{ backgroundColor: moodColor(m.value)! }} />
            <span className="sr-only">{m.label}</span>
          </span>
        ))}
        <span className="inline-flex items-center gap-1">
          <span className="size-3 rounded-[3px] bg-primary/50" /> no rating
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="size-3 rounded-[3px] bg-muted" /> none
        </span>
        <span>· {count} day{count === 1 ? "" : "s"}{onPick && " · tap a day to write or edit"}</span>
      </div>
    </div>
  );
}

/** "Remind me daily": one recurring `journal` calendar event. Writing an entry satisfies
 *  the day (decoupled self-log model), so the nudge never double-fires. */
function JournalReminderCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const errorId = `event-create-error-${useId()}`;
  useFormatPreferences();
  const qc = useQueryClient();
  const [time, setTime] = useState("21:00");

  const events = useQuery({
    queryKey: ["events", familyId, memberId],
    queryFn: () => api.listEvents(familyId, { member_id: memberId }),
    enabled: !!familyId && !!memberId,
  });
  // Retained reminders are display only; a current read must authorize create/clear.
  // Twins: Android RetainedRead.current ↔ iOS RetainedRead.current.
  const ready = currentRead(events).state === "known";

  // One key per "Remind me daily" until it lands, so a retry after a lost response cannot set
  // up a second daily reminder.
  const eventBody = (): Schemas["EventCreate"] => ({
          member_id: memberId,
          event_type: "journal",
          title: "Write your journal",
          scheduled_for: today(),
          scheduled_time: time,
          timezone: eventTimezone(time),
          reminder_days_before: 0,
          recurrence_interval: 1,
          recurrence_unit: "day",
        });
  const create = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: (ack) => {
      if (ack.outcome !== "confirmed") return;
      const created = ack.result;
      // Into the cache first: the re-read below can be slow, and until it lands the cached []
      // would offer "Remind me daily" again under the toast — with the fresh key, a second one.
      qc.setQueryData<CalendarEvent[]>(["events", familyId, memberId], (rows) => [
        ...(rows ?? []),
        created,
      ]);
      qc.invalidateQueries({ queryKey: ["events", familyId] });
      toast.success("Daily reminder set");
    },
  });
  const submitEvent = () => { const body = eventBody(); create.correct(body); void create.submit(body); };
  const clear = useMutation({
    mutationFn: (id: string) => api.deleteEvent(familyId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["events", familyId] }),
    onError: () => toast.error("Could not clear the reminder."),
  });

  return (
    <SectionCard label="Daily reminder">
      <FormWriteError id={errorId} write={create} onRetry={create.retry} onStartNewAfterReview={create.startNewAfterReview} />
      <ReadSection key={`${familyId}:${memberId}`} subject="your journal reminder" query={events}
        onRetry={() => void events.refetch()}
        pending={<p className="text-sm text-muted-foreground">Checking…</p>}>
        {(rows) => {
          const reminders = rows.filter((e) => e.event_type === "journal" && e.status === "scheduled");
          return reminders.length > 0 ? (
            <div className="space-y-2">
              {reminders.map((r) => (
                <div key={r.id} className="flex items-center justify-between gap-2 text-sm">
                  <span className="flex items-center gap-2">
                    <AlarmClock className="size-4 text-muted-foreground" aria-hidden />
                    Every day{r.scheduled_time ? ` at ${eventTimeLabel(r)}` : ""}
                  </span>
                  <Button variant="ghost" size="sm" onClick={() => clear.mutate(r.id)} disabled={!ready || clear.isPending}>
                    Clear
                  </Button>
                </div>
              ))}
            </div>
          ) : ready ? (
            <fieldset disabled={create.editsLocked} aria-describedby={create.error ? errorId : undefined} className="flex flex-wrap items-end gap-2">
              <Field label="Time" htmlFor="jr-time">
                <Input
                  id="jr-time"
                  type="time"
                  className="w-28"
                  value={time}
                  onChange={(e) => setTime(e.target.value)}
                />
              </Field>
              <Button variant="outline" onClick={() => submitEvent()} disabled={create.editsLocked}>
                <AlarmClock /> Remind me daily
              </Button>
            </fieldset>
          ) : events.isFetching ? <p className="text-sm text-muted-foreground">Checking…</p> : null;
        }}
      </ReadSection>
    </SectionCard>
  );
}
