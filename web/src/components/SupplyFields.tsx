import { DecimalInput } from "@/components/DecimalInput";
import { Disclosure } from "@/components/ui/disclosure";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import type { Schemas } from "@/lib/schema";
import {
  defaultSupplyUnit,
  formatQuantity,
  SUPPLY_COPY,
  SUPPLY_UNITS,
  supplyFormError,
  type SupplyFormFields,
  type SupplyUnit,
  unitLabel,
  warnDaysLabel,
} from "@/lib/supply";
import { formatDecimalInput, parseNumber } from "@/lib/utils";

/**
 * The add/edit dialog's "Track supply" section and the request it makes.
 * Every quantity is the server's; this only collects settings.
 * The rules Android's and iOS's add/edit dialogs mirror:
 *  - A new item, or one not tracked when the dialog opened, sends `supply` only while the switch
 *    is on, and then with `on_hand` (required to start tracking).
 *  - A tracked item sends `supply: null` when switched off, nothing while the unit and every
 *    setting still hold the VALUE it opened with ("1.0" is "1"; text typed and put back is no
 *    change), and otherwise ALL five settings (the object replaces what is stored).
 *  - `on_hand` opens on the current amount and is sent only when its value changed and it is not
 *    blank — or when the unit changes, which clears an unchanged count and needs a new one (422
 *    `supply_count_required`). An unchanged count that isn't needed is never checked: the server's
 *    amount can exceed what a person may type (a count plus refills).
 *  - The unit follows the item's form (`defaultSupplyUnit`) until the person picks one.
 *  - Scheduled items show the warn-days field, as-needed items warn-left; the hidden threshold is
 *    sent as the editor opened it (stored, else the default), so a stray edit there never counts.
 *  - Each field's error is `supplyFormError` over that field alone, the others valid.
 *  - A draft host hides the section; its editors then neither check nor send supply.
 */

type SupplySettings = Exclude<keyof SupplyFormFields, "on_hand">;
const SETTINGS: readonly SupplySettings[] = ["per_dose", "pack_size", "warn_days", "warn_left"];
const FIELD_ORDER: readonly (keyof SupplyFormFields)[] = ["on_hand", ...SETTINGS];
/** A new item's fields: one unit a dose, warn 7 days ahead; blanks take the server's defaults. */
const NEW_FIELDS: SupplyFormFields = { on_hand: "", per_dose: "1", pack_size: "", warn_days: "7", warn_left: "" };
/** Values every check accepts, so one field can be checked on its own. */
const VALID_FIELDS: SupplyFormFields = { on_hand: "0", per_dose: "1", pack_size: "", warn_days: "0", warn_left: "" };
/** The server's default warn-left when none is given: this many doses. */
const WARN_LEFT_DOSES = 5;

export interface SupplyDraft {
  /** The "Track how much I have" switch. */
  track: boolean;
  /** Null: follow the item's form until the person picks a unit. */
  unit: SupplyUnit | null;
  fields: SupplyFormFields;
  /** The stored supply the editor opened on (a tracked item), else null. */
  opened: { unit: string; fields: SupplyFormFields } | null;
}

const decimal = (n: number | null) => (n === null ? "" : formatDecimalInput(n));

/** The section as it opens: on a tracked item's stored settings and current amount, else off. */
export function supplyDraft(supply: Schemas["SupplyOut"] | null | undefined): SupplyDraft {
  if (!supply) return { track: false, unit: null, fields: NEW_FIELDS, opened: null };
  const fields: SupplyFormFields = {
    on_hand: decimal(supply.on_hand),
    per_dose: decimal(supply.per_dose),
    pack_size: decimal(supply.pack_size),
    warn_days: String(supply.warn_days),
    warn_left: decimal(supply.warn_left),
  };
  return { track: true, unit: supply.unit as SupplyUnit, fields, opened: { unit: supply.unit, fields } };
}

const unitOf = (d: SupplyDraft, form: string | null): SupplyUnit => d.unit ?? defaultSupplyUnit(form);

/** A count is needed to start tracking, or when the unit changes. */
const needsCount = (d: SupplyDraft, form: string | null) => !d.opened || unitOf(d, form) !== d.opened.unit;

/** Two field texts hold the same value: the same number, or (when either is no number) the same text. */
function sameValue(a: string, b: string): boolean {
  const x = parseNumber(a);
  const y = parseNumber(b);
  return x !== null && y !== null ? x === y : a.trim() === b.trim();
}

/** The count's value differs from the one the editor opened on (always, for a new item). */
const countChanged = (d: SupplyDraft) => !d.opened || !sameValue(d.fields.on_hand, d.opened.fields.on_hand);

/** The fields as sent: the threshold the pattern hides keeps what the editor opened on. */
function sentFields(d: SupplyDraft, asNeeded: boolean): SupplyFormFields {
  const base = d.opened?.fields ?? NEW_FIELDS;
  return asNeeded ? { ...d.fields, warn_days: base.warn_days } : { ...d.fields, warn_left: base.warn_left };
}

/** Each field's own problem while tracking is on (none while it is off). */
export function supplyFieldErrors(
  d: SupplyDraft,
  form: string | null,
  asNeeded: boolean,
): Partial<Record<keyof SupplyFormFields, string>> {
  if (!d.track) return {};
  const fields = sentFields(d, asNeeded);
  const out: Partial<Record<keyof SupplyFormFields, string>> = {};
  const required = needsCount(d, form);
  for (const key of FIELD_ORDER) {
    // An unchanged count that isn't needed is not sent, so it is not checked either.
    if (key === "on_hand" && !required && !countChanged(d)) continue;
    const error = supplyFormError({ ...VALID_FIELDS, [key]: fields[key] }, key === "on_hand" && required);
    if (error) out[key] = error;
  }
  return out;
}

/** Whether the section blocks Save. */
export function supplyBlocksSave(d: SupplyDraft, form: string | null, asNeeded: boolean): boolean {
  return Object.keys(supplyFieldErrors(d, form, asNeeded)).length > 0;
}

const optional = (raw: string) => (raw.trim() === "" ? null : parseNumber(raw));

/** The request's `supply`: an object, `null` (stop tracking), or undefined (leave it out). */
export function supplyBody(d: SupplyDraft, form: string | null, asNeeded: boolean): Schemas["SupplyIn"] | null | undefined {
  if (!d.track) return d.opened ? null : undefined;
  const unit = unitOf(d, form);
  const fields = sentFields(d, asNeeded);
  const opened = d.opened;
  if (opened && unit === opened.unit && !countChanged(d) && SETTINGS.every((k) => sameValue(fields[k], opened.fields[k]))) {
    return undefined;
  }
  const count = (needsCount(d, form) || countChanged(d)) && fields.on_hand.trim() !== "";
  return {
    unit,
    per_dose: parseNumber(fields.per_dose) ?? 0,
    pack_size: optional(fields.pack_size),
    warn_days: parseNumber(fields.warn_days) ?? 0,
    warn_left: optional(fields.warn_left),
    ...(count ? { on_hand: parseNumber(fields.on_hand) ?? 0 } : {}),
  };
}

/** The warn-days label's number: what is typed when it is a whole number of days, else the opened value. */
function warnDaysShown(d: SupplyDraft): number {
  const n = parseNumber(d.fields.warn_days);
  if (n !== null && Number.isInteger(n) && n >= 0 && n <= 90) return n;
  return parseNumber((d.opened?.fields ?? NEW_FIELDS).warn_days) ?? 0;
}

/** The collapsible section: switch, count, unit, per dose, refill size, the pattern's threshold. */
export function SupplyFields({
  value,
  onChange,
  idPrefix,
  form,
  asNeeded,
}: {
  value: SupplyDraft;
  onChange: (next: SupplyDraft) => void;
  idPrefix: string;
  /** The item's form, which suggests the unit until one is picked. */
  form: string | null;
  asNeeded: boolean;
}) {
  const errors = supplyFieldErrors(value, form, asNeeded);
  const unit = unitOf(value, form);
  const set = (key: keyof SupplyFormFields) => (raw: string) =>
    onChange({ ...value, fields: { ...value.fields, [key]: raw } });
  const setUnit = (next: SupplyUnit) => {
    // A new unit needs a new count: the amount the editor opened on is in the old unit.
    const clear = value.opened !== null && next !== value.opened.unit && !countChanged(value);
    onChange({ ...value, unit: next, fields: clear ? { ...value.fields, on_hand: "" } : value.fields });
  };
  const perDose = parseNumber(value.fields.per_dose);
  return (
    <Disclosure label={SUPPLY_COPY.section_title} defaultOpen={value.track}>
      <div className="flex items-center justify-between rounded-md border p-3">
        <p className="pr-3 text-sm font-medium">{SUPPLY_COPY.switch_label}</p>
        <Switch
          checked={value.track}
          onCheckedChange={(track) => onChange({ ...value, track })}
          aria-label={SUPPLY_COPY.switch_label}
        />
      </div>
      {value.track && (
        <>
          <DecimalInput id={`${idPrefix}-onhand`} label={SUPPLY_COPY.field_on_hand} value={value.fields.on_hand}
            onChange={set("on_hand")} error={errors.on_hand} />
          <Field label={SUPPLY_COPY.field_unit} htmlFor={`${idPrefix}-supplyunit`}>
            <Select id={`${idPrefix}-supplyunit`} value={unit} onChange={(e) => setUnit(e.target.value as SupplyUnit)}>
              {SUPPLY_UNITS.map((u) => (
                <option key={u} value={u}>
                  {unitLabel(u, 2)}
                </option>
              ))}
            </Select>
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <DecimalInput id={`${idPrefix}-perdose`} label={SUPPLY_COPY.field_per_dose} value={value.fields.per_dose}
              onChange={set("per_dose")} error={errors.per_dose} showHint={false} />
            <DecimalInput id={`${idPrefix}-packsize`} label={SUPPLY_COPY.field_pack_size} value={value.fields.pack_size}
              onChange={set("pack_size")} error={errors.pack_size} showHint={false} />
          </div>
          {asNeeded ? (
            <DecimalInput id={`${idPrefix}-warnleft`} label={SUPPLY_COPY.field_warn_left} value={value.fields.warn_left}
              onChange={set("warn_left")} error={errors.warn_left} showHint={false}
              placeholder={perDose !== null && perDose > 0 ? formatQuantity(WARN_LEFT_DOSES * perDose) : undefined} />
          ) : (
            <Field label={warnDaysLabel(warnDaysShown(value))} htmlFor={`${idPrefix}-warndays`} error={errors.warn_days}>
              <Input id={`${idPrefix}-warndays`} inputMode="numeric" value={value.fields.warn_days}
                aria-invalid={errors.warn_days ? true : undefined}
                onChange={(e) => set("warn_days")(e.target.value)} />
            </Field>
          )}
        </>
      )}
      <p className="text-xs text-muted-foreground">{SUPPLY_COPY.settings_hint}</p>
    </Disclosure>
  );
}
