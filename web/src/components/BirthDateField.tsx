import { useId, useRef, useState } from "react";
import { Combobox } from "@/components/ui/combobox";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/section";
import { lifeDatesProblem } from "@/lib/lifeDates";
import { today } from "@/lib/utils";

// Years newest → 1900 with an "age N" hint, so typing "1948" jumps straight there — no
// calendar-spelunking for a grandparent's birth year.
const CURRENT_YEAR = new Date().getFullYear();
const YEAR_ITEMS = Array.from({ length: CURRENT_YEAR - 1900 + 1 }, (_, i) => {
  const y = CURRENT_YEAR - i;
  return { label: String(y), hint: `age ${CURRENT_YEAR - y}` };
});
const TODAY = today(); // TZ-safe device-local date (UTC toISOString rolled over near midnight)

/**
 * Precision-aware date-of-birth control (the genealogy pattern): a segmented toggle between
 * **Exact date** (a native date input — best for children/growth charts) and **Year only**
 * (a type-to-jump year picker — best for older relatives where only the year is known).
 * Owns both `birthDate` (ISO) and `birthYear`, deriving/clearing the other as the mode changes,
 * so the two model fields never drift. Shared by the add + edit person flows.
 *
 * `allowUnknown` adds an **Unknown** choice — an explicit "nobody knows when they
 * were born" that clears both values, so nobody has to invent a year for a relative. Only for
 * people WITHOUT a login: a login's own row always has a birth, so callers pass it for managed
 * people only. `unknown` is the initial choice; `onChange` reports it on every change.
 * Twin: Android `BirthDateField` in ui/Pickers.kt. Unknown is web-only for now
 * (tracked as an issue).
 */
export function BirthDateField({
  birthDate,
  birthYear,
  deceased = false,
  onChange,
  required = false,
  hint,
  allowUnknown = false,
  unknown = false,
}: {
  birthDate: string;
  birthYear: string;
  deceased?: boolean;
  onChange: (v: { birthDate: string; birthYear: string; unknown: boolean }) => void;
  required?: boolean;
  hint?: string;
  allowUnknown?: boolean;
  unknown?: boolean;
}) {
  const [precision, setPrecision] = useState<"date" | "year" | "unknown">(
    allowUnknown && unknown ? "unknown" : birthDate ? "date" : birthYear ? "year" : "date",
  );
  // What was entered before choosing Unknown, brought back on leaving it. The tabs' selection
  // follows focus and ArrowLeft from "Exact date" wraps onto Unknown, so one stray key press
  // mustn't wipe a birth someone typed.
  const beforeUnknown = useRef({ birthDate: "", birthYear: "" });
  // The exact date in the field when the person left "Exact date" — brought back on return, but
  // only while the year is still that date's.
  const lastExactDate = useRef("");
  const problemId = useId();
  // The free-text year box accepts any four digits; say so at once when it's in the future or
  // too long ago for a living person (the forms check the rest). Shown whenever no
  // exact date backs the year, which is always the case in year mode.
  const yearProblem = birthDate
    ? null
    : lifeDatesProblem({
        birthDate: "",
        birthYear,
        deceased,
        deceasedOn: "",
        deceasedApproximate: false,
        today: today(),
      });

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label
          htmlFor={precision === "unknown" ? undefined : "bdf-input"}
          className="text-sm font-medium"
        >
          Date of birth{required ? "" : " (optional)"}
        </label>
        <Segmented
          size="sm"
          label="Precision of the date of birth"
          options={[
            { value: "date", label: "Exact date" },
            { value: "year", label: "Year only" },
            ...(allowUnknown ? [{ value: "unknown" as const, label: "Unknown" }] : []),
          ]}
          value={precision}
          onChange={(p) => {
            const from = precision === "unknown" ? beforeUnknown.current : { birthDate, birthYear };
            if (precision === "date") lastExactDate.current = birthDate;
            setPrecision(p);
            if (p === "unknown") {
              if (precision !== "unknown") beforeUnknown.current = { birthDate, birthYear };
              onChange({ birthDate: "", birthYear: "", unknown: true });
            } else if (p === "year") {
              // Keep a year (derive from the date if we had one); drop the exact date.
              onChange({
                birthDate: "",
                birthYear: from.birthYear || from.birthDate.slice(0, 4),
                unknown: false,
              });
            } else {
              // date → keep whatever we have; the date input owns birthDate + derived year.
              const last = lastExactDate.current;
              const restored = last && last.slice(0, 4) === from.birthYear ? last : "";
              onChange({ ...from, birthDate: from.birthDate || restored, unknown: false });
            }
          }}
        />
      </div>
      {precision === "unknown" ? (
        <p role="note" className="text-xs text-muted-foreground">
          Fine for a relative whose birth date isn't known. Age-based features (growth charts,
          vaccine timing, screening) stay off until you add it.
        </p>
      ) : precision === "date" ? (
        <Input
          id="bdf-input"
          type="date"
          required={required}
          max={TODAY}
          aria-describedby={yearProblem ? problemId : undefined}
          value={birthDate}
          onChange={(e) =>
            onChange({
              birthDate: e.target.value,
              birthYear: e.target.value.slice(0, 4),
              unknown: false,
            })
          }
        />
      ) : (
        <Combobox
          id="bdf-input"
          value={birthYear}
          onChange={(v) =>
            onChange({
              birthDate: "",
              birthYear: v.replace(/[^0-9]/g, "").slice(0, 4),
              unknown: false,
            })
          }
          items={YEAR_ITEMS}
          placeholder="Year of birth — type e.g. 1948"
          required={required}
          aria-invalid={!!yearProblem}
          aria-describedby={yearProblem ? problemId : undefined}
        />
      )}
      {yearProblem && (
        <p id={problemId} role="alert" className="text-xs text-destructive">
          {yearProblem.message}
        </p>
      )}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
