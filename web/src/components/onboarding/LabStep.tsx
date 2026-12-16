import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useContext, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DecimalInput } from "@/components/DecimalInput";
import { FormWriteError } from "@/components/FormWriteError";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { autoFlag, FLAG_LABEL, isCritical, onboardingRangeNote, referenceText } from "@/lib/labs";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { isDefiniteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { parseNumber, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, useReportDirty, useReportWritePending } from "./contexts";
import type { FollowUpProps } from "./followUps";

/** The analyte key a name that is not in the catalogue is saved under (AddLabPanelDialog `slug`). */
const slug = (s: string) => s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
const sameUnit = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

type PanelBody = Parameters<typeof api.createLabPanel>[1];

/** Quick-add of ONE lab result for the signed-in person. It is saved as a one-result panel through
 *  the same `api.createLabPanel` call as `AddLabPanelDialog` (panel type "custom", today's date);
 *  the full report is added later from Labs. The flag chip is `autoFlag` against the suggested
 *  range — a preview only: the server stores the flag it resolves itself. The suggested range it
 *  saves is shown, and sent as `ref_source: "suggested"` (TWIN: Android/iOS
 *  onboarding LabStep). */
export function LabStep({ familyId, self, onDone }: FollowUpProps) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const addRecap = useContext(StarterRecapContext);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [unit, setUnit] = useState("");
  const [unitTouched, setUnitTouched] = useState(false);
  const setDirty = useReportDirty(name.trim() !== "" || value.trim() !== "" || unit.trim() !== "");
  // "Keep private" defaults from the space's setting for a new item, as the Add dialog does. Until
  // that read has answered (or if it fails) the item is saved private: this step has no toggle to
  // fix it afterwards, and a medical value must never be exposed by default (Android fails closed).
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });
  // The catalogue only helps (suggestions, unit, reference range); a name it lacks still saves.
  const catalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId],
    queryFn: ({ signal }) => api.getLabCatalog(familyId, signal),
    staleTime: 60 * 60_000,
    enabled: !!familyId,
  });
  const analytes = catalog.data?.analytes ?? [];
  const typed = name.trim();
  const entry = analytes.find((a) => a.label.trim().toLowerCase() === typed.toLowerCase());

  const onName = (next: string) => {
    setName(next);
    if (unitTouched) return;
    const hit = analytes.find((a) => a.label.trim().toLowerCase() === next.trim().toLowerCase());
    setUnit(hit?.unit ?? "");
  };

  const number = parseNumber(value);
  const valueError = value.trim() !== "" && number === null ? "Enter a number using a dot or comma." : undefined;
  const valid = slug(typed) !== "" && number !== null;
  // The catalogue's range is only meaningful in the catalogue's own unit.
  const range = entry && sameUnit(unit, entry.unit) && (entry.ref_low != null || entry.ref_high != null)
    ? { low: entry.ref_low, high: entry.ref_high }
    : null;
  const rangeNote = entry && range
    ? onboardingRangeNote(
        referenceText({ analyte: entry.key, unit, ref_low: range.low, ref_high: range.high, ref_text: null }),
        unit.trim() || null,
      )
    : null;
  const flag = number === null ? null : autoFlag(number, range?.low ?? null, range?.high ?? null);
  const flagColor = flag && isCritical(flag)
    ? "text-red-600 dark:text-red-400"
    : flag === "high" || flag === "low" || flag === "abnormal"
      ? "text-amber-600 dark:text-amber-400"
      : "text-emerald-600 dark:text-emerald-400";

  const buildBody = (): PanelBody => ({
    member_id: self.id,
    panel_type: "custom",
    panel_name: entry?.label ?? typed,
    collected_on: today(),
    fasting: false,
    exclude_from_processing: usage.data?.default_private ?? true,
    results: [{
      analyte: entry?.key ?? slug(typed),
      value: number,
      unit: unit.trim() || undefined,
      ref_low: range?.low ?? undefined,
      ref_high: range?.high ?? undefined,
      ...(range ? { ref_source: "suggested" as const } : {}),
    }],
  });

  const write = useFormWrite<PanelBody, Awaited<ReturnType<typeof api.createLabPanel>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "lab-panels" },
    correctable: isDefiniteRefusal,
    failureMessage: (e) => (e instanceof ApiError && e.status >= 400 && e.status < 500 ? e.message : null),
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createLabPanel(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    onAcknowledged: (ack, snapshot) => {
      void qc.invalidateQueries({ queryKey: ["lab-panels", familyId] });
      void qc.invalidateQueries({ queryKey: ["lab-trend", familyId] });
      const shown = [snapshot.body.panel_name, value.trim(), unit.trim()].filter(Boolean).join(" ");
      addRecap({ kind: "lab", id: ack.outcome === "confirmed" ? ack.result?.id : undefined, label: shown, href: "/labs" });
      setDirty(false);
      onDone();
    },
  });

  useEffect(() => {
    const reset = () => { setName(""); setValue(""); setUnit(""); setUnitTouched(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useReportWritePending(write.snapshot !== null);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  const errorId = "onboard-lab-write-error";
  const submit = () => {
    if (write.editsLocked || !valid) return;
    const body = buildBody();
    write.correct(body);
    void write.submit(body);
  };

  return (
    <div className="w-full space-y-3 text-left" aria-describedby={write.error ? errorId : undefined}>
      <fieldset disabled={write.editsLocked} className="space-y-3">
        <Field label="Test name" htmlFor="ob-lab-name" hint="Pick from the list, or type your own.">
          <Combobox id="ob-lab-name" value={name} onChange={onName}
            items={analytes.map((a) => ({ label: a.label, hint: a.unit || undefined }))}
            placeholder="e.g. HbA1c" />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <DecimalInput id="ob-lab-value" label="Result" value={value} onChange={(raw) => setValue(raw)}
            error={valueError} />
          <Field label="Unit" htmlFor="ob-lab-unit">
            <Input id="ob-lab-unit" value={unit}
              onChange={(e) => { setUnit(e.target.value); setUnitTouched(true); }} />
          </Field>
        </div>
        {flag && flag !== "indeterminate" && (
          <p className={`text-xs font-medium ${flagColor}`}>{FLAG_LABEL[flag]}</p>
        )}
        {rangeNote && <p className="text-xs text-muted-foreground">{rangeNote}</p>}
        <p className="text-sm text-muted-foreground">You can add the full report later from Labs.</p>
        <Button className="w-full" onClick={submit} disabled={write.busy || write.editsLocked || !valid}>
          {write.busy ? <Spinner className="size-4 text-primary-foreground" /> : <Check />} Save result
        </Button>
      </fieldset>
      <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    </div>
  );
}
