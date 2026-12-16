import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { SaveReceipt } from "./SaveReceipt";

it("keeps live status separate from the named retry action", () => {
  const retry = vi.fn();
  render(<SaveReceipt phase="failed" scope="account" label="Date format" attemptLabel="MM/DD/YYYY" retry={retry} />);
  expect(screen.getByRole("status").textContent).toMatch(/^Couldn't save. Try again.$/);
  expect(screen.getByRole("status").getAttribute("aria-live")).toBe("polite");
  expect(screen.getByRole("status").getAttribute("aria-atomic")).toBe("true");
  expect(screen.getByText("Retry: MM/DD/YYYY")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Retry Date format: MM/DD/YYYY" }));
  expect(retry).toHaveBeenCalledOnce();
});
it.each(["account", "family", "device"] as const)("uses truthful saved copy for %s", scope => {
  render(<SaveReceipt phase="saved" scope={scope} label="Preference" retry={() => {}} />);
  expect(screen.getByRole("status").textContent).toMatch(scope === "device" ? /^Saved on this device$/ : /^Saved$/);
});
