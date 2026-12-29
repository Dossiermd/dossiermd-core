import type { Schemas } from "@/lib/schema";
import { useFormWrite, type FormWriteHandle } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { browserSession } from "@/lib/browserSession";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardList } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { QuestionnaireAttribution } from "@/components/QuestionnaireAttribution";
import { AssessmentFlagCallout } from "@/components/AssessmentRisk";
import { PollReadError } from "@/components/PollReadError";
import { QuestionnairePicker } from "@/components/QuestionnairePicker";
import { Button } from "@/components/ui/button";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { OptionRadioGroup } from "@/components/ui/option-radio-group";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { clearDraft, loadDraft, saveDraft } from "@/lib/assessmentDraft";
import {
  allAnswered,
  bandForScore,
  canStartQuestionnaire,
  firedFlags,
  previewScore,
  severityBadgeClass,
  severityWithFlags,
} from "@/lib/questionnaires";
import { readState, sectionReadError } from "@/lib/readState";
import type { QuestionnaireDef } from "@/lib/types";
import { cn, today } from "@/lib/utils";

// Cadences offered after finishing a questionnaire, to track changes over time. A chosen
// cadence creates a recurring `assessment` reminder (event) that nudges a re-take. Exported so
// the standalone AssessmentReminderDialog (the Assessments-page "Reminders" button) reuses the
// exact same cadence set + event shape — one definition.
export type RetakeCadence = {
  label: string;
  interval: number;
  unit: "month" | "year";
  months: number;
};
export const RETAKE_CADENCES: RetakeCadence[] = [
  { label: "Every month", interval: 1, unit: "month", months: 1 },
  { label: "Every 3 months", interval: 3, unit: "month", months: 3 },
  { label: "Every 6 months", interval: 6, unit: "month", months: 6 },
  { label: "Every year", interval: 1, unit: "year", months: 12 },
];

/** Add `months` calendar months to an ISO date (YYYY-MM-DD), staying timezone-safe. */
export function addMonthsIso(iso: string, months: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const base = new Date(y, m - 1 + months, d);
  const mm = String(base.getMonth() + 1).padStart(2, "0");
  const dd = String(base.getDate()).padStart(2, "0");
  return `${base.getFullYear()}-${mm}-${dd}`;
}

/**
 * The interactive "Take a questionnaire" flow. Renders the *actual* instrument —
 * each question + its options — from the Tier-0 catalog, computes a live preview
 * score/band as the user answers, and POSTs the raw answers. The server validates
 * and computes the authoritative score (see app/api/assessments.py).
 *
 * `defaultKey` pre-selects an instrument (e.g. from a person-page card); omit it to
 * let the user choose from the catalog.
 *
 * Three things here are essential beyond "render a form"
 *:
 *  - the live preview shows fired item flags and crisis resources, and the
 *    badge takes the ESCALATED severity — so a PHQ-9 scoring 3/27 with item 9 endorsed can
 *    never render a green "Minimal depression" chip;
 *  - dismissing with answers in hand asks first, and a draft survives in
 *    sessionStorage so a stray Escape doesn't destroy fifteen items of work;
 *  - on a phone this is a full-screen sheet with a progress count and a sticky
 *    footer, not a 570px modal showing two of nine questions.
 */
export function TakeAssessmentDialog({
  familyId,
  memberId,
  memberName,
  defaultKey,
  trigger,
  open: openProp,
  onOpenChange,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  defaultKey?: string;
  trigger?: React.ReactNode;
  // Controlled mode (e.g. auto-opened from a re-take notification deep-link). When omitted,
  // the dialog manages its own open state behind the trigger.
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [openState, setOpenState] = useState(false);
  const controlled = openProp !== undefined;
  const open = controlled ? openProp : openState;
  const setOpen = (o: boolean) => (controlled ? onOpenChange?.(o) : setOpenState(o));
  // How much unsaved work the body is holding, so Escape / backdrop / X can ask first
  // instead of silently destroying it. A REF, not state: the wrapper only needs to read it
  // at the moment of a dismissal, and making it state would re-render the wrapper (and so
  // the body) on every keystroke.
  const dirtyRef = useRef<{ answered: number; total: number } | null>(null);
  const savingRef = useRef(false);
  const attemptRef = useRef(false);
  const unconfirmedRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [scheduling, setScheduling] = useState<QuestionnaireDef | null>(null);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const ownerScope = `${epoch}|${user?.id ?? ""}|${familyId}|${memberId}`;
  const currentOwner = useRef(ownerScope);
  currentOwner.current = ownerScope;
  const lifecycle = useRef(0);
  const [generation, setGeneration] = useState(0);
  const capturedLifecycle = lifecycle.current;
  const isCurrent = () => currentOwner.current === ownerScope && lifecycle.current === capturedLifecycle;
  // TWIN: Android PersistedRetakeDialog / iOS ScheduleRetakeDialog. Keep the reminder
  // attempt and instrument above conditional content; hiding must not forget a lost save.
  const schedule = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["events"] });
      qc.invalidateQueries({ queryKey: ["notifications"] });
      toast.success("Re-take reminder scheduled");
      setOpen(false);
    },
  });
  useEffect(() => { if (!open && !schedule.snapshot) setScheduling(null); }, [open, schedule.snapshot]);
  useEffect(() => { setScheduling(null); setConfirmLeave(false); setSaving(false); }, [ownerScope]);
  useEffect(() => {
    const clear = () => {
      lifecycle.current++;
      setGeneration((n) => n + 1);
      setScheduling(null); setConfirmLeave(false); setSaving(false);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  const [confirmDiscard, setConfirmDiscard] = useState<{ answered: number; total: number } | null>(
    null,
  );

  // TWIN: Android/iOS TakeAssessmentDialog apply the current launcher selection only on a fresh opening.
  const wasOpen = useRef(open);
  useEffect(() => {
    if (open && !wasOpen.current && !attemptRef.current && !schedule.snapshot) setGeneration((n) => n + 1);
    wasOpen.current = open;
  }, [open, schedule.snapshot]);
  const requestClose = () => {
    if (savingRef.current || schedule.busy) return;
    if (schedule.unconfirmed || unconfirmedRef.current) { setConfirmLeave(true); return; }
    // Refused: the answers stay for the next open.
    if (schedule.snapshot || attemptRef.current) { setOpen(false); return; }
    const dirty = dirtyRef.current;
    if (dirty) setConfirmDiscard(dirty);
    else { setScheduling(null); setOpen(false); }
  };

  return (
    <>
      <Dialog open={open} onOpenChange={(o) => (o ? setOpen(true) : requestClose())}>
        {!controlled && (
          <DialogTrigger asChild>
            {trigger ?? (
              <Button variant="outline" size="sm">
                <ClipboardList /> Take questionnaire
              </Button>
            )}
          </DialogTrigger>
        )}
            <TakeAssessmentBody
              key={`${ownerScope}|${generation}`}
              attemptRef={attemptRef}
              unconfirmedRef={unconfirmedRef}
              renderContent={(content) => open ? <DialogContent
                hideClose={saving || schedule.busy}
                className="flex max-h-[85dvh] flex-col gap-0 overflow-hidden p-0 max-sm:h-dvh max-sm:max-h-dvh max-sm:w-full max-sm:max-w-none max-sm:rounded-none sm:max-w-xl"
              >{content}</DialogContent> : null}
              familyId={familyId}
              memberId={memberId}
              memberName={memberName}
              defaultKey={defaultKey}
              onDone={requestClose}
              scheduling={scheduling}
              onSchedule={(def) => {
                if (!isCurrent() || schedule.snapshot) return;
                schedule.clear(); setScheduling(def);
              }}
              isCurrent={isCurrent}
              schedule={schedule}
              dirtyRef={dirtyRef}
              savingRef={savingRef}
              onSavingChange={setSaving}
            />
      </Dialog>

      <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />

      <ConfirmDialog
        open={confirmDiscard !== null}
        onOpenChange={(o) => !o && setConfirmDiscard(null)}
        title="Discard your answers?"
        description={
          confirmDiscard
            ? `You've answered ${confirmDiscard.answered} of ${confirmDiscard.total} questions. They won't be saved.`
            : undefined
        }
        confirmLabel="Discard"
        cancelLabel="Keep answering"
        destructive
        onConfirm={() => {
          setConfirmDiscard(null);
          dirtyRef.current = null;
          setOpen(false);
        }}
      />
    </>
  );
}

function TakeAssessmentBody({
  familyId,
  memberId,
  memberName,
  defaultKey,
  onDone,
  dirtyRef,
  savingRef,
  onSavingChange,
  scheduling,
  onSchedule,
  schedule,
  isCurrent,
  attemptRef,
  unconfirmedRef,
  renderContent,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  defaultKey?: string;
  onDone: () => void;
  /** Written by the body, read by the wrapper when a dismissal is attempted. */
  dirtyRef: React.MutableRefObject<{ answered: number; total: number } | null>;
  savingRef: React.MutableRefObject<boolean>;
  onSavingChange: (saving: boolean) => void;
  scheduling: QuestionnaireDef | null;
  onSchedule: (def: QuestionnaireDef) => void;
  schedule: FormWriteHandle<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>;
  isCurrent: () => boolean;
  attemptRef: React.MutableRefObject<boolean>;
  unconfirmedRef: React.MutableRefObject<boolean>;
  renderContent: (content: React.ReactNode) => React.ReactNode;
}) {
  const qc = useQueryClient();
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId),
    enabled: !!familyId,
    staleTime: Infinity,
  });
  const catalogRead = readState(catalog);

  const defs = catalog.data?.questionnaires ?? [];
  const crisis = catalog.data?.crisis_resources;
  const [key, setKey] = useState<string>(defaultKey ?? "");
  const [attemptDef, setAttemptDef] = useState<QuestionnaireDef | null>(null);
  const def: QuestionnaireDef | undefined = useMemo(
    () => attemptDef ?? scheduling ?? defs.find((d) => d.key === (key || defaultKey) && canStartQuestionnaire(d)),
    [attemptDef, scheduling, defs, key, defaultKey],
  );

  const draftOwner = useRef(browserSession.identity());
  const [answers, setAnswers] = useState<Record<string, number>>({});
  // Raw text for count questions (so out-of-range/partial typing stays visible;
  // only a valid in-range integer lands in `answers`).
  const [countRaw, setCountRaw] = useState<Record<string, string>>({});
  const [takenOn, setTakenOn] = useState<string>(today());
  const [notes, setNotes] = useState("");
  // A draft found on open, offered rather than silently applied — the user should know
  // why the form isn't empty.
  const [resumable, setResumable] = useState<ReturnType<typeof loadDraft>>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    const clear = () => { setAnswers({}); setCountRaw({}); setTakenOn(today()); setNotes(""); setResumable(null); setSaved(true); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  // Offer any draft for the instrument as soon as one is chosen.
  useEffect(() => {
    if (!def) return;
    setResumable(loadDraft(memberId, def.key, def));
  }, [def, memberId]);

  // Persist as the user answers, so a stray Escape (or a mis-swipe on a phone) costs a
  // click, not fifteen items of work.
  useEffect(() => {
    if (!def || saved) return;
    // Never write while a draft is still being OFFERED. This effect also runs on open,
    // when `answers` is empty — and an empty form clears the draft, which would erase the
    // very thing the Resume prompt is pointing at the moment the dialog appears.
    if (resumable) return;
    saveDraft(memberId, def.key, { answers, countRaw, takenOn, notes }, draftOwner.current);
  }, [def, memberId, answers, countRaw, takenOn, notes, saved, resumable]);

  // Tell the wrapper how much unsaved work a dismissal would destroy. Deps are primitives
  // plus a stable ref, so this can never feed back into a render.
  const answeredCount = Object.keys(answers).length;
  const totalQuestions = def?.questions.length ?? 0;
  useEffect(() => {
    dirtyRef.current =
      !saved && answeredCount > 0 && totalQuestions > 0
        ? { answered: answeredCount, total: totalQuestions }
        : null;
    return () => {
      dirtyRef.current = null;
    };
  }, [dirtyRef, saved, answeredCount, totalQuestions]);

  // Twins: Android PersistedAssessmentDialog and iOS TakeAssessmentDialog/CreateSubmit.
  const { user } = useAuth();
  const errorId = useId();
  const save = useFormWrite<Schemas["AssessmentCreate"], Awaited<ReturnType<typeof api.createAssessment>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "/assessments" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createAssessment(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? err.message : null,
    onAcknowledged: () => {
      if (!mounted.current || !isCurrent()) return;
      qc.invalidateQueries({ queryKey: ["assessments", familyId] });
      toast.success("Assessment saved");
      setSaved(true);
      clearDraft(memberId, def!.key);
      onSchedule(def!);
    },
  });
  attemptRef.current = save.snapshot !== null;
  unconfirmedRef.current = save.unconfirmed;
  const submit = () => {
    setAttemptDef(def ?? null);
    const body = { member_id: memberId, questionnaire_key: def!.key, taken_on: takenOn, answers, notes: notes.trim() || null };
    save.correct(body);
    void save.submit(body);
  };

  // Retry replays the launcher's frozen reminder, including after this body remounts.
  const eventBody = (c: (typeof RETAKE_CADENCES)[number]): Schemas["EventCreate"] => ({
          member_id: memberId,
          event_type: "assessment",
          questionnaire_key: def!.key,
          scheduled_for: addMonthsIso(today(), c.months),
          recurrence_interval: c.interval,
          recurrence_unit: c.unit,
          reminder_days_before: 0,
          title: `Re-take ${def!.short_name}`,
        });
  const submitEvent = (c: (typeof RETAKE_CADENCES)[number]) => { const body = eventBody(c); schedule.correct(body); void schedule.submit(body); };

  const writing = save.busy;
  useEffect(() => {
    savingRef.current = writing;
    onSavingChange(writing);
    return () => { savingRef.current = false; };
  }, [writing, savingRef, onSavingChange]);

  if (catalogRead.state === "pending") return renderContent(
    <div className="p-6">
      <DialogHeader>
        <DialogTitle>Take a questionnaire</DialogTitle>
      </DialogHeader>
      <LoadingScreen />
    </div>
  );

  const catalogRefreshError = catalogRead.state === "known" && catalog.isError ? (
    <PollReadError
      message={sectionReadError("questionnaires")}
      onRetry={() => void catalog.refetch()}
      checking={catalog.isFetching}
    />
  ) : null;

  // Instrument picker, or a recoverable first catalogue failure.
  if (catalogRead.state === "unavailable" || !def) {
    return renderContent(
      <div className="overflow-y-auto p-6">
        <DialogHeader>
          <DialogTitle>Take a questionnaire</DialogTitle>
          <DialogDescription>
            Standardised screening questionnaires for {memberName}. Choose one to begin.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4 space-y-4">
          {catalogRefreshError}
          {catalogRead.state === "unavailable" ? (
            <PollReadError
              message={sectionReadError("questionnaires")}
              onRetry={() => void catalog.refetch()}
              checking={catalog.isFetching}
            />
          ) : (
            <QuestionnairePicker
              defs={defs}
              onPick={(k) => {
                save.clear(); setAttemptDef(null);
                setKey(k);
                setAnswers({});
                setCountRaw({});
              }}
            />
          )}
        </div>
      </div>
    );
  }

  // Post-save: offer to schedule a recurring re-take so changes can be tracked over time.
  if (scheduling) {
    return renderContent(
      <div className="overflow-y-auto p-6">
        <DialogHeader>
          <DialogTitle>Track {def.short_name} over time?</DialogTitle>
          <DialogDescription>
            Get a reminder to re-take this for {memberName} on a schedule. Each re-take is charted
            against this one — overall score and per-question — so you can see changes.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4 grid gap-2" aria-describedby={schedule.error ? "assessment-reminder-error" : undefined}>
          <FormWriteError id="assessment-reminder-error" write={schedule} onRetry={schedule.retry}
            onStartNewAfterReview={schedule.startNewAfterReview} />
          {catalogRefreshError}
          {RETAKE_CADENCES.map((c) => (
            <Button
              key={c.label}
              variant="outline"
              className="justify-between"
              disabled={schedule.editsLocked}
              onClick={() => submitEvent(c)}
            >
              <span>{c.label}</span>
              <span className="text-xs text-muted-foreground">
                next {addMonthsIso(today(), c.months)}
              </span>
            </Button>
          ))}
          <Button variant="ghost" className="mt-1" disabled={schedule.busy} onClick={onDone}>
            No thanks
          </Button>
        </div>
      </div>
    );
  }

  const score = previewScore(answers);
  const band = bandForScore(def, score);
  const complete = allAnswered(def, answers);
  const flags = firedFlags(def, answers);
  // The badge takes the ESCALATED severity: an endorsed item-9 can never show green.
  const severity = severityWithFlags(band?.severity, flags);

  const applyDraft = () => {
    if (!resumable) return;
    setAnswers(resumable.answers);
    setCountRaw(resumable.countRaw);
    if (resumable.takenOn) setTakenOn(resumable.takenOn);
    setNotes(resumable.notes);
    setResumable(null);
  };

  return renderContent(
    <form
      className="flex min-h-0 flex-1 flex-col"
      aria-describedby={save.error ? errorId : undefined}
      onSubmit={(e) => {
        e.preventDefault();
        if (complete && !save.busy) submit();
      }}
    >
      {/* Header: pinned, so the instrument name and how far through you are stay visible.
          `pr-8` reserves the close button's width — the title used to wrap underneath it. */}
      <div className="shrink-0 border-b px-6 pb-3 pt-6">
        <DialogHeader>
          <DialogTitle>{def.name}</DialogTitle>
          <DialogDescription>{def.instructions}</DialogDescription>
        </DialogHeader>
        <p className="mt-2 text-xs font-medium tabular-nums text-muted-foreground">
          For {memberName} · {answeredCount} of {def.questions.length} answered
        </p>
      </div>

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-6 py-5">
        {catalogRefreshError}
        <QuestionnaireAttribution attribution={def.attribution} />
        {resumable && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-primary/30 bg-primary/5 p-3">
            <p className="text-sm">
              Resume where you left off? {Object.keys(resumable.answers).length} of{" "}
              {def.questions.length} answered.
            </p>
            <div className="flex gap-2">
              <Button type="button" size="sm" variant="outline" disabled={save.editsLocked} onClick={applyDraft}>
                Resume
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={save.editsLocked}
                onClick={() => {
                  clearDraft(memberId, def.key);
                  setResumable(null);
                }}
              >
                Start over
              </Button>
            </div>
          </div>
        )}

        {def.questions.map((q, qi) => (
          <div key={q.id}>
          {q.input === "count" ? (
            <div>
              <label htmlFor={`q-${q.id}`} className="mb-2 block text-sm font-medium">
                {qi + 1}. {q.text}
              </label>
              <div className="flex items-center gap-2">
                <Input
                  id={`q-${q.id}`}
                  type="number"
                  inputMode="numeric"
                  disabled={save.editsLocked}
                  min={q.count_min}
                  max={q.count_max}
                  className="max-w-[8rem]"
                  value={countRaw[q.id] ?? ""}
                  onChange={(e) => {
                    const raw = e.target.value;
                    setCountRaw((r) => ({ ...r, [q.id]: raw }));
                    const v = Number.parseInt(raw, 10);
                    setAnswers((a) => {
                      const next = { ...a };
                      if (Number.isInteger(v) && v >= q.count_min && v <= q.count_max) next[q.id] = v;
                      else delete next[q.id];
                      return next;
                    });
                  }}
                />
                <span className="text-xs text-muted-foreground">
                  {q.count_min}–{q.count_max}
                </span>
              </div>
            </div>
          ) : (
            <fieldset role="none" disabled={save.editsLocked} className="min-w-0">
              <p id={`q-${q.id}`} className="mb-2 text-sm font-medium">
                {qi + 1}. {q.text}
              </p>
              <OptionRadioGroup
                labelledBy={`q-${q.id}`}
                options={q.options}
                value={answers[q.id]}
                onChange={(v) => setAnswers((a) => ({ ...a, [q.id]: v }))}
              />
            </fieldset>
          )}
          {/* The warning belongs beside the answer that caused it: at the end of a long form it
              is off screen. Outside the fieldset, so saving never locks the help links. The
              live region is mounted before the callout, or screen readers don't announce it. */}
          {def.item_flags.some((f) => f.question_id === q.id) && (
            <div aria-live="polite">
              <AssessmentFlagCallout
                className="mt-3"
                flags={flags.filter((f) => f.question_id === q.id)}
                category={def.category}
                resources={crisis}
              />
            </div>
          )}
          </div>
        ))}

        {/* A severe total still brings up where to get help, where that fits, unless a crisis answer
            already shows it above. The band's advice is announced too. */}
        <div aria-live="polite" className="!mt-0">
          {!flags.some((f) => f.crisis) && (
            <AssessmentFlagCallout
              className="mt-5"
              flags={[]}
              bandSeverity={band?.severity}
              category={def.category}
              resources={crisis}
            />
          )}
          {complete && band?.advice && (
            <p className="mt-5 rounded-md border border-primary/30 bg-primary/5 p-3 text-sm text-muted-foreground">
              {band.advice}
            </p>
          )}
        </div>

        <Field label="Date" htmlFor="assessment-date">
          <Input
            id="assessment-date"
            type="date"
            disabled={save.editsLocked}
            value={takenOn}
            onChange={(e) => setTakenOn(e.target.value)}
          />
        </Field>
        <Field label="Notes (optional)" htmlFor="assessment-notes">
          <Input
            id="assessment-notes"
            disabled={save.editsLocked}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Anything to add"
          />
        </Field>

        <p className="text-[11px] text-muted-foreground">{def.disclaimer}</p>

        {/* Reference: which score bands mean what, for transparency. This is where the
            numeric weights belong — not beside each option, where they invite optimising
            the answer. */}
        <div className="border-t pt-3">
          <p className="mb-1.5 text-xs font-medium text-muted-foreground">Score bands</p>
          <div className="space-y-1">
            {def.bands.map((b) => (
              <div key={`${b.min}-${b.max}`} className="flex items-center gap-2 text-xs">
                <span
                  className={cn(
                    "rounded-full border px-2 py-0.5 font-medium tabular-nums",
                    severityBadgeClass(b.severity),
                  )}
                >
                  {b.min}–{b.max}
                </span>
                <span className="text-muted-foreground">{b.label}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <FormWriteError id={errorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
      {/* Sticky footer: the running score and the way out are always reachable, at every
          scroll position, on every viewport. */}
      <div className="shrink-0 space-y-3 border-t bg-card px-6 pb-6 pt-3">
        <div className="flex items-center justify-between gap-3">
          <span className="text-sm text-muted-foreground">
            {complete ? "Score" : "Score so far"}
            <span className="ml-1 font-semibold tabular-nums text-foreground">
              {score} / {def.max_score}
            </span>
          </span>
          {complete && band && (
            <span
              className={cn(
                "rounded-full border px-2 py-0.5 text-xs font-medium",
                severityBadgeClass(severity),
              )}
            >
              {band.label}
            </span>
          )}
        </div>
        <div className="flex gap-2">
          {!defaultKey && (
            <Button
              type="button"
              variant="ghost"
              disabled={save.editsLocked}
              onClick={() => {
                setAttemptDef(null); setKey("");
                setAnswers({});
                setCountRaw({});
                save.clear();
              }}
            >
              Back
            </Button>
          )}
          <Button type="submit" className="flex-1" disabled={!complete || save.editsLocked}>
            {save.busy && <Spinner className="size-4 text-primary-foreground" />}
            Save assessment
          </Button>
        </div>
      </div>
    </form>
  );
}
