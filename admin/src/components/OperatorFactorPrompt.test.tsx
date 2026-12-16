// The one canonical operator passkey prompt (it serves
// sign-in/enrollment and step-up). An authenticator call needs an explicit gesture.
import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { OperatorFactorPrompt } from "./OperatorFactorPrompt";

const fetch = vi.fn();
const get = vi.fn();
const create = vi.fn();
beforeEach(() => {
  vi.stubGlobal("fetch", fetch);
  Object.defineProperty(navigator, "credentials", { configurable: true, value: { get, create } });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  fetch.mockReset(); get.mockReset(); create.mockReset();
});

function renderPrompt(overrides: Partial<Parameters<typeof OperatorFactorPrompt>[0]> = {}) {
  const props = {
    title: "Confirm it's you",
    description: "Use your operator passkey to continue.",
    actionLabel: "Use passkey",
    onAccept: vi.fn(),
    onCancel: vi.fn(),
    ...overrides,
  };
  render(<OperatorFactorPrompt {...props} />);
  return props;
}

it("renders an accessible dialog and makes no call until the operator acts", () => {
  renderPrompt();
  const dialog = screen.getByRole("dialog", { name: "Confirm it's you" });
  expect(dialog).toHaveAttribute("aria-modal", "true");
  expect(dialog).toHaveAccessibleDescription("Use your operator passkey to continue.");
  expect(fetch).not.toHaveBeenCalled();
  expect(get).not.toHaveBeenCalled();
  expect(create).not.toHaveBeenCalled();
});

it("accepts only on an explicit gesture, once", async () => {
  const props = renderPrompt();
  expect(props.onAccept).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(props.onAccept).toHaveBeenCalledTimes(1);
  expect(props.onCancel).not.toHaveBeenCalled();
  // The prompt itself never talks to the network or the authenticator: its caller does.
  expect(fetch).not.toHaveBeenCalled();
  expect(get).not.toHaveBeenCalled();
});

it.each([
  ["the cancel button", async () => userEvent.click(screen.getByRole("button", { name: "Cancel" }))],
  ["the close button", async () => userEvent.click(screen.getByRole("button", { name: "Close" }))],
  ["Escape", async () => userEvent.keyboard("{Escape}")],
])("cancels with %s and never accepts", async (_case, act) => {
  const props = renderPrompt();
  await act();
  expect(props.onCancel).toHaveBeenCalledTimes(1);
  expect(props.onAccept).not.toHaveBeenCalled();
});

it("disables a second gesture while busy and announces an error", async () => {
  const props = renderPrompt({ busy: true, error: "Your passkey was not verified. Try again." });
  const action = screen.getByRole("button", { name: "Use passkey" });
  expect(action).toBeDisabled();
  await userEvent.click(action);
  expect(props.onAccept).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Your passkey was not verified. Try again.");
});
