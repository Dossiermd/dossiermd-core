import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { sessionEpoch } from "@/lib/api";
import { useId } from "react";
import { useRef } from "react";
import { useEffect } from "react";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Dna, Lock, Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation } from "@/components/HistoryContinuation";
import { CLASSIFICATIONS, classificationTone, ZYGOSITIES } from "@/lib/genetics";
import { useMemberRoute } from "@/lib/memberRoute";
import type { Schemas } from "@/lib/schema";
import { formatDate } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

type Variant = Schemas["GeneticVariantOut"];

/**
 * Structured genetics — variant-level results (gene, classification, zygosity). The most
 * identifying data class in the app: everything clinical is encrypted, variants are Tier-2
 * by default (no agent/report/share path reads them), and they leave your device only via
 * your own portable archive. This page is person-scoped.
 */
export function GeneticsPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [confirm, setConfirm] = useState<Variant | null>(null);
  const [editing, setEditing] = useState<Variant | null>(null);
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/genetics", selfId });

  const variantsKey = ["genetics", familyId, activeMember];
  const readVariants = (page: Parameters<typeof api.listGeneticVariants>[2]) =>
    api.listGeneticVariants(familyId, { member_id: activeMember }, page);
  const variants = useFeatureQuery(["genetics"], {
    queryKey: variantsKey,
    queryFn: ({ signal }) => historyWindow(readVariants, signal),
    enabled: !!familyId && !!activeMember,
  });

  const del = useMutation({
    mutationFn: (id: string) => api.deleteGeneticVariant(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["genetics", familyId] });
      toast.success("Variant removed");
    },
    onError: () => toast.error("Could not remove variant."),
  });

  if (!activeUnit) return <LoadingScreen />;
  const person = members.data?.find((m) => m.id === activeMember);
  const all = variants.data?.items ?? [];

  return (
    <div className="">
      <PageHeader
        title="Genetics"
        description={
          person
            ? `Genetic test results for ${person.display_name}.`
            : "Structured genetic test results."
        }
        actions={
          person ? (
            <WriteGate>
              <VariantDialog familyId={familyId} memberId={person.id} />
            </WriteGate>
          ) : undefined
        }
      />

      <div className="mb-3 flex items-start gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
        <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
        <p>
          Genetic results are the most identifying data you can store. They're encrypted, kept
          out of the assistant and any shared report by default, and never leave your device
          except in your own encrypted archive.
        </p>
      </div>

      {variants.isLoading ? (
        <PageSkeleton kind="list" rows={4} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<Dna />}
          title="No variants recorded"
          description="Record variant-level results from a clinical panel or a consumer test — gene, classification and zygosity — kept strictly private."
          sample="list"
        />
      ) : (
        <SectionCard label="Variants">
          <DividedList>
            {all.map((v) => (
              <div key={v.id} className="flex items-start gap-3 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="font-mono text-sm font-semibold text-ink-1">{v.gene}</p>
                    {v.variant && (
                      <span className="font-mono text-xs text-muted-foreground">{v.variant}</span>
                    )}
                    {v.classification && (
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${classificationTone(v.classification)}`}
                      >
                        {v.classification}
                      </span>
                    )}
                    {!v.exclude_from_processing && (
                      <span className="rounded-full bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                        Processing enabled
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                    {v.zygosity && <span>{v.zygosity}</span>}
                    {v.condition && <span>{v.condition}</span>}
                    {v.lab && <span>{v.lab}</span>}
                    {v.tested_on && <span>Tested {formatDate(v.tested_on)}</span>}
                  </div>
                  {v.notes && <p className="mt-1 text-xs text-ink-2">{v.notes}</p>}
                </div>
                <WriteGate block>
                  <div className="flex shrink-0 gap-1">
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Edit ${v.gene}`}
                      onClick={() => setEditing(v)}
                    >
                      <Pencil />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Remove ${v.gene}`}
                      onClick={() => setConfirm(v)}
                    >
                      <Trash2 />
                    </Button>
                  </div>
                </WriteGate>
              </div>
            ))}
          </DividedList>
          <HistoryContinuation queryKey={variantsKey} history={variants.data} read={readVariants} />
        </SectionCard>
      )}

      <MedicalDisclaimer>
        A classification (e.g. "pathogenic") reflects a lab's interpretation at the time of
        testing and can change. Discuss any genetic result with a clinician or genetic
        counsellor.
      </MedicalDisclaimer>

      {editing && person && (
        <VariantDialog
          familyId={familyId}
          memberId={person.id}
          existing={editing}
          open
          onClose={() => setEditing(null)}
        />
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this variant?"
        description={confirm ? `The ${confirm.gene} variant will be removed.` : ""}
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </div>
  );
}

function VariantDialog({
  familyId,
  memberId,
  existing,
  open: forcedOpen,
  onClose,
}: {
  familyId: string;
  memberId: string;
  existing?: Variant;
  open?: boolean;
  onClose?: () => void;
}) {
  const [open, setOpen] = useState(forcedOpen ?? false);
  const [gene, setGene] = useState(existing?.gene ?? "");
  const [variant, setVariant] = useState(existing?.variant ?? "");
  const [zygosity, setZygosity] = useState(existing?.zygosity ?? "");
  const [classification, setClassification] = useState(existing?.classification ?? "");
  const [condition, setCondition] = useState(existing?.condition ?? "");
  const [lab, setLab] = useState(existing?.lab ?? "");
  const [notes, setNotes] = useState(existing?.notes ?? "");
  const [testedOn, setTestedOn] = useState(existing?.tested_on ?? "");
  const [allowProcessing, setAllowProcessing] = useState(
    existing ? !existing.exclude_from_processing : false,
  );
  const qc = useQueryClient();

  const reset = () => {
    setGene("");
    setVariant("");
    setZygosity("");
    setClassification("");
    setCondition("");
    setLab("");
    setNotes("");
    setTestedOn("");
    setAllowProcessing(false);
  };
  const close = () => {
    if (save.isPending || write.busy) return;
    if (!existing && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(false);
    onClose?.();
    // Create path only — the edit instance remounts per open and keeps its prefill.
    if (!existing) reset();
  };

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const buildBody = () => {
      const body = {
        member_id: memberId,
        gene: gene.trim(),
        variant: variant.trim() || (existing ? "" : null),
        zygosity: zygosity.trim() || (existing ? "" : null),
        classification: classification.trim() || (existing ? "" : null),
        condition: condition.trim() || (existing ? "" : null),
        lab: lab.trim() || (existing ? "" : null),
        notes: notes.trim() || (existing ? "" : null),
        tested_on: testedOn || null,
        exclude_from_processing: !allowProcessing,
      };
      return body;
  };
  const saved = () => {
      qc.invalidateQueries({ queryKey: ["genetics", familyId] });
      toast.success(existing ? "Variant updated" : "Variant recorded");
      setOpen(false); onClose?.(); if (!existing) reset();
  };
  const save = useMutation({
    mutationFn: () => api.updateGeneticVariant(familyId, existing!.id, buildBody()),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save this variant. Your details are still here."),
  });
  const write = useFormWrite<Parameters<typeof api.createGeneticVariant>[1], Awaited<ReturnType<typeof api.createGeneticVariant>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "genetic-variants" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createGeneticVariant(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null,
    onAcknowledged: saved,
  });
  const submit = () => {
    if (existing) { save.mutate(); return; }
    const body = buildBody();
    if (write.phase === "failed" && !write.editsLocked) write.correct(body);
    void write.submit(body);
  };
  const scope = [familyId, user?.id, epoch, memberId].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope; reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  const valid = gene.trim() !== "";

  return (
    <>
    <Dialog open={open} onOpenChange={(o) => (o ? setOpen(true) : close())}>
      {!existing && (
        <DialogTrigger asChild>
          <Button>
            <Dna /> Add variant
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        <form aria-describedby={write.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{existing ? "Edit variant" : "Add a variant"}</DialogTitle>
            <DialogDescription>
              A structured genetic result. Everything here is encrypted and kept out of any
              shared report or the assistant by default.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={!existing && write.editsLocked} className="mt-4 min-w-0 space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <Field label="Gene" htmlFor="gv-gene">
                <Input
                  id="gv-gene"
                  required
                  value={gene}
                  onChange={(e) => setGene(e.target.value)}
                  placeholder="e.g. BRCA1"
                  className="font-mono"
                />
              </Field>
              <Field label="Variant" htmlFor="gv-variant" hint="HGVS / rsID — optional.">
                <Input
                  id="gv-variant"
                  value={variant}
                  onChange={(e) => setVariant(e.target.value)}
                  placeholder="e.g. c.68_69delAG"
                  className="font-mono"
                />
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Classification" htmlFor="gv-class" hint="Optional.">
                <Combobox
                  id="gv-class"
                  value={classification}
                  onChange={setClassification}
                  items={CLASSIFICATIONS.map((c) => ({ label: c }))}
                  placeholder="e.g. Pathogenic"
                />
              </Field>
              <Field label="Zygosity" htmlFor="gv-zyg" hint="Optional.">
                <Combobox
                  id="gv-zyg"
                  value={zygosity}
                  onChange={setZygosity}
                  items={ZYGOSITIES.map((z) => ({ label: z }))}
                  placeholder="e.g. Heterozygous"
                />
              </Field>
            </div>
            <Field label="Associated condition" htmlFor="gv-cond" hint="Optional.">
              <Input
                id="gv-cond"
                value={condition}
                onChange={(e) => setCondition(e.target.value)}
                placeholder="e.g. Hereditary breast and ovarian cancer"
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Testing lab / product" htmlFor="gv-lab" hint="Optional.">
                <Input id="gv-lab" value={lab} onChange={(e) => setLab(e.target.value)} />
              </Field>
              <Field label="Tested on" htmlFor="gv-date" hint="Optional.">
                <Input
                  id="gv-date"
                  type="date"
                  value={testedOn}
                  onChange={(e) => setTestedOn(e.target.value)}
                />
              </Field>
            </div>
            <Field label="Notes" htmlFor="gv-notes" hint="Optional.">
              <Textarea id="gv-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            <label className="flex items-start gap-3 rounded-lg border border-border px-3 py-2.5">
              <Switch checked={allowProcessing} onCheckedChange={setAllowProcessing} />
              <span className="text-sm">
                <span className="font-medium text-ink-1">Allow processing</span>
                <span className="block text-xs text-muted-foreground">
                  Off by default (recommended). When off, this variant is Tier-2 — never read by
                  the assistant or included in any shared report.
                </span>
              </span>
            </label>
            <Button type="submit" className="w-full" disabled={!valid || (save.isPending || write.busy)}>
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {existing ? "Save changes" : "Add variant"}
            </Button>
          </fieldset>
          {!existing && <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form" cancelLabel="Keep editing" onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
