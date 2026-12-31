import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, AlarmClock, CalendarPlus, ChevronRight, Leaf, Moon, Pill, Plus } from "lucide-react";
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
import { DECEASED_NO_REMINDERS, DeceasedNotice } from "@/components/DeceasedNotice";
import { livingFirst } from "@/components/MemberChip";
import type { Member, Supplement } from "@/lib/types";
import { formatClock, today } from "@/lib/utils";

type Step = "closed" | "choose" | "regimen" | "add-regimen" | "appointment" | "measurement" | "sleep" | "custom" | Supplement;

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

const kindIcon = (kind: "medication" | "supplement") => (kind === "supplement" ? <Leaf aria-hidden /> : <Pill aria-hidden />);

/** "Add reminder": what is it for? A medication's or supplement's reminders live in its own
 *  schedule, so that choice opens its editor and never makes an event.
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
  // Which list the regimen steps show and add to.
  const [kind, setKind] = useState<"medication" | "supplement">("medication");
  const regimens = useQuery({
    queryKey: ["supplements", familyId, memberId, kind],
    queryFn: () => api.listSupplements(familyId, { member_id: memberId, kind, include_inactive: true }),
    enabled: step === "regimen" && !!memberId,
    select: (rows) => rows.filter((s) => s.active),
  });
  const open = () => {
    setMemberId(defaultMemberId ?? members.find((m) => m.is_self)?.id ?? members[0]?.id ?? "");
    setStep("choose");
  };
  const openRegimens = (which: typeof kind) => {
    setKind(which);
    setStep("regimen");
  };
  const close = () => {
    setStep("closed");
    requestAnimationFrame(() => trigger.current?.focus());
  };
  // A saved schedule moves the reminders it owns.
  const closeRegimen = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
    close();
  };
  const onOpenChange = (o: boolean) => !o && close();
  const person = members.find((m) => m.id === memberId);
  const name = person?.display_name;

  return (
    <>
      <Button ref={trigger} onClick={open}>
        <AlarmClock /> Add reminder
      </Button>
      <Dialog open={step === "choose" || step === "regimen"} onOpenChange={onOpenChange}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{step === "regimen" ? `Which ${kind}?` : "Add a reminder"}</DialogTitle>
            <DialogDescription>
              {step === "regimen"
                ? `Reminders follow the ${kind}’s own schedule.${name ? ` These are ${name}’s.` : ""}`
                : "What is it for?"}
            </DialogDescription>
          </DialogHeader>
          {step === "regimen" ? (
            <div className="mt-4 space-y-2">
              {regimens.isError ? (
                <LoadError variant="inline" title={`Couldn’t load ${kind}s.`} onRetry={() => void regimens.refetch()} retrying={regimens.isFetching} />
              ) : !regimens.data ? (
                <Spinner />
              ) : (
                <>
                  {regimens.data.length === 0 && <p className="text-sm text-muted-foreground">No {kind}s yet.</p>}
                  {regimens.data.map((s) => (
                    <Choice key={s.id} icon={kindIcon(kind)} label={s.name} hint={describeSchedule(scheduleOf(s, today()), formatClock)} onClick={() => setStep(s)} />
                  ))}
                </>
              )}
              <Choice icon={<Plus aria-hidden />} label={`Add ${kind}`} onClick={() => setStep("add-regimen")} />
              <Button variant="ghost" onClick={() => setStep("choose")}>Back</Button>
            </div>
          ) : (
            <div className="mt-4 space-y-2">
              <Field label="Person" htmlFor="reminder-person">
                <Select id="reminder-person" value={memberId} onChange={(e) => setMemberId(e.target.value)}>
                  {livingFirst(members).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                      {m.is_self ? " (you)" : ""}
                      {m.is_deceased ? " (deceased)" : ""}
                    </option>
                  ))}
                </Select>
              </Field>
              <DeceasedNotice person={person}>{DECEASED_NO_REMINDERS}</DeceasedNotice>
              {flag("medications") && <Choice icon={kindIcon("medication")} label="Medication" hint="Set when each dose is due" onClick={() => openRegimens("medication")} />}
              {flag("supplements") && <Choice icon={kindIcon("supplement")} label="Supplement" hint="Set when to take it" onClick={() => openRegimens("supplement")} />}
              <Choice icon={<CalendarPlus aria-hidden />} label="Appointment" hint="A visit, test or vaccination" onClick={() => setStep("appointment")} />
              <Choice icon={<Activity aria-hidden />} label="Measurement" hint="Log a reading, such as weight" onClick={() => setStep("measurement")} />
              {flag("sleep") && <Choice icon={<Moon aria-hidden />} label="Sleep" hint="Log how you slept" onClick={() => setStep("sleep")} />}
              <Choice icon={<AlarmClock aria-hidden />} label="Custom" hint="Anything else, in your own words" onClick={() => setStep("custom")} />
            </div>
          )}
        </DialogContent>
      </Dialog>
      {(step === "appointment" || step === "measurement" || step === "sleep" || step === "custom") && (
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
      {step === "add-regimen" && (
        <AddSupplementDialog
          familyId={familyId}
          memberId={memberId}
          person={person}
          kind={kind}
          open
          onOpenChange={(o) => !o && closeRegimen()}
          hideTrigger
        />
      )}
      {typeof step === "object" && (
        <AddSupplementDialog
          familyId={familyId}
          memberId={memberId}
          person={person}
          kind={kind}
          supplement={step}
          open
          onOpenChange={(o) => !o && closeRegimen()}
          hideTrigger
        />
      )}
    </>
  );
}
