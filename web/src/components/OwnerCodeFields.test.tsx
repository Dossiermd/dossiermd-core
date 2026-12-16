import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import axe from "axe-core";
vi.unmock("@/lib/api");
import { api, clearTokens } from "@/lib/api";
import { useOwnerAdmission } from "@/lib/useOwnerAdmission";
import { OwnerCodeFields } from "./OwnerCodeFields";
function Fields({ email = "a@example.com" }: { email?: string }) {
  const owner = useOwnerAdmission(email, "primary");
  return <OwnerCodeFields owner={owner} />;
}
afterEach(() => { clearTokens(); vi.restoreAllMocks(); });
it("discards typed code when the account changes", () => {
  const view = render(<Fields />);
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000000000000000000000001" } });
  view.rerender(<Fields email="b@example.com" />);
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  expect(screen.getByLabelText("Sign-in code")).toHaveProperty("value", "");
});
it("a cancelled exchange cannot erase input in a new code attempt", async () => {
  let resolve!: (value: { attempt_grant: string; expires_in: 300 }) => void;
  vi.spyOn(api, "exchangeSigninLink").mockImplementation(() => new Promise(done => { resolve = done; }));
  render(<Fields />);
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000000000000000000000001" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel sign-in code" }));
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "new input" } });
  await act(async () => resolve({ attempt_grant: "stale", expires_in: 300 }));
  expect(screen.getByLabelText("Sign-in code")).toHaveProperty("value", "new input");
});
it("labels code entry and has no axe violations", async () => {
  const { container } = render(<Fields />);
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  expect((await axe.run(container, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
});
