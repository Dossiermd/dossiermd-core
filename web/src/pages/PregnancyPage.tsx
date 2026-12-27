import { measurementRequestBounds } from "@/lib/timeRange";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { sessionEpoch } from "@/lib/api";
import { useId } from "react";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Baby, Footprints, Leaf, Timer, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { PollReadError } from "@/components/PollReadError";
import { PageHeader } from "@/components/PageHeader";
import { KeepPrivateSwitch } from "@/components/KeepPrivateSwitch";
import { WriteGate } from "@/components/WriteGate";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, IconTile, SectionCard, SectionLabel, Segmented } from "@/components/ui/section";
import { measurementForComputation } from "@/lib/units";
import { FormError } from "@/components/ui/form-error";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  type GestAge,
  contractionStats,
  gestationalAge,
  dueDate,
  kickStats,
  MAX_GESTATION_DAYS,
  TRIMESTER_LABEL,
  weekInfo,
} from "@/lib/pregnancy";
import { addDaysIso, analyzeCycles } from "@/lib/cycle";
import type { Schemas } from "@/lib/schema";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import { readState, sectionReadError, type ReadState } from "@/lib/readState";
import { eventTypeLabel, isReminderEvent } from "@/lib/schedule";
import type { MetricType, Pregnancy, PregnancyLog } from "@/lib/types";
import { cn, effectiveTimeZone, formatDate, formatDateTime, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

export function PregnancyPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/pregnancy", selfId });

  const pregnancies = useQuery({
    queryKey: ["pregnancies", familyId, activeMember],
    queryFn: ({ signal }) => historyWindow((page) => api.listPregnancies(familyId!, activeMember, page), signal),
    enabled: !!familyId && !!activeMember,
  });
  const active = pregnancies.data?.items.find((p) => p.active) ?? null;

  const logs = useQuery({
    queryKey: ["pregnancy-logs", familyId, active?.id],
    // Newest first: the recent list, kick stats and the contraction timer read the newest rows.
    queryFn: ({ signal }) => historyWindow((page) => api.listPregnancyLogs(familyId!, active!.id, undefined, page), signal),
    enabled: !!familyId && !!active,
    select: (history) => history.items,
  });

  const invalidate = () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: ["pregnancies", familyId] }),
      qc.invalidateQueries({ queryKey: ["pregnancy-logs", familyId] }),
    ]);

  if (!activeUnit) return <LoadingScreen />;
  const ga = active ? gestationalAge(active, today()) : null;

  const person = members.data?.find((m) => m.id === activeMember);

  return (
    <div className="">
      <PageHeader
        title="Pregnancy"
        description={(members.data?.length ?? 0) > 1 && person ? `For ${person.display_name}` : undefined}
      />

      {/* `isPending` not `isLoading`: the query is disabled until activeMember resolves, and a
          disabled query reports isLoading=false — which flashed the "start tracking" form over
          a live pregnancy on every cold load. A failed fetch must not look like "no pregnancy"
          either, so errors get their own branch. A failed PEOPLE read leaves no person, so the
          pregnancy read never starts and `isPending` is true for good — answer it here. */}
      <StartPregnancy key={`${sessionEpoch()}|${user?.id}|${activeUnit.id}|${activeMember}`}
        familyId={activeUnit.id} memberId={activeMember} onDone={invalidate}
        past={pregnancies.data?.items ?? []} available={!pregnancies.isPending && !pregnancies.isError && !active} />
      {!activeMember && members.isError ? (
        <PollReadError
          message={sectionReadError("the people in this household")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      ) : pregnancies.isPending || !activeMember ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : pregnancies.isError ? (
        <SectionCard label="Pregnancy">
          <p className="text-sm text-muted-foreground">
            We couldn't load this person's pregnancy record.{" "}
            <button
              type="button"
              className="font-medium text-primary underline underline-offset-2"
              onClick={() => pregnancies.refetch()}
            >
              Try again
            </button>
          </p>
        </SectionCard>
      ) : !active ? (
null
      ) : (
        <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
          <div className="flex flex-col gap-4">
            {ga && <StatusCard p={active} ga={ga} />}
            {ga && <ThisWeekCard ga={ga} />}
            <ThisPregnancyCard familyId={activeUnit.id} memberId={activeMember} p={active} />
            <WriteGate>
              <KickCounter familyId={activeUnit.id} pregnancyId={active.id} onLogged={invalidate} />
              <ContractionTimer
                familyId={activeUnit.id}
                pregnancyId={active.id}
                logs={logs.data ?? []}
                onLogged={invalidate}
              />
            </WriteGate>
          </div>
          <div className="flex flex-col gap-4">
            <UpcomingAppointmentsCard familyId={activeUnit.id} memberId={activeMember} />
            <WeightCard memberId={activeMember} />
            <RecentLogs
              familyId={activeUnit.id}
              logs={readState(logs)}
              onRetry={() => void logs.refetch()}
              onDeleted={invalidate}
            />
            <WriteGate>
              <ManageCard p={active} familyId={activeUnit.id} onChanged={invalidate} />
            </WriteGate>
          </div>
        </div>
      )}

      <p className="mt-6 text-xs text-muted-foreground">
        Week-by-week development is general information, not medical advice. For kick-count or
        contraction concerns (e.g. reduced movements, or contractions before 37 weeks), contact
        your midwife or doctor.
      </p>
    </div>
  );
}

const KEEP_PRIVATE_HINT =
  "Leave this pregnancy out of shared reports and summaries. It stays visible to you here.";

// --- a ticking "now" for the live timers -------------------------------------
function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

/** The metrics the "This pregnancy" tiles summarise — fetched one query each so a busy series
 *  (a CGM's glucose) can't crowd the others out of a single capped response. Fetal heart rate
 *  is a custom series (`other` + a "fetal…" name): the server has no `fetal_heart_rate` type,
 *  and asking for one was a 422 on every load. `satisfies` keeps each entry a real MetricType. */
const PREGNANCY_METRICS = [
  "weight",
  "blood_pressure",
  "blood_glucose",
  "other",
] as const satisfies readonly MetricType[];

function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

function StartPregnancy({
  familyId,
  memberId,
  onDone,
  past,
  available = true,
}: {
  familyId: string;
  memberId: string;
  onDone: () => void;
  past: Pregnancy[];
  available?: boolean;
}) {
  useFormatPreferences();
  const [mode, setMode] = useState<"due" | "lmp">("due");
  const [due, setDue] = useState("");
  const [lmp, setLmp] = useState("");
  const [notes, setNotes] = useState("");
  // Null until the person chooses: a new pregnancy then follows the family's "Private by default".
  const [keepPrivate, setKeepPrivate] = useState<boolean | null>(null);

  // The app already knows when the last period started — asking the user to look it up again
  // invites a typo and a wrong gestational age for the next nine months. Offer the logged
  // value, clearly labelled, and let them override it.
  const cycleQ = useQuery({
    queryKey: ["cycle", familyId, memberId],
    queryFn: () => api.listCycle(familyId, memberId),
    enabled: !!familyId && !!memberId,
  });
  const loggedLmp = useMemo(
    () => analyzeCycles(cycleQ.data ?? []).lastPeriodStart,
    [cycleQ.data],
  );
  const lmpIsFromLog = mode === "lmp" && !!loggedLmp && lmp === loggedLmp;
  // A pregnancy dated before a logged period is a contradiction. Warn, never block — the
  // logged data can be wrong too, and only the person knows which.
  const contradictsLog = useMemo(() => {
    if (mode !== "lmp" || !lmp || !loggedLmp) return false;
    return loggedLmp > lmp;
  }, [mode, lmp, loggedLmp]);
  const { user } = useAuth();
  const errorId = useId();
  const create = useFormWrite<Parameters<typeof api.createPregnancy>[1], Awaited<ReturnType<typeof api.createPregnancy>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "pregnancies" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createPregnancy(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { setKeepPrivate(null); onDone(); toast.success("Pregnancy tracking started"); },
  });
  const familyDefault = useKeepPrivateDefault(familyId, !!memberId && (available || !!create.snapshot));
  const privacyReady = keepPrivate !== null || familyDefault.privacyReady;
  // While a save has no confirmed answer the form shows what that save sent.
  const shownPrivate = create.editsLocked && create.snapshot
    ? !!create.snapshot.body.exclude_from_processing
    : keepPrivate ?? familyDefault.defaultPrivate;
  const submit = () => {
    const body = { member_id: memberId, due_date: mode === "due" ? due || null : null,
      last_period_date: mode === "lmp" ? lmp || null : null, notes: notes.trim() || null,
      // An "off" nobody chose is left out: the server applies the setting as it is at save time.
      exclude_from_processing: keepPrivate ?? (familyDefault.defaultPrivate || undefined) };
    create.correct(body); void create.submit(body);
  };
  const ready = privacyReady && (mode === "due" ? !!due : !!lmp);
  if (!available && !create.snapshot) return null;

  return (
    <div className="max-w-lg space-y-4">
      {/* Starting a pregnancy is a write — viewers see a neutral card instead of the form. */}
      <WriteGate
        fallback={
          <SectionCard
            label={
              <span className="inline-flex items-center gap-1.5">
                <Baby className="size-3.5" /> Pregnancy
              </span>
            }
          >
            <p className="text-sm text-muted-foreground">
              No pregnancy is being tracked for this person yet.
            </p>
          </SectionCard>
        }
      >
      <SectionCard
        label={
          <span className="inline-flex items-center gap-1.5">
            <Baby className="size-3.5" /> Start tracking a pregnancy
          </span>
        }
        bodyClassName="space-y-4"
      >
        <fieldset disabled={create.editsLocked} aria-describedby={errorId} className="min-w-0 space-y-4">
        <Segmented
          options={[
            { value: "due", label: "I know the due date" },
            { value: "lmp", label: "First day of last period" },
          ]}
          value={mode}
          onChange={setMode}
          size="sm"
        />
        {mode === "due" ? (
          <Field label="Estimated due date" htmlFor="preg-due">
            <Input id="preg-due" type="date" value={due} onChange={(e) => setDue(e.target.value)} />
          </Field>
        ) : (
          <Field
            label="First day of last period (LMP)"
            htmlFor="preg-lmp"
            hint="We'll estimate the due date as 40 weeks (280 days) from this date."
          >
            <Input
              id="preg-lmp"
              type="date"
              value={lmp}
              min={addDaysIso(today(), -MAX_GESTATION_DAYS)}
              max={today()}
              onChange={(e) => setLmp(e.target.value)}
            />
          </Field>
        )}
        {mode === "lmp" && loggedLmp && !lmpIsFromLog && (
          <p className="text-xs text-muted-foreground">
            Your cycle log shows a period starting{" "}
            {formatDate(loggedLmp, { month: "short", day: "numeric", year: "numeric" })}.{" "}
            <button
              type="button"
              className="font-medium text-primary underline underline-offset-2"
              onClick={() => setLmp(loggedLmp)}
            >
              Use that date
            </button>
          </p>
        )}
        {contradictsLog && (
          <p className="rounded-xl bg-ochre-tint px-3 py-2 text-xs text-ochre">
            You have a period logged on{" "}
            {formatDate(loggedLmp!, { month: "short", day: "numeric", year: "numeric" })}, after
            the date you've entered. Double-check the date — or carry on if the log is the thing
            that's wrong.
          </p>
        )}
        <Field label="Notes (optional)" htmlFor="preg-notes">
          <Textarea id="preg-notes" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <KeepPrivateSwitch
          hint={KEEP_PRIVATE_HINT}
          checked={shownPrivate}
          onCheckedChange={setKeepPrivate}
          disabled={!privacyReady}
        />
        <Button onClick={() => submit()} disabled={!ready || create.busy}>
          {create.busy && <Spinner className="size-4 text-primary-foreground" />}
          Start tracking
        </Button>
        </fieldset>
        <FormWriteError id={errorId} write={create} onRetry={create.retry} onStartNewAfterReview={create.startNewAfterReview} />
      </SectionCard>
      </WriteGate>

      {past.length > 0 && (
        <SectionCard label="Past pregnancies">
          <DividedList>
            {past.map((p) => (
              <div key={p.id} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                <span>
                  {p.started_on ? formatDate(p.started_on) : "—"}
                  {p.ended_on ? ` → ${formatDate(p.ended_on)}` : ""}
                </span>
                <span className="text-xs text-muted-foreground">
                  {dueDate(p) ? `due ${formatDate(dueDate(p)!)}` : ""}
                </span>
              </div>
            ))}
          </DividedList>
        </SectionCard>
      )}
    </div>
  );
}

/** The trimester hero — eyebrow + serif week, progress bar and due-date readout (teal-tint). */
function StatusCard({ p, ga }: { p: Pregnancy; ga: GestAge }) {
  useFormatPreferences();
  const edd = dueDate(p);
  let dueLine = edd ? `Due ${formatDate(edd, { day: "numeric", month: "short", year: "numeric" })}` : "";
  if (ga.daysUntilDue != null) {
    const countdown =
      ga.daysUntilDue > 0
        ? `${ga.daysUntilDue} days`
        : ga.daysUntilDue === 0
          ? "due today"
          : `${-ga.daysUntilDue}d overdue`;
    dueLine = dueLine ? `${dueLine} · ${countdown}` : countdown;
  }
  return (
    <div className="rounded-lg border border-primary/30 bg-accent p-5">
      <SectionLabel tone="teal">{TRIMESTER_LABEL[ga.trimester]}</SectionLabel>
      <p className="mt-1.5 font-serif text-[34px] font-semibold leading-none">
        Week {ga.weeks}
        {ga.days > 0 && (
          <span className="font-sans text-[15px] font-medium text-muted-foreground">
            {" "}
            + {ga.days} day{ga.days === 1 ? "" : "s"}
          </span>
        )}
      </p>
      <div className="mt-4 h-2 overflow-hidden rounded-full bg-card">
        <div className="h-full rounded-full bg-primary" style={{ width: `${ga.progress * 100}%` }} />
      </div>
      <div className="mt-2 flex justify-between text-[11.5px] font-medium text-muted-foreground">
        <span>Week {ga.weeks} of 40</span>
        {dueLine && <span>{dueLine}</span>}
      </div>
    </div>
  );
}

function ThisWeekCard({ ga }: { ga: GestAge }) {
  const info = weekInfo(ga.weeks);
  if (!info) {
    return (
      <SectionCard label="Baby size · this week">
        <p className="text-sm text-muted-foreground">Development highlights appear from week 4.</p>
      </SectionCard>
    );
  }
  const dims = [
    info.lengthCm ? `~${info.lengthCm} cm` : null,
    info.weightG
      ? `~${info.weightG >= 1000 ? `${(info.weightG / 1000).toFixed(2)} kg` : `${info.weightG} g`}`
      : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <SectionCard>
      <div className="flex items-center gap-4">
        <IconTile tone="sage" size={64} className="rounded-2xl [&_svg]:size-8">
          <Leaf />
        </IconTile>
        <div className="min-w-0">
          <SectionLabel>Baby size · this week</SectionLabel>
          <p className="mt-1 font-serif text-xl font-semibold capitalize leading-tight">
            {info.size}
          </p>
          {dims && <p className="mt-0.5 text-xs font-medium text-muted-foreground">{dims}</p>}
        </div>
      </div>
      <p className="mt-3 text-sm text-muted-foreground">{info.note}</p>
    </SectionCard>
  );
}

/** The "This pregnancy" 2×2 stat grid — latest weight gain / BP / glucose / fetal HR pulled
 *  from the person's measurements (shows "—" when a series is absent, "Couldn't load" when its
 *  read failed). */
function ThisPregnancyCard({
  familyId,
  memberId,
  p,
}: {
  familyId: string;
  memberId: string;
  p: Pregnancy;
}) {
  // One query PER metric, windowed to the pregnancy. The old single `limit: 1000` fetch with
  // no metric filter meant a CGM user's newest 1000 rows could be under a day of glucose — so
  // weight gain, BP and fetal heart rate all rendered "—" while the data sat right there.
  const zone = effectiveTimeZone();
  const since = p.started_on ?? undefined;
  const bounds = useMemo(() => measurementRequestBounds({start: since, tz: zone}), [since, zone]);
  const results = useQueries({
    queries: PREGNANCY_METRICS.map((metric_type) => ({
      queryKey: ["measurements", familyId, memberId, "pregnancy-stats", metric_type, bounds.start ?? "", bounds.tz],
      queryFn: () =>
        api.listMeasurements(familyId, {
          member_id: memberId,
          metric_type,
          ...bounds,
          limit: 500,
        }),
      enabled: !!familyId && !!memberId,
    })),
  });
  const rows = useMemo(() => results.flatMap((r) => r.data ?? []), [results]);
  // A metric whose read failed with nothing held is unknown, not "never measured" ("—").
  const failedMetrics = new Set(
    PREGNANCY_METRICS.filter((_, i) => results[i].isError && results[i].data === undefined),
  );
  const shown = (metric: (typeof PREGNANCY_METRICS)[number], text: string) =>
    failedMetrics.has(metric) ? "Couldn't load" : text;

  const byDateAsc = (a: { measured_at: string }, b: { measured_at: string }) =>
    a.measured_at.localeCompare(b.measured_at);
  const series = (predicate: (m: (typeof rows)[number]) => boolean) =>
    rows.filter(predicate).sort(byDateAsc);

  // Weight gain = latest weight − earliest weight logged since the pregnancy started.
  const originalWeights = series(
    (m) => m.metric_type === "weight" && (!bounds.start || Date.parse(m.measured_at) >= Date.parse(bounds.start)),
  );
  const weights = originalWeights.flatMap((m) => { const checked = measurementForComputation(m); return checked ? [checked] : []; });
  const excluded = rows.filter((m) => !measurementForComputation(m)).length;
  let weightGain = "—";
  if (weights.length >= 2) {
    const first = weights[0];
    const last = weights[weights.length - 1];
    const gain = last.value - first.value;
    weightGain = `${gain >= 0 ? "+" : ""}${gain.toFixed(1)} kg`;
  }

  const latest = (predicate: (m: (typeof rows)[number]) => boolean) => {
    const s = series(predicate);
    return s.length ? measurementForComputation(s[s.length - 1]) : null;
  };
  const bp = latest((m) => m.metric_type === "blood_pressure");
  const bpText = bp && bp.value2 != null ? `${Math.round(bp.value)}/${Math.round(bp.value2)}` : "—";
  const glucose = latest((m) => m.metric_type === "blood_glucose");
  const glucoseText = glucose
    ? `${glucose.value}${glucose.unit ? ` ${glucose.unit}` : ""}`
    : "—";
  const fhr = latest(
    (m) => m.metric_type === "other" && (m.custom_metric ?? "").toLowerCase().includes("fetal"),
  );
  const fhrText = fhr?.unit === "bpm" ? `${Math.round(fhr.value)} bpm` : "—";

  const stats: { value: string; label: string }[] = [
    { value: shown("weight", weightGain), label: "Weight gain" },
    { value: shown("blood_pressure", bpText), label: "Latest BP" },
    { value: shown("blood_glucose", glucoseText), label: "Glucose" },
    { value: shown("other", fhrText), label: "Fetal heart rate" },
  ];

  return (
    <SectionCard label="This pregnancy">
      <div className="grid grid-cols-2 gap-x-2.5 gap-y-3.5">
        {stats.map((s) => (
          <div key={s.label}>
            <p className="font-serif text-[22px] font-semibold leading-none tabular-nums">
              {s.value}
            </p>
            <p className="mt-1 text-[11px] font-medium text-muted-foreground">{s.label}</p>
          </div>
        ))}
      </div>
      {excluded > 0 && <p className="mt-2 text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      {failedMetrics.size > 0 && (
        <div className="mt-3.5">
          <PollReadError
            message={sectionReadError("this pregnancy's readings")}
            onRetry={() =>
              results.forEach((r) => {
                if (r.isError && r.data === undefined) void r.refetch();
              })
            }
            checking={false}
          />
        </div>
      )}
    </SectionCard>
  );
}

/** Upcoming appointments / tests for this person — the scheduled (non-reminder) calendar
 *  events from today onward, rendered as the design's date-block rows. */
function UpcomingAppointmentsCard({
  familyId,
  memberId,
}: {
  familyId: string;
  memberId: string;
}) {
  useFormatPreferences();
  const events = useQuery({
    queryKey: ["events", familyId, memberId, "scheduled"],
    queryFn: () => api.listEvents(familyId, { member_id: memberId, status: "scheduled" }),
    enabled: !!familyId && !!memberId,
  });
  const td = today();
  // "No upcoming appointments." only from a calendar read that landed — a failed one is not "none".
  const read = readState(events, (rows) =>
    rows
      .filter((e) => !isReminderEvent(e) && e.scheduled_for >= td)
      .sort((a, b) => a.scheduled_for.localeCompare(b.scheduled_for))
      .slice(0, 5),
  );

  return (
    <SectionCard label="Upcoming appointments">
      {read.state === "pending" ? (
        <p className="text-sm text-muted-foreground">Checking upcoming appointments…</p>
      ) : read.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("upcoming appointments")}
          onRetry={() => void events.refetch()}
          checking={false}
        />
      ) : read.value.length === 0 ? (
        <p className="text-sm text-muted-foreground">No upcoming appointments.</p>
      ) : (
        <DividedList>
          {read.value.map((e) => (
            <div key={e.id} className="flex items-center gap-3 py-2.5">
              <div className="w-[42px] shrink-0 text-center">
                <p className="font-serif text-lg font-semibold leading-none">
                  {formatDate(e.scheduled_for, { day: "2-digit" })}
                </p>
                <p className="mt-0.5 text-[10px] font-semibold uppercase text-ink-3">
                  {formatDate(e.scheduled_for, { month: "short" })}
                </p>
              </div>
              <span className="self-stretch border-l border-border" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-[13.5px] font-semibold">{e.title}</p>
                <p className="truncate text-xs font-medium text-muted-foreground">
                  {e.location || eventTypeLabel(e.event_type)}
                </p>
              </div>
            </div>
          ))}
        </DividedList>
      )}
    </SectionCard>
  );
}

function KickCounter({
  familyId,
  pregnancyId,
  onLogged,
}: {
  familyId: string;
  pregnancyId: string;
  onLogged: () => void;
}) {
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [count, setCount] = useState(0);
  const now = useNow(startedAt != null);
  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createPregnancyLog>[1], Awaited<ReturnType<typeof api.createPregnancyLog>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: pregnancyId, endpoint: "pregnancy-logs" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createPregnancyLog(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      setStartedAt(null);
      setCount(0);
      onLogged();
      toast.success("Kick session saved");
    },
  });

  function submitSave(body: Record<string, unknown>) {
    const capturedBody = (() => { 
      return body;
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }

  const elapsed = startedAt != null ? (now - startedAt) / 1000 : 0;
  function finish() {
    if (startedAt == null) return;
    submitSave({
      pregnancy_id: pregnancyId,
      kind: "kick_session",
      started_at: new Date(startedAt).toISOString(),
      ended_at: new Date().toISOString(),
      count,
    });
  }

  return (
    <SectionCard
      label={
        <span className="inline-flex items-center gap-1.5">
          <Footprints className="size-3.5" /> Kick counter
        </span>
      }
    >
      <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId}>
      {startedAt == null ? (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            Count your baby's movements — many providers suggest timing how long 10 kicks take.
          </p>
          <Button
            onClick={() => {
              setStartedAt(Date.now());
              setCount(1);
            }}
          >
            Start &amp; count first kick
          </Button>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex items-baseline gap-4">
            <p className="font-serif text-4xl font-semibold leading-none tabular-nums">{count}</p>
            <p className="text-sm text-muted-foreground">kicks · {clock(elapsed)}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="lg" onClick={() => setCount((c) => c + 1)}>
              Record a kick
            </Button>
            <Button variant="outline" onClick={finish} disabled={save.busy}>
              {save.busy && <Spinner className="size-4" />} Finish &amp; save
            </Button>
            <Button
              variant="ghost"
              onClick={() => {
                save.clear();
                setStartedAt(null);
                setCount(0);
              }}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}
      </fieldset>
      <FormWriteError id={saveErrorId} nothingToCorrect write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
    </SectionCard>
  );
}

function ContractionTimer({
  familyId,
  pregnancyId,
  logs,
  onLogged,
}: {
  familyId: string;
  pregnancyId: string;
  logs: PregnancyLog[];
  onLogged: () => void;
}) {
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const now = useNow(startedAt != null);
  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createPregnancyLog>[1], Awaited<ReturnType<typeof api.createPregnancyLog>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: pregnancyId, endpoint: "pregnancy-logs" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createPregnancyLog(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => { setStartedAt(null); onLogged(); },
  });

  function submitSave(body: Record<string, unknown>) {
    const capturedBody = (() => { 
      return body;
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }
  const stats = contractionStats(logs);
  const elapsed = startedAt != null ? (now - startedAt) / 1000 : 0;

  function stop() {
    if (startedAt == null) return;
    submitSave({
      pregnancy_id: pregnancyId,
      kind: "contraction",
      started_at: new Date(startedAt).toISOString(),
      ended_at: new Date().toISOString(),
    });
  }

  return (
    <SectionCard
      label={
        <span className="inline-flex items-center gap-1.5">
          <Timer className="size-3.5" /> Contraction timer
        </span>
      }
      bodyClassName="space-y-3"
    >
      <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId}>
      {startedAt == null ? (
        <Button onClick={() => setStartedAt(Date.now())}>Start a contraction</Button>
      ) : (
        <div className="flex items-center gap-3">
          <p className="font-serif text-3xl font-semibold tabular-nums">{clock(elapsed)}</p>
          <Button variant="outline" onClick={stop} disabled={save.busy}>
            Stop
          </Button>
        </div>
      )}
      </fieldset>
      <FormWriteError id={saveErrorId} nothingToCorrect write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
      {stats.count > 0 && (
        <div className="rounded-md border bg-muted/40 p-2 text-sm">
          <p>
            <strong>{stats.count}</strong> in the last 2h
            {stats.avgIntervalMin != null ? ` · ~${stats.avgIntervalMin} min apart` : ""}
            {stats.avgDurationSec != null ? ` · ~${stats.avgDurationSec}s long` : ""}
          </p>
          <p className="mt-1 text-xs text-muted-foreground">
            The "5-1-1 rule" (≈5 min apart, ≈1 min long, for 1 hour) is a common sign to call your
            provider — follow their guidance.
          </p>
        </div>
      )}
    </SectionCard>
  );
}

function WeightCard({ memberId }: { memberId: string }) {
  return (
    <SectionCard
      label={
        <span className="inline-flex items-center gap-1.5">
          <Activity className="size-3.5" /> Weight
        </span>
      }
    >
      <p className="mb-2 text-sm text-muted-foreground">
        Track pregnancy weight with the rest of your measurements — charted over time with the same
        tools.
      </p>
      <Link
        to={`/measurements?member=${memberId}&metric=weight`}
        className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
      >
        Open weight tracking
      </Link>
    </SectionCard>
  );
}

function RecentLogs({
  familyId,
  logs: read,
  onRetry,
  onDeleted,
}: {
  familyId: string;
  /** "No logs yet." is only ever said from a logs read that landed — a failed one is not "none". */
  logs: ReadState<PregnancyLog[]>;
  onRetry: () => void;
  onDeleted: () => void;
}) {
  useFormatPreferences();
  const [pending, setPending] = useState<PregnancyLog | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => api.deletePregnancyLog(familyId, id),
    onSuccess: () => setPending(null),
    onSettled: (_done, error) => { if (deleteLanded(error)) onDeleted(); },
  });
  const logs = read.state === "known" ? read.value : [];
  const ks = kickStats(logs);
  return (
    <SectionCard label="Recent logs">
      {ks.lastCount != null && (
        <p className="mb-2 text-sm text-muted-foreground">
          Last kick session: {ks.lastCount} kicks
          {ks.lastDurationMin != null ? ` in ${ks.lastDurationMin} min` : ""}.
        </p>
      )}
      {read.state === "pending" ? (
        <p className="text-sm text-muted-foreground">Checking this pregnancy's logs…</p>
      ) : read.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("this pregnancy's logs")}
          onRetry={onRetry}
          checking={false}
        />
      ) : logs.length === 0 ? (
        <p className="text-sm text-muted-foreground">No logs yet.</p>
      ) : (
        <DividedList>
          {logs.slice(0, 12).map((l) => {
            const dur =
              l.ended_at && l.started_at
                ? Math.round(
                    (new Date(l.ended_at).getTime() - new Date(l.started_at).getTime()) / 1000,
                  )
                : null;
            return (
              <div
                key={l.id}
                className="flex items-center justify-between gap-3 py-2.5 text-sm"
              >
                <span className="min-w-0 truncate">
                  {l.kind === "kick_session" ? "🦶 Kicks" : "⏱ Contraction"} ·{" "}
                  {formatDateTime(l.started_at)}
                </span>
                <span className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  {l.kind === "kick_session"
                    ? `${l.count ?? 0} kicks${dur != null ? ` · ${Math.round(dur / 60)}m` : ""}`
                    : dur != null
                      ? `${dur}s`
                      : ""}
                  <WriteGate>
                    <button
                      aria-label="Delete log"
                      className="text-muted-foreground hover:text-destructive"
                      onClick={() => setPending(l)}
                    >
                      <Trash2 className="size-3.5" />
                    </button>
                  </WriteGate>
                </span>
              </div>
            );
          })}
        </DividedList>
      )}
      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(o) => { if (!o) { setPending(null); del.reset(); } }}
        error={deleteFailure(del.error, "Could not delete the log. Try again.")}
        title={pending?.kind === "kick_session" ? "Delete this kick count?" : "Delete this contraction?"}
        description="The timing and count are removed. This can't be undone."
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => pending && del.mutate(pending.id)}
      />
    </SectionCard>
  );
}

function ManageCard({
  p,
  familyId,
  onChanged,
}: {
  p: Pregnancy;
  familyId: string;
  onChanged: () => Promise<unknown>;
}) {
  const [due, setDue] = useState(p.due_date ?? "");
  // An LMP typo used to be uncorrectable — the field is accepted by the API but had no UI, so
  // the only fix was deleting the pregnancy and its logs. Same for the note, which was
  // collected at creation and then never shown again.
  const [lmp, setLmp] = useState(p.last_period_date ?? "");
  const [notes, setNotes] = useState(p.notes ?? "");
  const [endOpen, setEndOpen] = useState(false);
  const [endedOn, setEndedOn] = useState(today());
  const [confirmDelete, setConfirmDelete] = useState(false);
  const update = useMutation({
    mutationFn: (body: Schemas["PregnancyUpdate"]) => api.updatePregnancy(familyId, p.id, body),
    onSuccess: () => {
      setEndOpen(false);
      toast.success("Updated");
      // Pending until the pregnancy is read again, so "Keep private" never flips back in between.
      return onChanged();
    },
  });
  const updateError = update.error &&
    (outcomeUnknown(update.error) ? UNCONFIRMED_WRITE_MESSAGE : update.error.message);
  const del = useMutation({
    mutationFn: () => api.deletePregnancy(familyId, p.id),
    onSuccess: () => {
      setConfirmDelete(false);
      toast.success("Pregnancy removed");
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) onChanged(); },
  });

  return (
    <SectionCard label="Manage" bodyClassName="space-y-3">
      <div className="flex items-end gap-2">
        <Field label="Due date" htmlFor="preg-edit-due">
          <Input
            id="preg-edit-due"
            type="date"
            value={due}
            onChange={(e) => setDue(e.target.value)}
            className="w-44"
          />
        </Field>
        <Button
          size="sm"
          variant="outline"
          disabled={due === (p.due_date ?? "") || update.isPending}
          onClick={() => update.mutate({ due_date: due || null })}
        >
          Save
        </Button>
      </div>
      <div className="flex items-end gap-2">
        <Field label="First day of last period" htmlFor="preg-edit-lmp">
          <Input
            id="preg-edit-lmp"
            type="date"
            value={lmp}
            max={today()}
            onChange={(e) => setLmp(e.target.value)}
            className="w-44"
          />
        </Field>
        <Button
          size="sm"
          variant="outline"
          disabled={lmp === (p.last_period_date ?? "") || update.isPending}
          onClick={() => update.mutate({ last_period_date: lmp || null })}
        >
          Save
        </Button>
      </div>
      <div className="flex items-end gap-2">
        <div className="flex-1">
        <Field label="Notes" htmlFor="preg-edit-notes">
          <Textarea
            id="preg-edit-notes"
            rows={2}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </Field>
        </div>
        <Button
          size="sm"
          variant="outline"
          disabled={notes === (p.notes ?? "") || update.isPending}
          onClick={() => update.mutate({ notes: notes.trim() || null })}
        >
          Save
        </Button>
      </div>
      <KeepPrivateSwitch
        hint={KEEP_PRIVATE_HINT}
        checked={(update.isPending ? update.variables.exclude_from_processing : undefined) ?? p.exclude_from_processing}
        onCheckedChange={(keepPrivate) => update.mutate({ exclude_from_processing: keepPrivate })}
        disabled={update.isPending}
      />
      {!endOpen && <FormError message={updateError} />}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={update.isPending} onClick={() => { update.reset(); setEndOpen(true); }}>
          Mark pregnancy ended
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-destructive"
          onClick={() => setConfirmDelete(true)}
        >
          <Trash2 className="size-4" /> Delete
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Ending keeps the record in your history; deleting removes it and its logs.
      </p>

      {/* Ending a pregnancy used to hard-code today with no way to say otherwise. The date
          matters — it's what postpartum suspension and the newborn hand-off key off. No
          outcome is recorded here by design: if it belongs anywhere it's the encrypted note. */}
      <Dialog open={endOpen} onOpenChange={(o) => { if (!update.isPending) { setEndOpen(o); update.reset(); } }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Mark pregnancy ended</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <Field label="Date it ended" htmlFor="preg-ended-on">
              <Input
                id="preg-ended-on"
                type="date"
                value={endedOn}
                max={today()}
                onChange={(e) => setEndedOn(e.target.value)}
              />
            </Field>
            <p className="text-xs text-muted-foreground">
              Cycle predictions stay paused until you log your first period afterwards. The
              record stays in your history.
            </p>
            <FormError message={updateError} />
            <div className="flex justify-end gap-2">
              <Button variant="outline" disabled={update.isPending} onClick={() => { setEndOpen(false); update.reset(); }}>
                Cancel
              </Button>
              <Button
                disabled={update.isPending}
                onClick={() => update.mutate({ active: false, ended_on: endedOn })}
              >
                {update.isPending && <Spinner className="size-4 text-primary-foreground" />}
                Mark ended
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={(o) => { setConfirmDelete(o); if (!o) del.reset(); }}
        error={deleteFailure(del.error, "Could not delete the pregnancy. Try again.")}
        title="Delete this pregnancy?"
        description="The pregnancy record and every kick count and contraction logged against it are removed. This can't be undone — to keep the record, use “Mark pregnancy ended” instead."
        confirmLabel="Delete pregnancy"
        destructive
        loading={del.isPending}
        onConfirm={() => del.mutate()}
      />
    </SectionCard>
  );
}
