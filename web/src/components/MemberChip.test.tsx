import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Member } from "@/lib/types";
import { MemberChip, MemberFilterChips } from "./MemberChip";

const people = ["Alex", "Sam Lopez", "Sam Cruz", "Kim", "Lee", "Max", "Ana", "Ben", "Cleo", "Dev", "Eli", "Noor"].map(
  (name, i) => ({ id: `m${i}`, display_name: name, has_photo: false, is_deceased: false }) as Member,
);

const mount = (node: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);

afterEach(cleanup);

/** The avatar repeated the name written beside it, so a screen reader said "Alex Alex". */
describe("people chips read each name once", () => {
  it("in the person menu", async () => {
    mount(<MemberChip members={people.slice(0, 2)} familyId="f1" value="m0" onChange={vi.fn()} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Switch person" }));
    expect(screen.getByRole("menuitem", { name: "Alex" })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "Sam Lopez" })).toBeTruthy();
  });

  it("with a group glyph, not initials, on Everyone", () => {
    const everyone = { ...people[0], id: "", display_name: "Everyone" };
    mount(<MemberChip members={[everyone, people[0]]} familyId="f1" value="" onChange={vi.fn()} />);
    const chip = screen.getByRole("button", { name: "Switch person" });
    expect(chip.textContent).toBe("Everyone");
    expect(chip.querySelector(".lucide-users")).toBeTruthy();
  });

  it("on a chip that cannot switch", () => {
    mount(<MemberChip members={people.slice(0, 1)} familyId="f1" value="m0" onChange={vi.fn()} />);
    expect(screen.getByText("Alex")).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("on the filter chips and in their overflow menu", async () => {
    mount(<MemberFilterChips members={people} familyId="f1" value="all" onChange={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Alex" })).toBeTruthy();
    // Both chips read "Sam" on screen; the full names tell them apart.
    expect(screen.getByRole("button", { name: "Sam Lopez" }).textContent).toMatch(/Sam$/);
    expect(screen.getByRole("button", { name: "Sam Cruz" })).toBeTruthy();
    await userEvent.setup().click(screen.getByRole("button", { name: /more people/ }));
    expect(screen.getByRole("menuitem", { name: "Noor" })).toBeTruthy();
  });
});
