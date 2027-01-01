import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { scheduleOf } from "@/lib/doseSchedule";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { ReadState } from "@/lib/readState";
import { doseTargetLabel, isTaken, skippedSuffix } from "@/lib/supplements";
import { formatDate, formatTime } from "@/lib/utils";

type Intake = { id: string; taken_on: string; taken_at?: string | null; dose?: string | null; status?: string | null };
type Regimen = Parameters<typeof scheduleOf>[0] & Parameters<typeof doseTargetLabel>[0] & { id: string; name: string; ended_on?: string | null };

/** Pure inspection UI shared with the offline viewer. TWIN: Android ui/RegimenDaySheet.kt ↔ iOS UI/RegimenDaySheet.swift. */
export function RegimenDaySheet({ open, onOpenChange, date, personName, supplement, history, coverage, canEdit, onRemove, onRetry }: {
  open: boolean; onOpenChange: (open: boolean) => void; date: string; personName: string;
  supplement: Regimen; history: ReadState<readonly Intake[]>; canEdit: boolean;
  coverage?: { start: string; end: string };
  onRemove?: (intakeId: string) => Promise<void>; onRetry?: () => void;
}) {
  useFormatPreferences();
  const [removalId, setRemovalId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const returnFocus = useRef<HTMLElement | null>(null);
  const descriptionId = useId();
  useEffect(() => {
    generation.current++;
    setRemovalId(null); setError(null); setBusy(false);
    return () => { generation.current++; };
  }, [open, date, supplement.id, personName]);
  const covered = !coverage || (date >= coverage.start && date <= coverage.end);
  const rows = history.state === "known" && covered ? history.value.filter(i => i.taken_on === date) : [];
  const taken = rows.filter(isTaken).length;
  const first = history.state === "known" ? history.value.filter(isTaken).map(i => i.taken_on).sort()[0] : undefined;
  const outside = date < (supplement.started_on ?? first ?? date) || !!(supplement.ended_on && date > supplement.ended_on);
  const expected = doseTargetLabel(supplement, scheduleOf(supplement, date), date);
  const context = `${personName} · ${supplement.name} · ${formatDate(date, {weekday: "long", year: "numeric", month: "long", day: "numeric"})}`;
  const time = (i: Intake) => i.taken_at ? formatTime(i.taken_at) : "Time not recorded";
  const removalDescription = (i: Intake, index: number) => {
    const sameTime = rows.filter(r => time(r) === time(i)).length > 1;
    return `${i.taken_at ? `Remove the ${isTaken(i) ? "" : "skipped "}${time(i)} dose` : "Remove the dose with time not recorded"} · ${context}${sameTime ? ` · ${i.dose ?? "Amount not recorded"} · entry ${index + 1} of ${rows.length}` : ""}`;
  };
  const selected = rows.find(i => i.id === removalId);
  async function confirmRemoval() {
    if (!selected || !canEdit || !onRemove || busy || history.state !== "known") return;
    const owner = generation.current;
    setBusy(true); setError(null);
    try {
      await onRemove(selected.id);
      if (owner === generation.current) setRemovalId(null);
    } catch {
      if (owner === generation.current) setError("Could not remove this entry. Try again.");
    } finally {
      if (owner === generation.current) setBusy(false);
    }
  }
  return <>
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent hideClose
        onOpenAutoFocus={() => { returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null; }}
        onCloseAutoFocus={event => { event.preventDefault(); if (returnFocus.current?.isConnected) returnFocus.current.focus(); }}
        className="break-words [overflow-wrap:anywhere] motion-reduce:data-[state=open]:animate-none" overlayClassName="motion-reduce:data-[state=open]:animate-none">
        <DialogHeader>
          <DialogTitle>Dose history</DialogTitle>
          <DialogDescription>{context}</DialogDescription>
        </DialogHeader>
        {history.state === "known" && !covered ? <p role="status">Dose history not loaded for this date.</p> : history.state === "pending" ? <p role="status">Loading dose history…</p> : history.state === "unavailable" ?
          <div><p role="alert">Dose history is unavailable. Try again.</p>{onRetry && <Button className="min-h-11" onClick={onRetry}>Try again</Button>}</div> : <>
            <p>{taken} taken{skippedSuffix(rows.length - taken)} · {outside ? "outside active period" : expected}</p>
            <ul className="space-y-3">
              {rows.map((intake, index) => <li key={intake.id} className="space-y-2 rounded-lg border p-3">
                <p>{isTaken(intake) ? time(intake) : `Skipped · ${time(intake)}`}</p>
                {intake.dose && <p>{intake.dose}</p>}
                {canEdit && onRemove && <>
                  <span id={`${descriptionId}-${index}`} className="sr-only">{removalDescription(intake, index)}</span>
                  <Button variant="outline" className="min-h-11 h-auto whitespace-normal" aria-describedby={`${descriptionId}-${index}`} disabled={busy} onClick={() => setRemovalId(intake.id)}>Remove this entry</Button>
                </>}
              </li>)}
            </ul>
          </>}
        <Button variant="outline" className="min-h-11 h-auto whitespace-normal" onClick={() => onOpenChange(false)}>Go back</Button>
      </DialogContent>
    </Dialog>
    <ConfirmDialog contentClassName="motion-reduce:data-[state=open]:animate-none [&_button]:min-h-11 [&_button]:h-auto [&_button]:whitespace-normal break-words" overlayClassName="motion-reduce:data-[state=open]:animate-none" open={open && !!selected && (canEdit || busy)} onOpenChange={v => { if (!v) setRemovalId(null); }} title="Remove this entry?"
      description={selected ? removalDescription(selected, rows.indexOf(selected)) : ""}
      confirmLabel="Remove this entry" cancelLabel="Go back" destructive loading={busy} onConfirm={() => void confirmRemoval()}>
      {error && <p role="alert">{error}</p>}
    </ConfirmDialog>
  </>;
}
