import { measurementFetchBounds, measurementContains } from "@/lib/timeRange";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { sessionEpoch, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellPlus, ClipboardList, Pencil, Trash2, TrendingDown, TrendingUp } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { QuestionnaireAttribution } from "@/components/QuestionnaireAttribution";
import { AssessmentFlagCallout, useCrisisResources } from "@/components/AssessmentRisk";
import { AssessmentReminderDialog } from "@/components/AssessmentReminderDialog";
import { MeasurementChart } from "@/components/MeasurementChart";
import { PageHeader } from "@/components/PageHeader";
import { PollReadError } from "@/components/PollReadError";
import { TakeAssessmentDialog } from "@/components/TakeAssessmentDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { ApiError, api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { hydrationMeasuredAt } from "@/lib/nutrition";
import { assessmentFlags, audienceHint, canStartQuestionnaire, severeAdvice, severityBadgeClass } from "@/lib/questionnaires";
import { readState, sectionReadError } from "@/lib/readState";
import { useUnitRole } from "@/lib/roles";
import { CLOCK_AHEAD, dayLogSender, refusedAsFuture } from "@/lib/readingClock";
import { awaitOwnRefresh, ownWrite } from "@/lib/realtime";
import type { Assessment, Measurement, QuestionnaireDef } from "@/lib/types";
import { civilNoonIso, cn, effectiveTimeZone, formatDate, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** A tiny dependency-free sparkline of a single question's answer values over time. */
function QuestionSparkline({ values, max }: { values: number[]; max: number }) {
  const w = 64;
  const h = 16;
  const n = values.length;
  const span = max || 1;
  const pts = values
    .map((v, i) => {
      const x = n > 1 ? (i / (n - 1)) * (w - 2) + 1 : w / 2;
      const y = h - 1 - (Math.max(0, Math.min(v, max)) / span) * (h - 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} className="shrink-0 text-primary" aria-hidden>
      <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

/** Up/down arrow tinted by whether the latest step was better or worse for this instrument. */
function TrendArrow({ delta, higherIsWorse }: { delta: number; higherIsWorse: boolean }) {
  const worse = delta > 0 === higherIsWorse;
  const Icon = delta > 0 ? TrendingUp : TrendingDown;
  return (
    <Icon
      role="img"
      className={cn("size-3.5 shrink-0", worse ? "text-destructive" : "text-success")}
      aria-label={worse ? "worse than last time" : "better than last time"}
    />
  );
}

function InstrumentSection({
  familyId,
  memberId,
  memberName,
  def,
  rows,
  onRestore,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  def: QuestionnaireDef;
  rows: Assessment[];
  onRestore: (assessment: Assessment) => void;
}) {
  const formatContext = useFormatPreferences();
  const qc = useQueryClient();
  const crisis = useCrisisResources(familyId);
  // Deleting an assessment destroys Tier-1 answers that exist nowhere else, and takes a point
  // out of the very trend this page is for — so it asks first, and offers a way back when
  // the instrument can still be taken. Android
  // and iOS both confirmed already; web was the outlier.
  const [pendingDelete, setPendingDelete] = useState<Assessment | null>(null);
  // Correcting a mistyped date or adding a forgotten note used to mean delete-and-redo,
  // which destroys the answers.
  const [editing, setEditing] = useState<Assessment | null>(null);

  const del = useMutation({
    mutationFn: (a: Assessment) => api.deleteAssessment(familyId, a.id),
    onSuccess: (_res, a) => {
      qc.invalidateQueries({ queryKey: ["assessments", familyId] });
      toast.success("Assessment removed", canStartQuestionnaire(def) ? {
        action: { label: "Undo", onClick: () => onRestore(a) },
      } : {});
    },
    onError: () => toast.error("Could not remove."),
  });

  // Map scores into the shared chart (score over time). Oldest → newest for the line.
  const chart: Measurement[] = useMemo(
    () =>
      // Rows are newest-first; reversed first, so two takes of one day stay in order too.
      [...rows]
        .reverse()
        .map((a) => ({
          id: a.id,
          member_id: a.member_id,
          metric_type: "other" as const,
          custom_metric: def.short_name,
          unit: null,
          measured_at: civilNoonIso(a.taken_on),
          value: a.score,
          value2: null,
          notes: a.interpretation,
          source: "manual" as const,
          source_id: null,
          source_label: null,
        }))
        .sort((a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime()),
    [rows, def.short_name, formatContext],
  );

  const hint = audienceHint(def);
  // Rows are newest-first (API order): latest is the headline; compare to the prior
  // one for an "improving / worsening" trend that honours the scale's direction.
  const latest = rows[0];
  const prev = rows[1];
  const latestFlags = assessmentFlags(latest);
  const trend =
    latest && prev && latest.score !== prev.score
      ? {
          delta: latest.score - prev.score,
          improving: def.higher_is_worse
            ? latest.score < prev.score
            : latest.score > prev.score,
        }
      : null;

  return (
    <SectionCard>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15.5px] font-semibold leading-tight">{def.name}</p>
          <p className="mt-0.5 text-[11.5px] text-ink-3">
            {def.description}
            {hint ? ` · ${hint}` : ""}
          </p>
        </div>
        <p className="shrink-0 font-serif text-[26px] font-semibold leading-none tabular-nums">
          {latest.score}
          <span className="font-sans text-[13px] font-medium text-ink-3">/{latest.max_score}</span>
        </p>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        {latest.interpretation && (
          <span
            className={cn(
              "rounded-full border px-2.5 py-0.5 text-[11px] font-semibold",
              // `severity` arrives ESCALATED by any fired item flag, so a 3/27 PHQ-9 with
              // item 9 endorsed can never render as a calm green "Minimal depression".
              severityBadgeClass(latest.severity),
            )}
          >
            {latest.interpretation}
          </span>
        )}
        {trend && (
          <span
            className={cn(
              "inline-flex items-center gap-1 text-[11.5px] font-semibold",
              trend.improving ? "text-sage" : "text-clay",
            )}
          >
            {trend.delta < 0 ? (
              <TrendingDown className="size-3.5" aria-hidden />
            ) : (
              <TrendingUp className="size-3.5" aria-hidden />
            )}
            {trend.improving ? "improving" : "worsening"}
          </span>
        )}
        {canStartQuestionnaire(def) && (
          <div className="ml-auto">
            <WriteGate>
              <TakeAssessmentDialog
                familyId={familyId}
                memberId={memberId}
                memberName={memberName}
                defaultKey={def.key}
                trigger={
                  <Button variant="outline" size="sm">
                    Take
                  </Button>
                }
              />
            </WriteGate>
          </div>
        )}
      </div>

      {/* What the latest take flagged, and where to get help — carried through from the
          server, so it is on the record and not only in the moment of answering. */}
      <AssessmentFlagCallout
        flags={latestFlags}
        bandSeverity={latest.band_severity}
        category={def.category}
        advice={severeAdvice(def, latest.score)}
        resources={crisis}
        className="mt-3"
      />

      {chart.length >= 2 && (
        <figure className="mt-4 w-full">
          <figcaption className="mb-1 text-center text-sm text-muted-foreground">
            Score over time (0–{def.max_score}
            {def.higher_is_worse ? "; lower is better" : "; higher is better"})
          </figcaption>
          <MeasurementChart
        spokenTrend
            data={chart}
            // Assessments are sparse point-in-time events — the app's own re-take cadences
            // start at one month, so a 14-day default window can never hold more than one
            // point. Show the whole history; the preset chips still narrow it.
            defaultPreset="all"
            // The instrument's real scale, not a data-fitted axis reading "0.6 → 29.4" for a
            // 0–27 questionnaire.
            yDomain={[0, def.max_score]}
            // Which band a score sits in is the only thing that gives it meaning.
            scoreBands={def.bands}
            // Screening events, not a continuous signal: markers, no area fill.
            discrete
            refLow={null}
            refHigh={null}
            yLabel={`${def.short_name} score`}
            // The catalog already HAS the display name; the custom-metric humaniser would
            // split it on the hyphen and render "Phq 9".
            seriesLabel={def.short_name}
          />
          <ul className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-ink-3">
            {def.bands.map((b) => (
              <li key={`${b.min}-${b.max}`} className="flex items-center gap-1">
                <span
                  className={cn(
                    "rounded-full border px-1.5 font-medium tabular-nums",
                    severityBadgeClass(b.severity),
                  )}
                >
                  {b.min}–{b.max}
                </span>
                {b.label}
              </li>
            ))}
          </ul>
        </figure>
      )}

      {rows.length >= 2 && (
        <div className="mt-4">
          <Disclosure label="Per-question trend">
            <QuestionnaireAttribution attribution={def.attribution} />
            <div className="space-y-1.5">
              {def.questions.map((q, qi) => {
                // Oldest → newest values for this question across takes.
                const series = [...rows]
                  .reverse()
                  .map((a) => a.answers[q.id])
                  .filter((v): v is number => typeof v === "number");
                if (series.length < 2) return null;
                const value = series[series.length - 1];
                const delta = value - series[series.length - 2];
                const max =
                  q.input === "count"
                    ? q.count_max || Math.max(...series, 1)
                    : Math.max(...q.options.map((o) => o.value), 1);
                // An item carrying a risk rule is never quietly one row among many.
                const flagged = (def.item_flags ?? []).some(
                  (f) => f.question_id === q.id && value >= f.min_value,
                );
                return (
                  <div key={q.id} className="flex items-start gap-2">
                    <span className="w-4 shrink-0 pt-0.5 text-[11px] text-ink-3 tabular-nums">
                      {qi + 1}
                    </span>
                    {/* Wraps rather than truncating: on a 390px viewport this column is
                        ~192px, and item 9 of PHQ-9 is not a sentence to cut mid-phrase. */}
                    <span
                      className={cn(
                        "min-w-0 flex-1 text-[12px]",
                        flagged && "font-semibold text-destructive",
                      )}
                    >
                      {q.text}
                    </span>
                    <QuestionSparkline values={series} max={max} />
                    <span className="w-6 shrink-0 pt-0.5 text-right text-[12px] font-medium tabular-nums">
                      {value}
                    </span>
                    {delta !== 0 ? (
                      <TrendArrow delta={delta} higherIsWorse={def.higher_is_worse} />
                    ) : (
                      <span className="size-3.5 shrink-0" aria-hidden />
                    )}
                  </div>
                );
              })}
            </div>
          </Disclosure>
        </div>
      )}

      <div className="mt-4">
        <Disclosure label={`History (${rows.length})`}>
          <DividedList>
            {rows.map((a) => (
              <div key={a.id} className="flex items-center justify-between gap-3 py-2.5">
                <div className="flex min-w-0 items-center gap-2">
                  <span className="font-serif text-[15px] font-semibold tabular-nums">
                    {a.score}
                    <span className="font-sans text-[11px] font-normal text-ink-3">
                      /{a.max_score}
                    </span>
                  </span>
                  {a.interpretation && (
                    <span
                      className={cn(
                        "rounded-full border px-2 py-0.5 text-[11px] font-medium",
                        severityBadgeClass(a.severity),
                      )}
                    >
                      {a.interpretation}
                    </span>
                  )}
                  <span className="truncate text-[12px] text-muted-foreground">
                    {formatDate(a.taken_on)}
                    {a.notes ? ` · ${a.notes}` : ""}
                  </span>
                </div>
                <div className="flex shrink-0 items-center">
                  <WriteGate>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Edit ${def.short_name} from ${formatDate(a.taken_on)}`}
                      onClick={() => setEditing(a)}
                    >
                      <Pencil />
                    </Button>
                  </WriteGate>
                  <WriteGate>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Delete ${def.short_name} from ${formatDate(a.taken_on)}`}
                      onClick={() => setPendingDelete(a)}
                    >
                      <Trash2 />
                    </Button>
                  </WriteGate>
                </div>
              </div>
            ))}
          </DividedList>
        </Disclosure>
      </div>

      <EditAssessmentDialog
        familyId={familyId}
        shortName={def.short_name}
        canRetake={canStartQuestionnaire(def)}
        assessment={editing}
        onClose={() => setEditing(null)}
      />

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(o) => !o && setPendingDelete(null)}
        title="Delete assessment?"
        description={
          pendingDelete
            ? `This will remove the ${def.short_name} taken on ${formatDate(pendingDelete.taken_on)}.${canStartQuestionnaire(def) ? "" : ` ${def.short_name} can't be taken again right now, so this can't be restored.`}`
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => {
          if (pendingDelete) del.mutate(pendingDelete);
          setPendingDelete(null);
        }}
      />
    </SectionCard>
  );
}

/**
 * Correct a recorded take's date or note. The ANSWERS are deliberately not editable: they
 * were scored and banded at write time, so changing them would silently rewrite a clinical
 * result — a different set of answers is a different take.
 */
function EditAssessmentDialog({
  familyId,
  shortName,
  canRetake,
  assessment,
  onClose,
}: {
  familyId: string;
  shortName: string;
  canRetake: boolean;
  assessment: Assessment | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const [takenOn, setTakenOn] = useState("");
  const [notes, setNotes] = useState("");

  // Re-seed the form whenever a different row is opened.
  useEffect(() => {
    setTakenOn(assessment?.taken_on ?? "");
    setNotes(assessment?.notes ?? "");
  }, [assessment]);

  const save = useMutation({
    mutationFn: () =>
      api.updateAssessment(familyId, assessment!.id, {
        taken_on: takenOn,
        notes: notes.trim() || null,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["assessments", familyId] });
      toast.success("Assessment updated");
      onClose();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save."),
  });

  return (
    <Dialog open={assessment !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        {assessment && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
          >
            <DialogHeader>
              <DialogTitle>Edit {shortName}</DialogTitle>
              <DialogDescription>
                Change when this was taken, or add a note. The answers and score stay as
                recorded{canRetake ? " — retake the questionnaire to record different answers." : "."}
              </DialogDescription>
            </DialogHeader>
            <div className="mt-4 space-y-4">
              <p className="rounded-md border bg-muted/40 px-3 py-2 text-sm">
                Score{" "}
                <span className="font-semibold tabular-nums">
                  {assessment.score} / {assessment.max_score}
                </span>
                {assessment.interpretation && (
                  <span
                    className={cn(
                      "ml-2 rounded-full border px-2 py-0.5 text-xs font-medium",
                      severityBadgeClass(assessment.severity),
                    )}
                  >
                    {assessment.interpretation}
                  </span>
                )}
              </p>
              <Field label="Date" htmlFor="edit-assessment-date">
                <Input
                  id="edit-assessment-date"
                  type="date"
                  required
                  value={takenOn}
                  onChange={(e) => setTakenOn(e.target.value)}
                />
              </Field>
              <Field label="Notes (optional)" htmlFor="edit-assessment-notes">
                <Input
                  id="edit-assessment-notes"
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder="Anything to add"
                />
              </Field>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" onClick={onClose}>
                  Cancel
                </Button>
                <Button type="submit" disabled={!takenOn || save.isPending}>
                  {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
                  Save changes
                </Button>
              </div>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** An Undo owns its original answers even when deletion removes the last history section. */
function AssessmentRestore({ familyId, assessment, onSaved }: { familyId: string; assessment: Assessment; onSaved: () => void }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const errorId = useId();
  const write = useFormWrite<Parameters<typeof api.createAssessment>[1], Assessment>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: assessment.member_id, endpoint: "assessments" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createAssessment(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { qc.invalidateQueries({ queryKey: ["assessments", familyId] }); toast.success("Assessment restored"); onSaved(); },
  });
  const submit = () => void write.submit({ member_id: assessment.member_id, questionnaire_key: assessment.questionnaire_key,
    taken_on: assessment.taken_on, answers: assessment.answers, notes: assessment.notes,
    recorded_at: assessment.created_at });
  const latestSubmit = useRef(submit); latestSubmit.current = submit;
  useEffect(() => {
    let current = true;
    queueMicrotask(() => { if (current) latestSubmit.current(); });
    return () => { current = false; };
  }, []);
  return <div aria-describedby={errorId}>
    <FormWriteError id={errorId} nothingToCorrect write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    {write.phase === "editing" && <WriteGate><Button onClick={submit}>Restore assessment</Button></WriteGate>}
  </div>;
}

export function AssessmentsPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const canTake = canEdit && !user?.is_demo;
  const familyId = activeUnit?.id;
  const [restores, setRestores] = useState<Assessment[]>([]);
  const restoreOwner = `${sessionEpoch()}|${user?.id}|${familyId}`;
  const currentRestoreOwner = useRef(restoreOwner); currentRestoreOwner.current = restoreOwner;
  useEffect(() => { setRestores([]); }, [restoreOwner]);
  useEffect(() => {
    const clear = () => setRestores([]);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  const restore = (a: Assessment) => {
    if (currentRestoreOwner.current === restoreOwner && canTake) setRestores((rows) => rows.some((r) => r.id === a.id) ? rows : [...rows, a]);
  };

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/assessments", selfId });
  const memberName =
    members.data?.find((m) => m.id === activeMember)?.display_name ?? "this person";
  // A re-take reminder notification deep-links here with ?take=<questionnaire_key> to open
  // the take flow straight away for that instrument.
  const [searchParams, setSearchParams] = useSearchParams();
  const { memberId: pathMember } = useParams();
  const urlMember = pathMember ?? searchParams.get("member");
  const takeKey = searchParams.get("take");
  const clearTake = () => {
    const next = new URLSearchParams(searchParams);
    next.delete("take");
    setSearchParams(next, { replace: true });
  };

  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId!),
    enabled: !!familyId,
    staleTime: Infinity,
  });
  const catalogRead = readState(catalog);
  const unavailableTake = takeKey !== null && catalog.data !== undefined &&
    !catalog.data.questionnaires.some((def) => def.key === takeKey && canStartQuestionnaire(def));
  const takeHandled = useRef(false);
  useEffect(() => {
    if (takeKey === null || (canTake && !unavailableTake)) {
      takeHandled.current = false;
      return;
    }
    if (takeHandled.current) return;
    takeHandled.current = true;
    if (canTake) toast.error("This questionnaire isn't available for new assessments.");
    const next = new URLSearchParams(searchParams);
    next.delete("take");
    setSearchParams(next, { replace: true });
  }, [takeKey, canTake, unavailableTake, searchParams, setSearchParams]);
  const assessments = useQuery({
    queryKey: ["assessments", familyId, activeMember],
    queryFn: () => api.listAssessments(familyId!, { member_id: activeMember }),
    enabled: !!familyId && !!activeMember,
  });

  // Group results by instrument, in catalog order, keeping the API's newest-first order.
  const historyRead = useMemo(() => readState(assessments, (rows) => {
    const byKey = new Map<string, Assessment[]>();
    for (const a of rows) {
      const arr = byKey.get(a.questionnaire_key) ?? [];
      arr.push(a);
      byKey.set(a.questionnaire_key, arr);
    }
    const sections = (catalog.data?.questionnaires ?? [])
      .filter((d) => byKey.has(d.key))
      .map((d) => ({ def: d, rows: byKey.get(d.key)! }));
    return { rows, sections };
  }), [assessments.data, assessments.isError, catalog.data]);

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      {restores.map((a) => <AssessmentRestore key={a.id} familyId={activeUnit.id} assessment={a}
        onSaved={() => setRestores((rows) => rows.filter((r) => r.id !== a.id))} />)}
      <PageHeader
        title="Assessments"
        actions={
          activeMember ? (
            <WriteGate>
              <AssessmentReminderDialog
                familyId={activeUnit.id}
                memberId={activeMember}
                memberName={memberName}
                trigger={
                  <Button variant="outline">
                    <BellPlus className="size-4" /> Reminders
                  </Button>
                }
              />
              <TakeAssessmentDialog
                familyId={activeUnit.id}
                memberId={activeMember}
                memberName={memberName}
                trigger={
                  <Button>
                    <ClipboardList className="size-4" /> Take questionnaire
                  </Button>
                }
              />
            </WriteGate>
          ) : undefined
        }
      />

      {canTake && activeMember && (
        <TakeAssessmentDialog
          familyId={activeUnit.id}
          memberId={activeMember}
          memberName={memberName}
          defaultKey={takeKey ?? undefined}
          open={!!takeKey && catalog.data !== undefined && !unavailableTake}
          onOpenChange={(o) => !o && clearTake()}
        />
      )}

      {catalogRead.state === "known" && catalog.isError && (
        <PollReadError
          message={sectionReadError("questionnaires")}
          onRetry={() => void catalog.refetch()}
          checking={catalog.isFetching}
        />
      )}
      {historyRead.state === "known" && assessments.isError && (
        <PollReadError
          message={sectionReadError("this person's assessments")}
          onRetry={() => void assessments.refetch()}
          checking={assessments.isFetching}
        />
      )}
      {members.data === undefined && members.isError && !urlMember ? (
        <PollReadError
          message={sectionReadError("people")}
          onRetry={() => void members.refetch()}
          checking={members.isFetching}
        />
      ) : catalogRead.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("questionnaires")}
          onRetry={() => void catalog.refetch()}
          checking={catalog.isFetching}
        />
      ) : catalogRead.state === "pending" ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : historyRead.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("this person's assessments")}
          onRetry={() => void assessments.refetch()}
          checking={assessments.isFetching}
        />
      ) : historyRead.state === "pending" ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : historyRead.value.rows.length === 0 ? (
        <BlurredPreview
          icon={<ClipboardList />}
          title="No assessments yet"
          description="Take a standardised questionnaire — your scores and trends appear like the preview behind this."
          sample="list"
          action={
            activeMember ? (
              <WriteGate>
                <TakeAssessmentDialog
                  familyId={activeUnit.id}
                  memberId={activeMember}
                  memberName={memberName}
                  trigger={
                    <Button>
                      <ClipboardList className="size-4" /> Take your first questionnaire
                    </Button>
                  }
                />
              </WriteGate>
            ) : undefined
          }
        />
      ) : (
        <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr))]">
          {historyRead.value.sections.map(({ def, rows }) => (
            <InstrumentSection
              onRestore={restore}
              key={def.key}
              familyId={activeUnit.id}
              memberId={activeMember}
              memberName={memberName}
              def={def}
              rows={rows}
            />
          ))}
        </div>
      )}

      {activeMember && (
        <MoodCheckinCard familyId={activeUnit.id} memberId={activeMember} />
      )}

      {/* The page that renders "Severe depression" beside a red badge carries the same
          framing the card and the take dialog already did. */}
      <MedicalDisclaimer className="mt-6">
        Screening scores are a starting point for a conversation with a healthcare professional,
        not a diagnosis.
      </MedicalDisclaimer>
    </div>
  );
}

/**
 * Daily mood check-in — one-tap 0–10 scales for mood / stress / energy, stored as
 * ordinary custom-metric measurements ("mood", "stress", "energy") so they chart,
 * correlate (episode Patterns), and ride the archive like any series. The daily
 * texture between monthly PHQ-9/GAD-7 scores. NOTE: cycle trackers also log a
 * per-day mood inside their cycle diary (encrypted, phase-aware) — that stays the
 * cycle's own context; this series is the general one.
 * TWIN: Android `ui/AssessmentsScreen.kt` MoodCheckinCard.
 */
function MoodCheckinCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const qc = useQueryClient();
  // The user's "today" (profile timezone via the canonical helper), anchored like the
  // Water card: readings log at local midday so the UTC instant stays on this date.
  const todayIso = today();
  const zone = effectiveTimeZone();
  const checkinWindow = useMemo(() => measurementFetchBounds({preset: "custom", start: todayIso, end: todayIso}, zone), [todayIso, zone]);
  const readings = useQuery({
    queryKey: ["measurements", familyId, memberId, "mood", todayIso, checkinWindow.tz],
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: memberId,
        metric_type: "other",
        start: checkinWindow.start,
        end: checkinWindow.end,
        tz: checkinWindow.tz,
      }),
    enabled: !!familyId && !!memberId,
  });

  // The LATEST reading for the scale, not the first one the API happens to return. Tapping
  // 3 then 8 used to leave the card showing 3 — the value the user had just changed their
  // mind about — while quietly accumulating a second row.
  const todayReading = (name: string) =>
    (readings.data ?? [])
      .filter((m) => (m.custom_metric ?? "").toLowerCase() === name && measurementContains(Date.parse(m.measured_at), checkinWindow))
      .sort((a, b) => new Date(b.measured_at).getTime() - new Date(a.measured_at).getTime())[0] ??
    null;

  const logErrorId = useId();
  const [refreshing, setRefreshing] = useState(false);
    const writeOwner = { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "measurements" };
  const currentWriteOwner = useRef(writeOwner); currentWriteOwner.current = writeOwner;
  const writeMounted = useRef(true);
  useEffect(() => { writeMounted.current = true; return () => { writeMounted.current = false; }; }, []);
  const isCurrent = (submitted: typeof writeOwner) => {
    const current = currentWriteOwner.current;
    return writeMounted.current && submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId && submitted.subjectId === current.subjectId;
  };
  const [sendDayLog] = useState(dayLogSender);
const log = useFormWrite<{ payload: Parameters<typeof api.createMeasurement>[1]; existingId: string | null; day: string }, Awaited<ReturnType<typeof api.createMeasurement>>>({
    owner: writeOwner,
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await ownWrite(qc, owner.familyId, "measurements", () => body.existingId
      ? api.updateMeasurement(owner.familyId, body.existingId, { value: body.payload.value })
      : sendDayLog(body.payload, key, (sent) => api.createMeasurement(owner.familyId, sent, { idempotencyKey: key })), (created) => !("idempotent_replay" in created && created.idempotent_replay === true), () => isCurrent(owner)) }),
    failureMessage: (failure) => (refusedAsFuture(failure) ? CLOCK_AHEAD : null),
    onAcknowledged: async (_ack, snapshot) => {
      setRefreshing(true);
      try { await awaitOwnRefresh(qc, ["measurements", snapshot.owner.familyId, snapshot.owner.subjectId, "mood", snapshot.body.day, checkinWindow.tz]); }
      finally { setRefreshing(false); }
    },
  });
  function submitLog({ name, value }: { name: string; value: number }) {
    const body = { existingId: todayReading(name)?.id ?? null, day: todayIso, payload: {
      member_id: memberId, metric_type: "other" as const, custom_metric: name, unit: "", value,
      measured_at: hydrationMeasuredAt(todayIso), source: "manual" as const,
    } };
    log.correct(body); void log.submit(body);
  }

  // Anchors matter: without them "Mood 8" and "Stress 8" read as two good things. Stress
  // runs the other way, so it carries the inverse tint as well as the inverse wording.
  const scales: { name: string; label: string; low: string; high: string; higherIsWorse: boolean }[] =
    [
      { name: "mood", label: "Mood", low: "Low", high: "Great", higherIsWorse: false },
      { name: "stress", label: "Stress", low: "Calm", high: "Stressed", higherIsWorse: true },
      { name: "energy", label: "Energy", low: "Drained", high: "Energised", higherIsWorse: false },
    ];

  return (
    <SectionCard label="Daily mood check-in" className="mt-4">
      <p className="-mt-1 mb-3 text-sm text-muted-foreground">
        A 10-second daily log of how you feel. Each scale is saved as a measurement series you
        can chart over time — and the Trigger patterns view can test it as a day-before factor.
      </p>
      <FormWriteError id={logErrorId} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
      <div aria-describedby={logErrorId} className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        {scales.map((sc) => {
          const v = todayReading(sc.name)?.value ?? null;
          return (
            <div key={sc.name}>
              <p className="mb-1 text-sm font-medium">
                {sc.label}
                {v != null && (
                  <span className="ml-1 text-xs text-muted-foreground">today: {v}/10</span>
                )}
              </p>
              {/* Fixed columns, so "10" is never alone on a line; two rows where 11 buttons would be too small to tap. */}
              <div
                className="grid grid-cols-6 gap-1.5 sm:grid-cols-11 xl:grid-cols-6"
                role="group"
                aria-label={`${sc.label}, 0 (${sc.low}) to 10 (${sc.high})`}
              >
                {Array.from({ length: 11 }, (_, i) => (
                  <WriteGate key={i}>
                    <button
                      type="button"
                      onClick={() => submitLog({ name: sc.name, value: i })}
                      // A second tap before the refetch lands would still read a cache with
                      // no row for today and CREATE one — the duplicate this card exists to
                      // stop. Disabling for the round trip is the whole guard.
                      disabled={log.editsLocked || refreshing || !readings.isSuccess}
                      aria-pressed={v === i}
                      aria-label={`${sc.label} ${i} of 10`}
                      className={cn(
                        "inline-flex min-h-[44px] items-center justify-center rounded-md border text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        "disabled:cursor-not-allowed disabled:opacity-60",
                        v === i
                          ? sc.higherIsWorse && i >= 7
                            ? "border-clay bg-clay-tint text-clay"
                            : "border-primary bg-primary/15 text-primary"
                          : "bg-card text-muted-foreground hover:bg-muted",
                      )}
                    >
                      {i}
                    </button>
                  </WriteGate>
                ))}
              </div>
              <p className="mt-1 flex justify-between text-[10.5px] text-muted-foreground">
                <span>{sc.low}</span>
                <span>{sc.high}</span>
              </p>
              <Link
                to={`/measurements?member=${memberId}&metric=other:${sc.name}`}
                className="mt-1 inline-block text-[11px] text-primary hover:underline"
              >
                View {sc.label.toLowerCase()} trend →
              </Link>
            </div>
          );
        })}
      </div>
    </SectionCard>
  );
}
