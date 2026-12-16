import { useState } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GoalId } from "@/lib/onboardingGoals";
import { GoalGate } from "./GoalGate";

afterEach(cleanup);

describe("GoalGate", () => {
  it("lists only the offered goals, in the order given, unticked by default", () => {
    render(<GoalGate available={["condition", "documents"]} selected={[]} onChange={() => {}} />);
    const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes).toHaveLength(2);
    expect(boxes.every((b) => !b.checked)).toBe(true);
    expect(screen.getByLabelText(/Manage a condition/)).toBeTruthy();
    expect(screen.queryByLabelText(/Track my family/)).toBeNull();
  });

  it("pre-ticks the stored goals", () => {
    render(<GoalGate available={["condition", "family"]} selected={["family"]} onChange={() => {}} />);
    expect((screen.getByLabelText(/Track my family/) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText(/Manage a condition/) as HTMLInputElement).checked).toBe(false);
  });

  it("reports ticks and unticks", () => {
    const onChange = vi.fn();
    function Host() {
      const [sel, setSel] = useState<GoalId[]>([]);
      return (
        <GoalGate
          available={["condition", "family"]}
          selected={sel}
          onChange={(n) => {
            onChange(n);
            setSel(n);
          }}
        />
      );
    }
    render(<Host />);
    fireEvent.click(screen.getByLabelText(/Track my family/));
    expect(onChange).toHaveBeenLastCalledWith(["family"]);
    fireEvent.click(screen.getByLabelText(/Manage a condition/));
    expect(onChange).toHaveBeenLastCalledWith(["family", "condition"]);
    fireEvent.click(screen.getByLabelText(/Track my family/));
    expect(onChange).toHaveBeenLastCalledWith(["condition"]);
  });
});
