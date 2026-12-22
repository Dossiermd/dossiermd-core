import { measurementForComputation } from "@/lib/units";
import { PrivateCreationNote } from "./IntakeWizard";
import { useQueries } from "@tanstack/react-query";
import { RefreshCw, RotateCcw, X } from "lucide-react";
import { useMemo, useState } from "react";
import { MemberSelect } from "@/components/MemberSelect";
import { CaptureRangeContext } from "@/components/CaptureRangeContext";
import { DecimalInput } from "@/components/DecimalInput";
import type { CaptureDraft } from "@/lib/measurementSummary";
import { MeasurementUnitField } from "@/components/MeasurementUnitField";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ChoiceChipGroup } from "@/components/ui/choice-chip";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field, Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import { EPISODE_KINDS, episodeKindLabel } from "@/lib/episodes";
import { MOODS } from "@/lib/journal";
import { bigJumpNote, hasJumpRule, looksSwapped, measurementDraftError, unusualNote } from "@/lib/measurementBounds";
import { mealLabel } from "@/lib/nutrition";
import {
  METRICS,
  glucoseDefaultUnit,
  metricDefaultUnit,
  metricIsPaired,
  metricLabel,
} from "@/lib/schedule";
import type { Measurement, Member, MetricType } from "@/lib/types";
import { useMeasurementBounds } from "@/lib/useMeasurementBounds";
import { DECIMAL_HINT, parseNumber, tempUnitLabel, today, zonedIso } from "@/lib/utils";
import {
  FOOD_NOT_FOUND,
  LOGGABLE_KINDS,
  LOW_CONFIDENCE,
  VOICE_KINDS,
  describeIntent,
  intentActions,
  lowConfidence,
  nightError,
  resolveWhen,
  unknownText,
  voiceTimeZone,
  whenFields,
  type VoiceApplyRequest,
  type VoiceIntentOut,
  type VoiceKind,
} from "@/lib/voice";
import {
  VOICE_MEALS,
  doseAmountProblem,
  draftFromAction,
  draftProblems,
  draftToAction,
  draftToApply,
  isLoggable,
  personLocked,
  rescaleFoodItem,
  selectSupplement,
  spokenCountNote,
  switchKind,
  type FoodItemDraft,
  type Meal,
  type UnitSystem,
  type VoiceDraft,
} from "@/lib/voiceDraft";
import { ACTIVITY_LABELS, activityLabel } from "@/lib/workouts";
import { useAuth } from "@/providers/AuthProvider";

// The same sentence the measurement log dialog shows for a reversed blood pressure
// (AddMeasurementDialog) — twin of Android/iOS `SWAP_PROMPT`.
const SWAP_PROMPT = "Diastolic is higher than systolic — did you swap them?";

/** The unit a fresh reading of `m` starts in — the measurement dialog's own defaults. */
function defaultUnitFor(m: MetricType, system: UnitSystem, country: string | null | undefined): string {
  if (m === "temperature") return tempUnitLabel();
  if (m === "blood_glucose") return glucoseDefaultUnit(country);
  return metricDefaultUnit(m, system);
}

/**
 * The voice CONFIRM CARD — every action the utterance held, each a row with its own checkbox,
 * edit fields, time, person and soft confirms, and ONE "Confirm & save" that hands the checked
 * rows up as apply bodies. Nothing is written by rendering this. It reads the measurement
 * bounds and each reading's previous value through TanStack Query (the same keys the
 * measurement dialog uses), so it renders under a QueryClientProvider; the save itself belongs
 * to the dialog. Remount it (a `key`) for each new parse.
 */
export function VoiceReviewCard({
  intent,
  familyId,
  members,
  applying,
  applyError,
  onConfirm,
  onRetry,
  onReread,
}: {
  intent: VoiceIntentOut;
  familyId: string;
  members: Member[];
  applying: boolean;
  /** Why the last save didn't go through (e.g. no connection) — shown above the buttons. */
  applyError?: string | null;
  onConfirm: (bodies: VoiceApplyRequest[]) => void;
  onRetry: () => void;
  onReread: (text: string) => void;
}) {
  const { user } = useAuth();
  const system: UnitSystem = user?.unit_system ?? "metric";
  const country = user?.country;
  const actions = useMemo(() => intentActions(intent), [intent]);
  const [rows, setRows] = useState<VoiceDraft[]>(() =>
    actions.map((a, i) => {
      const d = draftFromAction(a, i, whenFields(a.occurred_at), system);
      // A reading parsed without a unit starts in the one the log dialog would pre-fill — never
      // a unit picker showing one value while the row would send none.
      return d.kind === "measurement" && d.metric && d.metric !== "other" && !d.unit
        ? { ...d, unit: defaultUnitFor(d.metric, system, country) }
        : d;
    }),
  );
  const [transcript, setTranscript] = useState(intent.transcript);
  // The first Save acknowledges any soft confirm on screen; the button then reads "Save anyway"
  // and THAT click saves. Any edit resets it (the measurement dialogs' rule).
  const [acknowledged, setAcknowledged] = useState(false);

  const update = (key: string, patch: Partial<VoiceDraft> | ((d: VoiceDraft) => VoiceDraft)) => {
    setAcknowledged(false);
    setRows((rs) =>
      rs.map((d) => (d.key !== key ? d : typeof patch === "function" ? patch(d) : { ...d, ...patch })),
    );
  };

  const nameOf = (id: string, fallback: string) =>
    members.find((m) => m.id === id)?.display_name ?? fallback;

  // --- soft confirms (measurement rows) ------------------------------------------------------
  const bounds = useMeasurementBounds();
  // The previous reading of each (person, metric) a row would log — the measurement dialog's
  // own query (limit 1 lifts the 90-day default), only for metrics with a jump rule.
  const prevPairs = useMemo(() => {
    const seen = new Map<string, { memberId: string; metric: MetricType }>();
    for (const d of rows) {
      if (d.include && d.kind === "measurement" && d.metric && hasJumpRule(d.metric))
        seen.set(`${d.memberId}|${d.metric}`, { memberId: d.memberId, metric: d.metric });
    }
    return [...seen.values()];
  }, [rows]);
  const prevQueries = useQueries({
    queries: prevPairs.map((p) => ({
      queryKey: ["measurements", familyId, p.memberId, "prev", p.metric],
      queryFn: () => api.listMeasurements(familyId, { member_id: p.memberId, metric_type: p.metric, limit: 1 }),
    })),
  });
  const prevFor = (memberId: string, metric: MetricType): Measurement | null => {
    const i = prevPairs.findIndex((p) => p.memberId === memberId && p.metric === metric);
    let prev: Measurement | null = null;
    for (const m of (i >= 0 ? prevQueries[i]?.data : undefined) ?? [])
      if (m.metric_type === metric && (!prev || Date.parse(m.measured_at) > Date.parse(prev.measured_at)))
        prev = m;
    return prev ? measurementForComputation(prev) : null;
  };

  const nowMs = Date.now();
  const todayIso = today();
  const softPromptFor = (d: VoiceDraft): string | null => {
    if (!d.include || d.kind !== "measurement" || !d.metric) return null;
    if (measurementDraftError(d.metric, d.value, metricIsPaired(d.metric) ? d.value2 : null, d.unit)) return null;
    const v = parseNumber(d.value);
    if (v == null) return null;
    const unit = d.unit.trim() || null;
    const unusual = d.metric !== "other" ? unusualNote(bounds, d.metric, v, unit, d.value) : null;
    if (unusual) return unusual;
    const v2 = parseNumber(d.value2);
    if (metricIsPaired(d.metric) && v2 != null && looksSwapped(v, v2)) return SWAP_PROMPT;
    const prev = prevFor(d.memberId, d.metric);
    if (!prev) return null;
    const w = resolveWhen(d.date, d.time, nowMs, zonedIso, todayIso);
    const atMs = "iso" in w && w.iso ? Date.parse(w.iso) : nowMs;
    return bigJumpNote(d.metric, v, unit, prev.value, prev.unit, Date.parse(prev.measured_at), atMs);
  };

  const included = rows.filter((d) => d.include && isLoggable(d.kind));
  const problems = new Map(rows.map((d) => [d.key, draftProblems(d, nowMs, zonedIso, todayIso)]));
  const prompts = new Map(rows.map((d) => [d.key, softPromptFor(d)]));
  const anyPrompt = included.some((d) => prompts.get(d.key));
  const blocked = included.some((d) => (problems.get(d.key) ?? []).length > 0);
  const allUnknown = rows.every((d) => !isLoggable(d.kind));
  const canConfirm = !applying && included.length > 0 && !blocked;

  // ↔ Android/iOS VoiceLabels.headline: name · recorded dose for person.
  const headlineOf = (d: VoiceDraft) => {
    const a = draftToAction(d, nameOf(d.memberId, d.original.member_name), system);
    return describeIntent(a, system);
  };

  const submit = () => {
    if (!canConfirm) return;
    if (anyPrompt && !acknowledged) {
      setAcknowledged(true);
      return;
    }
    const now = Date.now();
    const tz = voiceTimeZone();
    const t = today();
    onConfirm(included.map((d) => draftToApply(d, { tz, system, nowMs: now, toIso: zonedIso, todayIso: t })));
  };

  return (
    <div className="space-y-4">
      {/* What the speech engine heard — editable, so one misheard word is fixed in place. */}
      <div className="space-y-2">
        <Field label="What I heard" htmlFor="voice-transcript">
          <Textarea
            id="voice-transcript"
            rows={2}
            value={transcript}
            maxLength={500}
            onChange={(e) => setTranscript(e.target.value)}
          />
        </Field>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={applying || !transcript.trim()}
          onClick={() => onReread(transcript.trim())}
        >
          <RefreshCw /> Re-read
        </Button>
      </div>

      <fieldset disabled={applying} className="min-w-0 space-y-3">
        {rows.map((d) => (
          <VoiceActionRow
            key={d.key}
            d={d}
            familyId={familyId}
            members={members}
            system={system}
            headline={headlineOf(d)}
            problems={problems.get(d.key) ?? []}
            prompt={prompts.get(d.key) ?? null}
            onChange={(patch) => update(d.key, patch)}
            onMetricChange={(m) =>
              update(d.key, { metric: m, unit: m ? defaultUnitFor(m, system, country) : "", value2: "" })
            }
          />
        ))}
      </fieldset>

      <PrivateCreationNote />
      {applyError && (
        <p role="alert" className="text-sm text-destructive">
          {applyError}
        </p>
      )}

      <div className="flex gap-2">
        <Button variant="outline" onClick={onRetry} disabled={applying}>
          <RotateCcw /> {allUnknown ? "Try again" : "Start over"}
        </Button>
        {!allUnknown && (
          <Button className="flex-1" onClick={submit} disabled={!canConfirm}>
            {applying && <Spinner className="size-4 text-primary-foreground" decorative />}
            {anyPrompt && acknowledged ? "Save anyway" : "Confirm & save"}
          </Button>
        )}
      </div>
    </div>
  );
}

/** One proposed action: checkbox + headline, then (while ticked) its type, person, fields and
 *  time. An `unknown` action is read-only — it says why nothing was proposed. */
function VoiceActionRow({
  d,
  familyId,
  members,
  system,
  headline,
  problems,
  prompt,
  onChange,
  onMetricChange,
}: {
  d: VoiceDraft;
  familyId: string;
  members: Member[];
  system: UnitSystem;
  headline: string;
  problems: string[];
  prompt: string | null;
  onChange: (patch: Partial<VoiceDraft> | ((d: VoiceDraft) => VoiceDraft)) => void;
  onMetricChange: (m: MetricType | "") => void;
}) {
  const id = `voice-${d.key}`;
  const KindIcon = VOICE_KINDS[d.kind].icon;
  const loggable = isLoggable(d.kind);
  const isNewSupplement = d.kind === "supplement" && d.supplementId == null;
  const whenError =
    d.kind === "sleep" ? nightError(d.nightOf) : (() => {
      const w = resolveWhen(d.date, d.time, Date.now(), zonedIso);
      return "error" in w ? w.error : null;
    })();
  const doseAmountError = d.kind === "dose" ? doseAmountProblem(d) : undefined;
  // Date and decimal errors are already associated with their editable fields.
  const otherProblems = problems.filter((p) => p !== whenError && p !== DECIMAL_HINT && p !== doseAmountError);

  return (
    <div className="space-y-3 rounded-xl border border-border p-3">
      <div className="flex items-start gap-3">
        {loggable && (
          <input
            id={`${id}-include`}
            type="checkbox"
            className="mt-2.5 size-4 shrink-0 accent-primary"
            checked={d.include}
            onChange={(e) => onChange({ include: e.target.checked })}
          />
        )}
        <span
          aria-hidden
          className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent text-primary [&_svg]:size-5"
        >
          <KindIcon />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-3">
            {VOICE_KINDS[d.kind].label}
          </p>
          {loggable ? (
            <label htmlFor={`${id}-include`} className="font-medium">
              {headline}
            </label>
          ) : (
            // A deliberate refusal ("Sounds like you didn't take it — nothing to log.") explains
            // itself; otherwise nothing was recognised and we suggest phrasings.
            <p className="text-sm text-muted-foreground">{unknownText(d.original.summary)}</p>
          )}
          {isNewSupplement && d.include && (
            <p className="mt-1 text-xs text-muted-foreground">
              <Badge variant="success" className="mr-1.5 align-middle">
                New
              </Badge>
              We&rsquo;ll add this to the supplement list.
            </p>
          )}
          {d.include && lowConfidence(d.kind, d.original.confidence) && (
            <p className="mt-1 text-xs font-medium text-ochre">{LOW_CONFIDENCE}</p>
          )}
        </div>
      </div>

      {loggable && d.include && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Type" htmlFor={`${id}-kind`}>
              <Select
                id={`${id}-kind`}
                value={d.kind}
                onChange={(e) => onChange((cur) => switchKind(cur, e.target.value as VoiceKind))}
              >
                {LOGGABLE_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {VOICE_KINDS[k].label}
                  </option>
                ))}
              </Select>
            </Field>
            {members.length > 1 &&
              (personLocked(d) ? (
                // A regimen item belongs to one person — logging it for someone else 404s.
                <div className="space-y-1.5">
                  <p className="text-sm font-medium">Person</p>
                  <p className="flex h-10 items-center text-sm">
                    {members.find((m) => m.id === d.memberId)?.display_name ?? d.original.member_name}
                  </p>
                </div>
              ) : (
                <MemberSelect
                  id={`${id}-member`}
                  members={members}
                  value={d.memberId}
                  onChange={(memberId) => onChange({ memberId })}
                />
              ))}
          </div>
          {personLocked(d) && members.length > 1 && (
            <p className="-mt-1 text-xs text-muted-foreground">
              This is on {members.find((m) => m.id === d.memberId)?.display_name ?? d.original.member_name}
              &rsquo;s list, so it&rsquo;s logged for them.
            </p>
          )}

          <KindFields d={d} id={id} familyId={familyId} system={system} onChange={onChange} onMetricChange={onMetricChange} />

          {d.kind === "sleep" ? (
            <Field label="Night of" htmlFor={`${id}-night`} hint="Blank = last night." error={whenError ?? undefined}>
              <Input
                id={`${id}-night`}
                type="date"
                max={today()}
                placeholder="Last night"
                value={d.nightOf}
                onChange={(e) => onChange({ nightOf: e.target.value })}
              />
            </Field>
          ) : (
            <div className="grid grid-cols-2 gap-3">
              <Field label="Date" htmlFor={`${id}-date`} error={whenError ?? undefined}>
                <Input
                  id={`${id}-date`}
                  type="date"
                  max={today()}
                  placeholder="Now"
                  value={d.date}
                  onChange={(e) => onChange({ date: e.target.value })}
                />
              </Field>
              <Field label="Time" htmlFor={`${id}-time`}>
                <Input
                  id={`${id}-time`}
                  type="time"
                  placeholder="Now"
                  value={d.time}
                  onChange={(e) => onChange({ time: e.target.value })}
                />
              </Field>
            </div>
          )}

          {prompt && (
            <p role="status" className="text-[13px] text-amber-700 dark:text-amber-400">
              {prompt}
            </p>
          )}
          {otherProblems.length > 0 && (
            <ul className="space-y-0.5 text-xs text-destructive">
              {otherProblems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function KindFields({
  d,
  id,
  familyId,
  system,
  onChange,
  onMetricChange,
}: {
  d: VoiceDraft;
  id: string;
  familyId: string;
  system: UnitSystem;
  onChange: (patch: Partial<VoiceDraft> | ((d: VoiceDraft) => VoiceDraft)) => void;
  onMetricChange: (m: MetricType | "") => void;
}) {
  switch (d.kind) {
    case "supplement":
      return <SupplementFields d={d} id={id} onChange={onChange} />;
    case "measurement":
      return <MeasurementFields d={d} id={id} familyId={familyId} system={system} onChange={onChange} onMetricChange={onMetricChange} />;
    case "water":
      return (
        <DecimalInput label="Amount (ml)"
            id={`${id}-value`}
            value={d.value} error={d.value.trim() && parseNumber(d.value) === null ? DECIMAL_HINT : undefined}
            onChange={(raw) => onChange({ value: raw })}
           />
      );
    case "sleep":
      return (
        <div className="grid grid-cols-2 gap-3">
          <DecimalInput label="Hours" id={`${id}-hours`} value={d.hours}
            onChange={(raw) => onChange({ hours: raw })}
            error={d.hours.trim() && (parseNumber(d.hours) == null || parseNumber(d.hours)! < 0 || parseNumber(d.hours)! > 24) ? "Enter a number from 0 to 24." : undefined} />
          <DecimalInput label="Minutes" id={`${id}-minutes`} value={d.minutes}
            onChange={(raw) => onChange({ minutes: raw })}
            error={d.minutes.trim() && (parseNumber(d.minutes) == null || parseNumber(d.minutes)! < 0 || parseNumber(d.minutes)! > 59) ? "Enter a number from 0 to 59." : undefined} />
        </div>
      );
    case "dose":
      return (
        <div className="space-y-3">
          <Field label="What" htmlFor={`${id}-dose-name`}>
            <Input
              id={`${id}-dose-name`}
              value={d.doseName}
              placeholder="e.g. insulin"
              onChange={(e) => onChange({ doseName: e.target.value })}
            />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <DecimalInput label="Amount"
                id={`${id}-dose-amount`}
                value={d.doseAmount} error={doseAmountProblem(d)}
                onChange={(raw) => onChange({ doseAmount: raw })}
               />
            <Field label="Unit" htmlFor={`${id}-dose-unit`}>
              <Input
                id={`${id}-dose-unit`}
                value={d.doseUnit}
                placeholder="e.g. units"
                onChange={(e) => onChange({ doseUnit: e.target.value })}
              />
            </Field>
          </div>
        </div>
      );
    case "journal":
      return <JournalFields d={d} id={id} onChange={onChange} />;
    case "symptom":
      return <SymptomFields d={d} id={id} onChange={onChange} />;
    case "food":
      return <FoodFields d={d} id={id} onChange={onChange} />;
    case "exercise":
      return <ExerciseFields d={d} id={id} system={system} onChange={onChange} />;
    default:
      return null;
  }
}

type FieldsProps = {
  d: VoiceDraft;
  id: string;
  onChange: (patch: Partial<VoiceDraft> | ((d: VoiceDraft) => VoiceDraft)) => void;
};

function SupplementFields({ d, id, onChange }: FieldsProps) {
  const candidates = d.original.kind === "supplement" ? d.original.candidates : [];
  const countNote = spokenCountNote(d.original.spoken_count);
  return (
    <div className="space-y-3">
      {d.supplementId == null ? (
        <Field label="Supplement name" htmlFor={`${id}-supp-name`}>
          <Input
            id={`${id}-supp-name`}
            value={d.supplementName}
            placeholder="e.g. Vitamin D"
            onChange={(e) => onChange({ supplementName: e.target.value })}
          />
        </Field>
      ) : candidates.length > 1 ? (
        <Field label="Which one?" htmlFor={`${id}-supp`}>
          <Select
            id={`${id}-supp`}
            value={d.supplementId}
            onChange={(e) => onChange((cur) => selectSupplement(cur, e.target.value))}
          >
            {candidates.map((c) => (
              <option key={c.supplement_id} value={c.supplement_id}>
                {c.name}
              </option>
            ))}
          </Select>
        </Field>
      ) : null}
      <Field label="Dose" htmlFor={`${id}-intake-dose`}>
        <Input
          id={`${id}-intake-dose`}
          placeholder="Usual dose"
          maxLength={120}
          value={d.dose}
          onChange={(e) => onChange({ dose: e.target.value })}
        />
      </Field>
      {countNote && <p className="text-xs text-muted-foreground">{countNote}</p>}
    </div>
  );
}

function MeasurementFields({
  d,
  id,
  familyId,
  onChange,
  onMetricChange,
}: FieldsProps & { familyId: string; system: UnitSystem; onMetricChange: (m: MetricType | "") => void }) {
  const paired = !!d.metric && metricIsPaired(d.metric);
  // The spoken values against the delivered server policy of this row's person, series
  // and time (CaptureRangeContext). Informational only — Confirm never waits for it.
  const value = parseNumber(d.value);
  const when = resolveWhen(d.date, d.time, Date.now(), zonedIso);
  const captureDraft: CaptureDraft | null = !d.metric || value === null || "error" in when ||
    (d.metric === "other" && !d.customName.trim()) ? null : {
      memberId: d.memberId, metric: d.metric, customMetric: d.metric === "other" ? d.customName.trim() : null,
      unit: d.unit.trim() || null, measuredAt: when.iso ?? new Date().toISOString(),
      value, value2: paired ? parseNumber(d.value2) : null,
    };
  const unitField = (fieldId: string) => d.metric
    ? <MeasurementUnitField id={fieldId} metric={d.metric} unit={d.unit} onChange={(unit) => onChange({ unit })} />
    : <Input id={fieldId} value={d.unit} onChange={(e) => onChange({ unit: e.target.value })} />;
  return (
    <div className="space-y-3">
      <Field label="Measurement" htmlFor={`${id}-metric`}>
        <Select
          id={`${id}-metric`}
          value={d.metric}
          onChange={(e) => onMetricChange(e.target.value as MetricType | "")}
        >
          {!d.metric && (
            <option value="" disabled>
              Choose…
            </option>
          )}
          {METRICS.filter((m) => m.value !== "other").map((m) => (
            <option key={m.value} value={m.value}>
              {m.label}
            </option>
          ))}
          <option value="other">Custom…</option>
        </Select>
      </Field>
      {d.metric === "other" && (
        <Field label="Measurement name" htmlFor={`${id}-custom`} hint="Reuse a name to add to that series.">
          <Input
            id={`${id}-custom`}
            value={d.customName}
            placeholder="e.g. Ketones"
            onChange={(e) => onChange({ customName: e.target.value })}
          />
        </Field>
      )}
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput
          label={paired ? "Systolic" : d.metric && d.metric !== "other" ? metricLabel(d.metric) : "Value"}
          id={`${id}-value`} value={d.value} error={d.value.trim() && parseNumber(d.value) === null ? DECIMAL_HINT : undefined} onChange={(value) => onChange({ value })}
        />
        {paired ? (
          <DecimalInput label="Diastolic" id={`${id}-value2`}
            value={d.value2} error={d.value2.trim() && parseNumber(d.value2) === null ? DECIMAL_HINT : undefined} onChange={(value2) => onChange({ value2 })} />
        ) : (
          <Field label="Unit" htmlFor={`${id}-unit`}>
            {unitField(`${id}-unit`)}
          </Field>
        )}
      </div>
      {paired && (
        <Field label="Unit" htmlFor={`${id}-unit`}>
          {unitField(`${id}-unit`)}
        </Field>
      )}
      <CaptureRangeContext familyId={familyId} draft={captureDraft} />
    </div>
  );
}

const MOOD_OPTIONS = [
  { value: "", label: "No mood" },
  ...MOODS.map((m) => ({ value: String(m.value), label: `${m.emoji} ${m.label}` })),
];

function JournalFields({ d, id, onChange }: FieldsProps) {
  const [tag, setTag] = useState("");
  const addTag = () => {
    const t = tag.trim().slice(0, 40);
    if (!t) return;
    onChange((cur) =>
      cur.tags.some((x) => x.toLowerCase() === t.toLowerCase()) || cur.tags.length >= 10
        ? cur
        : { ...cur, tags: [...cur.tags, t] },
    );
    setTag("");
  };
  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <p className="text-sm font-medium">Mood</p>
        <ChoiceChipGroup
          label="Mood"
          options={MOOD_OPTIONS}
          value={d.mood == null ? "" : String(d.mood)}
          onChange={(v) => onChange({ mood: v ? Number(v) : null })}
        />
      </div>
      {d.tags.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Tags">
          {d.tags.map((t) => (
            <li
              key={t}
              className="inline-flex items-center gap-1 rounded-full border border-border bg-card py-0.5 pl-3 pr-1 text-sm"
            >
              {t}
              <button
                type="button"
                aria-label={`Remove tag ${t}`}
                className="rounded-full p-0.5 text-muted-foreground hover:bg-muted"
                onClick={() => onChange((cur) => ({ ...cur, tags: cur.tags.filter((x) => x !== t) }))}
              >
                <X className="size-3.5" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex items-end gap-2">
        <div className="flex-1">
          <Field label="Add a tag" htmlFor={`${id}-tag`}>
            <Input
              id={`${id}-tag`}
              value={tag}
              placeholder="e.g. stress"
              onChange={(e) => setTag(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === ",") {
                  e.preventDefault();
                  addTag();
                }
              }}
            />
          </Field>
        </div>
        <Button type="button" variant="outline" onClick={addTag} disabled={!tag.trim()}>
          Add
        </Button>
      </div>
      <Field label="Note" htmlFor={`${id}-note`}>
        <Textarea
          id={`${id}-note`}
          rows={2}
          maxLength={2000}
          value={d.journalText}
          onChange={(e) => onChange({ journalText: e.target.value })}
        />
      </Field>
    </div>
  );
}

function SymptomFields({ d, id, onChange }: FieldsProps) {
  const known = EPISODE_KINDS.some((k) => k.value === d.symptomKind);
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3">
        <Field label="Symptom" htmlFor={`${id}-symptom`}>
          <Select
            id={`${id}-symptom`}
            value={d.symptomKind}
            onChange={(e) => onChange({ symptomKind: e.target.value })}
          >
            {!d.symptomKind && (
              <option value="" disabled>
                Choose…
              </option>
            )}
            {!known && d.symptomKind && <option value={d.symptomKind}>{episodeKindLabel(d.symptomKind)}</option>}
            {EPISODE_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Severity (0–10)" htmlFor={`${id}-severity`}>
          <Input
            id={`${id}-severity`}
            type="number"
            inputMode="numeric"
            min={0}
            max={10}
            step={1}
            value={d.severity}
            onChange={(e) => onChange({ severity: e.target.value })}
          />
        </Field>
      </div>
      <div className="flex items-center gap-3">
        <Switch
          id={`${id}-ongoing`}
          checked={d.ongoing}
          onCheckedChange={(ongoing) => onChange({ ongoing })}
        />
        <Label htmlFor={`${id}-ongoing`}>Still going</Label>
      </div>
    </div>
  );
}

function FoodFields({ d, id, onChange }: FieldsProps) {
  const setItem = (key: string, fn: (i: FoodItemDraft) => FoodItemDraft) =>
    onChange((cur) => ({ ...cur, items: cur.items.map((i) => (i.key === key ? fn(i) : i)) }));
  return (
    <div className="space-y-3">
      <Field label="Meal" htmlFor={`${id}-meal`}>
        <Select id={`${id}-meal`} value={d.meal || "snack"} onChange={(e) => onChange({ meal: e.target.value as Meal })}>
          {VOICE_MEALS.map((m) => (
            <option key={m} value={m}>
              {mealLabel(m)}
            </option>
          ))}
        </Select>
      </Field>
      {d.items.map((item) => {
        const fid = `${id}-${item.key}`;
        return (
          <div key={item.key} className="space-y-2 rounded-lg bg-muted/50 p-2">
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <Field label="Food" htmlFor={`${fid}-name`}>
                  <Input
                    id={`${fid}-name`}
                    value={item.name}
                    onChange={(e) => setItem(item.key, (i) => ({ ...i, name: e.target.value }))}
                  />
                </Field>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={`Remove ${item.name || "this food"}`}
                onClick={() => onChange((cur) => ({ ...cur, items: cur.items.filter((i) => i.key !== item.key) }))}
              >
                <X />
              </Button>
            </div>
            {item.nutrients == null ? (
              <p className="text-xs font-medium text-destructive">{FOOD_NOT_FOUND}</p>
            ) : (
              <div className="grid grid-cols-3 gap-2">
                <DecimalInput label="Qty"
                    id={`${fid}-qty`}
                    value={item.quantity} error={item.quantity.trim() && parseNumber(item.quantity) === null ? DECIMAL_HINT : undefined}
                    onChange={(raw) => setItem(item.key, (i) => rescaleFoodItem(i, raw))}
                   />
                <Field label="Unit" htmlFor={`${fid}-unit`}>
                  <Input
                    id={`${fid}-unit`}
                    value={item.servingUnit}
                    placeholder="serving"
                    onChange={(e) => setItem(item.key, (i) => ({ ...i, servingUnit: e.target.value }))}
                  />
                </Field>
                <DecimalInput label="kcal"
                    id={`${fid}-kcal`}
                    value={item.kcal} error={item.kcal.trim() && parseNumber(item.kcal) === null ? DECIMAL_HINT : undefined}
                    onChange={(raw) => setItem(item.key, (i) => ({ ...i, kcal: raw }))}
                   />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function ExerciseFields({ d, id, system, onChange }: FieldsProps & { system: UnitSystem }) {
  const known = Object.prototype.hasOwnProperty.call(ACTIVITY_LABELS, d.activity);
  return (
    <div className="space-y-3">
      <Field label="Activity" htmlFor={`${id}-activity`}>
        <Select id={`${id}-activity`} value={d.activity} onChange={(e) => onChange({ activity: e.target.value })}>
          {!known && d.activity && <option value={d.activity}>{activityLabel(d.activity)}</option>}
          {Object.entries(ACTIVITY_LABELS).map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </Select>
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Duration (min)" htmlFor={`${id}-duration`}>
          <Input
            id={`${id}-duration`}
            type="number"
            inputMode="numeric"
            min={0}
            value={d.durationMin}
            onChange={(e) => onChange({ durationMin: e.target.value })}
          />
        </Field>
        <DecimalInput label={system === "imperial" ? "Distance (mi)" : "Distance (km)"}
          id={`${id}-distance`} value={d.distance} error={d.distance.trim() && parseNumber(d.distance) === null ? DECIMAL_HINT : undefined} onChange={(distance) => onChange({ distance })} />
      </div>
    </div>
  );
}
