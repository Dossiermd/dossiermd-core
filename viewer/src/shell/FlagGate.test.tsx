/**
 * The one place a hidden section is handled — so it is tested once, properly, rather than
 * twenty times badly.
 *
 * Two halves: the gate itself (does it hide, does the reveal switch bring it back), and the
 * WIRING (is every flagged section actually wrapped in it). The second is what stops a new
 * section from quietly rendering a page its owner had switched off.
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { isValidElement, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { viewerRoutes } from "~/App";
import { SECTIONS } from "~/registry";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { RevealProvider } from "./reveal";
import { FlagGate } from "./FlagGate";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  deliverFixtureArchive();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

function show(flag: string | undefined, label = "Cycle") {
  return render(
    <RevealProvider>
      <FlagGate flag={flag} label={label}>
        <p>the section itself</p>
      </FlagGate>
    </RevealProvider>,
  );
}

describe("a section the export-time snapshot hid", () => {
  it("renders an unflagged section untouched", () => {
    show(undefined, "Allergies");
    expect(screen.getByText("the section itself")).toBeTruthy();
  });

  it("renders a section whose flag was on", () => {
    // The fixture snapshot has `nutrition: true`.
    show("nutrition", "Nutrition");
    expect(screen.getByText("the section itself")).toBeTruthy();
  });

  it("holds back a section whose flag was off, and says why", () => {
    // The fixture snapshot has `cycle: false`.
    show("cycle");
    expect(screen.queryByText("the section itself")).toBeNull();
    expect(screen.getByRole("heading", { name: "Cycle was hidden" })).toBeTruthy();
    expect(screen.getByText(/data is in the archive either way/)).toBeTruthy();
  });

  it("holds back a section the user had hidden, not just a flag that was off", () => {
    // The fixture snapshot lists `insurance` in hidden_features.
    show("insurance", "Insurance");
    expect(screen.getByRole("heading", { name: "Insurance was hidden" })).toBeTruthy();
  });

  it("shows it anyway when the reader asks — hiding is never unreachable", () => {
    show("cycle");
    fireEvent.click(screen.getByRole("button", { name: "Show it anyway" }));
    expect(screen.getByText("the section itself")).toBeTruthy();
  });
});

describe("the routing wires it in", () => {
  const children = viewerRoutes()[0].children ?? [];

  it("wraps every section, carrying its own flag and label", () => {
    // One route per section plus the catch-all.
    expect(children).toHaveLength(SECTIONS.length + 1);
    for (const [index, section] of SECTIONS.entries()) {
      const element = children[index].element;
      expect(isValidElement(element), section.id).toBe(true);
      const node = element as ReactElement<{ flag?: string; label: string }>;
      expect(node.type, section.id).toBe(FlagGate);
      expect(node.props.flag, section.id).toBe(section.flag);
      expect(node.props.label, section.id).toBe(section.label);
    }
  });
});
