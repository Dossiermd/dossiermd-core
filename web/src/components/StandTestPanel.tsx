import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Check, HeartPulse } from "lucide-react";
import { useState, useId } from "react";
import { toast } from "sonner";
import { OrthostaticSummaryView } from "@/components/OrthostaticSummaryView";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { api, sessionEpoch } from "@/lib/api";
import type { Member } from "@/lib/types";

// A guided active-stand test: capture supine HR, then standing HR at these minutes.
const STAND_MINUTES = [1, 3, 5, 10];

/**
 * The POTS active-stand test panel: the orthostatic-HR-rise evidence pack (count, average/max/
 * latest delta, % meeting the ≥30 bpm criterion) + a trend chart + a guided stand-test logger.
 * Framed as organising your own measurements for a clinician — never a diagnosis. All stats are
 * server-side. TWIN: Android ConditionHubScreen `StandTestPanel`.
 */
export function StandTestPanel({ familyId, member, framed = true }: { familyId: string; member: Member; framed?: boolean }) {
  const summary = useQuery({
    queryKey: ["orthostatic-summary", familyId, member.id],
    queryFn: () => api.getOrthostaticSummary(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });
  const [logOpen, setLogOpen] = useState(false);
  const s = summary.data;

  const body = (
      <div className="space-y-4">
        <div className="flex items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground">
            The heart-rate rise from lying to standing, tracked over time — the evidence a
            clinician can review.
          </p>
          <WriteGate><Button variant="outline" size="sm" onClick={() => setLogOpen(true)}>
            <HeartPulse /> Log a test
          </Button></WriteGate>
        </div>

        {summary.isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner className="size-5" />
          </div>
        ) : (
          <OrthostaticSummaryView showControls summary={s} memberId={member.id} />
        )}


        <p className="flex items-start gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
          <Activity className="mt-0.5 size-3.5 shrink-0" />
          This organises your own measurements for a clinician — it is not a diagnosis of POTS
          or any condition.
        </p>
      </div>

  );
  const dialog = (
      <StandTestDialog
        open={logOpen}
        onOpenChange={setLogOpen}
        familyId={familyId}
        member={member}
      />
  );
  return framed ? <SectionCard label="Active-stand test">{body}{dialog}</SectionCard> : <>{body}{dialog}</>;
}

function StandTestDialog({
  open,
  onOpenChange,
  familyId,
  member,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  familyId: string;
  member: Member;
}) {
  const qc = useQueryClient();
  const [supine, setSupine] = useState("");
  const [hrs, setHrs] = useState<Record<number, string>>({});
  const [salt, setSalt] = useState(false);
  const [fluids, setFluids] = useState(false);

  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.createStandTest>[1], Awaited<ReturnType<typeof api.createStandTest>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: member.id, endpoint: "stand-tests" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.createStandTest(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["orthostatic-summary", familyId, member.id] });
      toast.success("Stand test logged");
      onOpenChange(false);
      setSupine("");
      setHrs({});
      setSalt(false);
      setFluids(false);
    },
  });

  function submitSave() {
    const capturedBody = (() => { 
      return {
        member_id: member.id,
        taken_at: new Date().toISOString(),
        supine_hr: Number(supine),
        readings: STAND_MINUTES.filter((m) => hrs[m]).map((m) => ({ minute: m, hr: Number(hrs[m]) })),
        salt,
        fluids,
      };
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }

  const canSave = Number(supine) > 0 && STAND_MINUTES.some((m) => Number(hrs[m]) > 0);

  return (
    <GuardedDialog open={open} onOpenChange={onOpenChange} unresolved={save.snapshot !== null}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Active-stand test</DialogTitle>
        </DialogHeader>
        <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Rest lying down for ~5 minutes and record your resting heart rate. Then stand and
            record your heart rate at each interval.
          </p>
          <Field label="Resting (lying) heart rate" htmlFor="supine-hr">
            <Input
              id="supine-hr"
              type="number"
              inputMode="numeric"
              placeholder="bpm"
              value={supine}
              onChange={(e) => setSupine(e.target.value)}
            />
          </Field>
          <div>
            <p className="mb-1.5 text-sm font-medium">Standing heart rate (bpm)</p>
            <div className="grid grid-cols-4 gap-2">
              {STAND_MINUTES.map((m) => (
                <Field key={m} label={`${m} min`} htmlFor={`hr-${m}`}>
                  <Input
                    id={`hr-${m}`}
                    type="number"
                    inputMode="numeric"
                    value={hrs[m] ?? ""}
                    onChange={(e) => setHrs((h) => ({ ...h, [m]: e.target.value }))}
                  />
                </Field>
              ))}
            </div>
          </div>
          <div className="space-y-2">
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>Salt-loaded beforehand</span>
              <Switch checked={salt} onCheckedChange={setSalt} aria-label="Salt-loaded" />
            </label>
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>Well-hydrated beforehand</span>
              <Switch checked={fluids} onCheckedChange={setFluids} aria-label="Well-hydrated" />
            </label>
          </div>
        </fieldset>
        <div className="mt-5 flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="ghost">Cancel</Button>
          </DialogClose>
          <Button onClick={() => submitSave()} disabled={!canSave || save.editsLocked}>
            {save.busy ? <Spinner className="size-4" /> : <Check />} Save
          </Button>
        </div>
      
<FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
</DialogContent>
    </GuardedDialog>
  );
}
