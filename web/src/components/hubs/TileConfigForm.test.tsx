import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import type { TileDraft } from "@/lib/hubEditor";
import type { HubSeries } from "@/lib/hubTypes";
import { TileConfigForm } from "./TileConfigForm";

afterEach(cleanup);

const series = [
  { ref: { domain: "measurement", key: "weight", field: "value" }, label: "Weight", unit: "kg", native_grain: "reading", cumulative: false, count: 40 },
  { ref: { domain: "sleep", key: "night", field: "duration" }, label: "Sleep duration", unit: "h", native_grain: "day", cumulative: false, count: 30 },
] as unknown as HubSeries[];

let latest: TileDraft | null = null;
function Harness({ initial }: { initial: TileDraft }) {
  const [d, setD] = useState(initial);
  latest = d;
  return <TileConfigForm draft={d} onChange={setD} series={series} packs={[]} />;
}

describe("TileConfigForm", () => {
  it("titles a tile after the series it shows until the user types a title", () => {
    render(<Harness initial={{ id: "t1", kind: "stat" }} />);
    fireEvent.change(screen.getByLabelText("Series"), { target: { value: "measurement|weight|value" } });
    expect(latest?.title).toBe("Weight");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Morning weight" } });
    fireEvent.change(screen.getByLabelText("Series"), { target: { value: "sleep|night|duration" } });
    expect(latest?.title).toBe("Morning weight");
  });

  it("greys out series a chart can't show", () => {
    render(<Harness initial={{ id: "t1", kind: "chart" }} />);
    const option = screen.getByRole("option", { name: /Sleep duration/ }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
  });

  it("won't pair a series with itself in a correlation", () => {
    render(<Harness initial={{ id: "t1", kind: "correlation", x: series[0].ref }} />);
    const second = screen.getByLabelText("Second series");
    const same = [...second.querySelectorAll("option")].find((o) => o.value === "measurement|weight|value") as HTMLOptionElement;
    expect(same.disabled).toBe(true);
  });

  it("gives a tile its own window", () => {
    render(<Harness initial={{ id: "t1", kind: "note", text: "x" }} />);
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "30d" } });
    expect(latest?.window).toEqual({ preset: "30d", start: null, end: null });
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "" } });
    expect(latest?.window).toBeNull();
  });
});

it("describes an empty filtered medication checklist without claiming no records", () => {
  render(<TileConfigForm draft={{ id: "meds", kind: "medications" }} onChange={() => {}} series={series} packs={[]} />);
  expect(screen.getByText("No items are available to select.")).toBeTruthy();
  expect(screen.queryByText("Nothing recorded for this person yet.")).toBeNull();
});
