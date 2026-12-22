import { useState } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DOSE_NOT_KNOWN, regimenDose, REGIMEN_DOSE_PROMPT } from "@/lib/regimenCreation";
import { DOSE_UNITS } from "@/lib/supplements";
import { formatDecimalInput, parseNumber } from "@/lib/utils";

/** The dose as the form holds it. */
export interface DoseDraft {
  amount: string;
  unit: string;
  unknown: boolean;
}

/** A stored, suggested or drafted dose in the form's shape, a half-filled pair included. `unknown`
 *  is for an item already saved without a dose; a new one is never answered for the person. */
export const doseDraft = (dose?: number | null, unit?: string | null, unknown = false): DoseDraft => ({
  amount: dose != null ? formatDecimalInput(dose) : "",
  unit: unit ?? "",
  unknown: unknown && dose == null && !unit,
});

export const doseOf = (d: DoseDraft) => regimenDose(d.amount, d.unit, d.unknown);

const amountError = (raw: string): string | undefined => {
  if (!raw.trim()) return undefined;
  const value = parseNumber(raw);
  return value === null ? "Enter a number using a dot or comma." : value <= 0 ? "Enter an amount above zero." : undefined;
};

/** The one dose group of the medication and supplement forms: amount, unit and "Dose not known".
 *  Callers hold Save while `doseOf` is null. TWIN: Android ui/RegimenCreation.kt ↔ iOS
 *  UI/RegimenDoseFields.swift. */
export function RegimenDoseFields({
  value,
  onChange,
  idPrefix,
}: {
  value: DoseDraft;
  onChange: (next: DoseDraft) => void;
  idPrefix: string;
}) {
  const promptId = `${idPrefix}-dose-prompt`;
  return (
    <fieldset className="space-y-2" aria-describedby={promptId}>
      <legend className="sr-only">Dose</legend>
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput
          id={`${idPrefix}-dose`}
          label="Dose"
          value={value.amount}
          onChange={(amount) => onChange({ ...value, amount })}
          error={amountError(value.amount)}
          disabled={value.unknown}
          placeholder="e.g. 500"
        />
        <Field label="Dose unit" htmlFor={`${idPrefix}-unit`}>
          <DoseUnitField
            id={`${idPrefix}-unit`}
            value={value.unit}
            onChange={(unit) => onChange({ ...value, unit })}
            disabled={value.unknown}
          />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={value.unknown}
          onChange={(e) => onChange({ amount: "", unit: "", unknown: e.target.checked })}
        />
        {DOSE_NOT_KNOWN}
      </label>
      {/* Always mounted, so it is announced when half a dose is all there is. */}
      <p id={promptId} aria-live="polite" className="text-xs text-muted-foreground">
        {doseOf(value) ? "" : REGIMEN_DOSE_PROMPT}
      </p>
    </fieldset>
  );
}

/** Dose-unit picker — a dropdown of common units (mg/mcg/IU/mL/…) instead of a free-text field,
 *  with an "Other…" escape that reveals a small input for a rare unlisted unit. */
function DoseUnitField({
  value,
  onChange,
  id,
  disabled,
}: {
  value: string;
  onChange: (v: string) => void;
  id?: string;
  disabled?: boolean;
}) {
  const [custom, setCustom] = useState(!!value && !DOSE_UNITS.includes(value));
  if (custom) {
    return (
      <div className="flex gap-1.5">
        <Input
          id={id}
          value={value}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
          placeholder="custom unit"
          // eslint-disable-next-line jsx-a11y/no-autofocus
          autoFocus
        />
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={disabled}
          onClick={() => {
            setCustom(false);
            onChange("");
          }}
        >
          List
        </Button>
      </div>
    );
  }
  return (
    <Select
      id={id}
      value={value}
      disabled={disabled}
      onChange={(e) => {
        if (e.target.value === "__custom") {
          setCustom(true);
          onChange("");
        } else {
          onChange(e.target.value);
        }
      }}
    >
      <option value="">Unit…</option>
      {DOSE_UNITS.map((u) => (
        <option key={u} value={u}>
          {u}
        </option>
      ))}
      <option value="__custom">Other…</option>
    </Select>
  );
}
