import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MeasurementUnitField } from "./MeasurementUnitField";
import { METRICS } from "@/lib/schedule";
import { MEASUREMENT_REGISTRY_V1 } from "@/lib/units";

describe("MeasurementUnitField", () => {
  it.each(METRICS.filter((m) => m.value !== "other"))("$value offers exactly the registry units", ({ value: metric }) => {
    render(<MeasurementUnitField id="unit" metric={metric} unit="" onChange={vi.fn()} />);
    const select = screen.getByRole("combobox") as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(MEASUREMENT_REGISTRY_V1[metric].allowed_units);
    expect(screen.queryByRole("textbox")).toBeNull();
    if (metric === "inr") expect(select.options[0].textContent).toBe("No unit");
  });
  it.each([["Kilogrammes", "weight", "kg"], ["lbs", "weight", "lb"], ["MG/DL", "blood_glucose", "mg/dL"], ["deg F", "temperature", "°F"], ["  ", "blood_glucose", "mmol/L"]] as const)("displays %s as its allowed unit", (unit, metric, expected) => {
    render(<MeasurementUnitField id="unit" metric={metric} unit={unit} onChange={vi.fn()} />);
    expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe(expected);
  });
  it("keeps a stale unsupported spelling visible until an allowed unit is chosen", () => {
    const onChange = vi.fn();
    render(<MeasurementUnitField id="unit" metric="weight" unit="cups" onChange={onChange} />);
    const select = screen.getByRole("combobox") as HTMLSelectElement;
    expect(select.value).toBe("cups");
    expect(select.selectedOptions[0].disabled).toBe(true);
    fireEvent.change(select, { target: { value: "lb" } });
    expect(onChange).toHaveBeenCalledWith("lb");
  });
  it("allows text only for a custom metric", () => {
    const onChange = vi.fn();
    render(<MeasurementUnitField id="unit" metric="other" unit="cups" onChange={onChange} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "scoops" } });
    expect(onChange).toHaveBeenCalledWith("scoops");
    expect(screen.queryByRole("combobox")).toBeNull();
  });
});
