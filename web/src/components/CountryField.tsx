import { useMemo } from "react";
import { Field } from "@/components/ui/label";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { COUNTRIES, COUNTRY_ALIASES } from "@/lib/countries";

/**
 * THE country picker. One concept, one component — signup, invite acceptance and
 * Settings → Profile all render this, so the option list, the placeholder and the strict
 * no-free-text behaviour can't drift between them.
 *
 * `SearchableSelect` only ever commits a value from `options`, which is what keeps the
 * field self-declared but valid: the server independently validates against the same
 * ISO-3166 set (`app/localization.py`), and a client is not a trust boundary.
 */

/** The full ISO-3166 list as picker options. Built once at module scope. */
export const COUNTRY_OPTIONS = COUNTRIES.map((c) => ({
  value: c.code,
  label: c.name,
  hint: c.code,
  keywords: COUNTRY_ALIASES[c.code] ?? [],
}));

const NOT_SET = { value: "", label: "— Not set —" };

export function CountryField({
  id = "country",
  value,
  onChange,
  label = "Country",
  hint,
  error,
  allowUnset = false,
  className = "w-64",
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  label?: string;
  hint?: string;
  error?: string;
  /** Settings allows clearing the field; account creation requires a real answer. */
  allowUnset?: boolean;
  className?: string;
}) {
  const options = useMemo(
    () => (allowUnset ? [NOT_SET, ...COUNTRY_OPTIONS] : COUNTRY_OPTIONS),
    [allowUnset],
  );

  return (
    <Field label={label} htmlFor={id} hint={hint} error={error}>
      <SearchableSelect
        id={id}
        aria-label={label}
        className={className}
        value={value}
        onChange={onChange}
        options={options}
        placeholder="Search countries…"
      />
    </Field>
  );
}
