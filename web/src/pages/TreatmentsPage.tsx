import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { sessionEpoch } from "@/lib/api";
import { useId } from "react";
import { useRef } from "react";
import { useEffect } from "react";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellOff, BellRing, CheckCircle2, Pencil, Syringe, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import {
  courseProgress,
  cycleSchedule,
  cycleStatus,
  daysBetween,
  FINISHED_STATUSES,
  nextInfusion,
  STATUS_LABEL,
  STATUSES,
  type TreatmentCycleItem,
} from "@/lib/treatment";
import { formatDate, today } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Treatment cycles — chemo / biologics / infusion regimens tracked by cycle ("C3D8 of
 * FOLFOX"). The regimen name is encrypted; the schedule is plaintext, so the current
 * cycle/day and the NEXT infusion day are computed on-device (lib/treatment.ts).
 *
 * Infusion reminders are armed/disarmed through dedicated server endpoints rather than
 * composed here: this page used to build a `POST /events` body anchored at cycle 1, which
 * for anyone mid-course produced a series in the past and a calendar of red OVERDUE
 * treatment days.
 */
export function TreatmentsPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [confirm, setConfirm] = useState<TreatmentCycleItem | null>(null);
  const [editing, setEditing] = useState<TreatmentCycleItem | null>(null);
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/treatments", selfId });

  const cycles = useQuery({
    queryKey: ["treatments", familyId, activeMember],
    queryFn: () => api.listTreatmentCycles(familyId, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["treatments", familyId] });
    qc.invalidateQueries({ queryKey: ["events", familyId] });
  };

  const del = useMutation({
    mutationFn: (id: string) => api.deleteTreatmentCycle(familyId, id),
    onSuccess: () => {
      invalidate();
      toast.success("Treatment removed, along with its reminders");
    },
    onError: (err) => toast.error(message(err, "Could not remove treatment.")),
  });

  const reminders = useMutation({
    mutationFn: async (c: TreatmentCycleItem) => {
      if (c.reminders_event_id) await api.disarmTreatmentReminders(familyId, c.id);
      else await api.armTreatmentReminders(familyId, c.id);
    },
    onSuccess: (_data, c) => {
      invalidate();
      toast.success(c.reminders_event_id ? "Reminders turned off" : "Infusion-day reminders on");
    },
    // Surface what the server actually said. The old handler threw the message away and
    // showed "Could not create the reminders." for every failure, including the one users
    // actually hit (a cycle longer than the recurrence bound allowed).
    onError: (err) => toast.error(message(err, "Could not change the reminders.")),
  });

  const finish = useMutation({
    mutationFn: (c: TreatmentCycleItem) =>
      api.updateTreatmentCycle(familyId, c.id, { status: "completed" }),
    onSuccess: () => {
      invalidate();
      toast.success("Marked as completed");
    },
    onError: (err) => toast.error(message(err, "Could not update the treatment.")),
  });

  if (!activeUnit) return <LoadingScreen />;
  const person = members.data?.find((m) => m.id === activeMember);
  const all = cycles.data ?? [];
  const now = today();

  // The server already orders active-first; grouping here makes that visible and lets a
  // long history collapse instead of burying the regimen the person is actually on.
  const live = all.filter((c) => c.status === "active" || c.status === "paused");
  const finished = all.filter((c) =>
    (FINISHED_STATUSES as readonly string[]).includes(c.status),
  );

  const rowProps = {
    now,
    memberId: activeMember,
    onEdit: setEditing,
    onRemove: setConfirm,
    onToggleReminders: (c: TreatmentCycleItem) => reminders.mutate(c),
    onFinish: (c: TreatmentCycleItem) => finish.mutate(c),
    busy: reminders.isPending || finish.isPending,
  };

  return (
    <div className="">
      <PageHeader
        title="Treatment cycles"
        description={
          person
            ? `Chemo, biologics and infusion regimens for ${person.display_name}.`
            : "Cycle-based treatment regimens."
        }
        actions={
          person ? (
            <WriteGate>
              <CycleDialog familyId={familyId} memberId={person.id} />
            </WriteGate>
          ) : undefined
        }
      />

      {cycles.isLoading ? (
        <PageSkeleton kind="list" rows={4} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<Syringe />}
          title="No treatments tracked"
          description="Track a cycle-based regimen — its start, cycle length and number of cycles — to see the next treatment day, where you are in the course, and get infusion-day reminders."
          sample="list"
        />
      ) : (
        <div className="space-y-4">
          {live.length > 0 && (
            <SectionCard label="Current">
              <DividedList>
                {live.map((c) => (
                  <CycleRow key={c.id} cycle={c} {...rowProps} />
                ))}
              </DividedList>
            </SectionCard>
          )}
          {finished.length > 0 && (
            <SectionCard label="Finished">
              <Disclosure label={`${finished.length} past ${plural(finished.length)}`}>
                <DividedList>
                  {finished.map((c) => (
                    <CycleRow key={c.id} cycle={c} {...rowProps} />
                  ))}
                </DividedList>
              </Disclosure>
            </SectionCard>
          )}
        </div>
      )}

      <MedicalDisclaimer>
        Log treatment side-effects as{" "}
        <Link className="font-semibold underline" to={`/episodes/${activeMember}`}>
          Episodes
        </Link>{" "}
        and injection sites as{" "}
        <Link className="font-semibold underline" to={`/people/${activeMember}#doses`}>
          doses
        </Link>
        . This tracker is for organisation, not medical advice.
      </MedicalDisclaimer>

      {editing && person && (
        <CycleDialog
          familyId={familyId}
          memberId={person.id}
          existing={editing}
          open
          onClose={() => setEditing(null)}
        />
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this treatment?"
        description={
          confirm
            ? `${confirm.regimen} will be removed${confirm.reminders_event_id ? ", and its infusion-day reminders will stop" : ""}.`
            : ""
        }
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </div>
  );
}

function plural(n: number) {
  return n === 1 ? "regimen" : "regimens";
}

/** The server's message when it has one — a generic toast hides the reason from the user. */
function message(err: unknown, fallback: string): string {
  return err instanceof ApiError && err.message ? err.message : fallback;
}

function CycleRow({
  cycle: c,
  now,
  memberId,
  onEdit,
  onRemove,
  onToggleReminders,
  onFinish,
  busy,
}: {
  cycle: TreatmentCycleItem;
  now: string;
  memberId: string;
  onEdit: (c: TreatmentCycleItem) => void;
  onRemove: (c: TreatmentCycleItem) => void;
  onToggleReminders: (c: TreatmentCycleItem) => void;
  onFinish: (c: TreatmentCycleItem) => void;
  busy: boolean;
}) {
  useFormatPreferences();
  const st = cycleStatus(c, now);
  const active = c.status === "active";
  const next = active ? nextInfusion(c, now) : null;
  const progress = courseProgress(c, now);
  const armed = !!c.reminders_event_id;

  return (
    <div className="py-3">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm font-semibold text-ink-1">{c.regimen}</p>
            <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-semibold text-muted-foreground">
              {STATUS_LABEL[c.status] ?? c.status}
            </span>
            {active && !st.complete && !st.notStarted && (
              <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-semibold text-primary">
                {st.label}
                {c.cycles_planned ? ` · cycle ${st.cycle}/${c.cycles_planned}` : ""}
              </span>
            )}
            {c.exclude_from_processing && (
              <span
                className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-semibold text-muted-foreground"
                title="Kept out of reports and shared summaries"
              >
                Private
              </span>
            )}
          </div>

          {/* The single most useful fact, and the one the page never showed. */}
          {next && (
            <p className="mt-1 text-sm font-medium text-ink-1">
              Next treatment {relativeDay(next.on, now)}{" "}
              <span className="font-normal text-muted-foreground">
                · {formatDate(next.on)} · cycle {next.cycle}
              </span>
            </p>
          )}
          {active && st.complete && (
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium text-green-600 dark:text-green-400">
                Course complete
              </span>
              <WriteGate block>
                <Button size="sm" variant="ghost" onClick={() => onFinish(c)} disabled={busy}>
                  <CheckCircle2 /> Mark as completed
                </Button>
              </WriteGate>
            </div>
          )}

          {progress != null && active && (
            <div
              className="mt-2 h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-muted"
              role="img"
              aria-label={`Course progress: ${Math.round(progress * 100)} percent`}
            >
              <div
                className="h-full rounded-full bg-primary"
                style={{ width: `${Math.round(progress * 100)}%` }}
              />
            </div>
          )}

          <div className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
            <span>
              {c.cycle_length_days}-day cycles
              {c.cycles_planned ? ` × ${c.cycles_planned}` : " · ongoing"}
            </span>
            <span>Started {formatDate(c.started_on)}</span>
            {st.notStarted && <span>Starts in the future</span>}
            {armed && <span>Reminders on</span>}
          </div>
          {c.notes && <p className="mt-1 text-xs text-ink-2">{c.notes}</p>}
        </div>

        <WriteGate block>
          <div className="flex shrink-0 gap-1">
            {/* Shown whenever there is something to DO: arm an active regimen, or turn off a
                live series. A finished course has neither — offering a bell there would be a
                button that can only fail. (Before the fix the bell was `active`-only, so a
                stopped treatment's reminders could never be turned off at all.) */}
            {(armed || active) && (
            <Button
              variant="ghost"
              size="icon"
              aria-label={
                armed
                  ? `Turn off infusion reminders for ${c.regimen}`
                  : `Add infusion reminders for ${c.regimen}`
              }
              title={armed ? "Turn off infusion-day reminders" : "Add infusion-day reminders"}
              aria-pressed={armed}
              onClick={() => onToggleReminders(c)}
              disabled={busy}
            >
              {armed ? <BellRing className="text-primary" /> : <BellOff />}
            </Button>
            )}
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Edit ${c.regimen}`}
              onClick={() => onEdit(c)}
            >
              <Pencil />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Remove ${c.regimen}`}
              onClick={() => onRemove(c)}
            >
              <Trash2 />
            </Button>
          </div>
        </WriteGate>
      </div>

      <div className="mt-2">
        <Disclosure label="Cycle schedule">
        <ScheduleTable cycle={c} now={now} />
        <p className="mt-2 text-xs text-muted-foreground">
          Log this cycle's side-effects as an{" "}
          <Link className="underline" to={`/episodes/${memberId}`}>
            Episode
          </Link>
          .
        </p>
        </Disclosure>
      </div>
    </div>
  );
}

/**
 * The cycle-by-cycle plan. The offline archive viewer has rendered this since it shipped;
 * the live app never did, so the only place you could see your own schedule was an
 * exported archive.
 */
function ScheduleTable({ cycle: c, now }: { cycle: TreatmentCycleItem; now: string }) {
  useFormatPreferences();
  const rows = cycleSchedule(c, now);
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <caption className="sr-only">
          Cycle schedule for {c.regimen}: each cycle's first and last day
        </caption>
        <thead>
          <tr className="text-left text-muted-foreground">
            <th scope="col" className="py-1 pr-3 font-medium">
              Cycle
            </th>
            <th scope="col" className="py-1 pr-3 font-medium">
              Day 1
            </th>
            <th scope="col" className="py-1 pr-3 font-medium">
              Last day
            </th>
            <th scope="col" className="py-1 font-medium">
              Status
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.cycle} className="border-t border-border">
              <td className={`py-1 pr-3 ${r.state === "current" ? "font-semibold" : ""}`}>
                C{r.cycle}
              </td>
              <td className="py-1 pr-3 tabular-nums">{formatDate(r.firstDay)}</td>
              <td className="py-1 pr-3 tabular-nums">{formatDate(r.lastDay)}</td>
              <td className="py-1">
                {r.state === "current" ? (
                  <span className="font-semibold text-primary">Now</span>
                ) : r.state === "done" ? (
                  <span className="text-muted-foreground">Done</span>
                ) : (
                  <span className="text-muted-foreground">Upcoming</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {c.cycles_planned == null && (
        <p className="mt-1 text-xs text-muted-foreground">
          No planned number of cycles, so the first {rows.length} are shown.
        </p>
      )}
    </div>
  );
}

/** "today" / "tomorrow" / "in 5 days" — the shape a patient actually thinks in. */
function relativeDay(iso: string, now: string): string {
  const days = daysBetween(now, iso);
  if (days <= 0) return "today";
  if (days === 1) return "tomorrow";
  return `in ${days} days`;
}

function CycleDialog({
  familyId,
  memberId,
  existing,
  open: forcedOpen,
  onClose,
}: {
  familyId: string;
  memberId: string;
  existing?: TreatmentCycleItem;
  open?: boolean;
  onClose?: () => void;
}) {
  const [open, setOpen] = useState(forcedOpen ?? false);
  const [regimen, setRegimen] = useState(existing?.regimen ?? "");
  const [startedOn, setStartedOn] = useState(existing?.started_on ?? today());
  const [cycleLength, setCycleLength] = useState(String(existing?.cycle_length_days ?? 21));
  const [cyclesPlanned, setCyclesPlanned] = useState(
    existing?.cycles_planned != null ? String(existing.cycles_planned) : "",
  );
  const [status, setStatus] = useState(existing?.status ?? "active");
  const [notes, setNotes] = useState(existing?.notes ?? "");
  // Null until the person chooses: a new treatment then follows the family's "Private by default".
  const [priv, setPriv] = useState<boolean | null>(existing?.exclude_from_processing ?? null);
  const familyDefault = useKeepPrivateDefault(familyId, open && !existing);
  const privacyReady = priv !== null || familyDefault.privacyReady;
  const qc = useQueryClient();

  const reset = () => {
    setRegimen("");
    setStartedOn(today());
    setCycleLength("21");
    setCyclesPlanned("");
    setStatus("active");
    setNotes("");
    setPriv(null);
  };
  const close = () => {
    if (save.isPending || write.busy) return;
    if (!existing && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(false);
    onClose?.();
    // Create path only — the edit instance remounts per open and keeps its prefill.
    if (!existing) reset();
  };

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const buildBody = () => {
      const body = {
        member_id: memberId,
        regimen: regimen.trim(),
        started_on: startedOn,
        cycle_length_days: Math.max(1, Math.min(365, Number.parseInt(cycleLength, 10) || 1)),
        cycles_planned: cyclesPlanned
          ? Math.max(1, Math.min(99, Number.parseInt(cyclesPlanned, 10)))
          : null,
        status,
        notes: notes.trim() || (existing ? "" : null),
        // An "off" nobody chose is left out: the server applies the setting as it is at save time.
        exclude_from_processing: priv ?? (familyDefault.defaultPrivate || undefined),
      };
      return body;
  };
  const saved = () => {
      qc.invalidateQueries({ queryKey: ["treatments", familyId] });
      qc.invalidateQueries({ queryKey: ["events", familyId] });
      toast.success(existing ? "Treatment updated" : "Treatment added");
      setOpen(false); onClose?.(); if (!existing) reset();
  };
  const save = useMutation({
    mutationFn: () => api.updateTreatmentCycle(familyId, existing!.id, buildBody()),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save."),
  });
  const write = useFormWrite<Parameters<typeof api.createTreatmentCycle>[1], Awaited<ReturnType<typeof api.createTreatmentCycle>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "treatment-cycles" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createTreatmentCycle(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null,
    onAcknowledged: saved,
  });
  const submit = () => {
    if (existing) { save.mutate(); return; }
    const body = buildBody();
    if (write.phase === "failed" && !write.editsLocked) write.correct(body);
    void write.submit(body);
  };
  const scope = [familyId, user?.id, epoch, memberId].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope; reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  // While a save has no confirmed answer the form shows what that save sent.
  const shownPrivate = write.editsLocked && write.snapshot
    ? !!write.snapshot.body.exclude_from_processing
    : priv ?? familyDefault.defaultPrivate;
  const valid = regimen.trim() !== "" && startedOn !== "" && Number.parseInt(cycleLength, 10) >= 1;

  return (
    <>
    <Dialog open={open} onOpenChange={(o) => (o ? setOpen(true) : close())}>
      {!existing && (
        <DialogTrigger asChild>
          <Button>
            <Syringe /> Add treatment
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        <form aria-describedby={write.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (valid && privacyReady) submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{existing ? "Edit treatment" : "Add a treatment"}</DialogTitle>
            <DialogDescription>
              The regimen name is encrypted and never appears in a reminder. The schedule drives
              the cycle/day display and the infusion-day reminders.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={!existing && write.editsLocked} className="mt-4 min-w-0 space-y-4">
            <Field label="Regimen" htmlFor="tc-regimen">
              <Input
                id="tc-regimen"
                required
                maxLength={120}
                value={regimen}
                onChange={(e) => setRegimen(e.target.value)}
                placeholder="e.g. FOLFOX, R-CHOP, Humira"
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Started on" htmlFor="tc-start">
                <Input
                  id="tc-start"
                  type="date"
                  required
                  value={startedOn}
                  onChange={(e) => setStartedOn(e.target.value)}
                />
              </Field>
              <Field label="Status" htmlFor="tc-status">
                <Select id="tc-status" value={status} onChange={(e) => setStatus(e.target.value)}>
                  {STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {STATUS_LABEL[s]}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Cycle length (days)" htmlFor="tc-len">
                <Input
                  id="tc-len"
                  type="number"
                  min={1}
                  max={365}
                  required
                  value={cycleLength}
                  onChange={(e) => setCycleLength(e.target.value)}
                />
              </Field>
              <Field label="Cycles planned" htmlFor="tc-count" hint="Optional — blank = ongoing.">
                <Input
                  id="tc-count"
                  type="number"
                  min={1}
                  max={99}
                  value={cyclesPlanned}
                  onChange={(e) => setCyclesPlanned(e.target.value)}
                />
              </Field>
            </div>
            <Field label="Notes" htmlFor="tc-notes" hint="Optional.">
              <Textarea
                id="tc-notes"
                maxLength={4000}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </Field>
            <label className="flex items-start justify-between gap-3 text-sm">
              <span>
                <span className="font-medium text-ink-1">Keep private</span>
                <span className="mt-0.5 block text-xs text-muted-foreground">
                  Leave this regimen out of shared reports and summaries. It stays visible to
                  you here.
                </span>
              </span>
              <Switch checked={shownPrivate} onCheckedChange={setPriv} disabled={!privacyReady} aria-label="Keep private" />
            </label>
            <Button type="submit" className="w-full" disabled={!valid || !privacyReady || (save.isPending || write.busy)}>
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {existing ? "Save changes" : "Add treatment"}
            </Button>
          </fieldset>
          {!existing && <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form" cancelLabel="Keep editing" onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
