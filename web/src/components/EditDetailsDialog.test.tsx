import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Member } from "@/lib/types";
import { EditDetailsDialog } from "./EditDetailsDialog";

const state = vi.hoisted(() => ({ updateMember: vi.fn() }));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: { updateMember: state.updateMember },
}));

// The edit dialog had no "Unknown" birth for a relative
// and let impossible life dates reach the server. Unknown is for managed people only — a row with
// a login is someone's own row, and they know when they were born.

function member(overrides: Partial<Member> = {}): Member {
  return {
    id: "m1",
    display_name: "Aunt Rose",
    relationship_label: null,
    sex: "female",
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
    ...overrides,
  };
}

function open(m: Member) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <EditDetailsDialog familyId="f1" member={m} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit details" }));
  return qc;
}

const unknownTab = () => screen.queryByRole("tab", { name: "Unknown" });
const save = () => screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;

afterEach(() => {
  cleanup();
  state.updateMember.mockReset();
});

describe("EditDetailsDialog", () => {
  it("opens a managed relative with no birth on Unknown", () => {
    open(member());
    expect(unknownTab()?.getAttribute("aria-selected")).toBe("true");
  });

  it("guard: never offers Unknown on a row with a login", () => {
    open(member({ user_id: "u1", is_self: true }));
    expect(screen.getByRole("tab", { name: "Exact date" })).toBeTruthy();
    expect(unknownTab()).toBeNull();
  });

  it("saving Unknown clears both birth fields", async () => {
    state.updateMember.mockImplementation(async (_f: string, _id: string, body: Partial<Member>) =>
      member(body),
    );
    const qc = open(member({ birth_year: 1950 }));
    const summary = ["measurements", "f1", "m1", "summary"];
    qc.setQueryData(summary, []);
    expect(unknownTab()?.getAttribute("aria-selected")).toBe("false");

    fireEvent.click(unknownTab() as HTMLElement);
    fireEvent.click(save());

    await waitFor(() => expect(state.updateMember).toHaveBeenCalledTimes(1));
    expect(state.updateMember).toHaveBeenCalledWith(
      "f1",
      "m1",
      expect.objectContaining({ birth_date: null, birth_year: null }),
    );
    // The blood pressure category depends on age, so the summary is read again.
    await waitFor(() => expect(qc.getQueryState(summary)?.isInvalidated).toBe(true));
  });

  it("explains and blocks a date of passing before the date of birth", () => {
    open(
      member({
        birth_date: "2000-01-01",
        birth_year: 2000,
        is_deceased: true,
        deceased_on: "2010-01-01",
      }),
    );
    fireEvent.change(screen.getByLabelText(/Date of passing/), { target: { value: "1990-01-01" } });
    expect(screen.getByRole("alert").textContent).toMatch(
      /Date of passing can['’]t be before the date of birth\./,
    );
    expect(save().disabled).toBe(true);
    // The date picker itself starts at the birth date.
    expect((screen.getByLabelText(/Date of passing/) as HTMLInputElement).min).toBe("2000-01-01");

    fireEvent.change(screen.getByLabelText(/Date of passing/), { target: { value: "2020-01-01" } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(save().disabled).toBe(false);
  });

  it("an approximate date of passing only has to follow the birth YEAR", () => {
    open(
      member({
        birth_date: "1950-06-01",
        birth_year: 1950,
        is_deceased: true,
        deceased_on: "1950-03-01",
        deceased_on_approximate: true,
      }),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(save().disabled).toBe(false);
    expect((screen.getByLabelText(/Date of passing/) as HTMLInputElement).min).toBe("1950-01-01");
  });

  it("announces a future birth year once and blocks Save", () => {
    const nextYear = new Date().getFullYear() + 1;
    open(member({ birth_year: 1950 }));
    fireEvent.change(document.getElementById("bdf-input") as HTMLElement, {
      target: { value: String(nextYear) },
    });
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0].textContent).toMatch(/Birth year can['’]t be in the future\./);
    expect(save().disabled).toBe(true);
  });

  // A person stored with an impossible pair of dates, from before the server refused them.
  const impossible = member({
    birth_date: "2000-01-01",
    birth_year: 2000,
    is_deceased: true,
    deceased_on: "1990-01-01",
  });

  it("renames a person whose stored dates are impossible, sending only the name", async () => {
    state.updateMember.mockResolvedValue(impossible);
    open(impossible);
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Rose Ellen" } });
    fireEvent.click(save());
    await waitFor(() =>
      expect(state.updateMember).toHaveBeenCalledWith("f1", "m1", { display_name: "Rose Ellen" }),
    );
  });

  it("checks impossible stored dates again as soon as one of them is edited", () => {
    open(impossible);
    fireEvent.change(screen.getByLabelText(/Date of passing/), { target: { value: "1991-01-01" } });
    expect(screen.getByRole("alert").textContent).toMatch(/before the date of birth/);
    expect(save().disabled).toBe(true);
  });

  it("sends the whole death group when the person is marked alive again", async () => {
    state.updateMember.mockResolvedValue(member());
    open(member({ is_deceased: true, deceased_on: "1990-01-01" }));
    fireEvent.click(screen.getByLabelText("Deceased"));
    fireEvent.click(save());
    await waitFor(() =>
      expect(state.updateMember).toHaveBeenCalledWith("f1", "m1", {
        is_deceased: false,
        deceased_on: null,
        deceased_on_approximate: false,
      }),
    );
  });

  it("sends a field again after a lost answer, even when its old value is typed back", async () => {
    state.updateMember.mockRejectedValueOnce(new Error("lost")).mockResolvedValueOnce(member());
    open(member());
    const name = screen.getByLabelText("Name");
    fireEvent.change(name, { target: { value: "Aunt Rosa" } });
    fireEvent.click(save());
    await waitFor(() => expect(state.updateMember).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(save().disabled).toBe(false));
    fireEvent.change(name, { target: { value: "Aunt Rose" } });
    fireEvent.click(save());
    await waitFor(() =>
      expect(state.updateMember).toHaveBeenLastCalledWith("f1", "m1", { display_name: "Aunt Rose" }),
    );
  });
});
