import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImmunizationsPage } from "./ImmunizationsPage";
import { api, NetworkError } from "@/lib/api";
import { formatDate } from "@/lib/utils";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1", onboarding: gate.onboarding }, refreshUser: async () => {} }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1", role: gate.role } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: gate.member }) }));
const gate = vi.hoisted(() => ({ member: "m1", writable: false, role: "viewer", onboarding: {} as Record<string, string> }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children?: ReactNode }) => (gate.writable ? <>{children}</> : null),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMembers: vi.fn(), listImmunizations: vi.fn(), createImmunization: vi.fn(), updateProfile: vi.fn() } };
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); gate.member = "m1"; gate.writable = false; gate.role = "viewer"; gate.onboarding = {}; });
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

describe("what is due, and when", () => {
  async function open(member: object, records: unknown[] = []) {
    vi.mocked(api.listMembers).mockResolvedValue([member] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockResolvedValue(records as Awaited<ReturnType<typeof api.listImmunizations>>);
    page();
    await screen.findByText("Full schedule");
  }
  const hepb = { id: "a", member_id: "m1", vaccine_code: "hepb", dose_number: 1, given_on: "2019-01-02" };

  it("refuses a dose dated in the future and sends nothing", async () => {
    gate.writable = true;
    vi.mocked(api.createImmunization).mockReset().mockResolvedValue({ id: "i1" } as Awaited<ReturnType<typeof api.createImmunization>>);
    await open(person);
    const date = document.querySelector<HTMLInputElement>("#im-date")!;
    fireEvent.change(date, { target: { value: "2062-07-01" } });
    await userEvent.click(screen.getByRole("button", { name: "Record dose" }));
    expect(screen.getByText("Date given can't be in the future.")).toBeTruthy();
    expect(api.createImmunization).not.toHaveBeenCalled();
    fireEvent.change(date, { target: { value: "2022-07-01" } });
    await userEvent.click(screen.getByRole("button", { name: "Record dose" }));
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("Date given can't be in the future.")).toBeNull();
  });

  it("colours the due and overdue counts only when there is something to do", async () => {
    const tone = (label: string) =>
      screen.getAllByText(label).map((n) => n.parentElement!).find((n) => /^\d+$/.test(n.textContent!.replace(label, "")))!.innerHTML;
    await open(person);
    expect(tone("Overdue")).toContain("text-destructive");
    cleanup();
    await open({ ...person, birth_date: "1980-01-01" });
    expect(tone("Overdue")).not.toContain("text-destructive");
    expect(tone("Due now")).not.toContain("text-ochre");
  });

  it("names the next dose and dates every dose still to have", async () => {
    await open(person, [hepb]);
    expect(screen.getByText(`Next: Hepatitis B dose 2, due ${formatDate("2019-02-01")}`)).toBeTruthy();
    expect(screen.getAllByText(new RegExp(`^1–2 months · due ${formatDate("2019-02-01")}`)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(new RegExp(`^16 years · due ${formatDate("2035-01-01")}`))).toHaveLength(1);
  });

  it("asks for the brand only where it changes the doses, and drops it with the vaccine", async () => {
    gate.writable = true;
    vi.mocked(api.createImmunization).mockReset().mockResolvedValue({ id: "i1" } as Awaited<ReturnType<typeof api.createImmunization>>);
    await open(person);
    expect(screen.queryByLabelText("Brand")).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Vaccine"), "rv");
    await userEvent.selectOptions(screen.getByLabelText("Brand"), "Rotarix");
    await userEvent.selectOptions(screen.getByLabelText("Vaccine"), "hib");
    expect(screen.getByLabelText<HTMLSelectElement>("Brand").value).toBe("");
    await userEvent.selectOptions(screen.getByLabelText("Vaccine"), "rv");
    await userEvent.selectOptions(screen.getByLabelText("Brand"), "Rotarix");
    await userEvent.click(screen.getByRole("button", { name: "Record dose" }));
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createImmunization).mock.calls[0][1]).toMatchObject({ vaccine_code: "rv", brand: "Rotarix" });
  });

  it("marks a dose an earlier one made unnecessary, with nothing to book", async () => {
    gate.writable = true;
    await open(person, [{ ...hepb, id: "h1", vaccine_code: "hib", given_on: "2020-06-01" }]);
    expect(screen.getAllByText("Not needed").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /^Schedule Hib/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /^Record Hib/ }).length).toBeGreaterThan(0);
  });

  it.each([
    ["without a date of birth", { ...person, birth_date: null }],
    ["for an adult with no record", { ...person, birth_date: "1980-01-01" }],
  ])("guesses no date %s", async (_, member) => {
    await open(member);
    expect(screen.queryByText(/^Next:/)).toBeNull();
    expect(screen.queryByText(/· due /)).toBeNull();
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
    expect(first[1]).toEqual({ member_id: "m1", vaccine_code: "mmr", dose_number: 1, given_on: null, brand: null });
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

describe("someone who has died", () => {
  // Born in 2019 with no doses: alive, this person has overdue vaccines.
  const died = { ...person, is_deceased: true, deceased_on: "2024-01-01" };
  async function open(records: unknown[]) {
    gate.writable = true;
    gate.role = "owner";
    vi.mocked(api.listMembers).mockResolvedValue([died] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockResolvedValue(records as Awaited<ReturnType<typeof api.listImmunizations>>);
    page();
    await screen.findByText("Robert has died.");
  }

  it("lists recorded doses and plans nothing", async () => {
    await open([{ id: "a", member_id: "m1", vaccine_code: "mmr", dose_number: 1, given_on: "2020-02-01" }]);
    expect(within(screen.getByText("Recorded doses").closest("section, div")!.parentElement!).getByText(/MMR.* · dose 1/)).toBeTruthy();
    for (const gone of ["Overdue", "Due now", "Upcoming", "Needs attention", "Full schedule"]) {
      expect(screen.queryByText(gone)).toBeNull();
    }
    expect(screen.queryByRole("button", { name: /^Schedule / })).toBeNull();
    // A past dose can still be added to the record.
    expect(screen.getByRole("button", { name: "Record dose" })).toBeTruthy();
  });

  it("offers no setup card and no date-of-birth note", async () => {
    vi.mocked(api.listMembers).mockReset();
    await open([]);
    expect(screen.getByText("No doses recorded yet.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
    expect(screen.queryByText(/date of birth/)).toBeNull();
  });
});

describe("the first-run card", () => {
  async function open(records: unknown[] = []) {
    gate.writable = true;
    gate.role = "owner";
    vi.mocked(api.updateProfile).mockReset().mockResolvedValue({} as Awaited<ReturnType<typeof api.updateProfile>>);
    vi.mocked(api.listMembers).mockResolvedValue([person] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockResolvedValue(records as Awaited<ReturnType<typeof api.listImmunizations>>);
    page();
  }

  it("stands in for the page until Record a dose opens the form", async () => {
    await open();
    const start = await screen.findByRole("button", { name: "Record a dose" });
    expect(screen.queryByText("Full schedule")).toBeNull();
    await userEvent.click(start);
    expect(screen.getByText("Full schedule")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByLabelText("Vaccine"));
    expect(api.updateProfile).toHaveBeenCalledWith({ onboarding: { immunizations: "done" } });
  });

  it("opens the page on Skip even when the answer can't be saved, and is skipped for good", async () => {
    await open();
    vi.mocked(api.updateProfile).mockRejectedValue(new NetworkError("offline"));
    await userEvent.click(await screen.findByRole("button", { name: "Skip for now" }));
    expect(screen.getByText("Full schedule")).toBeTruthy();
    expect(api.updateProfile).toHaveBeenCalledWith({ onboarding: { immunizations: "skipped" } });
    cleanup();
    gate.onboarding = { immunizations: "skipped" };
    await open();
    expect(await screen.findByText("Full schedule")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
  });

  it("is not answered by switching between people", async () => {
    gate.writable = true;
    gate.role = "owner";
    vi.mocked(api.updateProfile).mockReset().mockResolvedValue({} as Awaited<ReturnType<typeof api.updateProfile>>);
    vi.mocked(api.listMembers).mockResolvedValue([person, { ...person, id: "m2", user_id: null }] as Awaited<ReturnType<typeof api.listMembers>>);
    vi.mocked(api.listImmunizations).mockImplementation(async (_family, member) =>
      (member === "m1" ? [{ id: "a", member_id: "m1", vaccine_code: "mmr", dose_number: 1, given_on: "2020-02-01" }] : []) as Awaited<ReturnType<typeof api.listImmunizations>>);
    // Kept in the cache, so going back to the first person shows no loading screen between the two.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    const ui = () => <QueryClientProvider client={client}><MemoryRouter><ImmunizationsPage /></MemoryRouter></QueryClientProvider>;
    const view = render(ui());
    await screen.findByText("Full schedule");
    gate.member = "m2";
    view.rerender(ui());
    await screen.findByRole("button", { name: "Skip for now" });
    gate.member = "m1";
    view.rerender(ui());
    expect(await screen.findByText("Full schedule")).toBeTruthy();
    expect(api.updateProfile).not.toHaveBeenCalled();
  });

  it("does not show once a dose is on record", async () => {
    await open([{ id: "a", member_id: "m1", vaccine_code: "mmr", dose_number: 1, given_on: "2020-02-01" }]);
    expect(await screen.findByText("Full schedule")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
  });
});
