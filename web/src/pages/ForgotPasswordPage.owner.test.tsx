import { vi, expect, it, afterEach } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, render, screen, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api, ApiError } from "@/lib/api";
import { ForgotPasswordPage } from "./ForgotPasswordPage";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
it("can send prior-code reset evidence while ordinary reset is waiting", async () => {
  const reset = vi.spyOn(api, "requestPasswordReset").mockRejectedValueOnce(new ApiError(429, "limit")).mockResolvedValue(undefined);
  render(<MemoryRouter><ForgotPasswordPage /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Send reset link" })));
  await screen.findByText("Too many attempts. Try again in 1 minute.");
  fireEvent.change(screen.getByLabelText("Prior sign-in code (optional)"), { target: { value: "00000-00000-00000-00000-000001" } });
  fireEvent.click(screen.getByRole("button", { name: "Email me a new reset link" }));
  await screen.findByText(/we’ve sent a reset link/);
  expect(reset.mock.calls).toEqual([["a@example.com"], ["a@example.com", { prior_signin_code: "00000000000000000000000001" }]]);
});
