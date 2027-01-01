import { fireEvent, screen } from "@testing-library/react";
import { NEW_OWN_MEASUREMENT } from "@/lib/measurementPicker";
import { seriesLabel } from "@/lib/schedule";

/** Chooses a series (a metric, "other:<name>", or "other" for a new one) in the measurement form's list. */
export function pickMeasurement(series: string) {
  fireEvent.click(screen.getByRole("button", { name: "All measurements" }));
  const label = series === "other" ? NEW_OWN_MEASUREMENT : seriesLabel(series);
  const search = screen.getByRole("combobox", { name: "Search measurements" });
  fireEvent.change(search, { target: { value: label } });
  const option = screen.getAllByRole("option").find((o) => o.querySelector("span")?.textContent === label);
  if (!option) throw new Error(`${label} is not in the measurement list`);
  fireEvent.mouseDown(option);
}

/** The series the form's tiles show as chosen. */
export const pickedMeasurement = () => (screen.getByRole("radio", { checked: true }) as HTMLInputElement).value;
