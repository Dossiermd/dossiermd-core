import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, TrendingUp } from "lucide-react";
import { useState, useId } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { api, sessionEpoch } from "@/lib/api";
import { doseChangeStart } from "@/lib/episodes";
import { tooManyReadings } from "@/lib/triggers";
import { today as todayIso } from "@/lib/utils";

/**
 * Titration tracker on the Medications page: log a dose change, then see how outcomes (sleep,
 * mood, energy, resting HR/HRV) moved in the ~4 weeks after vs before it — an
 * interrupted-time-series "before → after", never a dose suggestion. Stats are server-side
 * (`pack=med_change`). TWIN: Android SupplementsScreen `MedChangeCard`.
 */
export function MedChangeCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const analysis = useQuery({
    queryKey: ["trigger-analysis", familyId, memberId, "med_change"],
    queryFn: () => api.getTriggerAnalysis(familyId, memberId, "med_change", 180),
    enabled: !!familyId && !!memberId,
  });
  const [logOpen, setLogOpen] = useState(false);
  const a = analysis.data;
  const leftOut = tooManyReadings(a?.features_unavailable);
  const measured = (a?.findings ?? []).filter((f) => f.before != null && f.after != null);

  return (
    <SectionCard label="Titration tracker">
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="min-w-0 flex-1 text-sm text-muted-foreground">
            Record a dose change to see how your sleep, mood, energy and heart rate followed.
          </p>
          <Button variant="outline" size="sm" className="shrink-0" onClick={() => setLogOpen(true)}>
            <TrendingUp /> Log a change
          </Button>
        </div>

        {analysis.isLoading ? (
          <div className="flex justify-center py-4">
            <Spinner className="size-5" />
          </div>
        ) : a?.status === "locked" ? (
          <p className="rounded-xl border border-border bg-muted/40 p-3 text-sm text-muted-foreground">
            Log a dose change to start tracking its effect.
          </p>
        ) : a?.status === "ready" && measured.length > 0 ? (
          <div className="rounded-xl border border-border p-3">
            {a.change_label && (
              <p className="mb-2 text-sm font-medium">Since {a.change_label}:</p>
            )}
            <table className="w-full text-sm">
              <tbody>
                {measured.map((f) => (
                  <tr key={f.feature} className="border-t border-border first:border-t-0">
                    <td className="py-1.5 pr-2 font-medium">{f.label}</td>
                    <td className="py-1.5 pr-2 text-right tabular-nums text-muted-foreground">
                      {f.before} → {f.after}
                    </td>
                    <td className="py-1.5 text-right tabular-nums font-medium">
                      {f.delta != null && (f.delta > 0 ? `+${f.delta}` : f.delta)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : a?.status === "ready" ? (
          <p className="rounded-xl border border-border bg-muted/40 p-3 text-sm text-muted-foreground">
            Not enough daily data around your last change yet — keep logging your daily mood and
            energy so the before/after comparison can fill in.
          </p>
        ) : null}
        {leftOut && <p className="text-xs text-muted-foreground">{leftOut}</p>}

        <p className="text-xs text-muted-foreground">
          Describes what followed your doctor's change — it never suggests a dose.
        </p>
      </div>

      <DoseChangeDialog
        open={logOpen}
        onOpenChange={setLogOpen}
        familyId={familyId}
        memberId={memberId}
      />
    </SectionCard>
  );
}

function DoseChangeDialog({
  open,
  onOpenChange,
  familyId,
  memberId,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  familyId: string;
  memberId: string;
}) {
  const qc = useQueryClient();
  const [med, setMed] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [date, setDate] = useState(todayIso());

  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createEpisode>[1], Awaited<ReturnType<typeof api.createEpisode>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: memberId, endpoint: "episodes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createEpisode(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["trigger-analysis", familyId, memberId, "med_change"] });
      qc.invalidateQueries({ queryKey: ["episodes", familyId] });
      toast.success("Dose change logged");
      onOpenChange(false);
      setMed("");
      setFrom("");
      setTo("");
      setDate(todayIso());
    },
  });

  function submitSave() {
    const capturedBody = (() => { const change = [from, to].filter(Boolean).join(" → ");
const notes = [med, change].filter(Boolean).join(": ");
      return {
        member_id: memberId,
        started_at: doseChangeStart(date),
        kind: "dose_change",
        notes: notes || "Dose change",
      };
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }

  return (
    <GuardedDialog open={open} onOpenChange={onOpenChange} writes={[save]}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Log a dose change</DialogTitle>
        </DialogHeader>
        <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-4">
          <Field label="Medication" htmlFor="dc-med">
            <Input
              id="dc-med"
              placeholder="e.g. Sertraline"
              value={med}
              onChange={(e) => setMed(e.target.value)}
            />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="From" htmlFor="dc-from">
              <Input id="dc-from" placeholder="e.g. 50 mg" value={from} onChange={(e) => setFrom(e.target.value)} />
            </Field>
            <Field label="To" htmlFor="dc-to">
              <Input id="dc-to" placeholder="e.g. 100 mg" value={to} onChange={(e) => setTo(e.target.value)} />
            </Field>
          </div>
          <Field label="Date of change" htmlFor="dc-date">
            <Input id="dc-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </Field>
        </fieldset>
        <div className="mt-5 flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="ghost">Cancel</Button>
          </DialogClose>
          <Button onClick={() => submitSave()} disabled={!med.trim() || save.editsLocked}>
            {save.busy ? <Spinner className="size-4" /> : <Check />} Save
          </Button>
        </div>
      
<FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
</DialogContent>
    </GuardedDialog>
  );
}
