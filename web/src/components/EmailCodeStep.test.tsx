import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { CODE_INVALID_COPY, RESEND_COPY } from "@/lib/emailVerification";
import { EmailCodeStep } from "./EmailCodeStep";

afterEach(() => {
  vi.useRealTimers();
});

describe("EmailCodeStep", () => {
  it.each(["confirm", "resend"])("holds only the denied %s action and preserves its code", async (action) => {
    const denied = vi.fn().mockRejectedValue(new ApiError(429, "raw limit"));
    render(<EmailCodeStep email="ada@example.com" onSubmit={action === "confirm" ? denied : async () => {}} onResend={action === "resend" ? denied : async () => {}} onBack={() => {}} />);
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "012345" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: action === "confirm" ? "Continue" : RESEND_COPY })));
    expect(screen.getByRole("alert").textContent).toBe("Too many attempts. Try again in 1 minute.");
    expect(screen.getByRole("textbox", { name: "6-digit code" })).toHaveProperty("value", "012345");
    expect(screen.getByRole("button", { name: action === "confirm" ? "Continue" : RESEND_COPY })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: action === "confirm" ? RESEND_COPY : "Continue" })).toHaveProperty("disabled", false);
    expect(screen.getByRole("button", { name: "Use a different email" })).toHaveProperty("disabled", false);
  });
  it("enables submit only for six digits and submits a pasted code", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<EmailCodeStep email="ada@example.com" onSubmit={onSubmit} onResend={async () => {}} />);
    const input = screen.getByRole("textbox", { name: "6-digit code" });
    const submit = screen.getByRole("button", { name: "Continue" });

    expect(submit).toHaveProperty("disabled", true);
    fireEvent.change(input, { target: { value: "01234" } });
    expect(submit).toHaveProperty("disabled", true);
    fireEvent.change(input, { target: { value: "0123456" } });
    expect(submit).toHaveProperty("disabled", true);
    fireEvent.change(input, { target: { value: "012 345" } });
    expect(submit).toHaveProperty("disabled", false);
    await act(async () => fireEvent.click(submit));
    expect(onSubmit).toHaveBeenCalledExactlyOnceWith("012345");
  });

  it("announces a rejected code with the shared invalid-code copy", async () => {
    const onSubmit = vi.fn().mockRejectedValue(new ApiError(400, "x", { code: "code_invalid" }));
    render(<EmailCodeStep email="ada@example.com" onSubmit={onSubmit} onResend={async () => {}} />);
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012345" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect((await screen.findByRole("alert")).textContent).toBe(CODE_INVALID_COPY);
  });

  it.each([
    ["signup_unavailable", "This sign-up can no longer be completed. Sign in, or reset your password."],
    ["email_unavailable", "That address can no longer be used. Try a different one."],
  ])("announces the terminal %s message instead of invalid-code copy", async (code, message) => {
    const onSubmit = vi.fn().mockRejectedValue(new ApiError(400, "x", { code, message }));
    render(<EmailCodeStep email="ada@example.com" onSubmit={onSubmit} onResend={async () => {}} />);
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012345" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText(CODE_INVALID_COPY)).toBeNull();
  });

  it.each([new Error("offline"), new ApiError(500, "server detail")])(
    "shows the generic failure copy for other submit errors (%s)",
    async (error) => {
      render(<EmailCodeStep email="ada@example.com" onSubmit={async () => { throw error; }} onResend={async () => {}} />);
      fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
        target: { value: "012345" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Continue" }));
      expect((await screen.findByRole("alert")).textContent).toBe("Could not create your account.");
    },
  );

  it("prevents duplicate submits while confirmation is pending", async () => {
    let resolve!: () => void;
    const onSubmit = vi.fn(() => new Promise<void>((done) => { resolve = done; }));
    render(<EmailCodeStep email="ada@example.com" onSubmit={onSubmit} onResend={async () => {}} />);
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012345" },
    });
    const submit = screen.getByRole("button", { name: "Continue" });
    fireEvent.click(submit);
    expect(submit).toHaveProperty("disabled", true);
    expect(submit.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(submit);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    await act(async () => resolve());
    expect(submit).toHaveProperty("disabled", false);
  });

  // The submit spinner is decorative (aria-busy says "in progress"): an announced spinner made
  // the in-flight resend's only live region an empty "Loading" status ahead of "Sent.".
  it("keeps the busy submit button free of a live region while a resend is in flight", async () => {
    let resolve!: () => void;
    const onResend = vi.fn(() => new Promise<void>((done) => { resolve = done; }));
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={onResend} />);
    fireEvent.click(screen.getByRole("button", { name: RESEND_COPY }));
    const submit = screen.getByRole("button", { name: "Continue" });
    expect(submit.getAttribute("aria-busy")).toBe("true");
    expect(screen.queryByRole("status")).toBeNull();
    await act(async () => resolve());
    expect(screen.getByRole("status").textContent).toBe("Sent.");
  });

  it("resends once, announces success, and enforces a 30-second cooldown after each click", async () => {
    vi.useFakeTimers();
    const onResend = vi.fn().mockResolvedValue(undefined);
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={onResend} />);
    const resend = screen.getByRole("button", { name: RESEND_COPY });

    await act(async () => fireEvent.click(resend));
    expect(onResend).toHaveBeenCalledTimes(1);
    expect(resend).toHaveProperty("disabled", true);
    expect(screen.getByRole("status").textContent).toBe("Sent.");
    fireEvent.click(resend);
    expect(onResend).toHaveBeenCalledTimes(1);
    act(() => vi.advanceTimersByTime(29_999));
    expect(resend).toHaveProperty("disabled", true);
    act(() => vi.advanceTimersByTime(1));
    expect(resend).toHaveProperty("disabled", false);
    await act(async () => fireEvent.click(resend));
    expect(onResend).toHaveBeenCalledTimes(2);
    expect(resend).toHaveProperty("disabled", true);
  });

  it("keeps the cooldown when resend fails and announces the failure", async () => {
    vi.useFakeTimers();
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={async () => { throw new Error("offline"); }} />);
    const resend = screen.getByRole("button", { name: RESEND_COPY });
    await act(async () => fireEvent.click(resend));
    expect(resend).toHaveProperty("disabled", true);
    expect(screen.getByRole("alert").textContent).toBe("Could not create your account.");
    expect(screen.queryByRole("status")).toBeNull();
    act(() => vi.advanceTimersByTime(30_000));
    expect(resend).toHaveProperty("disabled", false);
  });

  it("shows a structured resend error in the alert instead of the signup fallback", async () => {
    const onResend = vi.fn().mockRejectedValue(new ApiError(400, "email_unavailable", {
      code: "email_unavailable", message: "That address can no longer be used. Try a different one.",
    }));
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={onResend} />);
    const resend = screen.getByRole("button", { name: RESEND_COPY });
    await act(async () => fireEvent.click(resend));

    expect(screen.getByRole("alert").textContent).toBe("That address can no longer be used. Try a different one.");
    expect(resend).toHaveProperty("disabled", true);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("labels the code input and supports one-time-code autofill", () => {
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={async () => {}} />);
    const input = screen.getByRole("textbox", { name: "6-digit code" });
    expect(screen.getByLabelText("Code")).toBe(input);
    expect(input.getAttribute("inputmode")).toBe("numeric");
    expect(input.getAttribute("autocomplete")).toBe("one-time-code");
    expect(input.getAttribute("maxlength")).toBe("11");
    expect(screen.queryByRole("button", { name: "Use a different email" })).toBeNull();
  });

  it("uses a custom submit label and provides the optional back action", () => {
    const onBack = vi.fn();
    render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={async () => {}} onBack={onBack} submitLabel="Verify" />);
    expect(screen.getByRole("button", { name: "Verify" })).toHaveProperty("disabled", true);
    fireEvent.click(screen.getByRole("button", { name: "Use a different email" }));
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});

it("supports invitation resend copy and blocks confirmation while the resend is pending", async () => {
  let resolve!: () => void;
  render(<EmailCodeStep email="ada@example.com" onSubmit={async () => {}} onResend={() => new Promise<void>(done => { resolve = done; })} resendSuccessCopy="Use the newest email." />);
  fireEvent.change(screen.getByLabelText("6-digit code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByRole("button", { name: RESEND_COPY }));
  expect(screen.getByRole("button", { name: /Continue/ })).toHaveProperty("disabled", true);
  await act(async () => resolve());
  expect(screen.getByRole("status").textContent).toBe("Use the newest email.");
});
