import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { MeasurementUnitField } from "@/components/MeasurementUnitField";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { looksSwapped, unusualNote, measurementDraftError, measurementServerRefusal, measurementValueAllowed, type MeasurementFormError } from "@/lib/measurementBounds";
import { ownWrite } from "@/lib/realtime";
import { metricIsPaired } from "@/lib/schedule";
import type { Measurement } from "@/lib/types";
import { useMeasurementBounds } from "@/lib/useMeasurementBounds";
import { DECIMAL_HINT, formatDecimalInput, parseNumber, today as todayIso, zonedHhmm, zonedIso } from "@/lib/utils";

/**
 * Edit ONE reading — the single editor, shared by the Data table and the Measurements page.
 *
 * It lived only inside `MeasurementsTablePage`, so the page where you actually notice a typo
 * ("Recent readings") had a delete button and no edit at all: the fix for a mistyped value was
 * to delete and re-enter it, losing its notes and original timestamp. One concept, one
 * component.
 *
 * Three defects came with the move:
 *
 * * **`<input type="datetime-local">`** rendered `08/25/2026, 01:45 AM` under an en-GB account,
 *   three rows above a table showing `25/08/2026`. The binding convention special-cases
 *   `type="date"` and `type="time"` through `FormattedDateInput`; `datetime-local` isn't
 *   covered, so it bypassed the account's format entirely. Split into the Date + Time pair the
 *   logging dialog already uses.
 * * **No `max`**, so a reading could be edited into the future although the create path blocks
 *   it and the API rejects it.
 * * **No `step`**, so the browser defaulted to `step=1` and flagged `72.5` as invalid on a
 *   weight — the value still saved (the form isn't gated on native validity), but the spinner
 *   moved in whole units and the browser called a legitimate reading wrong.
 */
export function EditMeasurementDialog({
  familyId,
  measurement,
  onClose,
  onSaved,
}: {
  familyId: string;
  measurement: Measurement;
  onClose: () => void;
  onSaved: () => void;
}) {
  const qc = useQueryClient();
  const [value, setValue] = useState(formatDecimalInput(measurement.value));
  const [value2, setValue2] = useState(measurement.value2 != null ? formatDecimalInput(measurement.value2) : "");
  const [unit, setUnit] = useState(measurement.unit ?? "");
  const [notes, setNotes] = useState(measurement.notes ?? "");
  // Split date + time so both go through the shared Input, which renders them in the account's
  // format. Seeded from the reading's date and time in the account's zone.
  const [opened] = useState(() => ({
    date: todayIso(new Date(measurement.measured_at)),
    time: zonedHhmm(measurement.measured_at),
  }));
  const [date, setDate] = useState(opened.date);
  const [time, setTime] = useState(opened.time);
  // Left alone, the reading keeps its exact instant: the fields hold no seconds, and a clock
  // change can repeat an hour. Android's edit dialog does the same.
  const measuredAt = () =>
    date === opened.date && time === opened.time ? measurement.measured_at : zonedIso(date, time || "00:00");

  const hasV2 = metricIsPaired(measurement.metric_type) || measurement.value2 != null;
  const bounds = useMeasurementBounds();
  const numeric = parseNumber(value), numeric2 = parseNumber(value2);
  const [formError, setFormError] = useState<MeasurementFormError | null>(null);
  useEffect(() => setFormError(null), [value, value2, unit, date, time, notes]);
  const unusualPrompt =
    numeric !== null ? unusualNote(bounds, measurement.metric_type, numeric, unit, value) : null;
  // A blood pressure edited so the diastolic is at or above the systolic is almost certainly the
  // two fields swapped — a soft confirmation, never a rejection.
  const swapPrompt =
    measurement.metric_type === "blood_pressure" && numeric !== null && numeric2 !== null && looksSwapped(numeric, numeric2)
      ? "Diastolic is higher than systolic — did you swap them?"
      : null;
  const softPrompt = unusualPrompt ?? swapPrompt;
  const [confirmedUnusual, setConfirmedUnusual] = useState(false);
  useEffect(() => setConfirmedUnusual(false), [value, value2, unit, date, time, notes]);

  const today = todayIso();

  const save = useMutation({
    // ownWrite refreshes every measurement view once and absorbs the server's echo,
    // so callers' onSaved no longer invalidate.
    mutationFn: () =>
      ownWrite(qc, familyId, "measurements", () =>
        api.updateMeasurement(familyId, measurement.id, {
          value: parseNumber(value)!,
          ...(numeric2 !== measurement.value2 ? { value2: numeric2 } : {}),
          unit: unit.trim() || null,
          measured_at: measuredAt(),
          notes: notes.trim() || null,
        }),
      ),
    onSuccess: () => {
      toast.success("Reading updated");
      onSaved();
    },
    onError: (err) => setFormError(
      (err instanceof ApiError && measurementServerRefusal(err.detail)) ||
      { field: "", message: err instanceof ApiError ? err.message : "Could not save." },
    ),
  });

  const submit = () => {
    if (save.isPending) return;
    const refusal = measurementDraftError(measurement.metric_type, value, hasV2 ? value2 : null, unit);
    if (refusal) { setFormError(refusal); return; }
    // Emptied, or a year too long to be one: the date inputs allow both.
    if (Number.isNaN(Date.parse(`${date}T00:00:00Z`))) {
      setFormError({ field: "", message: "Enter a valid date." });
      return;
    }
    if (Date.parse(measuredAt()) > Date.now()) {
      toast.error("Measurement time can't be in the future.");
      return;
    }
    // Unusual, or a reversed BP: confirm, never refuse.
    if (softPrompt && !confirmedUnusual) {
      setConfirmedUnusual(true);
      return;
    }
    save.mutate();
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit reading</DialogTitle>
        </DialogHeader>
        <div className="mt-4 space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <DecimalInput showHint={false} hintId={formError?.message === DECIMAL_HINT ? "ed-error" : "ed-decimal-hint"} id="ed-v" label={hasV2 ? "Systolic" : "Value"} placeholder="Tap to enter"
              value={value} onChange={(raw) => { if (measurementValueAllowed(measurement.metric_type, raw)) setValue(raw); }} disabled={save.isPending}
              aria-invalid={formError?.field === "value" || undefined}
              aria-describedby={formError?.field === "value" ? "ed-error" : undefined} />
            {hasV2 && (
              <DecimalInput showHint={false} hintId={formError?.message === DECIMAL_HINT ? "ed-error" : "ed-decimal-hint"} id="ed-v2" label="Diastolic" placeholder="Tap to enter"
                value={value2} onChange={(raw) => { if (measurementValueAllowed(measurement.metric_type, raw)) setValue2(raw); }} disabled={save.isPending}
                aria-invalid={formError?.field === "value2" || undefined}
                aria-describedby={formError?.field === "value2" ? "ed-error" : undefined} />
            )}
            <Field label="Unit" htmlFor="ed-u">
              <MeasurementUnitField id="ed-u" metric={measurement.metric_type} unit={unit} onChange={setUnit}
                disabled={save.isPending} invalid={formError?.field === "unit"}
                describedBy={formError?.field === "unit" ? "ed-error" : undefined} />
            </Field>
            <Field label="Date" htmlFor="ed-date">
              <Input
                id="ed-date"
                type="date"
                max={today}
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </Field>
            <Field label="Time" htmlFor="ed-time">
              <Input
                id="ed-time"
                type="time"
                value={time}
                onChange={(e) => setTime(e.target.value)}
              />
            </Field>
          </div>
            {formError?.message !== DECIMAL_HINT && <p id="ed-decimal-hint" className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>}
          <Field label="Notes" htmlFor="ed-n">
            <Textarea id="ed-n" value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          {formError && <p id="ed-error" role="alert" className="text-sm text-destructive">{formError.message}</p>}
          {softPrompt && !formError && (
            <p role="status" className="text-[13px] text-ochre">
              {softPrompt}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            {softPrompt && confirmedUnusual && <Button variant="outline" onClick={() => {
              setConfirmedUnusual(false);
              document.getElementById("ed-v")?.focus();
            }}>Go back</Button>}
            <Button onClick={submit} disabled={save.isPending || !value.trim()}>
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {/* The first "Save" acknowledges the concern; "Save anyway" is the click that saves. */}
              {softPrompt && confirmedUnusual ? "Save anyway" : "Save"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
