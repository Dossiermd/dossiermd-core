import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ClipboardList, Plus } from "lucide-react";
import { useMemo, useState, useId } from "react";
import { toast } from "sonner";
import { TriggerFindings } from "@/components/TriggerFindings";
import { WriteGate } from "@/components/WriteGate";
import { useUnitRole } from "@/lib/roles";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Switch } from "@/components/ui/switch";
import { SectionCard } from "@/components/ui/section";
import { api, sessionEpoch } from "@/lib/api";
import { eventTimezone } from "@/lib/eventActions";
import { episodeKindLabel } from "@/lib/episodes";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import type { Schemas } from "@/lib/schema";
import { useDoIntent } from "@/lib/intent";
import type { ConditionPack, PackCheckinField } from "@/lib/triggers";
import type { Member } from "@/lib/types";
import { cn, today as todayIso } from "@/lib/utils";

/**
 * The trigger / pattern-finder panel inside a condition hub. Shows the honest "unlock at N
 * attacks" progress, then FDR-corrected, tiered associations (association, never cause) once
 * enough attacks are logged — and a one-tap daily check-in. All stats are computed
 * server-side; this only renders. TWIN: Android ConditionHubScreen `TriggersPanel`.
 */
export function TriggersPanel({
  familyId,
  member,
  packKey,
  recordId = null,
  framed = true,
}: {
  familyId: string;
  member: Member;
  packKey: string;
  recordId?: string | null;
  framed?: boolean;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const catalog = useQuery({
    queryKey: ["condition-pack-catalog", familyId],
    queryFn: () => api.getConditionPackCatalog(familyId),
    staleTime: Infinity,
  });
  const analysis = useQuery({
    queryKey: ["trigger-analysis", familyId, member.id, packKey],
    queryFn: () => api.getTriggerAnalysis(familyId, member.id, packKey, 180),
    enabled: !!familyId && !!member.id,
  });
  const [checkinOpen, setCheckinOpen] = useState(false);
  // Deep-link from a check-in reminder (/condition/:id?do=checkin) opens the logger.
  useDoIntent("checkin", () => { if (canEdit) setCheckinOpen(true); });

  // Is a daily "log your check-in" reminder already set for this person? (One per member —
  // the check-in is one shared row per day, so we don't stack a reminder per condition.)
  const events = useQuery({
    queryKey: ["events", familyId, member.id, "checkin"],
    // One that was turned off is turned on again, never set up twice.
    queryFn: () => api.listEvents(familyId, { member_id: member.id, include_off: true }),
    enabled: !!familyId && !!member.id,
  });
  const checkins = (events.data ?? []).filter((e) => e.event_type === "checkin");
  const reminder = checkins.find((e) => e.remind !== false) ?? checkins[0];

  const refreshReminder = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId, member.id, "checkin"] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };
  const reminderWrite = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: member.id, endpoint: "events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: refreshReminder,
  });
  const toggleReminder = useMutation({
    mutationFn: async (on: boolean) => {
      if (on) await api.updateEvent(familyId, reminder!.id, { remind: true });
      else await api.deleteEvent(familyId, reminder!.id);
    },
    onSuccess: refreshReminder,
    onError: () => toast.error("Couldn't update the reminder."),
  });
  const setReminder = (on: boolean) => {
    if (!on || reminder) { if (reminder) toggleReminder.mutate(on); return; }
    const body: Schemas["EventCreate"] = { member_id: member.id, event_type: "checkin", title: "Daily check-in",
      record_id: recordId, scheduled_for: todayIso(), scheduled_time: "20:00", timezone: eventTimezone("20:00"), recurrence_interval: 1,
      recurrence_unit: "day", reminder_days_before: 0 };
    reminderWrite.correct(body); void reminderWrite.submit(body);
  };

  const pack = useMemo(
    () => catalog.data?.packs.find((p) => p.key === packKey),
    [catalog.data, packKey],
  );

  // One-tap "I had one now" — logs an episode of the pack's primary symptom at the
  // current time, so unlock progress ticks up without leaving the hub. It's editable
  // (severity, exact time) on the Episodes page afterwards.
  const attackKind = pack?.symptom_kinds[0];
  const logAttackErrorId = useId();
  const logAttack = useFormWrite<Parameters<typeof api.createEpisode>[1], Awaited<ReturnType<typeof api.createEpisode>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: member.id, endpoint: "episodes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createEpisode(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["trigger-analysis", familyId, member.id] });
      qc.invalidateQueries({ queryKey: ["episodes", familyId] });
      toast.success("Logged — adjust the time or severity on the Episodes page.");
    },
  });

  function submitLogAttack() {
    const capturedBody = (() => { 
      return {
        member_id: member.id,
        started_at: new Date().toISOString(),
        kind: attackKind,
      };
    })();
    logAttack.correct(capturedBody);
    void logAttack.submit(capturedBody);
  }

  const body = (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 max-sm:flex-wrap">
        <p className="text-sm text-muted-foreground">
          What tends to precede an attack — found by comparing the days before your attacks to your own typical days.
        </p>
        <WriteGate><div className="flex shrink-0 gap-2 max-sm:flex-wrap">
          {attackKind && (
            <Button variant="outline" size="sm" disabled={logAttack.editsLocked} aria-describedby={logAttackErrorId} onClick={() => submitLogAttack()}>
              <Plus /> Log {episodeKindLabel(attackKind).toLowerCase()}
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => setCheckinOpen(true)}>
            <ClipboardList /> Check in
          </Button>
        </div></WriteGate>
      </div>

      <WriteGate block><label className="flex items-center justify-between gap-3 rounded-xl border border-border bg-muted/40 px-3 py-2 text-sm">
        <span>
          Remind me to check in daily
          <span className="block text-xs text-muted-foreground">
            A gentle 8pm nudge — logging is what makes the pattern-finder work.
          </span>
        </span>
        <Switch
          checked={!!reminder && reminder.remind !== false}
          disabled={events.data === undefined || toggleReminder.isPending || reminderWrite.editsLocked} aria-describedby="checkin-reminder-error"
          onCheckedChange={setReminder}
          aria-label="Remind me to check in daily"
        />
      </label></WriteGate>
      {events.isError && events.data === undefined && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <p className="text-destructive">Couldn't check whether a reminder is set.</p>
          <Button variant="outline" size="sm" disabled={events.isFetching} onClick={() => void events.refetch()}>Try again</Button>
        </div>
      )}

      <FormWriteError id={logAttackErrorId} nothingToCorrect write={logAttack} onRetry={logAttack.retry} onStartNewAfterReview={logAttack.startNewAfterReview} />
      <FormWriteError id="checkin-reminder-error" write={reminderWrite} onRetry={reminderWrite.retry} onStartNewAfterReview={reminderWrite.startNewAfterReview} />
      {analysis.isLoading ? (
        <div className="flex justify-center py-6">
          <Spinner className="size-5" />
        </div>
      ) : (
        <TriggerFindings analysis={analysis.data} disclaimer={pack?.disclaimer ?? null} />
      )}
    </div>
  );
  const dialog = pack && (
    <CheckinDialog open={checkinOpen} onOpenChange={setCheckinOpen} familyId={familyId} member={member} pack={pack} />
  );
  return framed ? (
    <SectionCard label="Trigger patterns">
      {body}
      {dialog}
    </SectionCard>
  ) : (
    <>
      {body}
      {dialog}
    </>
  );
}

function CheckinDialog({
  open,
  onOpenChange,
  familyId,
  member,
  pack,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  familyId: string;
  member: Member;
  pack: ConditionPack;
}) {
  const qc = useQueryClient();
  const scales = pack.checkin_fields.filter((f) => f.kind === "scale");
  const toggleFields = pack.checkin_fields.filter((f) => f.kind === "toggle");
  const [scaleVals, setScaleVals] = useState<Record<string, number>>({});
  const [toggles, setToggles] = useState<Record<string, boolean>>({});

  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createCheckin>[1], Awaited<ReturnType<typeof api.createCheckin>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: member.id, endpoint: "checkins" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createCheckin(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["trigger-analysis", familyId, member.id] });
      qc.invalidateQueries({ queryKey: ["checkins", familyId, member.id] });
      toast.success("Check-in logged");
      onOpenChange(false);
      setScaleVals({});
      setToggles({});
    },
  });

  function submitSave() {
    const capturedBody = (() => { 
      return {
        member_id: member.id,
        logged_on: todayIso(),
        stress: scaleVals.stress ?? null,
        toggles,
      };
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }

  return (
    <GuardedDialog open={open} onOpenChange={onOpenChange} writes={[save]}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Today's check-in</DialogTitle>
        </DialogHeader>
        <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-4">
          {scales.map((f) => (
            <ScaleField
              key={f.key}
              field={f}
              value={scaleVals[f.key] ?? null}
              onChange={(v) => setScaleVals((s) => ({ ...s, [f.key]: v }))}
            />
          ))}
          <div className="space-y-2">
            {toggleFields.map((f) => (
              <label key={f.key} className="flex items-center justify-between gap-3 text-sm">
                <span>{f.label}</span>
                <Switch
                  checked={!!toggles[f.key]}
                  onCheckedChange={(v) => setToggles((t) => ({ ...t, [f.key]: v }))}
                  aria-label={f.label}
                />
              </label>
            ))}
          </div>
        </fieldset>
        <div className="mt-5 flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="ghost">Cancel</Button>
          </DialogClose>
          <Button onClick={() => submitSave()} disabled={save.editsLocked}>
            {save.busy ? <Spinner className="size-4" /> : <Check />} Save
          </Button>
        </div>
      
<FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
</DialogContent>
    </GuardedDialog>
  );
}

function ScaleField({
  field,
  value,
  onChange,
}: {
  field: PackCheckinField;
  value: number | null;
  onChange: (v: number) => void;
}) {
  return (
    <div>
      <p className="mb-1.5 text-sm font-medium">{field.label}</p>
      <div className="flex gap-1.5" role="group" aria-label={field.label}>
        {[1, 2, 3, 4, 5].map((n) => (
          <button
            key={n}
            type="button"
            aria-pressed={value === n}
            onClick={() => onChange(n)}
            className={cn(
              "size-9 rounded-lg border text-sm font-medium transition-colors",
              value === n
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border hover:bg-muted",
            )}
          >
            {n}
          </button>
        ))}
      </div>
    </div>
  );
}
