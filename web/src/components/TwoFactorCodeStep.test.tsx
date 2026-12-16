import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { TwoFactorCodeStep } from "./TwoFactorCodeStep";

it("keeps the authentication code and Back usable while verification waits", () => {
  const onVerify = vi.fn();
  const onBack = vi.fn();
  const { rerender } = render(<TwoFactorCodeStep busy={false} error={null} onVerify={onVerify} onBack={onBack} />);
  fireEvent.change(screen.getByLabelText("Authentication code"), { target: { value: "123456" } });
  rerender(<TwoFactorCodeStep busy={false} error="Too many attempts. Try again in 2 minutes." onVerify={onVerify} onBack={onBack} retryDisabled />);
  expect(screen.getByLabelText("Authentication code")).toHaveProperty("value", "123456");
  expect(screen.getByRole("button", { name: "Verify" })).toHaveProperty("disabled", true);
  fireEvent.submit(screen.getByRole("button", { name: "Verify" }).closest("form")!);
  expect(onVerify).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(onBack).toHaveBeenCalledTimes(1);
});
