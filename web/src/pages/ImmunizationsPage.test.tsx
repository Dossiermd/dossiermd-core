import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImmunizationsPage } from "./ImmunizationsPage";
import { api, NetworkError } from "@/lib/api";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1", role: "viewer" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
const gate = vi.hoisted(() => ({ writable: false }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children?: ReactNode }) => (gate.writable ? <>{children}</> : null),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMembers: vi.fn(), listImmunizations: vi.fn(), createImmunization: vi.fn() } };
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); gate.writable = false; });
function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><MemoryRouter><ImmunizationsPage /></MemoryRouter></QueryClientProvider>);
}
const person = { id: "m1", display_name: "Robert", birth_date: "2019-01-01", user_id: "u1" };

describe("unknown immunisation records", () => {
  it("does not derive overdue statuses while the dose request is pending", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([person] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockImplementation(() => new Promise(() => {}));
    page();
    await waitFor(() => expect(api.listImmunizations).toHaveBeenCalled());
    expect(screen.queryByText("Overdue")).toBeNull();
    expect(screen.queryByText("Full schedule")).toBeNull();
  });
  it("shows retry for failed reads and then renders a successfully empty schedule", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([person] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockRejectedValueOnce(new Error("network unavailable")).mockResolvedValue([]);
    page();
    expect((await screen.findByRole("alert")).textContent).toContain("Could not load immunisations");
    expect(screen.queryByText("Overdue")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Full schedule")).not.toBeNull();
  });
});

describe("manual dose free text (16 KiB of UTF-8 per field)", () => {
  const TOO_LONG = "This field is too long. Use 16 KiB or less.";
  async function form() {
    gate.writable = true;
    vi.mocked(api.listMembers).mockResolvedValue([person] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockResolvedValue([]);
    vi.mocked(api.createImmunization).mockResolvedValue({ id: "i1" } as Awaited<ReturnType<typeof api.createImmunization>>);
    page();
    await screen.findByText("Full schedule");
  }

  it.each([
    ["Provider", "a".repeat(16_385)],
    ["Lot #", "💊".repeat(4_096) + "a"],
  ])("refuses an oversized %s inline, keeps the draft and sends nothing", async (label, text) => {
    await form();
    const input = screen.getByLabelText(label) as HTMLInputElement;
    fireEvent.change(input, { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Record dose" }));
    expect(await screen.findByText(TOO_LONG)).toBeTruthy();
    expect(input.value).toBe(text);
    expect(api.createImmunization).not.toHaveBeenCalled();
  });

  it("sends text at exactly the limit", async () => {
    await form();
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "💊".repeat(4_096) } });
    fireEvent.change(screen.getByLabelText("Lot #"), { target: { value: "a".repeat(16_384) } });
    fireEvent.click(screen.getByRole("button", { name: "Record dose" }));
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(TOO_LONG)).toBeNull();
  });
});

describe("an adult with no vaccine records", () => {
  const adult = { ...person, birth_date: "1980-01-01" };
  async function open(records: unknown[] = []) {
    gate.writable = true;
    vi.mocked(api.listMembers).mockResolvedValue([adult] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockResolvedValue(records as Awaited<ReturnType<typeof api.listImmunizations>>);
    page();
    await screen.findByText("Full schedule");
  }

  it("reads No record, and nothing needs attention", async () => {
    await open();
    expect(screen.getAllByText("No record").length).toBeGreaterThan(0);
    expect(screen.queryByText("Needs attention")).toBeNull();
    // The one "Overdue" and the one "Due now" left are the summary tiles, both at zero.
    expect(screen.getAllByText("Overdue")).toHaveLength(1);
    expect(screen.getByText("Overdue").parentElement!.textContent).toBe("0Overdue");
    expect(screen.getByText("Due now").parentElement!.textContent).toBe("0Due now");
  });

  it("records a dose with no date, and retries a lost answer unchanged", async () => {
    await open();
    vi.mocked(api.createImmunization).mockReset().mockRejectedValueOnce(new NetworkError("lost"))
      .mockResolvedValue({ id: "i1" } as Awaited<ReturnType<typeof api.createImmunization>>);
    await userEvent.click(screen.getByRole("button", { name: /^MMR.*12–15 months: I've had this, date unknown$/ }));
    expect(screen.queryByLabelText("Date given", { selector: "#mark-date" })).toBeNull();
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Record dose" }));
    await userEvent.click(await screen.findByRole("button", { name: /Try again|Retry/ }));
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(2));
    const [first, second] = vi.mocked(api.createImmunization).mock.calls;
    expect(first[1]).toEqual({ member_id: "m1", vaccine_code: "mmr", dose_number: 1, given_on: null });
    expect(second).toEqual(first);
  });

  it("shows an undated dose as given with its date unknown, and flu still offers a new dose", async () => {
    await open([
      { id: "a", member_id: "m1", vaccine_code: "tdap", dose_number: 1, given_on: null },
      { id: "b", member_id: "m1", vaccine_code: "influenza", dose_number: 1, given_on: null },
    ]);
    expect(screen.getAllByText("Given, date unknown").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Date unknown")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Record Tdap booster as given" })).toBeNull();
    expect(screen.getByRole("button", { name: "Record Influenza (flu) as given" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Influenza.*date unknown/ })).toBeNull();
  });
});
