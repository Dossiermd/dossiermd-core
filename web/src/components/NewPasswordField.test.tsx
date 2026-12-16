import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import vectors from "../../../tests/fixtures/password_policy_errors.json";
import { NewPasswordField } from "./NewPasswordField";

it("associates one announced error, focuses the unchanged password and restores the hint", () => {
  const props = { id: "new-password", label: "New password", value: "chosen password", onChange: () => {} };
  const view = render(<NewPasswordField {...props} />);
  const input = screen.getByLabelText("New password");
  expect(input.getAttribute("autocomplete")).toBe("new-password");
  expect(input.hasAttribute("minLength")).toBe(false);
  expect(input.hasAttribute("maxLength")).toBe(false);
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(vectors.hint);
  view.rerender(<NewPasswordField {...props} error={vectors.cases[0].expected!.message} />);
  expect(document.activeElement).toBe(input);
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(input).toHaveProperty("value", "chosen password");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(screen.getByRole("alert").getAttribute("id")).toBe(input.getAttribute("aria-describedby"));
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(vectors.cases[0].expected!.message);
  view.rerender(<NewPasswordField {...props} />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(input.getAttribute("aria-invalid")).not.toBe("true");
  expect(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent).toBe(vectors.hint);
});
