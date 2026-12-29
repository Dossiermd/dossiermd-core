import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { createPortal } from "react-dom";
import { api } from "@/lib/api";
import { ownWrite } from "@/lib/realtime";
import { FormWriteError } from "@/components/FormWriteError";
import {
  MeasurementOffsetChoice,
  MeasurementValueInputs,
} from "@/components/MeasurementReadingFields";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/label";
import { Input, Textarea } from "@/components/ui/input";
import type { MeasurementFormError } from "@/lib/measurementBounds";
import type { Schemas } from "@/lib/schema";
import { useFormWrite, type FormWriteHandle, type WriteAck, type WriteOwner, type WritePhase, type WriteSnapshot } from "@/lib/useFormWrite";
import type { Measurement, MetricType } from "@/lib/types";

// The day sheet's rows ("Enter several readings"). Content inside the canonical
// AddMeasurementDialog, never another dialog or form. Each row is ONE ordinary keyed measurement
// create with its own write state; the dialog only validates, freezes and walks a cursor.
// TWIN: Android ui/MeasurementDaySheet.kt ↔ iOS Screens/MeasurementDaySheet.swift.

export type MeasurementCreateBody = Omit<Schemas["MeasurementCreate"], "source" | "overwrite">;
export type MeasurementCreateResult = Measurement | Schemas["MeasurementCreateReplayOut"];

export type DayRowDraft = {
  /** A UI identity — never the time, value or position. */
  id: string;
  time: string; value: string; value2: string; notes: string;
  /** The chosen instant when the time falls in a repeated hour. */
  offsetAt: number | null;
  /** The row's soft confirmation has been shown; the next Save sends it anyway. */
  softAck: boolean;
};
export type DayRowState = {
  phase: WritePhase; attempted: boolean; unconfirmed: boolean; canRetry: boolean; locked: boolean;
  error: string | null; failureRevision: number; busy: boolean;
};
export type DayRowWrite = FormWriteHandle<MeasurementCreateBody, MeasurementCreateResult>;

let rowSeq = 0;
export function newDayRow(): DayRowDraft {
  rowSeq += 1;
  return { id: `row-${rowSeq}`, time: "", value: "", value2: "", notes: "", offsetAt: null, softAck: false };
}

type RowView = Omit<Parameters<typeof MeasurementDayRow>[0], "write">;

/** Owns one row's keyed write. Mounted OUTSIDE the dialog content, so a guarded hide/reopen of
 *  the dialog never unmounts a frozen attempt (its body, key and capture age stay); its controls
 *  are portalled into the sheet's row slot while the dialog is open. */
export function DayRowWriter({ id, owner, isCurrent, onAcknowledged, onState, onSendFailure, expose, slot, view }: {
  id: string; owner: WriteOwner;
  /** Where the open sheet shows its rows; null while the dialog is hidden. */
  slot: HTMLElement | null;
  view: RowView;
  /** The editor's owner fence: a reply for a previous session, unit or person publishes nothing. */
  isCurrent: (owner: WriteOwner) => boolean;
  onAcknowledged: (id: string, ack: WriteAck<MeasurementCreateResult>, snapshot: WriteSnapshot<MeasurementCreateBody>) => void;
  onState: (id: string, state: DayRowState) => void;
  /** The transport failure of this row's latest send, so the cursor can tell a spent key (skip,
   *  history review) from an answer still to be had (stop, Retry). */
  onSendFailure: (id: string, failure: unknown) => void;
  expose: (id: string, write: DayRowWrite | null) => void;
}) {
  const qc = useQueryClient();
  // The same ordinary keyed create as the single-reading form (never /measurements/batch).
  const write = useFormWrite<MeasurementCreateBody, MeasurementCreateResult>({
    owner,
    send: async (snapshot) => ({ outcome: "confirmed", result: await ownWrite(
      qc, snapshot.owner.familyId, ["measurements", "notifications"], async () => {
        const created = await api.createMeasurement(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key })
          .catch((failure: unknown) => { onSendFailure(id, failure); throw failure; });
        if (!isCurrent(snapshot.owner)) throw new Error("Write owner changed");
        return created;
      }, (created) => !("idempotent_replay" in created && created.idempotent_replay === true),
      // The bell is the whole family's: a change of person must not hold back its refresh.
      (resource) => resource === "notifications" || isCurrent(snapshot.owner),
    ) }),
    onAcknowledged: (ack, snapshot) => onAcknowledged(id, ack, snapshot),
  });
  expose(id, write);
  useEffect(() => () => expose(id, null), [id, expose]);
  const attempted = write.snapshot !== null || write.phase === "confirmed";
  useEffect(() => {
    onState(id, { phase: write.phase, attempted, unconfirmed: write.unconfirmed, canRetry: write.canRetry,
      locked: write.phase === "confirmed" || write.editsLocked, error: write.error,
      failureRevision: write.failureRevision, busy: write.busy });
  }, [id, onState, write.phase, attempted, write.unconfirmed, write.canRetry, write.editsLocked, write.error, write.failureRevision, write.busy]);
  return slot ? createPortal(<MeasurementDayRow {...view} write={write} />, slot) : null;
}

/** A row's controls. Its write lives in its DayRowWriter; this is presentation only. */
export function MeasurementDayRow(props: {
  index: number; draft: DayRowDraft; onChange: (patch: Partial<DayRowDraft>) => void;
  write: DayRowWrite; metric: MetricType; paired: boolean; date: string; zone: string;
  error: MeasurementFormError | null; softPrompt: string | null; hintId: string; running: boolean;
  onRetry: () => void;
  onRemove?: () => void;
}) {
  const { index, draft, onChange, write, metric, paired, date, zone, error, softPrompt, hintId, running } = props;
  const confirmed = write.phase === "confirmed";
  const attempted = write.snapshot !== null || confirmed;
  const locked = confirmed || write.editsLocked || running;
  const prefix = `msd-${draft.id}`;
  const errorId = `${prefix}-error`;
  const status = confirmed ? "Saved" : write.phase === "submitting" ? "Saving…" : null;
  return (
    <fieldset id={prefix} className="min-w-0 space-y-3 rounded-md border border-border p-3">
      <legend className="px-1 text-sm font-medium">Reading {index + 1}</legend>
      {status && <p role="status" className="text-xs text-muted-foreground">{status}</p>}
      {/* Inner fieldset: a saved or in-flight row is read-only, while its Retry stays usable. */}
      <fieldset disabled={locked} className="m-0 min-w-0 space-y-3 border-0 p-0">
      <Field label="Time" htmlFor={`${prefix}-time`}>
        <Input id={`${prefix}-time`} type="time" value={draft.time}
          aria-invalid={error?.field === "time" || error?.field === "offset" || undefined}
          aria-describedby={error?.field === "time" || error?.field === "offset" ? errorId : undefined}
          onChange={(e) => onChange({ time: e.target.value, offsetAt: null, softAck: false })} />
      </Field>
      <MeasurementOffsetChoice id={`${prefix}-offset`} date={date} time={draft.time} zone={zone} value={draft.offsetAt}
        disabled={locked} onChange={(offsetAt) => onChange({ offsetAt })} />
      <MeasurementValueInputs idPrefix={prefix} metric={metric} paired={paired} value={draft.value} value2={draft.value2}
        onValue={(value) => onChange({ value, softAck: false })} onValue2={(value2) => onChange({ value2, softAck: false })}
        disabled={locked} error={error} errorId={errorId} hintId={hintId} />
      <Field label="Notes" htmlFor={`${prefix}-notes`} hint="Optional.">
        <Textarea id={`${prefix}-notes`} value={draft.notes} onChange={(e) => onChange({ notes: e.target.value })} />
      </Field>
      </fieldset>
      {error && <p id={errorId} className="text-sm text-destructive" role="alert">{error.message}</p>}
      {softPrompt && !error && !attempted && (
        <p role="status" className="text-[13px] text-ochre">{softPrompt}</p>
      )}
      {!confirmed && (
        <div className="[&_button]:min-h-11 [&_button]:min-w-11">
          <FormWriteError id={`${prefix}-write-error`} write={write} onRetry={props.onRetry} />
        </div>
      )}
      {props.onRemove && !attempted && (
        <Button type="button" variant="ghost" size="sm" className="min-h-11" disabled={running} onClick={props.onRemove}
          aria-label={`Remove reading ${index + 1}`}>Remove</Button>
      )}
    </fieldset>
  );
}
