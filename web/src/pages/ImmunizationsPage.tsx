import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarPlus, Check, FileUp, Syringe, Trash2 } from "lucide-react";
import { useId, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { WriteGate } from "@/components/WriteGate";
import { UploadDocumentDialog } from "@/components/UploadDocumentDialog";
import { Button } from "@/components/ui/button";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import {
  DividedList,
  IconTile,
  ListRow,
  SectionCard,
  SectionLabel,
  StatusPill,
  type Tone,
} from "@/components/ui/section";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { hasDiedLine } from "@/lib/age";
import { IMMUNIZATION_TEXT_FIELDS, clinicalTextFieldErrors } from "@/lib/clinicalText";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  type DoseStatus,
  HAD_IT_DATE_UNKNOWN,
  NO_BRAND,
  type ScheduleDose,
  VACCINES,
  doseDetails,
  doseStatusLabel,
  doseTiming,
  nextDoseLine,
  scheduleStatus,
  summarize,
  vaccineName,
} from "@/lib/immunizations";
import { useShouldShowSetup } from "@/lib/onboarding";
import type { Immunization } from "@/lib/types";
import { cn, formatDate, today } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

// Status → tinted pill + icon-tile tone (the design's editorial accent set).
const STATUS_PILL: Record<DoseStatus, string> = {
  given: "bg-sage-tint text-sage",
  // A repeating vaccine given at an unknown time is not up to date, and a missing record for an
  // adult is not a missed dose: neither is a colour of its own.
  date_unknown: "bg-muted text-muted-foreground",
  no_record: "bg-muted text-muted-foreground",
  not_needed: "bg-muted text-muted-foreground",
  due: "bg-ochre-tint text-ochre",
  overdue: "bg-destructive/10 text-destructive",
  upcoming: "bg-muted text-muted-foreground",
  // Neither of these carries urgency: an unknown age is an actionable gap, a closed window
  // is not a claim at all.
  unknown: "bg-muted text-muted-foreground",
  not_applicable: "bg-muted text-muted-foreground",
};
const STATUS_ICON_TONE: Record<DoseStatus, Tone> = {
  given: "sage",
  date_unknown: "muted",
  no_record: "muted",
  not_needed: "muted",
  due: "ochre",
  overdue: "clay",
  upcoming: "muted",
  unknown: "muted",
  not_applicable: "muted",
};

export function ImmunizationsPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId, user?.id],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/immunizations", selfId });
  const member = members.data?.find((m) => m.id === activeMember);

  const imms = useQuery({
    queryKey: ["immunizations", familyId, activeMember, user?.id],
    queryFn: () => api.listImmunizations(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });

  const birthDate = member?.birth_date;
  const day = today();
  // Someone who has died has recorded doses and no schedule: nothing is due or upcoming.
  const deceased = !!member?.is_deceased;
  const schedule = useMemo(
    () => (deceased ? [] : scheduleStatus(imms.data ?? [], birthDate, day)),
    [imms.data, birthDate, day, deceased],
  );
  const summary = summarize(schedule, imms.data ?? []);

  const invalidate = () =>
    qc.invalidateQueries({ queryKey: ["immunizations", familyId, activeMember] });

  const del = useMutation({
    mutationFn: (id: string) => api.deleteImmunization(familyId!, id),
    onSuccess: invalidate,
    onError: () => toast.error("Could not delete."),
  });
  // Row actions open small dialogs instead of firing silently: marking a dose asks for
  // its DATE (not everything happened today), scheduling books a vaccination event,
  // and deleting a recorded dose confirms like every other destructive action.
  const [markTarget, setMarkTarget] = useState<ScheduleDose | null>(null);
  const [markUndated, setMarkUndated] = useState(false);
  const mark = (s: ScheduleDose, undated: boolean) => { setMarkUndated(undated); setMarkTarget(s); };
  const [scheduleTarget, setScheduleTarget] = useState<ScheduleDose | null>(null);
  const [confirmDel, setConfirmDel] = useState<Immunization | null>(null);
  const [certOpen, setCertOpen] = useState(false);

  // Either answer on the setup card opens the page at once, also when it can't be saved (the
  // schedule must never stay behind the card); "Record a dose" opens it on its form.
  const [setupAnswer, setSetupAnswer] = useState<"record" | "skip" | null>(null);
  const setupEmpty = imms.isSuccess && imms.data.length === 0 && !!member && !deceased;
  const firstRun = useShouldShowSetup("immunizations", setupEmpty) && !setupAnswer;
  useEffect(() => {
    if (setupAnswer === "record") document.getElementById("im-vaccine")?.focus();
  }, [setupAnswer]);

  if (!activeUnit) return <LoadingScreen />;
  return <>
      {schedule.map((entry) => (
        <MarkDoseDialog key={`${activeUnit.id}|${activeMember}|${entry.vaccine.code}|${entry.dose.dose}`}
          familyId={activeUnit.id} memberId={activeMember} s={entry} undated={markUndated}
          open={markTarget?.vaccine.code === entry.vaccine.code && markTarget?.dose.dose === entry.dose.dose}
          onClose={() => setMarkTarget(null)} onSaved={invalidate} />
      ))}
  <RecordDoseCard key={`${sessionEpoch()}|${user?.id}|${familyId}|${activeMember}`}
    familyId={activeUnit.id} memberId={activeMember} onSaved={invalidate}
    available={!!member && !members.isError && !imms.isError && !imms.isPending}
    renderContent={(recordDose) => {
  // Unknown records are not an empty vaccination history. Gate the entire derived schedule.
  if (members.isError || imms.isError) return (
    <div className="mx-auto max-w-[1040px]">
      <PageHeader title="Immunisations" />
      <p role="alert">Could not load immunisations. Try again to see the recorded doses.</p>
      {recordDose}
      <Button disabled={members.isFetching || imms.isFetching} onClick={() => { void members.refetch(); if (activeMember) void imms.refetch(); }}>Try again</Button>
    </div>
  );
  if (members.isPending || (!!activeMember && imms.isPending)) return <LoadingScreen />;
  if (!activeMember || !member) return <div><PageHeader title="Immunisations" /><p>Add a person to start tracking.</p></div>;

  const overdue = schedule.filter((s) => s.status === "overdue");
  const due = schedule.filter((s) => s.status === "due");
  const next = nextDoseLine(schedule, member.birth_date);

  return (
    <div className="mx-auto max-w-[1040px]">
      <PageHeader
        title="Immunisations"
        actions={
          <WriteGate>
            <Button variant="outline" onClick={() => setCertOpen(true)}>
              <FileUp /> Attach certificate
            </Button>
          </WriteGate>
        }
      />

      {!setupAnswer && (
        <PageSetup
          pageKey="immunizations"
          icon={<Syringe />}
          title="Record a vaccination"
          description="Add the doses already given and see what's due next — the schedule fills in like the preview behind this."
          sample="list"
          empty={setupEmpty}
          onSkip={() => setSetupAnswer("skip")}
          action={(markDone) => (
            <Button onClick={() => { markDone(); setSetupAnswer("record"); }}>Record a dose</Button>
          )}
        />
      )}

      {!firstRun && (
      <>
      {deceased && (
        <p className="mb-4 text-sm text-muted-foreground">{hasDiedLine(member.display_name)}</p>
      )}

      {!deceased && !member.birth_date && (
        <p className="mb-4 rounded-lg border border-ochre/30 bg-ochre-tint px-3 py-2 text-xs text-ochre">
          Add this person's date of birth (on their profile) to see which vaccines are due or
          overdue by age.
        </p>
      )}

      {next && <p className="mb-4 text-sm font-medium">{next}</p>}

      {!deceased && <div className="mb-4 grid grid-cols-3 gap-3.5">
        {/* "Recorded" counts RECORDS, not credited schedule rows — the tile and the list of
            recorded doses on the same screen must not disagree. */}
        <Stat label="Recorded" value={String(summary.recorded)} />
        <Stat label="Due now" value={String(summary.due)} tone={summary.due > 0 ? "text-ochre" : undefined} />
        <Stat label="Overdue" value={String(summary.overdue)} tone={summary.overdue > 0 ? "text-destructive" : undefined} />
      </div>}

      {/* `grid-cols-1` (minmax(0,1fr)) below lg: without a template the implicit column
          sized itself to the longest vaccine name / <select> option and widened the page on
          a phone. */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {!deceased && <div className="flex flex-col gap-4">
          {(overdue.length > 0 || due.length > 0) && (
            <SectionCard label="Needs attention">
              <DividedList>
                {[...overdue, ...due].map((s, i) => (
                  <ScheduleRow
                    key={`${s.vaccine.code}-${s.dose.dose}-${i}`}
                    s={s}
                    birthDate={member.birth_date}
                    onMark={() => mark(s, false)}
                    onMarkUndated={() => mark(s, true)}
                    onSchedule={() => setScheduleTarget(s)}
                    marking={false}
                  />
                ))}
              </DividedList>
            </SectionCard>
          )}

          <SectionCard label="Full schedule">
            <div className="space-y-4">
              {(["childhood", "adolescent", "adult"] as const).map((cat) => {
                // A dose whose routine window has closed for this person is not a gap and is
                // not actionable — showing an adult a wall of greyed infant rows is the noise
                // people complained about. `unknown` rows stay: the date-of-birth note above is
                // the action that resolves them.
                const rows = schedule.filter(
                  (s) => s.vaccine.category === cat && s.status !== "not_applicable",
                );
                if (rows.length === 0) return null;
                return (
                  <div key={cat}>
                    <SectionLabel className="mb-1">{cat}</SectionLabel>
                    <DividedList>
                      {rows.map((s, i) => (
                        <ScheduleRow
                          key={`${s.vaccine.code}-${s.dose.dose}-${i}`}
                          s={s}
                          birthDate={member.birth_date}
                          onMark={() => mark(s, false)}
                          onMarkUndated={() => mark(s, true)}
                          onSchedule={() => setScheduleTarget(s)}
                          marking={false}
                        />
                      ))}
                    </DividedList>
                  </div>
                );
              })}
            </div>
          </SectionCard>
        </div>}

        <div className="flex flex-col gap-4">
          <WriteGate>
            {recordDose}
          </WriteGate>
          <SectionCard label="Recorded doses">
            {imms.data && imms.data.length > 0 ? (
              <DividedList>
                {imms.data.map((im: Immunization) => (
                  <ListRow
                    key={im.id}
                    wrap
                    leading={
                      <IconTile tone="sage" size={32}>
                        <Syringe />
                      </IconTile>
                    }
                    title={
                      <>
                        {vaccineName(im.vaccine_code)}
                        {im.dose_number ? ` · dose ${im.dose_number}` : ""}
                      </>
                    }
                    subtitle={doseDetails(im) || undefined}
                    trailing={
                      <span className="flex shrink-0 items-center gap-2 text-[12px] text-muted-foreground">
                        {im.given_on ? formatDate(im.given_on) : "Date unknown"}
                        <WriteGate>
                          <button
                            aria-label="Delete dose"
                            className="hover:text-destructive"
                            onClick={() => setConfirmDel(im)}
                          >
                            <Trash2 className="size-3.5" />
                          </button>
                        </WriteGate>
                      </span>
                    }
                  />
                ))}
              </DividedList>
            ) : (
              <p className="text-sm text-muted-foreground">No doses recorded yet.</p>
            )}
          </SectionCard>
        </div>
      </div>

      {!deceased && <p className="mt-6 text-xs text-muted-foreground">
        The schedule shown is a general routine guide, not medical advice — vaccine timing varies by
        country and individual circumstances, and some health conditions need more doses. Follow your
        clinician and national immunisation schedule.
      </p>}
      </>
      )}

      {schedule.map((entry) => (
        <ScheduleDoseDialog key={`${activeUnit.id}|${activeMember}|${entry.vaccine.code}|${entry.dose.dose}`}
          familyId={activeUnit.id} memberId={activeMember} s={entry}
          open={scheduleTarget?.vaccine.code === entry.vaccine.code && scheduleTarget?.dose.dose === entry.dose.dose}
          onClose={() => setScheduleTarget(null)} />
      ))}
      <ConfirmDialog
        open={confirmDel !== null}
        onOpenChange={(o) => !o && setConfirmDel(null)}
        destructive
        title={
          confirmDel
            ? `Delete ${vaccineName(confirmDel.vaccine_code)}${confirmDel.dose_number ? ` dose ${confirmDel.dose_number}` : ""}?`
            : ""
        }
        description="This removes the recorded dose from the register. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => {
          if (confirmDel) del.mutate(confirmDel.id, { onSuccess: () => setConfirmDel(null) });
        }}
      />
      {members.data && (
        <UploadDocumentDialog
          familyId={activeUnit.id}
          members={members.data}
          open={certOpen}
          onOpenChange={setCertOpen}
          defaultType="vaccination_record"
          defaultMemberId={activeMember}
        />
      )}
    </div>
  );
  }} /></>;
}

/** Record a schedule dose with ITS date — not silently "today" (the previous ✓ button
 *  stamped today with no way to say it happened last week) — or, when `undated`, with none. */
function MarkDoseDialog({
  s,
  undated,
  onClose,
  familyId, memberId, open, onSaved,
}: {
  s: ScheduleDose;
  undated: boolean;
  onClose: () => void;
  familyId: string; memberId: string; open: boolean; onSaved: () => void;
}) {
  const [givenOn, setGivenOn] = useState(today());
  const [brand, setBrand] = useState("");
  const { user } = useAuth();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const write = useFormWrite<Parameters<typeof api.createImmunization>[1], Awaited<ReturnType<typeof api.createImmunization>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: `immunizations/${s.vaccine.code}/${s.dose.dose}` },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createImmunization(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { onSaved(); toast.success("Dose recorded"); onClose(); },
  });
  const close = () => { if (write.busy) return; if (write.unconfirmed) setConfirmLeave(true); else onClose(); };
  // An unconfirmed save is shown as it was sent, whichever button reopened the dialog.
  const noDate = write.snapshot ? !write.snapshot.body.given_on : undated;
  return (
    <>
    <Dialog open={open} onOpenChange={(o) => !o && close()}>
      <DialogContent>
        <form aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            if (!noDate && !givenOn) return;
            const body = { member_id: memberId, vaccine_code: s.vaccine.code, dose_number: s.dose.dose, given_on: noDate ? null : givenOn, brand: (!noDate && brand) || null };
            write.correct(body); void write.submit(body);
          }}
        >
          <DialogHeader>
            <DialogTitle>
              Record {s.vaccine.name} — {s.dose.label}
            </DialogTitle>
            <DialogDescription>
              {noDate ? "This saves the dose as given, with no date." : "When was this dose given?"}
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={write.editsLocked} className="mt-4 min-w-0 space-y-4">
            {!noDate && (
              <Field label="Date given" htmlFor="mark-date">
                <Input
                  id="mark-date"
                  type="date"
                  required
                  max={today()}
                  value={givenOn}
                  onChange={(e) => setGivenOn(e.target.value)}
                />
              </Field>
            )}
            {!noDate && <BrandField id="mark-brand" code={s.vaccine.code} value={brand} onChange={setBrand} />}
            <Button type="submit" className="w-full" disabled={!noDate && !givenOn}>
              Record dose
            </Button>
          </fieldset>
          <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => onClose()} />
    </>
  );
}

/** Book a due dose as a vaccination calendar event with a reminder — the Screening
 *  page's one-tap pattern. Recurring vaccines (flu) book as a yearly series. */
function ScheduleDoseDialog({
  familyId,
  memberId,
  s,
  onClose,
  open = true,
}: {
  familyId: string;
  memberId: string;
  s: ScheduleDose;
  onClose: () => void;
  open?: boolean;
}) {
  const qc = useQueryClient();
  const [date, setDate] = useState("");
  const errorId = `event-create-error-${useId()}`;
  const [confirmLeave, setConfirmLeave] = useState(false);
  const recurring = !!s.vaccine.recurring;
  // Each schedule row keeps its frozen attempt while its dialog is hidden.
  const eventBody = (): Schemas["EventCreate"] => ({
          member_id: memberId,
          event_type: "vaccination",
          title: `${s.vaccine.name} — ${s.dose.label}`,
          scheduled_for: date,
          reminder_days_before: 7,
          recurrence_interval: recurring ? 1 : null,
          recurrence_unit: recurring ? "year" : null,
        });
  const save = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["events", familyId] });
      toast.success("Vaccination booked");
      setDate(""); onClose();
    },
  });
  const submitEvent = () => { const body = eventBody(); save.correct(body); void save.submit(body); };
  useEffect(() => { setDate(""); setConfirmLeave(false); }, [familyId, memberId]);
  useEffect(() => {
    const clear = () => { setDate(""); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  useEffect(() => {
    if (!save.snapshot) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [save.snapshot]);

  return (
    <>
    <Dialog open={open} onOpenChange={(next) => { if (!next) { if (save.unconfirmed) setConfirmLeave(true); else onClose(); } }}>
      <DialogContent>
        <form aria-describedby={save.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (date) submitEvent();
          }}
        >
          <DialogHeader>
            <DialogTitle>Schedule {s.vaccine.name}</DialogTitle>
            <DialogDescription>
              Adds a vaccination event with a 7-day reminder
              {recurring ? " that repeats every year." : " (a one-off)."}
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={save.editsLocked} className="mt-4 space-y-4">
            <Field label="Date" htmlFor="sched-date">
              <Input
                id="sched-date"
                type="date"
                required
                min={today()}
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </Field>
            <Button type="submit" className="w-full" disabled={!date || save.editsLocked}>
              {save.busy && <Spinner className="size-4 text-primary-foreground" />}
              Schedule
            </Button>
          </fieldset>
          <FormWriteError id={errorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => onClose()} />
    </>
  );
}

function Stat({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <SectionCard>
      <p className={cn("font-serif text-[28px] font-semibold leading-none tabular-nums", tone)}>
        {value}
      </p>
      <p className="mt-1.5 text-[12px] font-medium text-muted-foreground">{label}</p>
    </SectionCard>
  );
}

function ScheduleRow({
  s,
  birthDate,
  onMark,
  onMarkUndated,
  onSchedule,
  marking,
}: {
  s: ScheduleDose;
  birthDate: string | null | undefined;
  onMark: () => void;
  onMarkUndated: () => void;
  onSchedule: () => void;
  marking: boolean;
}) {
  useFormatPreferences();
  // A dose given on a known date shows that date; every other row shows its status pill.
  const givenOn = s.status === "given" ? s.givenOn : null;
  return (
    <ListRow
      wrap
      leading={
        <IconTile tone={STATUS_ICON_TONE[s.status]} size={32}>
          {s.status === "given" ? <Check /> : <Syringe />}
        </IconTile>
      }
      title={s.vaccine.name}
      // On a phone the pill moves under the name so the title keeps its width; only one of
      // the two copies is ever displayed (display:none drops the other from the a11y tree),
      // so the status is announced once. The real space keeps the line's text "Birth Overdue"
      // (copy-paste, screen readers), not "BirthOverdue" — the margin alone is visual only.
      subtitle={
        <>
          {doseTiming(s, birthDate)}
          {!givenOn && (
            <>
              {" "}
              <StatusPill className={cn(STATUS_PILL[s.status], "ml-2 inline-block sm:hidden")}>
                {doseStatusLabel(s)}
              </StatusPill>
            </>
          )}
          {s.status === "no_record" && (
            <WriteGate>
              <Button
                size="sm"
                variant="link"
                className="mt-0.5 flex h-7 px-0 text-[12px]"
                onClick={onMarkUndated}
                aria-label={`${s.vaccine.name}, ${s.dose.label}: ${HAD_IT_DATE_UNKNOWN}`}
              >
                {HAD_IT_DATE_UNKNOWN}
              </Button>
            </WriteGate>
          )}
        </>
      }
      trailing={
        <span className="flex shrink-0 items-center gap-2">
          {givenOn ? (
            <span className="text-[12px] font-medium text-sage">{formatDate(givenOn)}</span>
          ) : (
            <StatusPill className={cn(STATUS_PILL[s.status], "hidden sm:inline")}>
              {doseStatusLabel(s)}
            </StatusPill>
          )}
          {s.status !== "given" && (
            <WriteGate>
              <span className="flex items-center gap-0.5">
                {s.status !== "not_needed" && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2"
                    onClick={onSchedule}
                    aria-label={`Schedule ${s.vaccine.name}`}
                    title="Book as a calendar event with a reminder"
                  >
                    <CalendarPlus className="size-4" />
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2"
                  onClick={onMark}
                  disabled={marking}
                  aria-label={`Record ${s.vaccine.name} as given`}
                  title="Record as given (asks for the date)"
                >
                  <Check className="size-4" />
                </Button>
              </span>
            </WriteGate>
          )}
        </span>
      }
    />
  );
}

/** The optional brand of a dose, for a vaccine whose brands need different doses. */
function BrandField({ id, code, value, onChange }: { id: string; code: string; value: string; onChange: (brand: string) => void }) {
  const brands = VACCINES.find((v) => v.code === code)?.brands;
  if (!brands) return null;
  return (
    <Field label="Brand" htmlFor={id} hint="Optional. Some brands need fewer doses.">
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{NO_BRAND}</option>
        {brands.map((b) => <option key={b} value={b}>{b}</option>)}
      </Select>
    </Field>
  );
}

function RecordDoseCard({
  familyId,
  memberId,
  onSaved,
  available = true,
  renderContent,
}: {
  familyId: string;
  memberId: string;
  onSaved: () => void;
  available?: boolean;
  renderContent?: (card: React.ReactNode) => React.ReactNode;
}) {
  const [code, setCode] = useState(VACCINES[0].code);
  const [dose, setDose] = useState("1");
  const [givenOn, setGivenOn] = useState(today());
  const [provider, setProvider] = useState("");
  const [lot, setLot] = useState("");
  const [brand, setBrand] = useState("");
  const [dateError, setDateError] = useState("");
  const [textErrors, setTextErrors] = useState<Partial<Record<(typeof IMMUNIZATION_TEXT_FIELDS)[number], string>>>({});
  const { user } = useAuth();
  const errorId = useId();
  const write = useFormWrite<Parameters<typeof api.createImmunization>[1], Awaited<ReturnType<typeof api.createImmunization>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "immunizations" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createImmunization(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { onSaved(); toast.success("Dose recorded"); setProvider(""); setLot(""); setBrand(""); },
  });
  const submit = () => {
    const body = { member_id: memberId, vaccine_code: code, dose_number: dose ? Number(dose) : null,
      given_on: givenOn || null, brand: brand || null, provider: provider.trim() || null, lot: lot.trim() || null };
    // 16 KiB of UTF-8 per free-text field: refuse here, keep the draft, send nothing.
    const errors = clinicalTextFieldErrors(body as Record<string, unknown>, IMMUNIZATION_TEXT_FIELDS);
    setTextErrors(errors);
    // `max` stops the picker, not a typed date.
    const inFuture = givenOn > today();
    setDateError(inFuture ? "Date given can't be in the future." : "");
    if (inFuture || Object.keys(errors).length > 0) return;
    write.correct(body); void write.submit(body);
  };
  useEffect(() => { setProvider(""); setLot(""); setBrand(""); setCode(VACCINES[0].code); setDose("1"); setGivenOn(today()); }, [familyId, memberId, user?.id]);
  useEffect(() => {
    const clear = () => { setProvider(""); setLot(""); setBrand(""); setCode(VACCINES[0].code); setDose("1"); setGivenOn(today()); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  const card = available || write.snapshot ? (
    <SectionCard label="Record a dose">
      <fieldset disabled={write.editsLocked} aria-describedby={errorId} className="min-w-0 space-y-3">
        <Field label="Vaccine" htmlFor="im-vaccine">
          <Select id="im-vaccine" value={code} onChange={(e) => { setCode(e.target.value); setBrand(""); }}>
            {VACCINES.map((v) => (
              <option key={v.code} value={v.code}>
                {v.name}
              </option>
            ))}
          </Select>
        </Field>
        <BrandField id="im-brand" code={code} value={brand} onChange={setBrand} />
        <div className="grid grid-cols-2 gap-3">
          <Field label="Dose #" htmlFor="im-dose">
            <Input
              id="im-dose"
              type="number"
              min={1}
              max={20}
              value={dose}
              onChange={(e) => setDose(e.target.value)}
            />
          </Field>
          <Field label="Date given" htmlFor="im-date" error={dateError}>
            <Input
              id="im-date"
              type="date"
              max={today()}
              value={givenOn}
              onChange={(e) => setGivenOn(e.target.value)}
            />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Provider" htmlFor="im-provider" hint="Optional." error={textErrors.provider}>
            <Input id="im-provider" value={provider} onChange={(e) => setProvider(e.target.value)} />
          </Field>
          <Field label="Lot #" htmlFor="im-lot" hint="Optional." error={textErrors.lot}>
            <Input id="im-lot" value={lot} onChange={(e) => setLot(e.target.value)} />
          </Field>
        </div>
        <Button onClick={() => submit()} disabled={write.busy}>
          {write.busy && <Spinner className="size-4 text-primary-foreground" />}
          Record dose
        </Button>
      </fieldset>
      <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    </SectionCard>
  ) : null;
  return renderContent ? renderContent(card) : card;
}
