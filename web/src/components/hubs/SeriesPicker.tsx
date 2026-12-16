import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { HubCopy } from "@/lib/hubs";
import { refKey, type SeriesDomain } from "@/lib/hubEditor";
import type { HubSeries, SeriesRef } from "@/lib/hubTypes";

export const DOMAIN_LABELS: Record<SeriesDomain, string> = {
  measurement: "Measurements",
  lab: "Lab results",
  supplement: "Medications & supplements",
  dose: "Doses",
  sleep: "Sleep",
  mood: "Mood (journal)",
  nutrition: "Nutrition",
  exercise: "Exercise",
  episode: "Episodes",
  checkin: "Check-ins",
  assessment: "Questionnaires",
};
const DOMAIN_ORDER = Object.keys(DOMAIN_LABELS) as SeriesDomain[];

/** Pick one series this person HAS data for (`hub-series`), grouped by domain. Combinations the
 *  tile can't use are shown but disabled, so the reason is visible rather than the item vanishing. */
export function SeriesPicker({
  id,
  label,
  series,
  value,
  onChange,
  allowed,
}: {
  id: string;
  label: string;
  series: HubSeries[];
  value: SeriesRef | null | undefined;
  onChange: (s: HubSeries) => void;
  allowed?: (s: HubSeries) => boolean;
}) {
  const groups = DOMAIN_ORDER.map((d) => ({ d, items: series.filter((s) => s.ref.domain === d) })).filter(
    (g) => g.items.length > 0,
  );
  return (
    <Field label={label} htmlFor={id} hint={series.some((s) => !allowed || allowed(s)) ? undefined : HubCopy.noSelectableItems}>
      <Select
        id={id}
        value={value ? refKey(value) : ""}
        onChange={(e) => {
          const picked = series.find((s) => refKey(s.ref) === e.target.value);
          if (picked) onChange(picked);
        }}
      >
        <option value="" disabled>
          Choose…
        </option>
        {groups.map((g) => (
          <optgroup key={g.d} label={DOMAIN_LABELS[g.d]}>
            {g.items.map((s) => (
              <option key={refKey(s.ref)} value={refKey(s.ref)} disabled={allowed ? !allowed(s) : false}>
                {s.label}
                {s.unit ? ` (${s.unit})` : ""} · {s.count.toLocaleString()}
              </option>
            ))}
          </optgroup>
        ))}
      </Select>
    </Field>
  );
}
