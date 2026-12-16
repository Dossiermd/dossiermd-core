import { useEffect, useRef, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ChoiceChipGroup } from "@/components/ui/choice-chip";
import { Combobox } from "@/components/ui/combobox";
import { Disclosure } from "@/components/ui/disclosure";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ConditionCodingField, isCodeableRecordType, useConditionCoding } from "@/components/ConditionCodingField";
import { ALLERGY_PATTERNS } from "@/lib/allergies";
import { api } from "@/lib/api";
import {
  codedTermLabel,
  codingAfterTitleEdit,
  RECORD_COPY,
  recordDateError,
  recordVocabulary,
  type RecordCoding,
  type RecordDatePrecision,
  type RecordFormValue,
} from "@/lib/records";
import { ONSET_COPY, onsetFormError, showsOnsetField, type OnsetPrecision } from "@/lib/recordOnset";
import { INTAKE_TIMINGS } from "@/lib/supplements";
import type { InheritancePattern, MedicalRecord, Member, RecordType } from "@/lib/types";
import { CATALOGUE_MIN_QUERY, CatalogueScopeNote, CatalogueSearchNotice, useCatalogueSearch } from "@/lib/useCatalogueSearch";

export const RECORD_TYPE_LABELS: Record<RecordType, string> = {
  condition: "Condition / diagnosis",
  medication: "Medication / prescription",
  allergy: "Allergy",
  intolerance: "Intolerance",
  procedure: "Procedure",
  visit: "Visit",
  incident: "Incident / injury",
  lab_result: "Lab result",
  immunization: "Immunization",
  family_history: "Family history",
  note: "Note",
};

/**
 * The ONE record editor's fields — Add record, the record detail's Edit, and the setup wizard's
 * record step. Controlled: the caller owns `value` and the write (keys, drafts, retries). Twins:
 * Android `RecordFormFields` (ui/WriteDialogs.kt) ↔ iOS `RecordFormFields` (Screens/WriteDialogs.swift),
 * with the model in lib/records.ts ↔ ui/Records.kt ↔ UI/Records.swift.
 *
 * `existing` makes it an editor of a saved record: the type is fixed and the saved code is kept,
 * replaced or cleared only by an explicit choice — a material rename asks first. `quick` keeps
 * only type, name and date (the wizard).
 */
export function RecordForm({
  familyId,
  member,
  value,
  onChange,
  existing,
  allowedTypes,
  busy = false,
  error,
  quick = false,
  idPrefix = "r",
  autoFocus = false,
  isHeld,
  afterTitle,
  hereditaryOpen = false,
}: {
  familyId: string;
  member: Pick<Member, "id">;
  value: RecordFormValue;
  onChange: (next: RecordFormValue) => void;
  existing?: MedicalRecord;
  allowedTypes: RecordType[];
  busy?: boolean;
  error?: ReactNode;
  quick?: boolean;
  idPrefix?: string;
  autoFocus?: boolean;
  /** True when the person already holds this catalogue suggestion ("Already added"). */
  isHeld?: (label: string, code: string, taxonomy: string) => boolean;
  /** Rendered right under the name (e.g. the "already added" notice). */
  afterTitle?: ReactNode;
  /** Open the "Hereditary & privacy" section from the start — the family-history capture, where
   *  "Relevant to blood relatives" and the age at onset are the point of the form. */
  hereditaryOpen?: boolean;
}) {
  const latest = useRef(value);
  latest.current = value;
  const id = (name: string) => `${idPrefix}-${name}`;
  const type = value.type;
  const vocabulary = recordVocabulary(type);
  const hasCode = !!existing?.code;

  const setTitle = (title: string) => {
    const v = latest.current;
    onChange({ ...v, title, coding: existing ? codingAfterTitleEdit(v.coding, hasCode, existing.title, title) : v.coding });
  };
  const coding = useConditionCoding({ familyId, memberId: member.id, type, enabled: true, title: value.title, setTitle, isHeld });
  // The picked catalogue concept rides in the value so the body builders stay pure.
  const picked: RecordCoding | null = coding.willCode && coding.match
    ? { code_system: coding.taxonomy, code: coding.codePreview, code_display: coding.match.label }
    : null;
  const pickedKey = picked ? `${picked.code_system}|${picked.code}|${picked.code_display}` : "";
  useEffect(() => {
    const v = latest.current;
    const currentKey = v.concept ? `${v.concept.code_system}|${v.concept.code}|${v.concept.code_display}` : "";
    if (currentKey === pickedKey) return;
    let next = v.coding;
    if (existing) {
      // A pick replaces; losing the pick (the name moved off it) falls back to the rename rule.
      next = picked ? "replace"
        : v.coding === "replace" ? codingAfterTitleEdit("preserve", hasCode, existing.title, v.title) : v.coding;
    }
    onChange({ ...v, concept: picked, coding: next });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pickedKey]);

  const set = (patch: Partial<RecordFormValue>) => onChange({ ...latest.current, ...patch });
  const detail = (key: string) => value.details[key] ?? "";
  const setDetail = (key: string, v: string) => set({ details: { ...latest.current.details, [key]: v } });
  const freeText = () => {
    coding.freeText();
    set(existing ? { coding: "clear", concept: null } : { concept: null });
  };
  const chooseCode = () => document.getElementById(id("title"))?.focus();

  const codingStatus = !existing ? undefined
    : value.coding === "choice_required" ? RECORD_COPY.codingChoiceRequired
      : value.coding === "clear" ? "Saved as free text"
        : value.coding === "preserve" && hasCode
          ? codedTermLabel(existing.code_system, existing.code, existing.code_display) ?? undefined
          : undefined;

  const isMed = type === "medication";
  const isReactive = type === "allergy" || type === "intolerance";
  const hasEnd = isMed || type === "condition";
  const dateError = recordDateError(value);
  const onsetOptions: { value: OnsetPrecision; label: string }[] = [
    { value: "years", label: ONSET_COPY.exact },
    { value: "approximate", label: ONSET_COPY.approximate },
    { value: "unknown", label: ONSET_COPY.unknown },
  ];
  // Only once something was typed: an empty known age already keeps Save disabled.
  const onsetError = value.onset_age !== "" ? onsetFormError(value.onset, value.onset_age) : null;
  const precisionOptions: { value: RecordDatePrecision; label: string }[] = [
    { value: "day", label: RECORD_COPY.precisionDay },
    { value: "year", label: RECORD_COPY.precisionYear },
    { value: "unknown", label: RECORD_COPY.precisionUnknown },
  ];

  return (
    <fieldset disabled={busy} className="space-y-4">
      {!existing && allowedTypes.length > 1 && (
        <Field label="Type" htmlFor={id("type")}>
          <Select id={id("type")} value={type}
            onChange={(e) => set({ type: e.target.value as RecordType, concept: null })}>
            {allowedTypes.map((t) => <option key={t} value={t}>{RECORD_TYPE_LABELS[t]}</option>)}
          </Select>
        </Field>
      )}

      {isCodeableRecordType(type) ? (
        <ConditionCodingField coding={coding} type={type} id={id("title")} title={value.title} autoFocus={autoFocus}
          required placeholder={vocabulary.titleExample} status={codingStatus} onFreeText={freeText}
          hideFreeText={value.coding === "choice_required"} />
      ) : isMed && !existing ? (
        <MedicationNameField familyId={familyId} id={id("title")} title={value.title} setTitle={setTitle} />
      ) : (
        <Field label="Title" htmlFor={id("title")}>
          <Input id={id("title")} required autoFocus={autoFocus} value={value.title}
            onChange={(e) => setTitle(e.target.value)} placeholder={vocabulary.titleExample} />
        </Field>
      )}
      {value.coding === "choice_required" && (
        <div className="-mt-2 space-y-2">
          <p role="alert" className="text-sm text-destructive">{RECORD_COPY.codingChoiceRequired}</p>
          <div className="flex flex-wrap gap-2">
            {isCodeableRecordType(type) && (
              <Button type="button" variant="outline" size="sm" onClick={chooseCode}>{RECORD_COPY.chooseCode}</Button>
            )}
            <Button type="button" variant="outline" size="sm" onClick={freeText}>{RECORD_COPY.saveFreeText}</Button>
          </div>
        </div>
      )}
      {afterTitle}

      {!quick && isMed && (
        <>
          <div className="grid grid-cols-3 gap-3">
            <Field label="Dose" htmlFor={id("dose")} hint="Optional.">
              <Input id={id("dose")} value={detail("dose")} onChange={(e) => setDetail("dose", e.target.value)} placeholder="500" />
            </Field>
            <Field label="Unit" htmlFor={id("dose-unit")}>
              <Input id={id("dose-unit")} value={detail("dose_unit")} onChange={(e) => setDetail("dose_unit", e.target.value)} placeholder="mg" />
            </Field>
            <Field label="Route" htmlFor={id("route")}>
              <Input id={id("route")} value={detail("route")} onChange={(e) => setDetail("route", e.target.value)} placeholder="oral" />
            </Field>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Frequency" htmlFor={id("freq")}>
              <Input id={id("freq")} value={detail("frequency")} onChange={(e) => setDetail("frequency", e.target.value)} placeholder="twice daily" />
            </Field>
            <Field label="Prescriber" htmlFor={id("presc")}>
              <Input id={id("presc")} value={detail("prescriber")} onChange={(e) => setDetail("prescriber", e.target.value)} />
            </Field>
          </div>
          <Field label="Take with food" htmlFor={id("intake")} hint="Optional.">
            <Select id={id("intake")} value={detail("intake_timing")} onChange={(e) => setDetail("intake_timing", e.target.value)}>
              {INTAKE_TIMINGS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </Select>
          </Field>
        </>
      )}

      {!quick && isReactive && (
        <>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Reaction" htmlFor={id("reaction")} hint="Optional.">
              <Input id={id("reaction")} value={detail("reaction")} onChange={(e) => setDetail("reaction", e.target.value)} placeholder="e.g. rash, bloating" />
            </Field>
            <Field label="Severity" htmlFor={id("severity")}>
              <Select id={id("severity")} value={detail("severity")} onChange={(e) => setDetail("severity", e.target.value)}>
                <option value="">—</option>
                <option value="mild">Mild</option>
                <option value="moderate">Moderate</option>
                <option value="severe">Severe</option>
                <option value="life-threatening">Life-threatening</option>
              </Select>
            </Field>
          </div>
          <Field label="Pattern" htmlFor={id("allergy-pattern")} hint="e.g. seasonal pollen vs a year-round allergy.">
            <Select id={id("allergy-pattern")} value={detail("pattern")} onChange={(e) => setDetail("pattern", e.target.value)}>
              {ALLERGY_PATTERNS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            </Select>
          </Field>
        </>
      )}

      {!quick && type === "procedure" && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Surgeon / clinician" htmlFor={id("surgeon")} hint="Optional.">
              <Input id={id("surgeon")} value={detail("surgeon")} onChange={(e) => setDetail("surgeon", e.target.value)} placeholder="Dr Smith" />
            </Field>
            <Field label="Facility" htmlFor={id("facility")} hint="Optional.">
              <Input id={id("facility")} value={detail("facility")} onChange={(e) => setDetail("facility", e.target.value)} placeholder="e.g. St Mary's Hospital" />
            </Field>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Body site" htmlFor={id("bodysite")} hint="Optional.">
              <Input id={id("bodysite")} value={detail("body_site")} onChange={(e) => setDetail("body_site", e.target.value)} placeholder="e.g. left knee" />
            </Field>
            <Field label="Outcome" htmlFor={id("outcome")}>
              <Select id={id("outcome")} value={detail("outcome")} onChange={(e) => setDetail("outcome", e.target.value)}>
                <option value="">—</option>
                <option value="successful">Successful</option>
                <option value="partial">Partial</option>
                <option value="complications">Complications</option>
                <option value="ongoing">Ongoing</option>
              </Select>
            </Field>
          </div>
          <Field label="Follow-up" htmlFor={id("followup")} hint="Optional — e.g. review in 6 weeks.">
            <Input id={id("followup")} value={detail("follow_up")} onChange={(e) => setDetail("follow_up", e.target.value)} />
          </Field>
        </div>
      )}

      {!quick && type === "incident" && (
        <div className="space-y-3">
          <Field label="Injury" htmlFor={id("injury")} hint="Optional — what was hurt.">
            <Input id={id("injury")} value={detail("injury")} onChange={(e) => setDetail("injury", e.target.value)} placeholder="e.g. bruised hip" />
          </Field>
          <div className="flex items-center gap-2">
            <Switch id={id("ervisit")} checked={detail("er_visit") === "true"}
              onCheckedChange={(on) => setDetail("er_visit", on ? "true" : "")} />
            <label htmlFor={id("ervisit")} className="text-sm text-muted-foreground">Seen in A&E / ER for this</label>
          </div>
        </div>
      )}

      <div className="space-y-2">
        <p className="text-sm font-medium" aria-hidden>{vocabulary.dateLabel}</p>
        <ChoiceChipGroup label={vocabulary.dateLabel} options={precisionOptions} value={value.precision}
          onChange={(precision) => set({ precision })} className="[&>button]:normal-case" />
        {/* Switching modes keeps what was typed in each, so switching back restores it. */}
        <div className="grid grid-cols-2 gap-3">
          {value.precision === "day" && (
            <Field label={RECORD_COPY.precisionDay} htmlFor={id("date")}>
              <Input id={id("date")} type="date" required value={value.occurred_on}
                aria-describedby={dateError ? id("date-error") : undefined}
                onChange={(e) => set({ occurred_on: e.target.value })} />
            </Field>
          )}
          {value.precision === "year" && (
            <Field label={RECORD_COPY.yearField} htmlFor={id("year")}>
              <Input id={id("year")} inputMode="numeric" pattern="[0-9]*" maxLength={4} required
                value={value.occurred_year} placeholder="e.g. 2015"
                aria-describedby={dateError ? id("date-error") : undefined}
                onChange={(e) => set({ occurred_year: e.target.value })} />
            </Field>
          )}
          {!quick && hasEnd && (
            <Field label={type === "condition" ? "Resolved" : "Ended"} htmlFor={id("end")} hint="Blank = ongoing.">
              <Input id={id("end")} type="date" value={value.ended_on} onChange={(e) => set({ ended_on: e.target.value })} />
            </Field>
          )}
        </div>
        {value.precision !== "unknown" && (
          <div className="flex items-center gap-2">
            <Switch id={id("approx")} checked={value.approximate} onCheckedChange={(approximate) => set({ approximate })} />
            <label htmlFor={id("approx")} className="text-sm text-muted-foreground">{RECORD_COPY.approximate}</label>
          </div>
        )}
        {dateError && <p id={id("date-error")} role="alert" className="text-sm text-destructive">{dateError}</p>}
      </div>

      {!quick && (
        <>
          <Field label="Notes" htmlFor={id("body")} hint="Optional.">
            <Textarea id={id("body")} value={value.body} onChange={(e) => set({ body: e.target.value })} />
          </Field>
          <Disclosure label="Hereditary & privacy" defaultOpen={hereditaryOpen}>
            <div className="flex items-start justify-between gap-4">
              <div>
                <label htmlFor={id("hered")} className="text-sm font-medium">{ONSET_COPY.hereditary}</label>
                <p id={id("hered-hint")} className="text-xs text-muted-foreground">{ONSET_COPY.hereditaryHint}</p>
              </div>
              <Switch id={id("hered")} checked={value.hereditary} aria-describedby={id("hered-hint")}
                onCheckedChange={(hereditary) => set({ hereditary })} />
            </div>
            {value.hereditary && (
              <Field label="Inheritance pattern" htmlFor={id("pattern")}>
                <Select id={id("pattern")} value={value.pattern}
                  onChange={(e) => set({ pattern: e.target.value as InheritancePattern })}>
                  <option value="unknown">Unknown</option>
                  <option value="autosomal_dominant">Autosomal dominant</option>
                  <option value="autosomal_recessive">Autosomal recessive</option>
                  <option value="x_linked">X-linked</option>
                  <option value="mitochondrial">Mitochondrial</option>
                  <option value="multifactorial">Multifactorial</option>
                </Select>
              </Field>
            )}
            {showsOnsetField(type, existing) && (
              <div className="space-y-2">
                <p className="text-sm font-medium" aria-hidden>{ONSET_COPY.field}</p>
                <ChoiceChipGroup label={ONSET_COPY.field} options={onsetOptions} value={value.onset}
                  onChange={(onset) => set({ onset })} className="[&>button]:normal-case" />
                {value.onset !== "unknown" && (
                  <Field label={ONSET_COPY.ageField} htmlFor={id("onset-age")}>
                    <Input id={id("onset-age")} inputMode="numeric" pattern="[0-9]*" maxLength={3} required
                      value={value.onset_age} placeholder="e.g. 42"
                      aria-describedby={onsetError ? id("onset-error") : undefined}
                      onChange={(e) => set({ onset_age: e.target.value })} />
                  </Field>
                )}
                {onsetError && <p id={id("onset-error")} role="alert" className="text-sm text-destructive">{onsetError}</p>}
              </div>
            )}
            <div className="flex items-start justify-between gap-4">
              <div>
                <label htmlFor={id("priv")} className="text-sm font-medium">Keep private</label>
                <p className="text-xs text-muted-foreground">
                  {value.priv === undefined ? "Uses the family privacy default." : "Never analysed by tools and never auto-shared."}
                </p>
              </div>
              <Switch id={id("priv")} checked={value.priv === true} onCheckedChange={(priv) => set({ priv })} />
            </div>
          </Disclosure>
        </>
      )}
      {error}
    </fieldset>
  );
}

/** The medication name with the same catalogue typeahead as the Medications page (kind
 *  "medication"): pick a listed name, or keep what you typed — a free-text name always saves. */
function MedicationNameField({
  familyId,
  id,
  title,
  setTitle,
}: {
  familyId: string;
  id: string;
  title: string;
  setTitle: (title: string) => void;
}) {
  const results = useCatalogueSearch({
    queryKey: ["supplement-catalog", familyId, "medication"],
    query: title,
    search: (text, signal) => api.searchSupplementCatalog(familyId, text, "medication", signal),
    enabled: !!familyId && title.trim().length >= CATALOGUE_MIN_QUERY,
  });
  const items = results.items.map((i) => ({
    label: i.name,
    hint: i.default_dose != null ? `${i.default_dose} ${i.default_unit ?? ""}`.trim() : undefined,
  }));
  return (
    <>
      <Field label="Medication" htmlFor={id} hint="Pick from the list, or type your own.">
        <Combobox id={id} value={title} onChange={setTitle} items={items} filter={false} placeholder="e.g. Metformin" />
      </Field>
      <CatalogueSearchNotice search={results} />
      <CatalogueScopeNote search={results} />
    </>
  );
}
