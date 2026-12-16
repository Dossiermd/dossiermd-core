import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardList } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { IntakeWizard } from "@/components/IntakeWizard";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadingScreen } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useAuth } from "@/providers/AuthProvider";
import type { Schemas } from "@/lib/schema";
import type { Member } from "@/lib/types";

/**
 * The owner/member filling in a health history in-app. Opens the shared `IntakeWizard`
 * over the Tier-0 catalog; on Finish it POSTs one `IntakeAnswers` payload that the server
 * applies IMMEDIATELY to the person's chart (records/meds/allergies/…), then invalidates
 * the person's queries so the new data appears. Screeners are wired in from the
 * questionnaire catalog (the public filler omits them).
 */
export function IntakeDialog({
  familyId,
  member,
  trigger,
}: {
  familyId: string;
  member: Member;
  trigger?: ReactNode;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [generation, setGeneration] = useState(0);
  const [open, setOpen] = useState(false);

  const catalog = useQuery({
    queryKey: ["intake-catalog", familyId],
    queryFn: () => api.intakeCatalog(familyId),
    enabled: open,
  });
  // The scored screeners the catalog references by key (e.g. AUDIT-C) live in the
  // questionnaire catalog; fetch it so we can render them interactively in the wizard.
  const questionnaires = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId),
    enabled: open,
  });

  const screenerDefs = useMemo(() => {
    if (!catalog.data || !questionnaires.data) return undefined;
    const referenced = new Set(catalog.data.groups.flatMap((g) => g.screeners ?? []));
    return questionnaires.data.questionnaires.filter((q) => referenced.has(q.key));
  }, [catalog.data, questionnaires.data]);

  const write = useFormWrite<Schemas["IntakeAnswers"], Awaited<ReturnType<typeof api.submitIntake>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: member.id, endpoint: "intake-submissions" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.submitIntake(
      snapshot.owner.familyId, snapshot.owner.subjectId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    onAcknowledged: () => {
      // apply_intake touches records / demographics / meds / assessments / tree.
      for (const key of [
        ["records", familyId],
        ["member", familyId, member.id],
        ["members", familyId],
        ["tree", familyId],
        ["supplements", familyId],
        ["assessments", familyId],
        ["hereditary-risk", familyId],
        ["family-history", familyId],
      ]) {
        qc.invalidateQueries({ queryKey: key });
      }
      toast.success(`Health history added to ${member.display_name}'s profile`);
      setOpen(false);
      setGeneration((n) => n + 1);
    },
  });
  const onOpenChange = (next: boolean) => {
    if (!next && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next) { write.clear(); setGeneration((n) => n + 1); setReviewed(false); }
  };
  const ownerScope = [familyId, user?.id, epoch, member.id].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    setGeneration((n) => n + 1); setConfirmLeave(false); setReviewed(false);
  }, [ownerScope]);
  useEffect(() => {
    const clear = () => { setGeneration((n) => n + 1); setConfirmLeave(false); setReviewed(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  // Focus twin: Android IntakeWizard.kt FocusPresentation owns the entire wizard lifetime.
  // The wizard owns its fields above the modal subtree, which Radix destroys on close.
  const renderDialog = (wizard: ReactNode) => (
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Health history for {member.display_name}</DialogTitle>
          <DialogDescription>
            A guided questionnaire — conditions, medications, allergies, family history and more.
            Skip any section; nothing is saved until you finish. What you enter is added straight
            to {member.display_name}'s profile.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-2" aria-describedby={write.error ? "intake-write-error" : undefined}>
          {wizard}
          <FormWriteError id="intake-write-error" write={write} onRetry={write.retry} />
          {write.snapshot && !write.canRetry && !write.busy && <>
            <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
            {reviewed && <>
              <p>Starting a new entry could create duplicates if the earlier save completed.</p>
              <Button type="button" onClick={() => { write.startNewAfterReview(); setGeneration((n) => n + 1); setReviewed(false); }}>Start a new entry</Button>
            </>}
          </>}
        </div>
      </DialogContent>
  );
  return <>
    <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogTrigger asChild>
      {trigger ?? <Button variant="outline" size="sm"><ClipboardList /> Start health-history intake</Button>}
    </DialogTrigger>
    {catalog.isLoading || questionnaires.isLoading ? renderDialog(<LoadingScreen />)
      : catalog.isError || !catalog.data ? renderDialog(
        <p className="py-6 text-center text-sm text-muted-foreground">Couldn't load the questionnaire. Please try again.</p>,
      ) : <IntakeWizard key={`${ownerScope}:${generation}`} catalog={catalog.data} screenerDefs={screenerDefs}
        submitting={write.busy} editsLocked={write.editsLocked} submitLabel="Finish & save"
        reviewNote={`This will be added to ${member.display_name}'s profile right away.`}
        onSubmit={(answers) => {
          if (write.editsLocked) return;
          write.correct(answers); void write.submit(answers);
        }} renderContent={renderDialog} />}
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. If you reload or leave the page, check your saved history before starting again."
      confirmLabel="Leave" cancelLabel="Keep editing"
      onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
  </>;
}
