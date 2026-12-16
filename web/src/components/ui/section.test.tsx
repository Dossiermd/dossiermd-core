import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ListRow, SectionCard, Segmented } from "./section";

afterEach(cleanup);

/**
 * There is no layout in jsdom, so these pin the CLASS
 * contract; the real acceptance is a browser check at 320/390 px.
 */
describe("SectionCard header", () => {
  it("wraps, so a wide action drops under its label instead of widening the page", () => {
    render(
      <SectionCard label="Generational" action={<button type="button">Pedigree</button>}>
        body
      </SectionCard>,
    );
    const header = screen.getByText("Generational").parentElement!;
    expect(header.contains(screen.getByRole("button", { name: "Pedigree" }))).toBe(true);
    expect(header.classList.contains("flex-wrap")).toBe(true);
  });
});

describe("ListRow wrap", () => {
  it("with `wrap`, the title and subtitle wrap instead of truncating", () => {
    render(<ListRow wrap title="DTaP (diphtheria, tetanus, pertussis)" subtitle="Dose 4 of 5" />);
    for (const text of ["DTaP (diphtheria, tetanus, pertussis)", "Dose 4 of 5"]) {
      const el = screen.getByText(text);
      expect(el.classList.contains("truncate")).toBe(false);
      expect(el.classList.contains("[overflow-wrap:anywhere]")).toBe(true);
    }
  });

  it("guard: without `wrap`, the title and subtitle still truncate (default unchanged)", () => {
    render(<ListRow title="Hepatitis B" subtitle="Birth dose" />);
    for (const text of ["Hepatitis B", "Birth dose"]) {
      const el = screen.getByText(text);
      expect(el.classList.contains("truncate")).toBe(true);
      expect(el.classList.contains("[overflow-wrap:anywhere]")).toBe(false);
    }
  });
});

/**
 * `Segmented` renders `role="tablist"`, which promises the WAI-ARIA Tabs keyboard contract —
 * and did not keep it. Every tab was a tab stop and the arrow keys were inert, so on the
 * Measurements page (25 metric tabs) a keyboard user needed 24 Tab presses to reach the chart,
 * and a screen-reader user's arrow keys did nothing at all.
 */
const OPTIONS = [
  { value: "weight", label: "Weight" },
  { value: "height", label: "Height" },
  { value: "bmi", label: "BMI" },
];

function setup(value = "weight") {
  const onChange = vi.fn();
  render(<Segmented options={OPTIONS} value={value} onChange={onChange} label="Metric" />);
  return { onChange };
}

describe("Segmented keyboard support", () => {
  it("puts ONLY the selected tab in the tab order (roving tabindex)", () => {
    setup("height");
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((t) => t.getAttribute("tabindex"))).toEqual(["-1", "0", "-1"]);
  });

  it("moves selection with the arrow keys", () => {
    const { onChange } = setup("weight");
    fireEvent.keyDown(screen.getAllByRole("tab")[0], { key: "ArrowRight" });
    expect(onChange).toHaveBeenCalledWith("height");

    onChange.mockClear();
    fireEvent.keyDown(screen.getAllByRole("tab")[0], { key: "ArrowLeft" });
    expect(onChange).toHaveBeenCalledWith("bmi"); // wraps
  });

  it("jumps to the ends with Home and End", () => {
    const { onChange } = setup("height");
    fireEvent.keyDown(screen.getAllByRole("tab")[1], { key: "End" });
    expect(onChange).toHaveBeenCalledWith("bmi");

    onChange.mockClear();
    fireEvent.keyDown(screen.getAllByRole("tab")[1], { key: "Home" });
    expect(onChange).toHaveBeenCalledWith("weight");
  });

  it("moves focus with selection, so the arrows don't leave focus behind", () => {
    setup("weight");
    const tabs = screen.getAllByRole("tab");
    tabs[0].focus();
    fireEvent.keyDown(tabs[0], { key: "ArrowRight" });
    expect(document.activeElement).toBe(tabs[1]);
  });

  it("ignores keys that aren't part of the pattern", () => {
    const { onChange } = setup();
    fireEvent.keyDown(screen.getAllByRole("tab")[0], { key: "a" });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("still selects on click", () => {
    const { onChange } = setup();
    fireEvent.click(screen.getByRole("tab", { name: "BMI" }));
    expect(onChange).toHaveBeenCalledWith("bmi");
  });

  it("names the group and links it to the panel it controls", () => {
    const onChange = vi.fn();
    render(
      <Segmented
        options={OPTIONS}
        value="weight"
        onChange={onChange}
        label="Metric"
        panelId="metric-panel"
      />,
    );
    expect(screen.getByRole("tablist", { name: "Metric" })).toBeTruthy();
    for (const tab of screen.getAllByRole("tab"))
      expect(tab.getAttribute("aria-controls")).toBe("metric-panel");
  });

  it("keeps a tab stop when `value` matches nothing (otherwise the group is unreachable)", () => {
    const onChange = vi.fn();
    render(<Segmented options={OPTIONS} value="nonexistent" onChange={onChange} />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs.filter((t) => t.getAttribute("tabindex") === "0")).toHaveLength(1);
  });
});
