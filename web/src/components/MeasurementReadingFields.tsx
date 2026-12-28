import type { ReactNode, Ref } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { Field } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import {
  bigJumpNote,
  looksSwapped,
  measurementValueAllowed,
  type BoundsByMetric,
  type MeasurementFormError,
  unusualNote,
} from "@/lib/measurementBounds";
import { measurementTimeOptions, utcOffsetLabel } from "@/lib/measurementBackEntry";
import type { Measurement, MetricType } from "@/lib/types";
import { DECIMAL_HINT, formatClock } from "@/lib/utils";

// The reading-level pieces the canonical measurement editor shares between one reading
// and each row of its day sheet — the value inputs, the repeated-hour offset choice and the soft
// confirmation evaluator. One definition, so a row can't disagree with the single form.

export const SWAP_PROMPT = "Diastolic is higher than systolic — did you swap them?";
export { MEASUREMENT_OFFSET_REQUIRED as OFFSET_REQUIRED, MEASUREMENT_FUTURE_TIME as FUTURE_TIME } from "@/lib/measurementBackEntry";

/** The first Save surfaces whichever concern applies (unusual → swapped → big jump, with swapped
 *  normal BP like 72/118 recognised before low-systolic unusual); never a refusal. */
export function measurementSoftPrompt(args: {
  bounds: BoundsByMetric; metric: MetricType; unit: string; value: string; numeric: number | null;
  numeric2: number | null; paired: boolean; prev: Measurement | null; atMs: number;
}): string | null {
  const { bounds, metric, unit, value, numeric, numeric2, paired, prev, atMs } = args;
  const swapped = paired && numeric !== null && numeric2 !== null && looksSwapped(numeric, numeric2);
  // A reversed normal BP (e.g. 72/118) has a systolic below soft_min only because the fields were
  // swapped; check whether value2 would be a normal systolic so the user sees the swap hint.
  if (swapped && numeric2 > numeric && !unusualNote(bounds, metric, numeric2, unit)) return SWAP_PROMPT;
  const unusual = numeric !== null ? unusualNote(bounds, metric, numeric, unit, value) : null;
  if (unusual) return unusual;
  if (swapped) return SWAP_PROMPT;
  if (numeric === null || !prev) return null;
  // Measured against the reading's own time — a month's gap allows a month's change.
  return bigJumpNote(metric, numeric, unit.trim() || null, prev.value, prev.unit, Date.parse(prev.measured_at), atMs);
}

export function MeasurementValueInputs({
  idPrefix, metric, paired, value, value2, onValue, onValue2, disabled, error, errorId, hintId, autoFocus, valueRef,
  trailing,
}: {
  idPrefix: string; metric: MetricType; paired: boolean; value: string; value2: string;
  onValue: (raw: string) => void; onValue2: (raw: string) => void; disabled?: boolean;
  error: MeasurementFormError | null; errorId: string; hintId: string; autoFocus?: boolean;
  valueRef?: Ref<HTMLInputElement>;
  /** The second cell of an unpaired reading (the single form's Unit field). */
  trailing?: ReactNode;
}) {
  const hint = error?.message === DECIMAL_HINT ? errorId : hintId;
  return (
    <div className="grid grid-cols-1 gap-3 min-[360px]:grid-cols-2">
      <DecimalInput ref={valueRef} showHint={false} hintId={hint} id={`${idPrefix}-value`} label={paired ? "Systolic" : "Value"}
        required autoFocus={autoFocus} placeholder="Tap to enter" value={value}
        onChange={(raw) => { if (measurementValueAllowed(metric, raw)) onValue(raw); }} disabled={disabled}
        aria-invalid={error?.field === "value" || undefined}
        aria-describedby={error?.field === "value" ? errorId : undefined} />
      {paired ? (
        <DecimalInput showHint={false} hintId={hint} id={`${idPrefix}-value2`} label="Diastolic" required placeholder="Tap to enter"
          value={value2} onChange={(raw) => { if (measurementValueAllowed(metric, raw)) onValue2(raw); }} disabled={disabled}
          aria-invalid={error?.field === "value2" || undefined}
          aria-describedby={error?.field === "value2" ? errorId : undefined} />
      ) : trailing}
    </div>
  );
}

/** Shown only when a manually entered wall time names two instants (the repeated hour of a
 *  clock change): the person picks one, nothing is chosen for them. */
export function MeasurementOffsetChoice({ id, date, time, zone, value, onChange, disabled }: {
  id: string; date: string; time: string; zone: string; value: number | null;
  onChange: (instantMs: number | null) => void; disabled?: boolean;
}) {
  const options = date && time ? measurementTimeOptions(date, time, zone) : [];
  if (options.length < 2) return null;
  return (
    <Field label="Time offset" htmlFor={id} hint="This time happens twice when the clocks go back.">
      <Select id={id} value={value === null ? "" : String(value)} disabled={disabled}
        onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}>
        <option value="">Choose…</option>
        {options.map((o) => <option key={o.instantMs} value={o.instantMs}>{`${formatClock(o.time)} ${utcOffsetLabel(o.offsetMinutes)}`}</option>)}
      </Select>
    </Field>
  );
}
