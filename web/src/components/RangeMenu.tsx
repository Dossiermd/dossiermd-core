import { useRef } from "react";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { Select } from "@/components/ui/input";
import { pillFilter } from "@/components/ui/pillFilter";
import { TIME_RANGE_PRESETS, type TimeRangeSel } from "@/lib/timeRange";
import { addDays } from "@/lib/workouts";
import { today as todayIso } from "@/lib/utils";

const LABELS: Record<string, string> = {
  "7d": "7 days",
  "14d": "14 days",
  "30d": "30 days",
  "90d": "90 days",
  "1y": "1 year",
  all: "All time",
};

/** The time range as one pill that opens a list, for a page header where a full row of
 *  `TimeRangeChips` would push the health data down. Custom shows the same From/To row.
 *  TWIN: Android `RangeMenu` + `rangeMenuLabel` (ui/TimeRange.kt), iOS `RangeMenu` (UI/TimeRange.swift). */
export function RangeMenu({ value, onChange }: { value: TimeRangeSel; onChange: (v: TimeRangeSel) => void }) {
  // The close button on the custom row goes back to the preset it came from.
  const lastPreset = useRef("30d");
  if (value.preset !== "custom") lastPreset.current = value.preset;
  if (value.preset === "custom") {
    return <TimeRangeChips value={value} onChange={(v) => onChange(v.preset === "custom" ? v : { preset: lastPreset.current })} />;
  }
  return (
    <Select
      className={pillFilter(false)}
      value={value.preset}
      onChange={(e) => {
        const today = todayIso();
        onChange(e.target.value === "custom" ? { preset: "custom", start: addDays(today, -14), end: today } : { preset: e.target.value });
      }}
      aria-label="Time range"
    >
      {TIME_RANGE_PRESETS.map((p) => (
        <option key={p.key} value={p.key}>{LABELS[p.key] ?? p.label}</option>
      ))}
      <option value="custom">Custom…</option>
    </Select>
  );
}
