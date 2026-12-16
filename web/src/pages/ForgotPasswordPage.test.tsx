import { vi } from "vitest";
vi.unmock("@/lib/api");
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { ForgotPasswordPage } from "./ForgotPasswordPage";

afterEach(() => vi.restoreAllMocks());

it.each([
  [new ApiError(429, "raw limit"), "Too many attempts. Try again in 1 minute."],
  [new ApiError(503, "raw outage", { code: "security_store_unavailable" }), "Sign-in checks are temporarily unavailable. Try again in 5 seconds."],
  [new NetworkError(), "Can't reach DossierMD"],
])("keeps reset requests retryable after %s", async (error, copy) => {
  const request = vi.spyOn(api, "requestPasswordReset").mockRejectedValue(error);
  render(<MemoryRouter><ForgotPasswordPage /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Send reset link" })));
  expect(screen.getByRole("alert").textContent).toContain(copy);
  expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
  expect(screen.getByRole("button", { name: "Send reset link" })).toHaveProperty("disabled", !(error instanceof NetworkError));
  expect(request).toHaveBeenCalledTimes(1);
});

it("shows the uniform reset confirmation only after an accepted request", async () => {
  vi.spyOn(api, "requestPasswordReset").mockResolvedValue(undefined);
  render(<MemoryRouter><ForgotPasswordPage /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Send reset link" }));
  expect(await screen.findByText(/If an account exists for/)).toBeTruthy();
});
