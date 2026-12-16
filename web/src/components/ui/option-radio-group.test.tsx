import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OptionRadioGroup } from "./option-radio-group";

// PHQ-9's shared frequency scale — the shape this control exists for.
const OPTIONS = [
  { label: "Not at all", value: 0 },
  { label: "Several days", value: 1 },
  { label: "More than half the days", value: 2 },
  { label: "Nearly every day", value: 3 },
];

afterEach(cleanup);

function setup(value: number | undefined = undefined) {
  const onChange = vi.fn();
  const utils = render(
    <OptionRadioGroup
      label="Little interest or pleasure in doing things"
      options={OPTIONS}
      value={value}
      onChange={onChange}
    />,
  );
  return { onChange, radios: () => screen.getAllByRole("radio"), ...utils };
}

describe("OptionRadioGroup", () => {
  it("exposes a named radiogroup of radios", () => {
    setup();
    const group = screen.getByRole("radiogroup", {
      name: "Little interest or pleasure in doing things",
    });
    expect(group).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(4);
  });

  it("is exactly one tab stop — the FIRST option when nothing is answered yet", () => {
    // Regression: every option had tabIndex 0, so completing PHQ-9
    // took 36 tab stops. The inverse bug is just as bad — a roving group with no value
    // where every option is -1 is unreachable by keyboard at all.
    const { radios } = setup(undefined);
    expect(radios().map((r) => r.tabIndex)).toEqual([0, -1, -1, -1]);
  });

  it("moves the tab stop to the selected option once answered", () => {
    const { radios } = setup(2);
    expect(radios().map((r) => r.tabIndex)).toEqual([-1, -1, 0, -1]);
    expect(radios()[2].getAttribute("aria-checked")).toBe("true");
  });

  it("selects with ArrowDown/ArrowRight and wraps at the end", () => {
    const { onChange, radios } = setup(0);
    fireEvent.keyDown(radios()[0], { key: "ArrowDown" });
    expect(onChange).toHaveBeenLastCalledWith(1);
    fireEvent.keyDown(radios()[0], { key: "ArrowRight" });
    expect(onChange).toHaveBeenLastCalledWith(1);

    cleanup();
    const last = setup(3);
    fireEvent.keyDown(last.radios()[3], { key: "ArrowDown" });
    expect(last.onChange).toHaveBeenLastCalledWith(0); // wraps
  });

  it("selects with ArrowUp/ArrowLeft and wraps at the start", () => {
    const { onChange, radios } = setup(0);
    fireEvent.keyDown(radios()[0], { key: "ArrowUp" });
    expect(onChange).toHaveBeenLastCalledWith(3); // wraps
  });

  it("starts at the first option when arrowing with nothing selected", () => {
    const { onChange, radios } = setup(undefined);
    fireEvent.keyDown(radios()[0], { key: "ArrowDown" });
    expect(onChange).toHaveBeenLastCalledWith(0);
  });

  it("supports Home and End", () => {
    const { onChange, radios } = setup(1);
    fireEvent.keyDown(radios()[1], { key: "End" });
    expect(onChange).toHaveBeenLastCalledWith(3);
    fireEvent.keyDown(radios()[1], { key: "Home" });
    expect(onChange).toHaveBeenLastCalledWith(0);
  });

  it("moves DOM focus with the selection, so the roving tab stop follows the user", () => {
    const { radios } = setup(0);
    radios()[0].focus();
    fireEvent.keyDown(radios()[0], { key: "ArrowDown" });
    expect(document.activeElement).toBe(radios()[1]);
  });

  it("selects on click", () => {
    const { onChange, radios } = setup();
    fireEvent.click(radios()[3]);
    expect(onChange).toHaveBeenLastCalledWith(3);
  });

  it("does not print the raw scoring weight beside the label", () => {
    // Showing "0/1/2/3" invites optimising the answer. The band table below the form
    // is where the numbers belong.
    setup(1);
    for (const r of screen.getAllByRole("radio")) {
      expect(r.textContent).not.toMatch(/\d/);
    }
  });

  it("marks selection with a glyph, not colour alone", () => {
    // WCAG 1.4.1 + the app's high-contrast mode.
    const { radios } = setup(2);
    expect(radios()[2].querySelector("svg")).toBeTruthy();
    expect(radios()[0].querySelector("svg")).toBeNull();
  });
});
