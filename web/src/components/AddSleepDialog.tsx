import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { parseNumber, formatDecimalInput } from "@/lib/utils";
import { DeceasedNotice } from "@/components/DeceasedNotice";
import { DecimalInput } from "@/components/DecimalInput";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Moon } from "lucide-react";
import { type ReactNode, useId, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Input, Textarea } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { Segmented } from "@/components/ui/section";
import { MemberSelect } from "@/components/MemberSelect";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { fmtDuration } from "@/lib/sleep";
import type { Member, SleepEntry } from "@/lib/types";
import {
  cn,
  today as todayIso,
  zonedHhmm,
  zonedIso,
  zonedOffsetMinutes,
} from "@/lib/utils";

/** 1–5 with the word each number means, so the scale is announced, not just counted. */
const QUALITY: { value: number; word: string }[] = [
  { value: 1, word: "poor" },
  { value: 2, word: "fair" },
  { value: 3, word: "okay" },
  { value: 4, word: "good" },
  { value: 5, word: "great" },
];

/** Nights outside this band get a soft "is that right?" — never a block. Sleep is genuinely
 *  variable (a new parent, a night shift, flu), so the user always gets the last word. */
const IMPLAUSIBLE_SHORT_MIN = 3 * 60;
const IMPLAUSIBLE_LONG_MIN = 14 * 60;

type Mode = "times" | "duration";

/**
 * Log or edit a night's sleep — bedtime/wake (or just a total), perceived quality,
 * awakenings, nocturia, and a short note.
 *
 * Pass `entry` to edit that night in place instead of creating one. Bedtime is taken as the
 * previous evening when it's later in the clock than the wake time.
 */
export function AddSleepDialog({
  familyId,
  memberId,
  memberName,
  members,
  entry,
  trigger,
  open: openProp,
  onOpenChange,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  /** Optional list of local members — when passed from Quick Add, lets the caregiver switch person. */
  members?: Member[];
  /** When given, the dialog edits this night (PATCH) rather than logging a new one. */
  entry?: SleepEntry;
  trigger?: ReactNode;
  // Controlled-open (e.g. opened by a "log sleep" reminder intent). When provided, the
  // default trigger button is hidden unless an explicit `trigger` is passed.
  open?: boolean;
  onOpenChange?: (o: boolean) => void;
}) {
  const qc = useQueryClient();
  const isEdit = !!entry;
  const controlled = openProp !== undefined;
  const [openState, setOpenState] = useState(false);
  const open = openProp ?? openState;
  const [subjectId, setSubjectId] = useState(memberId);
  const subject = members?.find((m) => m.id === subjectId);
  const activeMemberId = isEdit ? memberId : (subject?.id ?? memberId);
  const activeMemberName = isEdit ? memberName : (subject?.display_name ?? memberName);
  const setOpen = (o: boolean) => {
    setOpenState(o);
    // An unconfirmed night stays with its person, so reopening still offers its Retry.
    if (!o && !write.snapshot) setSubjectId(memberId);
    if (!o) typed.current = null;
    onOpenChange?.(o);
  };

  const roundedDuration = entry?.duration_min != null ? Math.round(entry.duration_min) : null;
  const initial = () => ({
    night: entry?.night_of ?? todayIso(),
    // A stored night has instants; show them as the clock times they were entered as.
    bedtime: entry ? zonedHhmm(entry.sleep_start) || "23:00" : "23:00",
    wake: entry ? zonedHhmm(entry.sleep_end) || "07:00" : "07:00",
    mode: (entry && !entry.sleep_start ? "duration" : "times") as Mode,
    durH: roundedDuration != null ? formatDecimalInput(Math.floor(roundedDuration / 60)) : "7",
    durM: roundedDuration != null ? formatDecimalInput(roundedDuration % 60) : "30",
    quality: entry?.quality ?? null,
    latency: entry?.latency_min != null ? formatDecimalInput(entry.latency_min) : "",
    awakenings: entry?.awakenings != null ? String(entry.awakenings) : "0",
    nocturia: entry?.nocturia != null ? String(entry.nocturia) : "0",
    journal: entry?.journal ?? "",
  });

  const [form, setForm] = useState(initial);
  const [modeChanged, setModeChanged] = useState(false);
  const set = <K extends keyof ReturnType<typeof initial>>(
    key: K,
    v: ReturnType<typeof initial>[K],
  ) => setForm((f) => ({ ...f, [key]: v }));

  // Re-seed when the dialog is opened for a different night (the row-level edit buttons all
  // mount their own dialog, but a re-open must not show the previous night's values).
  useEffect(() => {
    // A retained, unresolved create keeps its frozen night; anything else opens fresh.
    if (open && !write.snapshot) { setForm(initial()); setModeChanged(false); mutation.reset(); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, entry?.id]);

  const { night, bedtime, wake, mode, durH, durM, quality, latency, awakenings, nocturia, journal } =
    form;

  // TWIN: Android SleepScreen.kt SleepEntryDialog / iOS SleepScreen.swift AddSleepDialog.
  const totalFromParts = useMemo(() => {
    const h = durH.trim() ? parseNumber(durH) : 0;
    const m = durM.trim() ? parseNumber(durM) : 0;
    if (h == null || m == null || h < 0 || h > 24 || m < 0 || m > 59) return null;
    // Rounded display prefills must not shorten an unchanged stored night (or its latency).
    const unchanged = roundedDuration != null && durH === formatDecimalInput(Math.floor(roundedDuration / 60)) && durM === formatDecimalInput(roundedDuration % 60);
    const total = unchanged ? entry!.duration_min! : h * 60 + m;
    return total > 0 ? total : null;
  }, [durH, durM, roundedDuration, entry?.duration_min]);

  // Bedtime belongs to the previous evening when it's a later clock time than wake
  // (23:00 > 07:00 → the night before). Strictly later: an identical pair is a typo, not a
  // 24-hour night — which is exactly what the old `>=` silently produced.
  const startDate = bedtime > wake ? prevDay(night) : night;

  const timedMinutes = useMemo(() => {
    if (mode !== "times" || !bedtime || !wake) return null;
    const s = Date.parse(zonedIso(startDate, bedtime));
    const e = Date.parse(zonedIso(night, wake));
    if (Number.isNaN(s) || Number.isNaN(e) || e <= s) return null;
    return (e - s) / 60000;
  }, [mode, bedtime, wake, startDate, night]);

  const latencyValue = parseNumber(latency);
  const durationMin = mode === "times" ? timedMinutes : totalFromParts;

  /** A blocking problem, or null. Shown inline; the server enforces the same rules. */
  const problem = useMemo(() => {
    if (mode === "duration") {
      if (totalFromParts == null) return "How long did you sleep?";
      if (totalFromParts > 1440) return "A night can't be longer than 24 hours.";
    } else {
      if (bedtime === wake) return "Bedtime and wake time are the same.";
      if (timedMinutes == null) return "Wake time must be after bedtime.";
      if (timedMinutes > 1440) return "A night can't be longer than 24 hours.";
    }
    if (latency.trim() && (latencyValue == null || latencyValue < 0 || latencyValue > 1440)) return "Enter a time from 0 to 1440 minutes.";
    // The night is wake − bed in times mode and the entered total in duration mode.
    // TWIN: ui/SleepScreen.kt ↔ Screens/SleepScreen.swift; server resolve_duration.
    if (latencyValue != null && durationMin != null && latencyValue > durationMin) {
      return "Time to fall asleep can't be longer than the night itself.";
    }
    return null;
  }, [mode, totalFromParts, bedtime, wake, timedMinutes, latency, latencyValue, durationMin]);

  /** A non-blocking "is that right?" for a night that's possible but unusual. */
  const warning = useMemo(() => {
    if (problem || durationMin == null) return null;
    if (durationMin >= IMPLAUSIBLE_LONG_MIN) {
      return `That's ${fmtDuration(durationMin)} — is the wake time right?`;
    }
    if (durationMin < IMPLAUSIBLE_SHORT_MIN) {
      return `That's only ${fmtDuration(durationMin)} — is that right?`;
    }
    return null;
  }, [problem, durationMin]);

  // An edit that changed neither the mode nor the displayed duration keeps the stored total.
  const preserveTotal = isEdit && !modeChanged && mode === initial().mode &&
    (mode === "times" || (durH === initial().durH && durM === initial().durM));
  const buildBody = () => {
      const total = preserveTotal ? {} : mode === "times"
        ? { duration_min: null, duration_basis: "unknown" as const }
        : { duration_min: totalFromParts, duration_basis: "reported" as const };
      const times =
        mode === "times"
          ? {
              sleep_start: zonedIso(startDate, bedtime),
              sleep_end: zonedIso(night, wake),
              // Which offset the clock times were entered in, so they read back as typed
              // even after the account moves timezone.
              tz_offset_min: zonedOffsetMinutes(night, wake),
            }
          : { sleep_start: null, sleep_end: null, tz_offset_min: null };
      return {
        night_of: night,
        ...times,
        ...total,
        quality,
        latency_min: latencyValue,
        awakenings: awakenings ? Number(awakenings) : null,
        nocturia: nocturia ? Number(nocturia) : null,
        journal: journal.trim() || null,
      };
  };
  const errorId = useId();
  const write = useFormWrite<Parameters<typeof api.createSleep>[1], Awaited<ReturnType<typeof api.createSleep>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: activeMemberId, endpoint: "sleep-entries" },
    send: async ({ owner, body, key }) => {
      try {
        return { outcome: "confirmed", result: await api.createSleep(owner.familyId, body, { idempotencyKey: key }) };
      } catch (err) {
        if (err instanceof ApiError && err.status === 409 && !err.message.includes("sleep_data_unreadable")) {
          // One night per person: point at the night that already exists rather than quietly
          // making a second row (TWIN: Android SleepScreen / iOS dispatchNight 409 hand-off).
          toast.error("You've already logged this night — edit that night instead.");
        }
        throw err;
      }
    },
    // The server's own reason for a refused night ("Time asleep can't be longer…").
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? err.message : null,
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["sleep", familyId, activeMemberId] });
      toast.success("Sleep logged"); setOpen(false); setSubjectId(memberId); setForm(initial()); setModeChanged(false);
    },
  });
  // An unconfirmed night waits with its person (useFormWrite parks it); its fields wait here.
  const unconfirmed = useRef(new Map<string, ReturnType<typeof initial>>());
  // What was typed for the person on screen when the leave question showed another one's night.
  const typed = useRef<{ id: string; form: ReturnType<typeof initial> } | null>(null);
  const pickSubject = (id: string) => {
    if (write.snapshot) {
      unconfirmed.current.set(activeMemberId, form);
      setForm(initial());
    }
    let waiting = unconfirmed.current.get(id);
    if (typed.current?.id === id) {
      waiting ??= typed.current.form;
      typed.current = null;
    }
    if (waiting) setForm(waiting);
    unconfirmed.current.delete(id);
    setSubjectId(id);
  };
  const waitingWrites = [...unconfirmed.current.keys()].filter((id) => write.waitsUnconfirmed({ subjectId: id }))
    .map((id) => ({ busy: false, unconfirmed: true, reveal: () => { typed.current = { id: activeMemberId, form }; pickSubject(id); } }));
  const mutation = useMutation({
    mutationFn: () => {
      const body = buildBody();
      // PATCH only fields the patient edited. Rebuilding an untouched clock loses seconds
      // (and can change a DST instant); displayed duration parts may also be rounded.
      const baseline = initial();
      const changed = new Set<string>();
      for (const [field, key] of [
        ["night", "night_of"], ["quality", "quality"], ["latency", "latency_min"],
        ["awakenings", "awakenings"], ["nocturia", "nocturia"], ["journal", "journal"],
      ] as const) if (form[field] !== baseline[field]) changed.add(key);
      if (!preserveTotal) { changed.add("duration_min"); changed.add("duration_basis"); }
      if (modeChanged) {
        for (const key of ["sleep_start", "sleep_end", "tz_offset_min"]) changed.add(key);
      } else if (mode === "times") {
        const oldStartDate = baseline.bedtime > baseline.wake ? prevDay(baseline.night) : baseline.night;
        if (bedtime !== baseline.bedtime || startDate !== oldStartDate) changed.add("sleep_start");
        if (wake !== baseline.wake || night !== baseline.night) {
          changed.add("sleep_end"); changed.add("tz_offset_min");
        }
      }
      return api.updateSleep(familyId, entry!.id, Object.fromEntries(Object.entries(body).filter(([key]) => changed.has(key))));
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["sleep", familyId, activeMemberId] });
      toast.success(isEdit ? "Night updated" : "Sleep logged");
      setOpen(false);
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409 && !err.message.includes("sleep_data_unreadable")) {
        // One night per person: point at the night that already exists rather than
        // quietly making a second row nobody asked for.
        toast.error("You've already logged this night — edit that night instead.");
        return;
      }
      toast.error(err instanceof ApiError ? err.message : "Could not save.");
    },
  });

  return (
    <GuardedDialog open={open} onOpenChange={setOpen} writes={[write, ...waitingWrites]}>
      {(!controlled || trigger) && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button size="sm">
              <Moon /> Log sleep
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (problem || write.busy) return;
            if (isEdit) mutation.mutate();
            else { const body = { member_id: activeMemberId, ...buildBody() }; write.correct(body); void write.submit(body); }
          }}
        >
          <DialogHeader>
            <DialogTitle>{isEdit ? "Edit this night" : "How did you sleep?"}</DialogTitle>
            <DialogDescription>
              For {activeMemberName}. Times and notes are encrypted.
            </DialogDescription>
          </DialogHeader>
          {mutation.error && <p role="alert" className="text-sm text-destructive">{mutation.error.message}</p>}
          <div className="mt-4 space-y-4">
          {/* Outside the locked fields: one person's unconfirmed night never blocks another's. */}
          {members && members.length > 1 && !isEdit && (
            <fieldset disabled={write.busy}>
              <MemberSelect id="sl-member" members={members} value={activeMemberId} onChange={pickSubject} />
            </fieldset>
          )}
          <fieldset disabled={mutation.isPending || write.editsLocked} aria-describedby={errorId} className="space-y-4">
            {!isEdit && <DeceasedNotice person={subject} />}
            <Field label="Night of (the morning you woke up)" htmlFor="sl-night">
              <Input
                id="sl-night"
                type="date"
                max={todayIso()}
                value={night}
                onChange={(e) => set("night", e.target.value)}
              />
            </Field>

            <Segmented
              size="sm"
              options={[
                { value: "times", label: "Bed & wake time" },
                { value: "duration", label: "Just how long" },
              ]}
              value={mode}
              onChange={(m) => { setModeChanged(true); set("mode", m as Mode); }}
            />

            {mode === "times" ? (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Bedtime" htmlFor="sl-bed">
                  <Input
                    id="sl-bed"
                    type="time"
                    value={bedtime}
                    onChange={(e) => set("bedtime", e.target.value)}
                  />
                </Field>
                <Field label="Wake time" htmlFor="sl-wake">
                  <Input
                    id="sl-wake"
                    type="time"
                    value={wake}
                    onChange={(e) => set("wake", e.target.value)}
                  />
                </Field>
              </div>
            ) : (
              /* The API always accepted a bare duration; no client could send one, so
                 "I slept about seven hours" meant inventing clock times you don't
                 remember — which then corrupted the schedule and consistency stats. */
              <div className="grid grid-cols-2 gap-3">
                <DecimalInput label="Hours" id="sl-dur-h" value={durH} onChange={(raw) => set("durH", raw)} error={durH.trim() && (parseNumber(durH) == null || parseNumber(durH)! < 0 || parseNumber(durH)! > 24) ? "Enter a number from 0 to 24." : undefined} />
                <DecimalInput label="Minutes" id="sl-dur-m" value={durM} onChange={(raw) => set("durM", raw)} error={durM.trim() && (parseNumber(durM) == null || parseNumber(durM)! < 0 || parseNumber(durM)! > 59) ? "Enter a number from 0 to 59." : undefined} />
              </div>
            )}

            {/* What those two fields actually add up to. Without it a 24-hour night looked
                exactly like a normal one until it was already saved and charted. */}
            <div aria-live="polite" className="min-h-5 text-sm">
              {problem ? (
                <span className="font-medium text-destructive">{problem}</span>
              ) : (
                <span className="text-muted-foreground">
                  That's <span className="font-medium text-foreground">{fmtDuration(durationMin)}</span>
                  {warning && <span className="text-ochre"> · {warning}</span>}
                </span>
              )}
            </div>

            <QualityPicker value={quality} onChange={(q) => set("quality", q)} />

            <DecimalInput label="Time to fall asleep" id="sl-latency" value={latency} onChange={(raw) => set("latency", raw)} error={latency.trim() && (parseNumber(latency) == null || parseNumber(latency)! < 0 || parseNumber(latency)! > 1440) ? "Enter a number from 0 to 1440." : undefined} />
            <div className="grid grid-cols-2 gap-3">
              <Field label="Times you woke" htmlFor="sl-wakes" hint="Awakenings you remember.">
                <Input
                  id="sl-wakes"
                  type="number"
                  min={0}
                  value={awakenings}
                  onChange={(e) => set("awakenings", e.target.value)}
                />
              </Field>
              {/* "Nocturia" is the clinical word; the plain phrasing leads and the term
                  follows, per the progressive-disclosure principle. */}
              <Field label="Times up to pee" htmlFor="sl-noct" hint="Nocturia.">
                <Input
                  id="sl-noct"
                  type="number"
                  min={0}
                  value={nocturia}
                  onChange={(e) => set("nocturia", e.target.value)}
                />
              </Field>
            </div>
            {/* "Notes", not "Journal" — Journal is a whole other feature in the same sidebar. */}
            <Field label="Notes" htmlFor="sl-journal" hint="Anything notable about the night.">
              <Textarea
                id="sl-journal"
                maxLength={10_000}
                value={journal}
                onChange={(e) => set("journal", e.target.value)}
              />
            </Field>
          </fieldset>
          <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
            <div className="flex gap-2">
              <DialogClose asChild>
                <Button type="button" variant="outline" className="flex-1">
                  Cancel
                </Button>
              </DialogClose>
              <Button type="submit" className="flex-1" disabled={mutation.isPending || write.editsLocked || !!problem}>
                {(mutation.isPending || write.busy) && <Spinner className="size-4 text-primary-foreground" />}
                {isEdit ? "Save changes" : "Save"}
              </Button>
            </div>
          </div>
        </form>
      </DialogContent>
    </GuardedDialog>
  );
}

/**
 * The 1–5 perceived-quality scale as a real radio group: one tab stop, arrow keys to move,
 * and every option announced with the word it means. It used to be five bare `aria-pressed`
 * buttons whose only content was a digit, under a plain `<p>Quality</p>` that was associated
 * with nothing — so a screen reader read "1, button, not pressed" five times over.
 */
function QualityPicker({
  value,
  onChange,
}: {
  value: number | null;
  onChange: (q: number | null) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const focusIndex = value ? QUALITY.findIndex((q) => q.value === value) : 0;

  const onKeyDown = (e: React.KeyboardEvent, i: number) => {
    const delta = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!delta) return;
    e.preventDefault();
    const next = (i + delta + QUALITY.length) % QUALITY.length;
    onChange(QUALITY[next].value);
    refs.current[next]?.focus();
  };

  return (
    <div>
      <p className="mb-1.5 text-sm font-medium" id="sl-quality-label">
        Quality
      </p>
      <div role="radiogroup" aria-labelledby="sl-quality-label" className="flex gap-1.5">
        {QUALITY.map((q, i) => (
          <button
            key={q.value}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="radio"
            aria-checked={value === q.value}
            aria-label={`${q.value} — ${q.word}`}
            tabIndex={i === focusIndex ? 0 : -1}
            onKeyDown={(e) => onKeyDown(e, i)}
            onClick={() => onChange(value === q.value ? null : q.value)}
            className={cn(
              "size-9 rounded-full border text-sm transition-colors",
              value === q.value
                ? "border-primary bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted",
            )}
          >
            {q.value}
          </button>
        ))}
        <span className="self-center pl-1 text-xs text-muted-foreground">1 poor · 5 great</span>
      </div>
    </div>
  );
}

function prevDay(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() - 1);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
