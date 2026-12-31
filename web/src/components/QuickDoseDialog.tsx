import { useAuth } from "@/providers/AuthProvider";
import { DeceasedNotice } from "@/components/DeceasedNotice";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useFormWrite } from "@/lib/useFormWrite";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Pill } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useId } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { MemberSelect } from "@/components/MemberSelect";
import { PrivateOmittedLine } from "@/components/PrivateOmittedLine";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState, LoadError, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, sessionEpoch } from "@/lib/api";
import { describeSchedule, isDueToday, quickDoseDay, scheduleOf } from "@/lib/doseSchedule";
import { useFeatureFlags } from "@/lib/featureFlags";
import { Badge } from "@/components/ui/badge";
import { doseLabel, skippedSuffix } from "@/lib/supplements";
import type { Member, Supplement } from "@/lib/types";
import { usePrivateOmitted } from "@/lib/privateOmitted";
import { cn, formatClock, today as todayIso, zonedHhmm, zonedIso } from "@/lib/utils";

/** The regimen's standard dose as the Dose field shows it ("500 mg"); "" when none is set. */
const standardDose = (s: Supplement) => doseLabel(s.dose, s.dose_unit);

/** Where today stands for one item: "1 of 2 today", "0 of 1 today · 1 skipped", "Not due today" or
 *  "As needed". */
export function todayStatus(s: Supplement, day: string): string {
  const schedule = scheduleOf(s, day);
  if (schedule.pattern === "as_needed") return "As needed";
  if (!isDueToday(s, day)) return "Not due today";
  return `${s.doses_today} of ${s.target_per_day ?? schedule.slots.length} today${skippedSuffix(s.skipped_today ?? 0)}`;
}

// By name ignoring case, in code-point order — NOT `localeCompare`, whose collation files
// "Ölbaum" under O where Android's CASE_INSENSITIVE_ORDER and iOS's lowercased compare put it
// after "Z". `sort` is stable, so names equal but for case keep their given order (iOS breaks
// that tie by index for the same reason).
const byName = (a: Supplement, b: Supplement) => {
  const x = a.name.toLowerCase();
  const y = b.name.toLowerCase();
  return x < y ? -1 : x > y ? 1 : 0;
};
const nowHhmm = () => zonedHhmm(new Date().toISOString());

/**
 * Quick add's "Log a dose": log one dose of something the person ALREADY tracks — their active
 * medications, then supplements — via the same `POST …/supplements/{id}/log` the Medications
 * and Supplements pages use, so it counts toward adherence and satisfies that day's reminder.
 * Adding something new is a link to that person's page (which opens its add dialog), never a
 * second add form here. The free-text `LogDoseDialog` (DosesCard) stays for ad-hoc doses on
 * the person page.
 *
 * Twins: Android `ui/QuickDoseSheet.kt` (`quickDoseRows`, pinned by `QuickDoseRowsTest.kt`) and
 * iOS `Screens/QuickDoseSheet.swift` (pinned by `QuickDoseRowsTests.swift`) — same rows, order,
 * status strings and links; change all three together.
 */
export function QuickDoseDialog({
  familyId,
  members,
  defaultMemberId,
  open,
  onOpenChange,
  onHandoff,
}: {
  familyId: string;
  members: Member[];
  /** The header's active person — who the dialog opens on. */
  defaultMemberId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onHandoff?: (pathname: string) => void;
}) {
  const handingOff = useRef(false);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [memberId, setMemberId] = useState(defaultMemberId);
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [dose, setDose] = useState("");
  const [date, setDate] = useState(todayIso);
  const [time, setTime] = useState(nowHhmm);
  // Untouched, "when" means the moment Log dose is pressed — not the moment the dialog opened.
  const [whenEdited, setWhenEdited] = useState(false);
  const [confirmLeave, setConfirmLeave] = useState(false);

  const leftOut = usePrivateOmitted(["supplements"], memberId, familyId);
  const list = useQuery({
    queryKey: ["supplements", familyId, memberId, "quick-dose"],
    queryFn: () => api.listSupplements(familyId, { member_id: memberId }),
    enabled: open && !!memberId,
  });
  const day = todayIso();
  const { meds, supps } = useMemo(() => {
    // A finished course is still `active` until someone stops it — it has nothing left to log.
    const current = (list.data ?? []).filter((s) => s.active && !s.course_complete);
    return {
      meds: current.filter((s) => s.kind === "medication").sort(byName),
      supps: current.filter((s) => s.kind !== "medication").sort(byName),
    };
  }, [list.data]);
  const rows = useMemo(() => [...meds, ...supps], [meds, supps]);
  const picked = rows.find((s) => s.id === pickedId) ?? null;
  const personName = members.find((m) => m.id === memberId)?.display_name ?? "";

  const pick = (s: Supplement) => {
    if (log.editsLocked) return;
    setPickedId(s.id);
    setDose(standardDose(s));
  };
  const changePerson = (id: string) => {
    if (log.editsLocked) return;
    setMemberId(id);
    setPickedId(null);
    setDose("");
  };
  const requestClose = () => {
    if (log.unconfirmed) setConfirmLeave(true);
    else onOpenChange(false);
  };
  // Held with the rest of the form while a dose is unconfirmed, so it never skips that question.
  const addNew = (page: "medications" | "supplements") => {
    const pathname = `/${page}/${memberId}`;
    handingOff.current = true;
    onHandoff?.(pathname);
    navigate(`${pathname}?do=add-supplement`);
    onOpenChange(false);
  };
  // A page that is off for this user (operator flag, or hidden in Settings) would only bounce
  // its link home or to a "feature off" panel — so that link isn't offered.
  const flag = useFeatureFlags();
  const canAddMedication = flag("medications");
  const canAddSupplement = flag("supplements");

  const logErrorId = useId();
  const log = useFormWrite<{ payload: Parameters<typeof api.logSupplement>[2]; target: string; input: {
      item: Supplement;
      person: string;
      body: { taken_at: string; taken_on: string; dose?: string };
    } }, Awaited<ReturnType<typeof api.logSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: "", endpoint: "supplement-intakes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logSupplement(owner.familyId, body.target, body.payload, { idempotencyKey: key }) }),
    onAcknowledged: (ack, snapshot) => { if (ack.outcome !== "confirmed") return; const v = snapshot.body.input;

      // Prefix match: every stack + today's-doses query, on every page, plus the chart overlay.
      qc.invalidateQueries({ queryKey: ["supplements", familyId] });
      qc.invalidateQueries({ queryKey: ["regimen-intakes", familyId] });
      toast.success(`Logged ${v.item.name} for ${v.person}`);
      onOpenChange(false);
     },
  });

  // Nothing left to ask about: the answer arrived, or the session ended.
  useEffect(() => { if (!log.snapshot) setConfirmLeave(false); }, [log.snapshot]);

  // Each opening starts fresh, on the header's active person, at "now".
  useEffect(() => {
    if (!open) return;
    handingOff.current = false;
    if (log.snapshot) return;
    setMemberId(defaultMemberId);
    setPickedId(null);
    setDose("");
    setDate(todayIso());
    setTime(nowHhmm());
    setWhenEdited(false);
  }, [open, defaultMemberId, log.snapshot]);

  function submitLog(v: {
      item: Supplement;
      person: string;
      body: { taken_at: string; taken_on: string; dose?: string };
    }) {
    const capturedBody: { payload: Parameters<typeof api.logSupplement>[2]; target: string; input: {
      item: Supplement;
      person: string;
      body: { taken_at: string; taken_on: string; dose?: string };
    } } = { payload: v.body, target: v.item.id, input: v };
    log.correct(capturedBody);
    void log.submit(capturedBody);
  }

  // A cleared Date or Time (the picker's Clear, or Backspace on a segment) is "" — there is
  // no instant to log, so Log dose waits for both rather than guessing one.
  const canLog = !!picked && !!date && !!time;

  const submit = () => {
    if (!picked || !canLog) return;
    const takenAt = whenEdited ? zonedIso(date, time) : new Date().toISOString();
    if (whenEdited && Date.parse(takenAt) > Date.now()) {
      toast.error("A dose can't be logged in the future.");
      return;
    }
    const edited = dose.trim();
    submitLog({
      item: picked,
      person: personName,
      body: {
        taken_at: takenAt,
        taken_on: quickDoseDay(picked, takenAt, whenEdited ? date : todayIso()),
        // Only a CHANGED dose is sent: no `dose` means "the regimen's standard dose".
        ...(edited && edited !== standardDose(picked) ? { dose: edited } : {}),
      },
    });
  };

  // One tab stop for the whole list, arrow keys move the pick — the radiogroup contract
  // (same behaviour as `OptionRadioGroup`, whose options can only be plain strings).
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const selectedIndex = rows.findIndex((s) => s.id === pickedId);
  const tabStop = selectedIndex === -1 ? 0 : selectedIndex;
  const moveTo = (index: number) => {
    const i = (index + rows.length) % rows.length;
    pick(rows[i]);
    refs.current[i]?.focus();
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    const from = selectedIndex;
    const keys: Record<string, () => void> = {
      ArrowDown: () => moveTo(from + 1),
      ArrowRight: () => moveTo(from + 1),
      ArrowUp: () => moveTo(from === -1 ? rows.length - 1 : from - 1),
      ArrowLeft: () => moveTo(from === -1 ? rows.length - 1 : from - 1),
      Home: () => moveTo(0),
      End: () => moveTo(rows.length - 1),
    };
    if (keys[e.key]) {
      e.preventDefault();
      keys[e.key]();
    }
  };

  const row = (s: Supplement) => {
    const i = rows.indexOf(s);
    const selected = s.id === pickedId;
    const schedule = scheduleOf(s, day);
    const detail = [
      standardDose(s),
      // "As needed" is already the status — don't say it twice.
      schedule.pattern === "as_needed" ? "" : describeSchedule(schedule, formatClock),
    ].filter(Boolean);
    return (
      <button
        key={s.id}
        ref={(el) => {
          refs.current[i] = el;
        }}
        type="button"
        role="radio"
        aria-checked={selected}
        tabIndex={i === tabStop ? 0 : -1}
        onClick={() => pick(s)}
        onKeyDown={onKeyDown}
        className={cn(
          "flex w-full items-start gap-2 rounded-md border px-3 py-2 text-left text-sm transition",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
          "focus-visible:ring-offset-background",
          selected ? "border-primary bg-primary/10" : "bg-card hover:bg-accent",
        )}
      >
        {selected ? (
          <Check className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
        ) : (
          <span className="size-4 shrink-0" aria-hidden />
        )}
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span className="truncate font-medium">{s.name}</span>
            {s.exclude_from_processing && <Badge variant="outline">Kept private</Badge>}
            <span className="shrink-0 text-xs text-muted-foreground">{todayStatus(s, day)}</span>
          </span>
          {detail.length > 0 && (
            <span className="block text-xs text-muted-foreground">{detail.join(" · ")}</span>
          )}
        </span>
      </button>
    );
  };

  const heading = "px-1 pt-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground";

  return (
    <>
    <Dialog open={open} onOpenChange={value => { if (value) onOpenChange(true); else requestClose(); }}>
      <DialogContent onCloseAutoFocus={event => { if (handingOff.current) event.preventDefault(); }}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>Log a dose</DialogTitle>
            <DialogDescription>Record a dose of something you already track.</DialogDescription>
          </DialogHeader>
          <fieldset disabled={log.editsLocked} aria-describedby={logErrorId} className="mt-4 space-y-4">
            <MemberSelect id="qd-member" members={members} value={memberId} onChange={changePerson} />
            <DeceasedNotice person={members.find((m) => m.id === memberId)} />

            <PrivateOmittedLine resources={["supplements"]} memberId={memberId} familyId={familyId} />
            {list.isPending ? (
              <div className="flex justify-center py-6">
                <Spinner />
              </div>
            ) : list.isError ? (
              <LoadError
                variant="inline"
                title="Couldn't load what's tracked."
                onRetry={() => list.refetch()}
                retrying={list.isFetching}
              />
            ) : rows.length === 0 ? (
              // Private ones may be tracked, so an empty list doesn't say that nothing is.
              !leftOut && <EmptyState icon={<Pill />} title={`Nothing tracked for ${personName} yet`} />
            ) : (
              <div role="radiogroup" aria-label="Medications and supplements" className="grid gap-1.5">
                {meds.length > 0 && <h3 className={heading}>Medications</h3>}
                {meds.map(row)}
                {supps.length > 0 && <h3 className={heading}>Supplements</h3>}
                {supps.map(row)}
              </div>
            )}

            {picked && (
              <>
                <Field label="Dose" htmlFor="qd-dose">
                  <Input id="qd-dose" value={dose} onChange={(e) => setDose(e.target.value)} />
                </Field>
                <Field label="When" htmlFor="qd-date">
                  <div className="grid grid-cols-2 gap-3">
                    <Input
                      id="qd-date"
                      type="date"
                      aria-label="When (date)"
                      max={day}
                      value={date}
                      onChange={(e) => {
                        setDate(e.target.value);
                        setWhenEdited(true);
                      }}
                    />
                    <Input
                      id="qd-time"
                      type="time"
                      aria-label="When (time)"
                      value={time}
                      onChange={(e) => {
                        setTime(e.target.value);
                        setWhenEdited(true);
                      }}
                    />
                  </div>
                </Field>
              </>
            )}

            {(canAddMedication || canAddSupplement) && (
              <p className="flex flex-wrap items-center gap-x-2 text-sm">
                {canAddMedication && (
                  <Button
                    type="button"
                    variant="link"
                    className="h-auto p-0"
                    onClick={() => addNew("medications")}
                  >
                    Add a new medication
                  </Button>
                )}
                {canAddMedication && canAddSupplement && (
                  <span aria-hidden className="text-muted-foreground">
                    ·
                  </span>
                )}
                {canAddSupplement && (
                  <Button
                    type="button"
                    variant="link"
                    className="h-auto p-0"
                    onClick={() => addNew("supplements")}
                  >
                    Add a new supplement
                  </Button>
                )}
              </p>
            )}

            <Button type="submit" className="w-full" disabled={!canLog || log.editsLocked}>
              {log.busy && <Spinner decorative className="size-4 text-primary-foreground" />}
              Log dose
            </Button>
          </fieldset>
          <FormWriteError id={logErrorId} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => onOpenChange(false)} />
    </>
  );
}
