import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Dna, Lock, Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { RecordDialog, useRecordDialog } from "@/components/RecordDialog";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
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
          onOpenChange={(o) => !o && setEditing(null)}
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

function variantFields(v?: Variant) {
  return {
    gene: v?.gene ?? "",
    variant: v?.variant ?? "",
    zygosity: v?.zygosity ?? "",
    classification: v?.classification ?? "",
    condition: v?.condition ?? "",
    lab: v?.lab ?? "",
    notes: v?.notes ?? "",
    testedOn: v?.tested_on ?? "",
    allowProcessing: v ? !v.exclude_from_processing : false,
  };
}

function VariantDialog({
  familyId,
  memberId,
  existing,
  open,
  onOpenChange,
}: {
  familyId: string;
  memberId: string;
  existing?: Variant;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [f, setF] = useState(() => variantFields(existing));
  const set = (patch: Partial<typeof f>) => setF((old) => ({ ...old, ...patch }));
  const dialog = useRecordDialog<Schemas["GeneticVariantCreate"], Variant>({
    familyId,
    subjectId: memberId,
    endpoint: "genetic-variants",
    editing: !!existing,
    open,
    onOpenChange,
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createGeneticVariant(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    update: (body) => api.updateGeneticVariant(familyId, existing!.id, body),
    reset: () => setF(variantFields()),
    refresh: [["genetics", familyId]],
    messages: {
      added: "Variant recorded",
      updated: "Variant updated",
      updateFailed: "Could not save this variant. Your details are still here.",
    },
  });
  const submit = () => {
    const text = (s: string) => s.trim() || (existing ? "" : null);
    dialog.save({
      member_id: memberId,
      gene: f.gene.trim(),
      variant: text(f.variant),
      zygosity: text(f.zygosity),
      classification: text(f.classification),
      condition: text(f.condition),
      lab: text(f.lab),
      notes: text(f.notes),
      tested_on: f.testedOn || null,
      exclude_from_processing: !f.allowProcessing,
    });
  };

  return (
    <RecordDialog
      dialog={dialog}
      trigger={
        <Button>
          <Dna /> Add variant
        </Button>
      }
      title={existing ? "Edit variant" : "Add a variant"}
      description="A structured genetic result. Everything here is encrypted and kept out of any shared report or the assistant by default."
      valid={f.gene.trim() !== ""}
      submitLabel={existing ? "Save changes" : "Add variant"}
      onSubmit={submit}
    >
      <div className="grid grid-cols-2 gap-3">
        <Field label="Gene" htmlFor="gv-gene">
          <Input
            id="gv-gene"
            required
            value={f.gene}
            onChange={(e) => set({ gene: e.target.value })}
            placeholder="e.g. BRCA1"
            className="font-mono"
          />
        </Field>
        <Field label="Variant" htmlFor="gv-variant" hint="HGVS / rsID — optional.">
          <Input
            id="gv-variant"
            value={f.variant}
            onChange={(e) => set({ variant: e.target.value })}
            placeholder="e.g. c.68_69delAG"
            className="font-mono"
          />
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Classification" htmlFor="gv-class" hint="Optional.">
          <Combobox
            id="gv-class"
            value={f.classification}
            onChange={(classification) => set({ classification })}
            items={CLASSIFICATIONS.map((c) => ({ label: c }))}
            placeholder="e.g. Pathogenic"
          />
        </Field>
        <Field label="Zygosity" htmlFor="gv-zyg" hint="Optional.">
          <Combobox
            id="gv-zyg"
            value={f.zygosity}
            onChange={(zygosity) => set({ zygosity })}
            items={ZYGOSITIES.map((z) => ({ label: z }))}
            placeholder="e.g. Heterozygous"
          />
        </Field>
      </div>
      <Field label="Associated condition" htmlFor="gv-cond" hint="Optional.">
        <Input
          id="gv-cond"
          value={f.condition}
          onChange={(e) => set({ condition: e.target.value })}
          placeholder="e.g. Hereditary breast and ovarian cancer"
        />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Testing lab / product" htmlFor="gv-lab" hint="Optional.">
          <Input id="gv-lab" value={f.lab} onChange={(e) => set({ lab: e.target.value })} />
        </Field>
        <Field label="Tested on" htmlFor="gv-date" hint="Optional.">
          <Input
            id="gv-date"
            type="date"
            value={f.testedOn}
            onChange={(e) => set({ testedOn: e.target.value })}
          />
        </Field>
      </div>
      <Field label="Notes" htmlFor="gv-notes" hint="Optional.">
        <Textarea id="gv-notes" value={f.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
      <label className="flex items-start gap-3 rounded-lg border border-border px-3 py-2.5">
        <Switch checked={f.allowProcessing} onCheckedChange={(allowProcessing) => set({ allowProcessing })} />
        <span className="text-sm">
          <span className="font-medium text-ink-1">Allow processing</span>
          <span className="block text-xs text-muted-foreground">
            Off by default (recommended). When off, this variant is Tier-2 — never read by
            the assistant or included in any shared report.
          </span>
        </span>
      </label>
    </RecordDialog>
  );
}
