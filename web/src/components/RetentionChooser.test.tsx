import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { NewOwnerPicker } from "./RetentionChooser";

describe("pending successor disclosure", () => {
  it.each([["owner", "Owner"], ["admin", "Admin"]] as const)("labels an invited %s and explains that choosing makes them an owner", (pending_role, label) => {
    render(<NewOwnerPicker candidates={[
      { user_id: "u1", display_name: "Sam", pending_role },
      { user_id: "u2", display_name: "Robin", pending_role: null },
    ]} value="" onChange={vi.fn()} />);
    expect(screen.getByRole("option", { name: `Sam (invited as ${label}, not confirmed yet)` })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Robin" })).toBeTruthy();
    expect(screen.getByText("Choose someone to own the family after you leave.")).toBeTruthy();
    expect(screen.getByText("Choosing someone whose role is still waiting makes them an owner.")).toBeTruthy();
  });
});
