import { act, fireEvent, render, screen } from "@testing-library/react";
import { toast, Toaster } from "sonner";
import { expect, it, vi } from "vitest";
import { settleToasts } from "./settleToasts";

it("outlasts the timer that removes a closed toast, even with fake timers left on", async () => {
  render(<Toaster closeButton />);
  toast("Saved");
  fireEvent.click(await screen.findByRole("button", { name: "Close toast" }));
  // Closed, but still here: sonner's removal timer is pending.
  expect(screen.getByText("Saved")).toBeTruthy();

  vi.useFakeTimers();
  try {
    await act(settleToasts);
  } finally {
    vi.useRealTimers();
  }
  expect(screen.queryByText("Saved")).toBeNull();
});
