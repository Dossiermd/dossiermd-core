import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { DecimalInput } from "@/components/DecimalInput";
import { parseNumber } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Syringe, Trash2 } from "lucide-react";
import { useState, useId } from "react";
import { toast } from "sonner";
import { PollReadError } from "@/components/PollReadError";
import { InsulinChart } from "@/components/InsulinChart";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, sessionEpoch } from "@/lib/api";
import { readState, sectionReadError } from "@/lib/readState";
import type { DoseLog, Member } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";

const KINDS = [
  { value: "insulin", label: "Insulin" },
  { value: "inhaler", label: "Inhaler (rescue)" },
  { value: "medication", label: "Medication" },
  { value: "other", label: "Other" },
];

function doseLine(d: DoseLog): string {
  const amt = d.amount != null ? `${d.amount}${d.unit ? ` ${d.unit}` : ""}` : (d.unit ?? "");
  return [d.name, amt].filter(Boolean).join(" · ");
}

/**
 * Ad-hoc dose log for one person — insulin units, a painkiller, a rescue inhaler.
 * Distinct from the supplement regimen: one-off doses at a point in time. Insulin
 * doses (any source — manual or a future connected-pen/CGM import) also chart over time.
 */
export function DosesCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const qc = useQueryClient();
  const doses = useQuery({
    queryKey: ["doses", familyId, member.id],
    queryFn: () => api.listDoses(familyId, { member_id: member.id }),
    enabled: !!familyId && !!member.id,
  });

  const del = useMutation({
    mutationFn: (id: string) => api.deleteDose(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["doses", familyId, member.id] });
      toast.success("Dose removed");
    },
    onError: () => toast.error("Could not remove dose."),
  });

  // "No doses logged." is only said from a read that landed: `?? []` typeset a failed or
  // still-pending read as a person who has taken nothing.
  const read = readState(doses);
  const subject = "this person's doses";
  const all = doses.data ?? [];
  const recent = all.slice(0, 8);

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <Syringe className="size-4 text-muted-foreground" /> Doses
        </CardTitle>
        <WriteGate>
          <LogDoseDialog familyId={familyId} member={member} />
        </WriteGate>
      </CardHeader>
      <CardContent className="space-y-4">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void doses.refetch()}
            checking={false}
          />
        ) : all.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No doses logged.
            <WriteGate> Use “Log dose” to record insulin, a painkiller, or any one-off dose.</WriteGate>
          </p>
        ) : (
          <>
            <InsulinChart showControls doses={all} />
            <div className="space-y-1">
              {recent.map((d) => (
                <div
                  key={d.id}
                  className="flex items-center justify-between gap-3 rounded-md border bg-card px-3 py-2"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">{doseLine(d)}</p>
                    <p className="truncate text-xs text-muted-foreground">
                      {formatDateTime(d.taken_at)}
                      {d.source !== "manual" ? ` · ${d.source}` : ""}
                      {d.notes ? ` · ${d.notes}` : ""}
                    </p>
                  </div>
                  <WriteGate>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label="Delete dose"
                      onClick={() => del.mutate(d.id)}
                    >
                      <Trash2 />
                    </Button>
                  </WriteGate>
                </div>
              ))}
            </div>
            {all.length > recent.length && (
              <Disclosure label={`All doses (${all.length})`}>
                <div className="space-y-1">
                  {all.map((d) => (
                    <div
                      key={d.id}
                      className="flex items-center justify-between gap-3 rounded-md border bg-card px-3 py-2"
                    >
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium">{doseLine(d)}</p>
                        <p className="truncate text-xs text-muted-foreground">
                          {formatDateTime(d.taken_at)}
                          {d.notes ? ` · ${d.notes}` : ""}
                        </p>
                      </div>
                      <WriteGate>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label="Delete dose"
                          onClick={() => del.mutate(d.id)}
                        >
                          <Trash2 />
                        </Button>
                      </WriteGate>
                    </div>
                  ))}
                </div>
              </Disclosure>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function nowLocalInput(): string {
  const d = new Date();
  const p = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

/**
 * Log a one-off dose for a person, from the Doses card's own trigger. (Quick add logs a
 * TRACKED item through `QuickDoseDialog` instead.)
 */
function LogDoseDialog({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("");
  const [unit, setUnit] = useState("units");
  const [kind, setKind] = useState("insulin");
  // Split date + time so both route through the shared account-formatted Input (a bare
  // datetime-local renders in the browser locale).
  const [takenDate, setTakenDate] = useState(() => nowLocalInput().slice(0, 10));
  const [takenTime, setTakenTime] = useState(() => nowLocalInput().slice(11, 16));
  const [notes, setNotes] = useState("");
  // One Idempotency-Key per dose: a Log whose response was lost looks exactly like one that
  // never ran, so the person presses it again — under the same key the server answers from the
  // first write instead of logging the dose twice. "When" is already pinned in the form, so the
  // retry is the same dose at the same moment. The key is discarded with the fields.

  const reset = () => {
    setName("");
    setAmount("");
    setUnit("units");
    setKind("insulin");
    setTakenDate(nowLocalInput().slice(0, 10));
    setTakenTime(nowLocalInput().slice(11, 16));
    setNotes("");
  };

  const parsedAmount = parseNumber(amount);
  const amountError = !amount.trim()
    ? undefined
    : parsedAmount === null
      ? "Enter a number using a dot or comma."
      : parsedAmount <= 0
        ? "Enter a positive amount."
        : undefined;

  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createDose>[1], Awaited<ReturnType<typeof api.createDose>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: member.id, endpoint: "doses" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createDose(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["doses", familyId, member.id] });
      toast.success("Dose logged");
      setOpen(false);
    },
  });

  function submitSave() {
    const capturedBody = (() => { 
      return {
          member_id: member.id,
          name: name.trim(),
          amount: parsedAmount,
          unit: unit.trim() || null,
          kind,
          notes: notes.trim() || null,
          taken_at: takenDate
            ? new Date(`${takenDate}T${takenTime || "00:00"}:00`).toISOString()
            : null,
          source: "manual" as const,
        };
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (save.busy) return;
        setOpen(o);
        if (o && !save.snapshot) reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Plus /> Log dose
        </Button>
      </DialogTrigger>
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim() && !amountError) submitSave();
          }}
        >
          <DialogHeader>
            <DialogTitle>Log a dose</DialogTitle>
            <DialogDescription>
              A one-off dose — insulin units, a painkiller, a rescue inhaler puff.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="mt-4 space-y-4">
            <Field label="Type" htmlFor="dose-kind">
              <Select
                id="dose-kind"
                value={kind}
                onChange={(e) => {
                  const k = e.target.value;
                  setKind(k);
                  if (k === "insulin" && !unit) setUnit("units");
                  if (k === "inhaler" && !unit) setUnit("puffs");
                }}
              >
                {KINDS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Name" htmlFor="dose-name">
              <Input
                id="dose-name"
                placeholder={kind === "insulin" ? "e.g. Insulin (rapid)" : kind === "inhaler" ? "e.g. Salbutamol" : "e.g. Ibuprofen"}
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoFocus
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <DecimalInput id="dose-amount" label="Amount" value={amount} onChange={setAmount}
                error={amountError} placeholder={kind === "insulin" ? "8" : "400"} aria-describedby="dose-amount-blank" />
              <Field label="Unit" htmlFor="dose-unit">
                <Input
                  id="dose-unit"
                  placeholder={kind === "insulin" ? "units" : "mg"}
                  value={unit}
                  onChange={(e) => setUnit(e.target.value)}
                />
              </Field>
            </div>
            <p id="dose-amount-blank" className="text-xs text-muted-foreground">
              Leave the amount blank for the usual dose.
              {kind === "insulin" && " Insulin with no amount is left out of charts and totals."}
            </p>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Date" htmlFor="dose-when-date">
                <Input
                  id="dose-when-date"
                  type="date"
                  max={nowLocalInput().slice(0, 10)}
                  value={takenDate}
                  onChange={(e) => setTakenDate(e.target.value)}
                />
              </Field>
              <Field label="Time" htmlFor="dose-when-time">
                <Input
                  id="dose-when-time"
                  type="time"
                  value={takenTime}
                  onChange={(e) => setTakenTime(e.target.value)}
                />
              </Field>
            </div>
            <Field label="Notes (optional)" htmlFor="dose-notes">
              <Input id="dose-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            <Button type="submit" className="w-full" disabled={save.editsLocked || !name.trim() || !!amountError}>
              {save.busy && <Spinner className="size-4 text-primary-foreground" />}
              Log dose
            </Button>
          </fieldset>
        </form>
      
<FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
</DialogContent>
    </Dialog>
  );
}
