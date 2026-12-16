import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AllClear, SignalsUnavailable } from "./SignalList";

afterEach(cleanup);

// The briefing's reassurance used to read "Nothing needs you today.
// Everything tracked is where it should be." whenever the sweep came back empty — on an account
// with nothing logged, and when every read had FAILED. These pin the three honest states.
describe("AllClear", () => {
  it("says there is not enough logged when the sweep had nothing to check", () => {
    render(<AllClear sources={[]} />);
    expect(screen.getByText("Not enough logged to check yet.")).toBeTruthy();
    expect(
      screen.getByText(
        "Once readings, lab results, medications or appointments are recorded, anything that needs you will show here.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Nothing needs you today/)).toBeNull();
    expect(screen.queryByText(/Everything tracked/)).toBeNull();
  });

  it("names exactly what was checked when there was something to check", () => {
    render(<AllClear sources={["labs"]} />);
    expect(screen.getByText("Nothing needs you today.")).toBeTruthy();
    expect(
      screen.getByText(
        "Nothing flagged in lab results from the last 120 days. We'll tell you when that changes.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Everything tracked/)).toBeNull();
  });
});

describe("SignalsUnavailable", () => {
  it("panel: says the check could not be completed, names what failed, and retries", () => {
    const onRetry = vi.fn();
    render(<SignalsUnavailable failed={["readings", "lab results"]} onRetry={onRetry} />);
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText(/Couldn['’]t check everything\./)).toBeTruthy();
    expect(
      within(alert).getByText(
        /We couldn['’]t load your readings and lab results just now, so we can['’]t say whether anything needs you\./,
      ),
    ).toBeTruthy();
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /try again/i, description: alert.textContent! }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("compact: a one-line note that the list may be incomplete", () => {
    render(<SignalsUnavailable failed={["documents"]} onRetry={() => {}} compact />);
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText(/Some records couldn['’]t be loaded \(documents\)\./)).toBeTruthy();
    expect(within(alert).getByText(/This list may be incomplete\./)).toBeTruthy();
  });
});
