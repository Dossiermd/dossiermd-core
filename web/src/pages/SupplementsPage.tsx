import { FormWriteError } from "@/components/FormWriteError";
import { useRegimenRestart } from "@/components/RegimenDuplicateReview";
import { useFormWrite } from "@/lib/useFormWrite";
import { useDateGrid } from "@/components/DateGrid";
import { useFormatPreferences } from "@/lib/formatPreferences";
import * as Collapsible from "@radix-ui/react-collapsible";
import { Link } from "react-router-dom";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bed,
  Check,
  ChevronDown,
  Clock,
  ExternalLink,
  Lock,
  MoreVertical,
  Moon,
  Pencil,
  Pill,
  Power,
  Sun,
  Sunrise,
  Sunset,
  Trash2,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useId } from "react";
import { toast } from "sonner";
import { RegimenDaySheet } from "@/components/RegimenDaySheet";
import { AddSupplementDialog } from "@/components/AddSupplementDialog";
import { QuickActionRouteScope } from "@/components/QuickActions";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { AdherenceRing } from "@/components/AdherenceRing";
import { PollReadError } from "@/components/PollReadError";
import { MedChangeCard } from "@/components/MedChangeCard";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { SupplyPanel } from "@/components/SupplyPanel";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { DividedList, ListRow, SectionCard } from "@/components/ui/section";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { rangeDays, type TimeRangeSel } from "@/lib/timeRange";
import { api, ApiError, sessionEpoch, SESSION_ENDED_EVENT } from "@/lib/api";
import {
  regimenNextDueLabel,
  todayIn,
  isDueToday,
  quickDoseDay,
  scheduleOf,
  slotsCarryWhen,
} from "@/lib/doseSchedule";
import { useDoIntent } from "@/lib/intent";
import { useShouldShowSetup } from "@/lib/onboarding";
import { LINKED_ITEM_RING, linkedItemDomId, regimenItemPath, useLinkedItem } from "@/lib/linkedItem";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  currentRead,
  mapReadState,
  readState,
  sectionReadError,
  type ReadState,
} from "@/lib/readState";
import { useUnitRole } from "@/lib/roles";
import {
  ADHERENCE_BUILDING,
  TREATMENT_CYCLES_POINTER,
  regimenHistoryMessage,
  adherenceDayLevel,
  doseChipLabel,
  isTaken,
  skippedSuffix,
  doseLabel,
  doseTarget,
  doseTargetLabel,
  underEarlierSchedule,
  removeDoseLabel,
  safeHttpUrl,
  regimenClassLabel,
  regimenVocabulary,
  supplementSummary,
} from "@/lib/supplements";
import type { Supplement, SupplementIntake } from "@/lib/types";
import { cn, formatDate, formatDateTime, formatTime, today as todayIso, zonedHhmm, zonedIso } from "@/lib/utils";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

export function SupplementsPage({ kind = "supplement" }: { kind?: "supplement" | "medication" } = {}) {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const flag = useFeatureFlags();
  const familyId = activeUnit?.id;
  const isMed = kind === "medication";
  const title = isMed ? "Medications" : "Supplements";
  const noun = isMed ? "medication" : "supplement";
  const [addOpen, setAddOpen] = useState(false);
  // Which supplement's intake history the shared history card shows (null = the first).
  const [historySelection, setHistorySelection] = useState<{ owner: string; id: string } | null>(null);
  // Help-center "Add a supplement" action deep-links here with ?do=add-supplement.
  useDoIntent("add-supplement", () => setAddOpen(true));

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  // Default to the signed-in user's own person.
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  // The active person comes from the GLOBAL header switcher (ActiveMemberProvider, via
  // useMemberRoute) — this page renders no member picker of its own.
  const { activeMember } = useMemberRoute({
    basePath: `/${kind === "medication" ? "medications" : "supplements"}`,
    selfId,
  });

  const supplements = useQuery({
    queryKey: ["supplements", familyId, activeMember, kind],
    queryFn: () =>
      api.listSupplements(familyId!, { member_id: activeMember, kind, include_inactive: true }),
    enabled: !!familyId && !!activeMember,
  });
  // The other kind's regimens, for its doses logged today (the quick dose dialog logs either
  // kind from this page). Same query as that page's own list; gated by its feature flag.
  const otherKind = isMed ? "supplement" : "medication";
  const otherPage = isMed ? "supplements" : "medications";
  const otherVisible = flag(otherPage);
  const others = useQuery({
    queryKey: ["supplements", familyId, activeMember, otherKind],
    queryFn: () =>
      api.listSupplements(familyId!, { member_id: activeMember, kind: otherKind, include_inactive: true }),
    enabled: !!familyId && !!activeMember && otherVisible,
  });
  const otherActive = useMemo(() => otherVisible
    ? (others.data ?? []).filter(s => s.member_id === activeMember && s.kind === otherKind && s.active && !s.course_complete)
    : [], [otherVisible, others.data, activeMember, otherKind]);
  // Home links to one item (`?item=<id>`): its card is scrolled to and marked, and the intake
  // history below opens on it.
  const linkedId = useLinkedItem("item", !!supplements.data);
  const historyOwner = JSON.stringify([user?.id, sessionEpoch(), familyId, activeMember, kind, linkedId]);
  const historyId = historySelection?.owner === historyOwner ? historySelection.id : linkedId || null;

  // Today's logged doses for the whole stack, in one query — so each row can list its
  // own doses (with remove) without N per-row fetches. Grouped by supplement.
  const todayStr = todayIso();
  const scheduleDays = [...(supplements.data ?? []), ...otherActive].map(s => s.schedule?.tz ? todayIn(s.schedule.tz) : todayStr);
  const intakeDays = [todayStr, ...scheduleDays].sort();
  const intakeStart = intakeDays[0];
  const intakeEnd = intakeDays[intakeDays.length - 1];
  const todayIntakes = useQuery({
    queryKey: ["supplements", familyId, "today-intakes", activeMember, todayStr,
      ...(intakeStart === intakeEnd ? [] : [intakeStart, intakeEnd])],
    queryFn: () =>
      api.listSupplementIntakes(familyId!, {
        member_id: activeMember,
        start: intakeStart,
        end: intakeEnd,
      }),
    enabled: !!familyId && !!activeMember,
  });
  const dosesBySupp = useMemo(() => {
    const m: Record<string, SupplementIntake[]> = {};
    const days = new Map([...(supplements.data ?? []), ...otherActive].map(s => [s.id, s.schedule?.tz ? todayIn(s.schedule.tz) : todayStr]));
    for (const i of todayIntakes.data ?? []) {
      if (i.taken_on === days.get(i.supplement_id)) (m[i.supplement_id] ??= []).push(i);
    }
    // Newest first (by logged time), so the most recent dose is easy to undo.
    for (const k of Object.keys(m)) {
      m[k].sort((a, b) => (b.taken_at ?? "").localeCompare(a.taken_at ?? ""));
    }
    return m;
  }, [todayIntakes.data, supplements.data, otherActive, todayStr]);

  // First-run setup layer (before any regimen exists). One component, keyed per kind.
  const pageKey = isMed ? "medications" : "supplements";
  const suppEmpty = !linkedId && supplements.isSuccess && (supplements.data?.length ?? 0) === 0;
  const suppFirstRun = useShouldShowSetup(pageKey, suppEmpty);
  // Before the early return below: hooks run in the same order on every render.
  const historyNotesPrefix = useId();

  if (!activeUnit) return <LoadingScreen />;

  // Queries do not retry, so a REJECTED read is not loading: a failed stack read said "No
  // medications yet", and a failed people read left no person, so the stack read never started
  // and said the same. Today's doses likewise read "0/1 today" over a read that never answered —
  // an invitation to take a second dose — so they must be current, not merely cached. Each claim
  // below is made only from a read that landed.
  // (An empty household has nobody to read a stack for — that read never starts, and is not
  // "still loading".)
  const stackRead: ReadState<Supplement[]> =
    !activeMember && members.isSuccess ? { state: "known", value: [] } : readState(supplements);
  const todayRead = currentRead(todayIntakes);
  const all = stackRead.state === "known" ? stackRead.value.filter(s => s.member_id === activeMember) : [];
  const missingTarget = !!linkedId && stackRead.state === "known" && !all.some(s => s.id === linkedId);
  // A finished course drops out of the active stack into the "stopped/past" list.
  const stack = all.filter((s) => s.active && !s.course_complete);
  const historyNotes = historyExplanations(stack, todayIso(), historyNotesPrefix);
  const inactive = all.filter((s) => !s.active || s.course_complete);
  // Only from a landed read of today's doses; never counted in this page's own figures.
  const loggedElsewhere = todayRead.state === "known"
    ? otherActive.filter(s => dosesBySupp[s.id]?.some(isTaken))
    : [];
  const loggedElsewhereCard = loggedElsewhere.length > 0 && (
    <LoggedElsewhere
      label={isMed ? "Supplements logged today" : "Medications logged today"}
      items={loggedElsewhere}
      dosesBySupp={dosesBySupp}
    />
  );

  const person = members.data?.find((m) => m.id === activeMember);
  const forOther = !!person && !person.is_self && person.user_id !== user?.id;

  return (
    <div className="">
      <PageHeader
        title={title}
        actions={
          activeMember ? (
            <WriteGate>
              <QuickActionRouteScope>
              <AddSupplementDialog
                familyId={activeUnit.id}
                memberId={activeMember}
                person={person}
                kind={kind}
                open={addOpen}
                onOpenChange={setAddOpen}
              />
              </QuickActionRouteScope>
            </WriteGate>
          ) : undefined
        }
      />

      {activeMember && (
        <PageSetup
          pageKey={pageKey}
          icon={<Pill />}
          title={
            forOther
              ? isMed ? `Add ${person.display_name}'s medications` : `Add ${person.display_name}'s supplements`
              : isMed ? "Add your current medications" : "Add your supplements"
          }
          description={
            isMed
              ? "Add current medications to track doses, adherence, and reminders — like the preview behind this."
              : "Add vitamins, minerals, or supplements to build a stack and track adherence — like the preview behind this."
          }
          sample="list"
          empty={suppEmpty}
          action={
            <AddSupplementDialog
              familyId={activeUnit.id}
              memberId={activeMember}
              person={person}
              kind={kind}
              trigger={
                <Button>{isMed ? "Add medications" : "Add supplements"}</Button>
              }
            />
          }
        />
      )}

      {/* The setup card replaces the list, not a dose just logged of the other kind. */}
      {suppFirstRun && loggedElsewhereCard}
      {missingTarget && <p role="status" className="mb-4 text-sm">This item is no longer available.</p>}
      {!suppFirstRun &&
        (!activeMember && members.isError ? (
        <PollReadError
          message={sectionReadError("the people in this household")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      ) : stackRead.state === "pending" ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : stackRead.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError(`this person's ${noun}s`)}
          onRetry={() => void supplements.refetch()}
          checking={false}
        />
      ) : all.length === 0 ? (
        // After "Skip for now" (or for a read-only viewer) the page is plainly empty: the
        // compact canonical state, never a second blurred overlay repeating the setup copy. No
        // action of its own — the header's Add button is the one way in.
        <>
          <EmptyState
            icon={<Pill />}
            title={`No ${noun}s yet`}
            description={
              isMed
                ? "Medications you add appear here with their schedule, doses and reminders."
                : "Supplements you add appear here with their schedule and adherence."
            }
          />
          {loggedElsewhereCard}
        </>
      ) : (
        <>
          {todayRead.state === "unavailable" && stack.length > 0 && (
            <div className="mb-4">
              <PollReadError
                message={sectionReadError("today's doses")}
                onRetry={() => void todayIntakes.refetch()}
                checking={false}
              />
            </div>
          )}
          {stack.length === 0 ? (
            <p className="text-sm text-muted-foreground">No active {noun}s.</p>
          ) : (
            <div className="grid items-stretch gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
              {stack.map((s) => (
                <div
                  key={s.id}
                  id={linkedItemDomId(s.id)}
                  aria-current={s.id === linkedId || undefined}
                  className={cn("rounded-lg", s.id === linkedId && LINKED_ITEM_RING)}
                >
                  <SupplementRow
                    familyId={activeUnit.id}
                    memberId={activeMember}
                    supplement={s}
                    todayDoses={mapReadState(todayRead, () => dosesBySupp[s.id] ?? [])}
                    historyNoteId={historyNotes.idOf(s.id)}
                  />
                </div>
              ))}
            </div>
          )}
          {/* One explanation region for the list's "Building history" pills — each
              distinct sentence once, each pill described by its own. */}
          {historyNotes.notes.length > 0 && (
            <ul aria-label="Why some adherence figures are not shown yet" className="mt-3 space-y-1 text-sm text-muted-foreground">
              {historyNotes.notes.map((n) => (
                <li key={n.id} id={n.id}>{n.text}</li>
              ))}
            </ul>
          )}

          {loggedElsewhereCard}

          {/* One shared intake-history card below the stack (the design's layout) — pick which
              regimen with the chips; defaults to a compact 30-day strip. */}
          {(() => {
            const historySupp = missingTarget ? undefined : all.find(s => s.id === historyId) ?? stack[0];
            if (!historySupp) return null;
            return (
              <SectionCard className="mt-5" label={`${historySupp.name} · Intake`}>
                {all.length > 1 && (
                  <div className="mb-3 flex flex-wrap gap-2">
                    {all.map((s) => {
                      const active = s.id === historySupp.id;
                      return (
                        <button
                          key={s.id}
                          type="button"
                          aria-pressed={active}
                          onClick={() => setHistorySelection({ owner: historyOwner, id: s.id })}
                          className={cn(
                            "rounded-full border px-3 py-1 text-[12px] font-semibold transition-colors",
                            active
                              ? "border-primary/30 bg-accent text-primary"
                              : "border-border bg-card text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {s.name}
                        </button>
                      );
                    })}
                  </div>
                )}
                <IntakeHistory key={`${historyOwner}:${historySupp.id}`} familyId={activeUnit.id} supplement={historySupp} personName={members.data?.find(m => m.id === activeMember)?.display_name ?? "Someone"} />
              </SectionCard>
            );
          })()}

          {isMed && activeMember && flag("trigger_finder") && (
            <div className="mt-5">
              <MedChangeCard familyId={activeUnit.id} memberId={activeMember} />
            </div>
          )}

          {inactive.length > 0 && (
            <div className="mt-4">
              <InactiveList key={historyOwner} familyId={activeUnit.id} items={inactive} noun={noun} linkedId={linkedId} />
            </div>
          )}
        </>
      ))}

      {/* Below the list, in every state: today's doses stay first, and someone with no
          medications yet is who this line is for. */}
      {isMed && flag("treatments") && (
        <p className="mt-5 text-sm">
          <Link
            to={activeMember ? `/treatments/${activeMember}` : "/treatments"}
            className="text-primary hover:underline"
          >
            {TREATMENT_CYCLES_POINTER}
          </Link>
        </p>
      )}
    </div>
  );
}

/** Collapsed list of stopped (inactive) supplements/medications, each reactivatable. */
function InactiveList({
  familyId,
  items,
  noun,
  linkedId,
}: {
  familyId: string;
  items: Supplement[];
  noun: string;
  linkedId: string;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [open, setOpen] = useState(items.some(s => s.id === linkedId));
  const restart = useRegimenRestart(familyId, {
    onStarted: () => {
      qc.invalidateQueries({ queryKey: ["supplements", familyId] });
      toast.success(regimenVocabulary(noun).start);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not reactivate."),
  });
  return (
    <Card className="overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-[18px] py-3.5 text-sm font-semibold"
      >
        <span>
          Stopped {noun}s ({items.length})
        </span>
        <span className="text-[12px] font-semibold text-primary">{open ? "Hide" : "Show"}</span>
      </button>
      {open && (
        <div className="border-t border-border px-[18px]">
          <DividedList>
            {items.map((s) => (
              <div key={s.id} id={linkedItemDomId(s.id)} aria-current={s.id === linkedId || undefined}
                className={cn("rounded-lg", s.id === linkedId && LINKED_ITEM_RING)}>
              <ListRow
                wrap
                className="flex-col items-start sm:flex-row sm:items-center"
                title={s.name}
                subtitle={`${s.dose ? `${s.dose} ${s.dose_unit ?? ""} · ` : ""}${
                  s.ended_on ? `${regimenVocabulary(noun).stopped} ${formatDate(s.ended_on)}` : regimenVocabulary(noun).stopped
                }`}
                trailing={
                  <span className="flex items-center gap-2">
                    <UnderstandRecordButton
                      familyId={familyId}
                      source={{ kind: "supplement", id: s.id }}
                      excluded={s.exclude_from_processing}
                    />
                    <WriteGate>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={restart.isPending}
                        onClick={() => restart.start(s)}
                      >
                        {regimenVocabulary(noun).start}
                      </Button>
                    </WriteGate>
                  </span>
                }
              />
              </div>
            ))}
          </DividedList>
        </div>
      )}
      {restart.dialog}
    </Card>
  );
}

/** The list's distinct "why no figure yet" sentences: each once, with a stable id
 *  each pill points at. */
function historyExplanations(rows: Supplement[], todayIso: string, prefix: string) {
  const notes: { id: string; text: string }[] = [];
  const byRow = new Map<string, string>();
  for (const s of rows) {
    const text = regimenHistoryMessage(s, todayIso);
    if (!text) continue;
    let note = notes.find((n) => n.text === text);
    if (!note) {
      note = { id: `${prefix}-history-${notes.length}`, text };
      notes.push(note);
    }
    byRow.set(s.id, note.id);
  }
  return { notes, idOf: (id: string) => byRow.get(id) };
}

/** Adherence over the last 30 days, as the design's circular ring gauge. As-needed
 *  regimens (no per-day target) have no meaningful adherence, so they keep a muted pill —
 *  and so does a scheduled regimen the server declined to score (too little history, or
 *  nothing expected yet: created on a non-dose day, most of a 12-weekly cycle). The two are
 *  different statements: only an as-needed SCHEDULE says "As needed"; collapsing them
 *  called a medication added today "As needed". */
function AdherencePill({ supplement, asNeeded, describedBy }: {
  supplement: Supplement;
  asNeeded: boolean;
  /** The id of this row's sentence in the list's one explanation region. */
  describedBy?: string;
}) {
  if (asNeeded || supplement.adherence_30d == null) {
    // aria-describedby on a plain span is not reliably announced, so the sentence also rides
    // inside the pill for screen readers; the visible notes region below lists it once.
    const reason = asNeeded ? null : regimenHistoryMessage(supplement, todayIso());
    return (
      <span
        aria-describedby={asNeeded ? undefined : describedBy}
        className="shrink-0 self-start rounded-full bg-muted px-2.5 py-1 text-[11px] font-semibold text-muted-foreground"
      >
        {asNeeded ? "As needed" : ADHERENCE_BUILDING}
        {reason && <span className="sr-only">: {reason}</span>}
      </span>
    );
  }
  return (
    <AdherenceRing
      value={supplement.adherence_30d}
      size={52}
      label={`30-day adherence ${Math.round(supplement.adherence_30d * 100)}%`}
    />
  );
}

/** Leading icon for the daily status pill, chosen by the supplement's time-of-day. */
const TIMING_ICONS: Record<string, LucideIcon> = {
  morning: Sunrise,
  noon: Sun,
  afternoon: Sun,
  evening: Sunset,
  night: Moon,
  bedtime: Bed,
};

function SupplementRow({
  familyId,
  memberId,
  supplement,
  todayDoses,
  historyNoteId,
}: {
  familyId: string;
  memberId: string;
  supplement: Supplement;
  /** Unknown until today's doses have been READ: "0/1 today" over a failed read invited a second
   *  dose, so the progress and the one-tap log wait for it. */
  todayDoses: ReadState<SupplementIntake[]>;
  /** The id of this row's "Building history" sentence in the list's explanation region. */
  historyNoteId?: string;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const vocabulary = regimenVocabulary(supplement.kind);
  const [logEarlier, setLogEarlier] = useState(false);
  const [earlierDate, setEarlierDate] = useState(todayIso);
  const [earlierTime, setEarlierTime] = useState(() => zonedHhmm(new Date().toISOString()));
  const today = todayIso();
  const currentTime = zonedHhmm(new Date().toISOString());
  const validEarlier = earlierDate && earlierTime && earlierDate <= today &&
    (earlierDate < today || earlierTime <= currentTime);

  // Prefix-match invalidation refreshes BOTH the stack and today's-doses queries
  // (["supplements", familyId, ...]).
  const invalidate = () => qc.invalidateQueries({ queryKey: ["supplements", familyId] });
  // Every intake write carries this key, so IntakeHistory holds removal controls while a
  // row dose is in flight and its history still describes the pre-write day.
  const intakeKey = intakeMutationKey(familyId, supplement.id);


  // Logging is always **additive** — one tap = one dose, stamped with the time so the
  // chip can show it. It never deletes; removal is an explicit per-dose action below.
  const logDoseErrorId = useId();
  const logDose = useFormWrite<{ payload: Parameters<typeof api.logSupplement>[2]; target: string }, Awaited<ReturnType<typeof api.logSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "supplement-intakes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logSupplement(owner.familyId, body.target, body.payload, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      return invalidate();
    },
  });

  function submitLogDose() {
    const capturedBody: { payload: Parameters<typeof api.logSupplement>[2]; target: string } = { payload: { taken_at: new Date().toISOString() }, target: supplement.id };
    logDose.correct(capturedBody);
    void logDose.submit(capturedBody);
  }

  // Log a forgotten/backdated dose at a chosen date + time.
  const logEarlierDoseErrorId = useId();
  const logEarlierDose = useFormWrite<{ payload: Parameters<typeof api.logSupplement>[2]; target: string }, Awaited<ReturnType<typeof api.logSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "supplement-intakes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logSupplement(owner.familyId, body.target, body.payload, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      setLogEarlier(false);
      setEarlierDate(todayIso());
      setEarlierTime(zonedHhmm(new Date().toISOString()));
      toast.success("Dose logged");
      // Held until the re-read lands, like Log dose: "0/1 today" is stale until it does.
      return invalidate();
    },
  });

  function submitLogEarlierDose() {
    const takenAt = zonedIso(earlierDate, earlierTime);
    const capturedBody: { payload: Parameters<typeof api.logSupplement>[2]; target: string } = { payload: {
          taken_on: quickDoseDay(supplement, takenAt, earlierDate),
          taken_at: takenAt,
        }, target: supplement.id };
    logEarlierDose.correct(capturedBody);
    void logEarlierDose.submit(capturedBody);
  }

  // Explicit undo — remove one specific logged dose (the chip's ✕).
  const removeIntake = useMutation({
    mutationKey: intakeKey,
    mutationFn: (intakeId: string) => api.deleteSupplementIntake(familyId, intakeId),
    onSuccess: invalidate,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not update."),
  });

  const busy = logDose.editsLocked || removeIntake.isPending || logEarlierDose.editsLocked;

  const stop = useMutation({
    mutationFn: () =>
      // No `ended_on`: the server ends the period on the schedule's own day.
      api.updateSupplement(familyId, supplement.id, { active: false }),
    onSuccess: () => {
      invalidate();
      toast.success(vocabulary.stopped);
      setConfirmStop(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not update."),
  });
  const restart = useRegimenRestart(familyId, {
    onStarted: () => {
      invalidate();
      toast.success(vocabulary.start);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not update."),
  });

  const del = useMutation({
    mutationFn: () => api.deleteSupplement(familyId, supplement.id),
    onSuccess: () => {
      invalidate();
      toast.success("Removed");
      setConfirmDelete(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not remove."),
  });

  const schedule = scheduleOf(supplement, today);
  // A pre-schedule time of day ("morning") shows only while no dose says when itself.
  const legacyTiming = slotsCarryWhen(schedule) ? null : supplement.timing;
  const sourceUrl = safeHttpUrl(supplement.source_url);
  const meta = supplementSummary(supplement, today);
  // Medications carry route + prescriber (a tertiary line, like the reference card).
  const clinicalLine = [supplement.route, supplement.prescriber].filter(Boolean).join(" · ");

  // Today's progress drives the indicator only — it never caps logging. A scheduled item has
  // a numeric target (doses per dose day); as-needed (null) just counts what's logged. On a
  // non-dose day (weekdays, every few days, a cycle's off week) there is nothing to hit, so
  // the chip says so instead of a 0/1 that reads as a miss.
  const target = supplement.target_per_day;
  const doses = todayDoses.state === "known" ? todayDoses.value : [];
  const count = doses.filter(isTaken).length;
  const skipped = doses.length - count;
  const nextDueText = regimenNextDueLabel(supplement, todayDoses.state === "known" ? doses.length : null, new Date());
  const dueToday = target == null || isDueToday(supplement, today);
  // Only from today's doses as READ: "0/1 today" over a failed read invited a second dose.
  const met = todayDoses.state === "known" && (target != null ? count >= target : count > 0);
  const done = dueToday && met;
  // "Log dose" is the primary action only while today's doses are still owed.
  const owed = dueToday && !met && (target == null || doses.length < target);
  // "Not due today" is the schedule's own fact, so it needs no read; a count does.
  const progressLabel = !dueToday
    ? "Not due today"
    : todayDoses.state === "pending"
      ? "Checking today…"
      : todayDoses.state === "unavailable"
        ? "Couldn't check today"
        : target != null
          ? `${count}/${target} today${skippedSuffix(skipped)}`
          : count > 0
            ? `${count} logged today${skippedSuffix(skipped)}`
            : `none logged today${skippedSuffix(skipped)}`;

  return (
    <SectionCard
      className={cn("flex h-full flex-col", !supplement.active && "border-dashed bg-muted/40")}
      bodyClassName="flex flex-1 flex-col gap-3.5"
    >
      {/* header: name + meta + adherence pill + menu (no leading dot — status reads from the
          adherence ring + the n/target chip, per the design's cleaner card). */}
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 basis-full sm:basis-0 flex-1 [overflow-wrap:anywhere]">
          <div className="flex flex-wrap items-center gap-1.5">
            <p className="text-[15px] font-semibold" title={supplement.name}>
              {supplement.name}
            </p>
            {supplement.brand && (
              <span
                className="text-[12px] font-medium text-muted-foreground"
                title={supplement.brand}
              >
                {supplement.brand}
              </span>
            )}
            {!supplement.active && (
              <Badge variant="outline" className="font-normal">
                {vocabulary.stopped}
              </Badge>
            )}
            {supplement.supplement_class && supplement.supplement_class !== "other" && (
              <Badge variant="outline" className="font-normal text-[11px]">
                {regimenClassLabel(supplement.kind, supplement.supplement_class)}
              </Badge>
            )}
            {supplement.code_system === "unii" && supplement.unii_code && (
              <Badge
                variant="outline"
                className="font-normal text-[11px]"
                title={`Coded as UNII ${supplement.unii_code}`}
              >
                UNII
              </Badge>
            )}
            {supplement.exclude_from_processing && (
              <Badge
                variant="outline"
                className="gap-1 font-normal text-[11px]"
                title="Kept private"
              >
                <Lock className="size-3" aria-hidden /> Kept private
              </Badge>
            )}
          </div>
          {meta && (
            <p className="text-[12px] font-medium text-muted-foreground" title={meta}>
              {meta}
            </p>
          )}
          {clinicalLine && (
            <p
              className="min-h-[2.6em] break-words text-[11.5px] font-medium leading-tight text-ink-3"
              title={clinicalLine}
            >
              {clinicalLine}
            </p>
          )}
          {supplement.storage && (
            <p className="text-[11.5px] text-ink-3">Storage: {supplement.storage}</p>
          )}
          {sourceUrl && (
            <a
              href={sourceUrl}
              target="_blank"
              rel="noopener noreferrer"
              onClick={(e) => e.stopPropagation()}
              className="mt-0.5 inline-flex max-w-full items-center gap-1 text-[12px] font-medium text-primary hover:underline"
            >
              <ExternalLink className="size-3 shrink-0" aria-hidden />
              <span className="truncate">Source</span>
            </a>
          )}
        </div>

        <AdherencePill supplement={supplement} asNeeded={schedule.pattern === "as_needed"} describedBy={historyNoteId} />

        <UnderstandRecordButton
          familyId={familyId}
          source={{ kind: "supplement", id: supplement.id }}
          excluded={supplement.exclude_from_processing}
        />

        <WriteGate>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon" className="-mr-2 -mt-1 size-8" aria-label={vocabulary.actions}>
                <MoreVertical className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <AddSupplementDialog
                familyId={familyId}
                memberId={memberId}
                supplement={supplement}
                trigger={
                  <DropdownMenuItem onSelect={(e) => e.preventDefault()}>
                    <Pencil /> Edit
                  </DropdownMenuItem>
                }
              />
              <DropdownMenuItem onSelect={() => supplement.active ? setConfirmStop(true) : restart.start(supplement)}>
                <Power /> {supplement.active ? vocabulary.stop : vocabulary.start}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="text-destructive focus:text-destructive"
                onSelect={() => setConfirmDelete(true)}
              >
                <Trash2 /> Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </WriteGate>
      </div>

      {nextDueText && (
        <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{nextDueText}</p>
      )}

      {/* TODAY — additive logging: a fixed bottom action row so every card's controls
          align on the same horizontal line. Log dose on the left, the n/target progress
          pill + today's dose chips (chips slot is always present — empty keeps the row
          aligned across cards), Earlier… on the right. Logging is always additive; the
          per-dose ✕ removes a specific dose. */}
      {supplement.active && (
        <div className="mt-auto flex flex-wrap items-center justify-between gap-2">
          <WriteGate block>
            <Button
              size="sm"
              variant={owed ? "default" : "outline"}
              onClick={() => submitLogDose()}
              disabled={busy || todayDoses.state !== "known"}
              className="shrink-0"
            >
              {logDose.busy && (
                <Spinner className={cn("size-4", owed && "text-primary-foreground")} />
              )}
              Log dose
            </Button>
          </WriteGate>

          <div className="flex min-w-0 flex-1 flex-wrap items-center justify-center gap-1.5">
            <span
              className={cn(
                "inline-flex max-w-full items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-semibold tabular-nums",
                done ? "bg-sage-tint text-sage" : "bg-muted text-muted-foreground",
              )}
            >
              {(() => {
                const TimingIcon = legacyTiming ? TIMING_ICONS[legacyTiming] : undefined;
                if (TimingIcon) return <TimingIcon className="size-3.5" aria-hidden />;
                return done ? <Check className="size-3.5" aria-hidden /> : null;
              })()}
              {progressLabel}
            </span>
            {doses.map((d) => (
              <span
                key={d.id}
                className="inline-flex items-center gap-1 rounded-full bg-muted py-0.5 pl-2.5 pr-1 text-[12px] font-medium text-muted-foreground"
                title={`${isTaken(d) ? "Logged" : "Skipped"} ${d.taken_at ? formatDateTime(d.taken_at) : `on ${formatDate(d.taken_on)}`}${d.source !== "manual" ? ` · ${d.source}` : ""}`}
              >
                {doseChipLabel(doseTime(d), d.dose, !isTaken(d))}
                <WriteGate>
                  <button
                    type="button"
                    aria-label={removeDoseLabel(doseTime(d), !isTaken(d))}
                    title={removeDoseLabel(doseTime(d), !isTaken(d))}
                    disabled={busy}
                    onClick={() => removeIntake.mutate(d.id)}
                    className="inline-flex min-h-[24px] min-w-[24px] items-center justify-center rounded-full p-0.5 transition-colors hover:bg-card hover:text-foreground disabled:opacity-40"
                  >
                    <X className="size-3" />
                  </button>
                </WriteGate>
              </span>
            ))}
          </div>

          <WriteGate block>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => setLogEarlier((v) => !v)}
              aria-expanded={logEarlier}
              className="max-w-full whitespace-normal"
            >
              <Clock className="size-3.5" /> Earlier…
            </Button>
          </WriteGate>
        </div>
      )}

      <FormWriteError id={logDoseErrorId} nothingToCorrect write={logDose} onRetry={logDose.retry} onStartNewAfterReview={logDose.startNewAfterReview} />
      <FormWriteError id={logEarlierDoseErrorId} write={logEarlierDose} onRetry={logEarlierDose.retry} onStartNewAfterReview={logEarlierDose.startNewAfterReview} />
      {logEarlier && (
        <fieldset disabled={logEarlierDose.editsLocked} aria-describedby={logEarlierDoseErrorId} className="flex flex-wrap items-end gap-2">
          <Input
            type="date"
            value={earlierDate}
            max={today}
            onChange={(e) => setEarlierDate(e.target.value)}
            className="w-auto"
            aria-label="Date the dose was taken"
          />
          <Input
            type="time"
            value={earlierTime}
            max={earlierDate === today ? currentTime : undefined}
            onChange={(e) => setEarlierTime(e.target.value)}
            className="w-auto"
            aria-label="Time the dose was taken"
          />
          <Button
            size="sm"
            onClick={() => submitLogEarlierDose()}
            disabled={logEarlierDose.busy || !validEarlier}
          >
            {logEarlierDose.busy && <Spinner className="size-4 text-primary-foreground" />}
            Log
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setLogEarlier(false)}>
            Cancel
          </Button>
        </fieldset>
      )}

      {supplement.supply && <SupplyPanel familyId={familyId} memberId={memberId} supplement={supplement} />}

      <ConfirmDialog
        open={confirmStop}
        onOpenChange={setConfirmStop}
        title={vocabulary.stop}
        description={vocabulary.stopConfirmation(supplement.name)}
        confirmLabel={vocabulary.stop}
        cancelLabel={vocabulary.keepTaking}
        loading={stop.isPending}
        onConfirm={() => stop.mutate()}
      />
      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={`Delete ${supplement.name}?`}
        description={vocabulary.deleteDescription}
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => del.mutate()}
      />
      {restart.dialog}
    </SectionCard>
  );
}

/** Per-day adherence. Selecting a date only inspects recorded history. */
function IntakeHistory({ familyId, supplement, personName }: { familyId: string; supplement: Supplement; personName: string }) {
  useFormatPreferences();
  const { canEdit } = useUnitRole();
  const [open, setOpen] = useState(true);
  const [range, setRange] = useState<TimeRangeSel>({ preset: "1y" });
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const live = useRef(true);
  const epoch = useRef(sessionEpoch());
  const [retired, setRetired] = useState(false);
  const qc = useQueryClient();
  useEffect(() => {
    live.current = true;
    const retire = () => { live.current = false; setRetired(true); setSelectedDate(null); };
    window.addEventListener(SESSION_ENDED_EVENT, retire);
    return () => { live.current = false; window.removeEventListener(SESSION_ENDED_EVENT, retire); };
  }, []);
  const current = () => live.current && epoch.current === sessionEpoch();
  // The day a dose taken now is filed on, which can be ahead of the account's.
  const today = quickDoseDay(supplement, new Date().toISOString(), todayIso());
  const rangeStart = range.preset === "custom" && range.start && range.end
    ? [range.start, range.end].sort()[0]
    : rangeDays(range) != null ? addDays(today, -rangeDays(range)!) : undefined;
  // Explicit dates override the API's default year. Keep the fetched bounds with the rows;
  // switching to All must never certify older dates from the cached year's response.
  const requestStart = [rangeStart ?? supplement.started_on ?? "1900-01-01", today].sort()[0];
  const intakes = useQuery({
    queryKey: ["supplements", familyId, "intakes", supplement.id, requestStart, today],
    queryFn: async () => {
      const rows = await api.listSupplementIntakes(familyId, { supplement_id: supplement.id, start: requestStart, end: today });
      if (!current()) throw new Error("History context changed");
      return { rows, start: requestStart, end: today };
    },
    enabled: open && !retired,
  });
  const history = mapReadState(currentRead(intakes), value => value.rows);
  const writing = useIsMutating({ mutationKey: intakeMutationKey(familyId, supplement.id) }) > 0;
  const remove = useMutation({
    mutationKey: intakeMutationKey(familyId, supplement.id),
    mutationFn: async (id: string) => {
      if (!current() || !canEdit || history.state !== "known" || writing) throw new Error("History context changed");
      await api.deleteSupplementIntake(familyId, id);
    },
    onSuccess: async () => { if (current()) await qc.invalidateQueries({queryKey: ["supplements", familyId]}); },
  });
  const locked = history.state !== "known" || retired;
  const select = (date: string, element: HTMLElement) => {
    trigger.current = element; navigation.activate(date); setSelectedDate(date);
  };
  const dismiss = () => {
    setSelectedDate(null);
    requestAnimationFrame(() => {
      if (!current()) return;
      if (trigger.current?.isConnected) trigger.current.focus();
      else navigation.focus();
    });
  };

  const taken = (intakes.data?.rows ?? []).filter(isTaken);
  const skipped = (intakes.data?.rows ?? []).filter((i) => !isTaken(i) && i.taken_on >= (rangeStart ?? "")).length;
  // Per-day counts + each dose's clock time and recorded amount (for the hover tooltip).
  const byDay = new Map<string, { count: number; times: string[] }>();
  for (const i of taken) {
    const e = byDay.get(i.taken_on) ?? { count: 0, times: [] };
    e.count += 1;
    if (i.taken_at) e.times.push(doseChipLabel(formatTime(i.taken_at), i.dose));
    else if (i.dose?.trim()) e.times.push(doseChipLabel("time not recorded", i.dose));
    byDay.set(i.taken_on, e);
  }
  const asNeeded = supplement.frequency === "as_needed" || supplement.target_per_day == null;
  // Doses per dose day (the legend's partial/missed wording).
  const target = supplement.target_per_day ?? 1;
  // Each day's OWN target from the schedule: 0 on a non-dose day (a weekly item's other six
  // days, a cycle's off week, a pause, a day under an older schedule), which adherenceDayLevel
  // never counts as a miss.
  const schedule = scheduleOf(supplement, today);
  const dayTarget = (d: string) => doseTarget(supplement, schedule, d) ?? 0;
  // The regimen's active window: don't count days before it started (or after it ended) as
  // missed. Fall back to the earliest logged intake, else today, so a supplement with no
  // start date never paints its whole pre-history orange.
  const firstIntake = taken
    .map((i) => i.taken_on)
    .sort((a, b) => a.localeCompare(b))[0];
  const effStart = supplement.started_on ?? firstIntake ?? today;
  const endedOn = supplement.ended_on;
  // The span adherenceDayLevel paints: days outside it are "off" whatever was logged.
  const inSpan = (d: string) => d >= effStart && !(endedOn && d > endedOn);
  // Window start from the shared picker; "all" falls back to the regimen start.
  const windowStart = rangeStart ?? effStart;
  const navigation = useDateGrid(windowStart <= today ? windowStart : today, today, today, "heatmap");

  // Build week columns (7 rows = Sun…Sat) covering the window, GitHub-style.
  const gridStart = addDays(windowStart, -new Date(`${windowStart}T00:00:00`).getDay());
  const weeks: string[][] = [];
  for (let cur = gridStart; cur <= today; ) {
    const col: string[] = [];
    for (let d = 0; d < 7; d++) {
      col.push(cur);
      cur = addDays(cur, 1);
    }
    weeks.push(col);
  }
  const inWindow = (d: string) => d >= windowStart && d <= today;
  const level = (d: string) =>
    underEarlierSchedule(supplement, d) && !asNeeded ? "off" : adherenceDayLevel(d, byDay.get(d)?.count ?? 0, {
      asNeeded,
      target: dayTarget(d),
      effStart,
      endedOn,
      today,
    });
  // Green when the full day's target was taken, orange for an incomplete (missed/partial) day,
  // muted for days off the schedule or still in progress.
  const cellClass = (lvl: "full" | "incomplete" | "off") =>
    lvl === "full" ? "bg-sage" : lvl === "incomplete" ? "bg-ochre" : "bg-muted hover:bg-sage/25";

  // Adherence summary over the window.
  const windowList: string[] = [];
  for (let d = windowStart; d <= today; d = addDays(d, 1)) windowList.push(d);
  const fullCount = windowList.filter((d) => level(d) === "full").length;
  const partialCount = windowList.filter((d) => level(d) === "incomplete").length;

  // Month labels above the columns (shown where a column's first in-window day starts a month).
  const monthLabel = (col: string[]): string => {
    const first = col.find(inWindow);
    if (!first) return "";
    return Number(first.slice(8, 10)) <= 7 ? formatDate(first, { month: "short" }) : "";
  };

  return (
    <Collapsible.Root open={open} onOpenChange={setOpen}>
      <Collapsible.Trigger className="flex items-center gap-1 text-[12px] font-semibold text-muted-foreground transition-colors hover:text-foreground">
        <ChevronDown className={cn("size-3.5 transition-transform", open && "rotate-180")} />
        Intake history
      </Collapsible.Trigger>
      {navigation.announcement && <p role="status" className="sr-only">{navigation.announcement}</p>}
      <Collapsible.Content>
        {history.state === "pending" ? (
          <p className="py-3 text-xs text-muted-foreground">Loading…</p>
        ) : history.state === "unavailable" ? (
          <div className="pt-3">
            <PollReadError
              message="Dose history is unavailable. Try again."
              onRetry={() => void intakes.refetch()}
              checking={false}
            />
          </div>
        ) : (
          <div className="space-y-3 pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-muted-foreground">
                {fullCount} full{partialCount > 0 ? ` · ${partialCount} incomplete` : ""} day
                {fullCount + partialCount === 1 ? "" : "s"}{" "}
                {range.preset === "all"
                  ? "all time"
                  : range.preset === "custom"
                    ? `since ${formatDate(windowStart, { year: "numeric", month: "short", day: "numeric" })}`
                    : `in the last ${rangeDays(range)} days`}
                {skipped > 0 && ` · ${skipped} ${skipped === 1 ? "dose" : "doses"} skipped`}
              </p>
              <TimeRangeChips value={range} onChange={v => { setSelectedDate(null); setRange(v); }} />
              {windowStart <= today
                ? <label className="text-xs">Choose date<Input type="date" aria-label="Choose date" min={windowStart} max={today} value={selectedDate ?? ""} onChange={e => { if (e.target.value && e.currentTarget.validity.valid) select(e.target.value, e.currentTarget); }} /></label>
                : <p className="text-xs text-muted-foreground">No history dates in this range.</p>}
            </div>

            <div className="overflow-x-auto">
              <div className="inline-flex flex-col gap-1">
                {/* month labels */}
                <div className="flex gap-[3px] pl-0">
                  {weeks.map((col, i) => (
                    <div
                      key={`m${i}`}
                      className="w-3 whitespace-nowrap text-[9px] leading-none text-muted-foreground"
                    >
                      {monthLabel(col)}
                    </div>
                  ))}
                </div>
                <div role="grid" aria-label="Intake history" aria-rowcount={7} aria-colcount={weeks.length} className="flex flex-col gap-[3px]">
                  {Array.from({ length: 7 }, (_, row) => (
                    <div role="row" key={row} className="flex gap-[3px]">
                      {weeks.map((col, ci) => {
                        const d = col[row];
                        if (!inWindow(d)) return <div role="gridcell" aria-rowindex={row + 1} aria-colindex={ci + 1} key={d} className="size-3" />;
                        const e = byDay.get(d);
                        const n = e?.count ?? 0;
                        const status = `${n} taken · ${!inSpan(d) ? "outside active period" : asNeeded ? "as needed" : doseTargetLabel(supplement, schedule, d)}`;
                        const unknownTime = (intakes.data?.rows ?? []).some(i => i.taken_on === d && !i.taken_at && !i.dose?.trim());
                        const times = [...(e?.times ?? []), ...(unknownTime ? ["time not recorded"] : [])].join(", ");
                        const description = `${formatDate(d, { weekday: "long", month: "long", day: "numeric" })} — ${status} · ${personName} · ${supplement.name}${times ? ` · ${times}` : ""}`;
                        return <div role="gridcell" aria-rowindex={row + 1} aria-colindex={ci + 1} aria-selected={selectedDate === d} key={d}>
                          <button {...navigation.button(d)} type="button" disabled={locked}
                            onClick={e => select(d, e.currentTarget)} data-history-date={d}
                            aria-label={description} title={description}
                            className={cn("block size-3 rounded-[2px] border border-transparent forced-colors:border-[CanvasText] motion-reduce:transition-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50",
                              selectedDate === d && "outline outline-2 outline-offset-2", cellClass(level(d)))} />
                        </div>;
                      })}
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* TWIN: Android SupplementsScreen IntakeHeatmap ↔ iOS SupplementDialogs IntakeHeatmap. */}
            <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
              <span className="flex items-center gap-1">
                <span className="size-3 shrink-0 rounded-[2px] bg-muted" /> not yet complete today / not scheduled / earlier schedule / outside active period
              </span>
              {!asNeeded && (
                <span className="flex items-center gap-1">
                  <span className="size-3 rounded-[2px] bg-ochre" /> {target > 1 ? "partial" : "missed"}
                </span>
              )}
              <span className="flex items-center gap-1">
                <span className="size-3 rounded-[2px] bg-sage" /> {asNeeded ? "taken" : "full"}
              </span>
              <span className="ml-auto">Select a day to inspect</span>
            </div>
          </div>
        )}
      </Collapsible.Content>
      <RegimenDaySheet open={!!selectedDate && !retired} onOpenChange={v => { if (!v) dismiss(); }}
        date={selectedDate ?? today} personName={personName} supplement={supplement} history={history} coverage={intakes.data}
        canEdit={canEdit && !writing && !intakes.isFetching} onRemove={id => remove.mutateAsync(id)} onRetry={() => void intakes.refetch()} />
    </Collapsible.Root>
  );
}

/** The other kind's doses logged today: the quick dose dialog logs either kind from this page,
 *  so a dose it logged here must not just vanish. Each row opens its own regimen.
 *  TWIN: Android SupplementsScreen `loggedElsewhereSection`, iOS `LoggedElsewhereSection`. */
function LoggedElsewhere({ label, items, dosesBySupp }: {
  label: string;
  items: Supplement[];
  dosesBySupp: Record<string, SupplementIntake[]>;
}) {
  return (
    <SectionCard className="mt-5" label={label}>
      <ul className="flex flex-col gap-1.5">
        {items.map(s => {
          const dose = doseLabel(s.dose, s.dose_unit);
          const times = (dosesBySupp[s.id] ?? []).filter(isTaken).map(d => doseChipLabel(doseTime(d), d.dose)).reverse().join(", ");
          return (
            <li key={s.id} className="flex items-center gap-2 text-[13.5px]">
              <Check aria-hidden="true" className="size-4 shrink-0 text-sage" strokeWidth={3} />
              <span className="min-w-0 [overflow-wrap:anywhere]">
                <Link to={regimenItemPath(s)} className="font-semibold hover:underline">{s.name}</Link>
                {dose && <span> · {dose}</span>}
                {s.exclude_from_processing && <Badge variant="outline">Kept private</Badge>}
                <span className="text-muted-foreground"> · Taken {times}</span>
              </span>
            </li>
          );
        })}
      </ul>
    </SectionCard>
  );
}

/** The mutation key every write of one regimen's intakes shares (row and heatmap alike). */
const intakeMutationKey = (familyId: string, supplementId: string) =>
  ["supplement-intake", familyId, supplementId] as const;

/** A dose chip's label: the local clock time it was logged at, or "logged" when an
 *  older dose has no recorded time. */
function doseTime(d: SupplementIntake): string {
  if (!d.taken_at) return "logged";
  return formatTime(d.taken_at);
}

function addDays(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() + n);
  const pad = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
