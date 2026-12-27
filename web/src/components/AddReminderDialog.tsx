import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, AlarmClock, CalendarPlus, ChevronRight, Pill, Plus } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { AddEventDialog } from "@/components/AddEventDialog";
import { AddSupplementDialog } from "@/components/AddSupplementDialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { describeSchedule, scheduleOf } from "@/lib/doseSchedule";
import { useFeatureFlags } from "@/lib/featureFlags";
import type { Member, Supplement } from "@/lib/types";
import { formatClock, today } from "@/lib/utils";

type Step = "closed" | "choose" | "medication" | "add-medication" | "appointment" | "measurement" | "custom" | Supplement;

function Choice({ icon, label, hint, onClick }: { icon: ReactNode; label: string; hint?: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex min-h-11 w-full items-center gap-3 rounded-lg border border-line px-3 py-2.5 text-left hover:bg-muted [&_svg]:size-[18px] [&_svg]:shrink-0"
    >
      {icon}
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-semibold">{label}</span>
        {hint && <span className="block text-xs text-muted-foreground">{hint}</span>}
      </span>
      <ChevronRight aria-hidden />
    </button>
  );
}

/** "Add reminder": what is it for? A medication's reminders live in its own schedule, so that
 *  choice opens the medication editor and never makes an event.
 *  TWIN: Android ui/AddReminderDialog.kt ↔ iOS Screens/AddReminderDialog.swift. */
export function AddReminderDialog({ familyId, members, defaultMemberId }: {
  familyId: string;
  members: Member[];
  defaultMemberId?: string;
}) {
  const qc = useQueryClient();
  const flag = useFeatureFlags();
  const trigger = useRef<HTMLButtonElement>(null);
  const [step, setStep] = useState<Step>("closed");
  const [memberId, setMemberId] = useState("");
  const medications = useQuery({
    queryKey: ["supplements", familyId, memberId, "medication"],
    queryFn: () => api.listSupplements(familyId, { member_id: memberId, kind: "medication", include_inactive: true }),
    enabled: step === "medication" && !!memberId,
    select: (rows) => rows.filter((s) => s.active),
  });
  const open = () => {
    setMemberId(defaultMemberId ?? members.find((m) => m.is_self)?.id ?? members[0]?.id ?? "");
    setStep("choose");
  };
  const close = () => {
    setStep("closed");
    requestAnimationFrame(() => trigger.current?.focus());
  };
  // A saved schedule moves the reminders it owns.
  const closeMedication = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
    close();
  };
  const onOpenChange = (o: boolean) => !o && close();
  const name = members.find((m) => m.id === memberId)?.display_name;

  return (
    <>
      <Button ref={trigger} onClick={open}>
        <AlarmClock /> Add reminder
      </Button>
      <Dialog open={step === "choose" || step === "medication"} onOpenChange={onOpenChange}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{step === "medication" ? "Which medication?" : "Add a reminder"}</DialogTitle>
            <DialogDescription>
              {step === "medication"
                ? `Reminders follow the medication’s own schedule.${name ? ` These are ${name}’s.` : ""}`
                : "What is it for?"}
            </DialogDescription>
          </DialogHeader>
          {step === "medication" ? (
            <div className="mt-4 space-y-2">
              {medications.isError ? (
                <LoadError variant="inline" title="Couldn’t load medications." onRetry={() => void medications.refetch()} retrying={medications.isFetching} />
              ) : !medications.data ? (
                <Spinner />
              ) : (
                <>
                  {medications.data.length === 0 && <p className="text-sm text-muted-foreground">No medications yet.</p>}
                  {medications.data.map((s) => (
                    <Choice key={s.id} icon={<Pill aria-hidden />} label={s.name} hint={describeSchedule(scheduleOf(s, today()), formatClock)} onClick={() => setStep(s)} />
                  ))}
                </>
              )}
              <Choice icon={<Plus aria-hidden />} label="Add medication" onClick={() => setStep("add-medication")} />
              <Button variant="ghost" onClick={() => setStep("choose")}>Back</Button>
            </div>
          ) : (
            <div className="mt-4 space-y-2">
              <Field label="Person" htmlFor="reminder-person">
                <Select id="reminder-person" value={memberId} onChange={(e) => setMemberId(e.target.value)}>
                  {[...members].sort((a, b) => (a.is_deceased ? 1 : 0) - (b.is_deceased ? 1 : 0)).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                      {m.is_self ? " (you)" : ""}
                      {m.is_deceased ? " (deceased)" : ""}
                    </option>
                  ))}
                </Select>
              </Field>
              {members.find((m) => m.id === memberId)?.is_deceased && (
                <p className="rounded-md border border-ochre/40 bg-ochre-tint px-2.5 py-1.5 text-xs text-foreground">
                  {members.find((m) => m.id === memberId)?.display_name} is marked deceased — reminders won&apos;t fire.
                </p>
              )}
              {flag("medications") && <Choice icon={<Pill aria-hidden />} label="Medication" hint="Set when each dose is due" onClick={() => setStep("medication")} />}
              <Choice icon={<CalendarPlus aria-hidden />} label="Appointment" hint="A visit, test or vaccination" onClick={() => setStep("appointment")} />
              <Choice icon={<Activity aria-hidden />} label="Measurement" hint="Log a reading, such as weight" onClick={() => setStep("measurement")} />
              <Choice icon={<AlarmClock aria-hidden />} label="Custom" hint="Anything else, in your own words" onClick={() => setStep("custom")} />
            </div>
          )}
        </DialogContent>
      </Dialog>
      {(step === "appointment" || step === "measurement" || step === "custom") && (
        <AddEventDialog
          familyId={familyId}
          members={members}
          defaultMemberId={memberId}
          defaultType={step === "custom" ? "other" : step}
          customReminder={step === "custom"}
          open
          onOpenChange={onOpenChange}
          hideTrigger
        />
      )}
      {step === "add-medication" && (
        <AddSupplementDialog
          familyId={familyId}
          memberId={memberId}
          memberName={members.find((m) => m.id === memberId)?.display_name}
          isDeceased={members.find((m) => m.id === memberId)?.is_deceased}
          kind="medication"
          open
          onOpenChange={(o) => !o && closeMedication()}
          hideTrigger
        />
      )}
      {typeof step === "object" && (
        <AddSupplementDialog
          familyId={familyId}
          memberId={memberId}
          memberName={members.find((m) => m.id === memberId)?.display_name}
          isDeceased={members.find((m) => m.id === memberId)?.is_deceased}
          kind="medication"
          supplement={step}
          open
          onOpenChange={(o) => !o && closeMedication()}
          hideTrigger
        />
      )}
    </>
  );
}
