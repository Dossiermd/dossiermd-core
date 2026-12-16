import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import type { ConditionConcept, RecordType } from "@/lib/types";
import { ALREADY_ADDED_LABEL } from "@/lib/conditionIdentity";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { isCodeableRecordType, RECORD_COPY } from "@/lib/records";

export { isCodeableRecordType };

/**
 * The coded condition/allergy picker behind "Add record" AND the setup wizard's record step — one
 * definition, so both store the same `code_system` / `code` / `code_display`. Twins:
 * `ConditionCatalogSelection` in Android/iOS `WriteDialogs`. A read never chooses or clears coding;
 * only a deliberate choice, a title edit or a scope change does.
 */
export function useConditionCoding({
  familyId,
  memberId,
  type,
  enabled,
  title,
  setTitle,
  isHeld,
}: {
  familyId: string;
  memberId: string;
  type: RecordType;
  /** The form is on screen (a dialog open, a wizard step showing). */
  enabled: boolean;
  title: string;
  setTitle: (title: string) => void;
  /** True when the person already holds this suggestion (shown as "Already added"). */
  isHeld?: (label: string, code: string, taxonomy: string) => boolean;
}) {
  const codeable = isCodeableRecordType(type);
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });
  // Server-side search as you type: the full ICD-10/SNOMED set lives behind the endpoint, so we
  // query it (debounced) rather than fetching everything. `category` scopes Condition vs Allergy.
  const category = type === "allergy" || type === "intolerance" ? "Allergy" : "Condition";
  const [debouncedQuery, setDebouncedQuery] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(title.trim()), 250);
    return () => clearTimeout(t);
  }, [title]);
  const taxonomy = usage.data?.preferred_taxonomy ?? "icd10";
  const scope = `${familyId}|${memberId}|${type}|${taxonomy}`;
  const [catalogRetry, setCatalogRetry] = useState<string>();
  const catalogIdentity = `${scope}|${debouncedQuery}`;
  const catalog = useFeatureQuery([], {
    queryKey: ["condition-catalog", scope, debouncedQuery, category],
    queryFn: ({ signal }) => api.conditionCatalog(familyId, { q: debouncedQuery, category }, signal),
    enabled: enabled && codeable && !!familyId,
    staleTime: 60 * 60_000,
  });
  const [selection, setSelection] = useState<{ concept: ConditionConcept; scope: string }>();
  const normalise = (value: string) => value.replace(/[\s\u0085]+/g, " ").trim().toLowerCase();
  const match = codeable && selection?.scope === scope &&
    normalise(selection.concept.label) === normalise(title) ? selection.concept : undefined;
  useEffect(() => { setSelection(undefined); }, [scope, enabled]);
  const concepts = debouncedQuery === title.trim() ? catalog.data?.concepts ?? [] : [];
  const changeTitle = (value: string) => {
    const chosen = concepts.find((c) => c.label === value);
    setSelection((old) => chosen ? { concept: chosen, scope } :
      old?.scope === scope && normalise(old.concept.label) === normalise(value) ? old : undefined);
    setTitle(value);
  };
  const codeFor = (c: ConditionConcept): string => {
    switch (taxonomy) {
      case "icd10": return c.icd10;
      case "snomed": return c.snomed;
      case "loinc": return c.loinc;
      default: return "";
    }
  };
  const taxonomyLabel = taxonomy === "snomed" ? "SNOMED CT" : taxonomy === "loinc" ? "LOINC" : "ICD-10";
  const codePreview = match ? codeFor(match) : "";
  const willCode = !!codePreview;
  const codingStatus = willCode ? `Coded as ${taxonomyLabel} ${codePreview}` :
    title.trim() ? "Saved as free text" : "Pick a listed term to code it, or type your own.";
  // Twins: Android/iOS ConditionCatalogSelection.alternatives; keep only other choices.
  const conceptItems = useMemo(
    () => concepts.filter((c) => c.label !== match?.label && !(codePreview && codeFor(c) === codePreview))
      .map((c) => ({
        label: c.label,
        hint: isHeld?.(c.label, codeFor(c), taxonomy) ? ALREADY_ADDED_LABEL
          : codeFor(c) ? `${taxonomyLabel} ${codeFor(c)}` : undefined,
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [concepts, taxonomy, match, codePreview, isHeld],
  );
  return {
    codeable, taxonomy, match, willCode, codePreview, codingStatus, conceptItems, changeTitle,
    freeText: () => setSelection(undefined),
    catalogFailed: catalog.isError || catalogRetry === catalogIdentity,
    retryCatalog: () => {
      setCatalogRetry(catalogIdentity);
      void catalog.refetch().finally(() => setCatalogRetry(undefined));
    },
    /** The coding fields a record create carries (empty when the title is free text). */
    codeFields: (): { code_system?: typeof taxonomy; code?: string; code_display?: string } =>
      willCode ? { code_system: taxonomy, code: codePreview, code_display: match!.label } : {},
  };
}

/** The title field of a codeable record: the catalogue combobox, its coding status, a retry when
 *  the catalogue could not be read, and the "save as free text" way out. An editor of a saved
 *  record passes its own `status` (the saved code's fate) and `onFreeText` (an explicit clear). */
export function ConditionCodingField({
  coding,
  type,
  id,
  title,
  autoFocus = false,
  required = false,
  placeholder = "e.g. Type 2 diabetes",
  status,
  onFreeText,
  hideFreeText = false,
}: {
  coding: ReturnType<typeof useConditionCoding>;
  type: RecordType;
  id: string;
  title: string;
  autoFocus?: boolean;
  required?: boolean;
  placeholder?: string;
  status?: string;
  onFreeText?: () => void;
  hideFreeText?: boolean;
}) {
  return (
    <>
      <Field
        label={type === "allergy" ? "Allergy" : "Condition"}
        htmlFor={id}
        hint="Pick a standard term to code it, or type your own."
      >
        <Combobox
          id={id}
          required={required}
          autoFocus={autoFocus}
          value={title}
          onChange={coding.changeTitle}
          items={coding.conceptItems}
          filter={false}
          hideExactMatch={!!coding.match}
          placeholder={placeholder}
        />
      </Field>
      <p role="status" aria-label="Coding status" aria-live="polite" aria-atomic="true"
        className="-mt-2 text-xs text-muted-foreground">{status ?? coding.codingStatus}</p>
      {coding.catalogFailed && (
        <>
          <p role="alert" className="text-sm text-destructive">{RECORD_COPY.codingError}</p>
          <Button type="button" variant="outline" size="sm" onClick={coding.retryCatalog}>Try again</Button>
        </>
      )}
      {!hideFreeText && (
        <Button type="button" variant="ghost" size="sm" onClick={onFreeText ?? coding.freeText}>{RECORD_COPY.saveFreeText}</Button>
      )}
    </>
  );
}
