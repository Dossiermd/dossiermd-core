import { Input, Select } from "@/components/ui/input";
import type { MetricType } from "@/lib/types";
import { metricDefinition, normaliseMeasurementUnit } from "@/lib/units";

/** Twin: Android AddMeasurementDialog.kt ↔ iOS PersonScreen.swift MeasurementUnitField. */
export function MeasurementUnitField({ metric, unit, onChange, id, disabled, invalid, describedBy }: {
  metric: MetricType;
  unit: string;
  onChange: (unit: string) => void;
  id: string;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
}) {
  const props = { id, disabled, "aria-invalid": invalid || undefined, "aria-describedby": describedBy };
  if (metric === "other") return <Input {...props} placeholder="Optional (e.g. mmol/L, score)" value={unit} onChange={(e) => onChange(e.target.value)} />;
  const options = metricDefinition(metric)?.allowed_units ?? [];
  const selected = normaliseMeasurementUnit(metric, unit);
  return (
    <Select {...props} value={selected ?? unit} onChange={(e) => onChange(e.target.value)}>
      {selected === null && <option value={unit} disabled>{unit}</option>}
      {options.map((u) => <option key={u} value={u}>{u || "No unit"}</option>)}
    </Select>
  );
}
