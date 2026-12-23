import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useContext, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { FormWriteError } from "@/components/FormWriteError";
import { createDuplicateReview, RegimenDuplicateReview, regimenConflictMessage } from "@/components/RegimenDuplicateReview";
import { doseDraft, doseOf } from "@/components/RegimenDoseFields";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import {
  applyPreset,
  defaultSchedule,
  normalizeForSave,
  resolvedTimeZone,
  SCHEDULE_PRESETS,
  type PresetKey,
} from "@/lib/doseSchedule";
import { sendRegimen } from "@/lib/regimenCreation";
import { isDefiniteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { CatalogueScopeNote, CatalogueSearchNotice, CATALOGUE_MIN_QUERY, useCatalogueSearch } from "@/lib/useCatalogueSearch";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, useReportDirty, useReportWritePending } from "./contexts";
import type { FollowUpProps } from "./followUps";

type MedicationBody = Parameters<typeof api.addSupplement>[1];

/** Quick-add of one REAL medication (`kind: "medication"`) for the signed-in person: a name from the
 *  same catalogue typeahead as the Medications page, and a schedule from the dose-schedule presets.
 *  It makes the same `api.addSupplement` call as `AddSupplementDialog`, with the same body shape
 *  (`buildCreateBody` there); everything the quick-add does not ask for takes the dialog's default. */
export function MedicationStep({ familyId, self, onDone, initialName = "", onNameChange, onLockedChange }: FollowUpProps & {
  /** The name already typed in the record step, which shows this form for its Medication type. */
  initialName?: string;
  onNameChange?: (name: string) => void;
  /** True while a save has no confirmed answer: leaving this form then would lose its retry. */
  onLockedChange?: (locked: boolean) => void;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const addRecap = useContext(StarterRecapContext);
  const [name, setName] = useState(initialName);
  const [preset, setPreset] = useState<PresetKey>("once");
  const setDirty = useReportDirty(name.trim() !== "");
  // "Keep private" defaults from the space's setting for a new item, as the Add dialog does. Until
  // that read has answered (or if it fails) the item is saved private: this step has no toggle to
  // fix it afterwards, and a medical value must never be exposed by default (Android fails closed).
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });

  const typed = name.trim();
  const results = useCatalogueSearch({
    queryKey: ["supplement-catalog", familyId, "medication"],
    query: name,
    search: (text, signal) => api.searchSupplementCatalog(familyId, text, "medication", signal),
    enabled: !!familyId && typed.length >= CATALOGUE_MIN_QUERY,
  });
  const items = results.items.map((i) => ({
    label: i.name,
    hint: i.default_dose != null ? `${i.default_dose} ${i.default_unit ?? ""}`.trim() : undefined,
  }));

  const buildBody = (): MedicationBody => {
    // A name that is exactly a listed medication is saved as that entry (dose, form, class, code),
    // like picking it in the dialog; any other name is saved as typed.
    const picked = results.items.find((i) => i.name.trim().toLowerCase() === typed.toLowerCase());
    const base = applyPreset(defaultSchedule(resolvedTimeZone()), preset);
    const schedule = normalizeForSave(base, base.tz ?? resolvedTimeZone());
    return {
      member_id: self.id,
      kind: "medication",
      name: typed,
      brand: null,
      // Only a whole suggestion: half a dose would be refused.
      ...(doseOf(doseDraft(picked?.default_dose, picked?.default_unit)) ?? { dose: null, dose_unit: null }),
      form: picked?.form ?? null,
      route: null,
      prescriber: null,
      source_url: null,
      nutrients: {},
      supplement_class: picked?.category ?? "other",
      unii_code: picked?.unii ?? null,
      unii_display: picked?.unii ? picked.name : null,
      started_on: today(),
      schedule,
      timing: null,
      intake_timing: null,
      is_course: false,
      ended_on: null,
      storage: null,
      exclude_from_processing: usage.data?.default_private ?? true,
    };
  };

  const write = useFormWrite<MedicationBody, Awaited<ReturnType<typeof api.addSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "addSupplement" },
    correctable: isDefiniteRefusal,
    failureMessage: (e) => regimenConflictMessage(e) ?? (e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : null),
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await sendRegimen(snapshot.body, (body) => api.addSupplement(snapshot.owner.familyId, body, { idempotencyKey: snapshot.key })),
    }),
    onAcknowledged: (ack, snapshot) => {
      void qc.invalidateQueries({ queryKey: ["supplements", familyId] });
      addRecap({
        kind: "medication",
        id: ack.outcome === "confirmed" ? ack.result?.id : undefined,
        label: snapshot.body.name ?? "",
        href: "/medications",
      });
      setDirty(false);
      onDone();
    },
  });

  useEffect(() => {
    const reset = () => { setName(""); setPreset("once"); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useReportWritePending(write.snapshot !== null);
  useEffect(() => { onLockedChange?.(write.editsLocked); }, [onLockedChange, write.editsLocked]);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  const errorId = "onboard-medication-write-error";
  const addButton = useRef<HTMLButtonElement>(null);
  const duplicate = createDuplicateReview(write, (body) => body, (_, body) => body);
  const submit = () => {
    if (write.editsLocked || !typed) return;
    const body = buildBody();
    write.correct(body);
    void write.submit(body);
  };

  return (
    <div className="w-full space-y-3 text-left" aria-describedby={write.error ? errorId : undefined}>
      <fieldset disabled={write.editsLocked} className="space-y-3">
        <Field label="Medication" htmlFor="ob-med-name" hint="Pick from the list, or type your own.">
          <Combobox
            id="ob-med-name"
            value={name}
            onChange={(next) => { setName(next); onNameChange?.(next); }}
            items={items}
            filter={false}
            placeholder="e.g. Metformin"
          />
        </Field>
        <CatalogueSearchNotice search={results} />
        <CatalogueScopeNote search={results} />
        <Field label="How often" htmlFor="ob-med-schedule">
          <Select id="ob-med-schedule" value={preset} onChange={(e) => setPreset(e.target.value as PresetKey)}>
            {SCHEDULE_PRESETS.map((p) => (
              <option key={p.key} value={p.key}>{p.label}</option>
            ))}
          </Select>
        </Field>
        <Button ref={addButton} className="w-full" onClick={submit} disabled={write.busy || write.editsLocked || !typed}>
          {write.busy ? <Spinner className="size-4 text-primary-foreground" /> : <Check />} Add medication
        </Button>
      </fieldset>
      {!duplicate.review && <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />}
      <RegimenDuplicateReview familyId={familyId} review={duplicate.review} returnFocus={addButton}
        onConfirm={duplicate.confirm} onBack={duplicate.back} />
    </div>
  );
}
