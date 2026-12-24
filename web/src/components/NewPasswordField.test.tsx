import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { PASSWORD_HINT, PASSWORD_LENGTH_MESSAGE } from "@/lib/authMessages";
import { NewPasswordField } from "./NewPasswordField";

it("associates one announced error, focuses the unchanged password and restores the hint", () => {
  const props = { id: "new-password", label: "New password", value: "chosen password", onChange: () => {} };
  const view = render(<NewPasswordField {...props} />);
  const input = screen.getByLabelText("New password");
  expect(input.getAttribute("autocomplete")).toBe("new-password");
  expect(input.hasAttribute("minLength")).toBe(false);
  expect(input.hasAttribute("maxLength")).toBe(false);
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(PASSWORD_HINT);
  view.rerender(<NewPasswordField {...props} error={PASSWORD_LENGTH_MESSAGE} />);
  expect(document.activeElement).toBe(input);
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(input).toHaveProperty("value", "chosen password");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(screen.getByRole("alert").getAttribute("id")).toBe(input.getAttribute("aria-describedby"));
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(PASSWORD_LENGTH_MESSAGE);
  view.rerender(<NewPasswordField {...props} />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(input.getAttribute("aria-invalid")).not.toBe("true");
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(PASSWORD_HINT);
});
