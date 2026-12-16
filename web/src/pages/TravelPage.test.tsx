import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import type { Member, TravelCatalog } from "@/lib/types";
import { TravelPage } from "./TravelPage";

/**
 * Failed reads and keyed writes on the Travel page. Queries do not retry, so a REJECTED read is not loading: a failed
 * immunisations read listed every vaccine as unrecorded with a live Record button, and a tap
 * filed a second dose dated today. A Record or Add retried after a lost response was a second
 * row, since nothing sent an Idempotency-Key.
 */
let globalMember = "m1";
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({
    activeMemberId: globalMember,
    adoptMember: () => {},
    setPageNavigator: () => {},
  }),
}));
vi.mock("@/components/MemberChip", () => ({ MemberFilterChips: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      getTravelCatalog: vi.fn(),
      listImmunizations: vi.fn(),
      createImmunization: vi.fn(),
      addSupplement: vi.fn(),
    },
  };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true, user_id: "u1" } as Member;
const catalog: TravelCatalog = {
  disclaimer: "",
  destinations: [
    {
      key: "thailand",
      name: "Thailand",
      region: "Southeast Asia",
      vaccines: [
        { code: "hep_a", name: "Hepatitis A", requirement: "recommended", note: "" },
        { code: "typhoid", name: "Typhoid", requirement: "recommended", note: "" },
      ],
      medications: [{ name: "Atovaquone-proguanil", category: "malaria", note: "" }],
      advice: [],
    },
  ],
};

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const tree = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TravelPage />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const { rerender } = render(tree());
  // The header switcher moves the global selection; re-render the same page to pick it up.
  return {
    switchTo: (id: string) => {
      globalMember = id;
      rerender(tree());
    },
  };
}

beforeEach(() => {
  globalMember = "m1";
  // restoreAllMocks does not clear a module-mock vi.fn — the key tests read its call list.
  vi.mocked(api.createImmunization).mockReset();
  vi.mocked(api.addSupplement).mockReset();
  vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
  vi.mocked(api.getTravelCatalog).mockResolvedValue(catalog as never);
  vi.mocked(api.listImmunizations).mockResolvedValue([] as never);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("TravelPage over failed reads", () => {
  it("aFailedImmunisationReadOffersNoRecordButtons", async () => {
    vi.mocked(api.listImmunizations).mockRejectedValue(new Error("network unavailable"));
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByText(/Couldn't check which vaccines are already recorded/)).toBeTruthy();
    // The requirements stay readable…
    expect(screen.getByText("Hepatitis A")).toBeTruthy();
    // …but nothing offers to file a dose over a record the page never read.
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();

    vi.mocked(api.listImmunizations).mockResolvedValue([
      { id: "i1", vaccine_code: "hep_a" },
    ] as never);
    await userEvent.click(retry);
    expect(await screen.findByText("Recorded")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Record" })).toHaveLength(1);
  });

  it("offers no Record button while the immunisations read is pending", async () => {
    vi.mocked(api.listImmunizations).mockReturnValue(new Promise(() => {}) as never);
    page();
    expect(await screen.findByText(/Checking which vaccines are already recorded/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
  });

  it("does not sit on 'Checking' for good when the people read failed", async () => {
    globalMember = "";
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(
      await screen.findByText(/We can't tell you about the people in this household yet/),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
  });

  it("aRecordRetryReusesTheKey: a vaccine retried after a lost response sends the same key", async () => {
    vi.mocked(api.createImmunization)
      .mockRejectedValueOnce(new NetworkError("offline"))
      .mockResolvedValue({ id: "i2", vaccine_code: "hep_a" } as never);
    page();
    const [hepA, typhoid] = await screen.findAllByRole("button", { name: "Record" });
    await userEvent.click(hepA);
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(1));
    expect((hepA as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((typhoid as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(typhoid);
    await waitFor(() => expect(api.createImmunization).toHaveBeenCalledTimes(3));

    const keys = vi.mocked(api.createImmunization).mock.calls.map((c) => c[2]?.idempotencyKey);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    // A different vaccine is a different intent, never the same key.
    expect(keys[2]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("holds Record until the re-read after a recorded vaccine lands", async () => {
    // Between a landed Record and the re-read that shows it, the list still says "not recorded"
    // and the key is already spent — a second tap there filed a second dose dated today.
    vi.mocked(api.createImmunization).mockResolvedValue({ id: "i2", vaccine_code: "hep_a" } as never);
    page();
    const [hepA] = (await screen.findAllByRole("button", { name: "Record" })) as HTMLButtonElement[];
    let land: (v: unknown) => void = () => {};
    vi.mocked(api.listImmunizations).mockReturnValue(
      new Promise((resolve) => {
        land = resolve;
      }) as never,
    );
    // The call list spans tests (restoreAllMocks does not clear a module-mock vi.fn).
    const reads = vi.mocked(api.listImmunizations).mock.calls.length;
    await userEvent.click(hepA);
    await waitFor(() => expect(api.listImmunizations).toHaveBeenCalledTimes(reads + 1));

    // "result is display only" and "current plus !loading && failure == null
    // is latest-read authority". The current-read gate removes Record during refresh.
    // Inspect the live controls, not the detached button captured before the read began.
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
    expect(screen.getByText("Hepatitis A")).toBeTruthy();
    expect(screen.getByText("Typhoid")).toBeTruthy();
    expect(screen.queryByText("Recorded")).toBeNull();
    expect(api.createImmunization).toHaveBeenCalledTimes(1);

    land([{ id: "i2", vaccine_code: "hep_a" }]);
    expect(await screen.findByText("Recorded")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Record" })).toHaveLength(1);
  });

  it("anAddRetryReusesTheKey: a medication retried after a lost response sends the same key", async () => {
    vi.mocked(api.addSupplement)
      .mockRejectedValueOnce(new NetworkError("offline"))
      .mockResolvedValue({ id: "s1" } as never);
    page();
    const add = await screen.findByRole("button", { name: "Add medication" });
    await userEvent.click(add);
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(1));
    // The lost answer locks the add; the inline Retry resends the frozen original.
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect((add as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(retry);
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(2));

    const keys = vi.mocked(api.addSupplement).mock.calls.map((c) => c[2]?.idempotencyKey);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
  });

  it("aMedicationAddedIsNotOfferedAgain", async () => {
    // Nothing on the page reads supplements, so the button stayed live after a landed add and
    // a second tap filed a second medication. Twin of Android/iOS `addedProphylaxis`.
    vi.mocked(api.addSupplement).mockResolvedValue({ id: "s1" } as never);
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Add medication" }));
    expect(await screen.findByText("Added")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add medication" })).toBeNull();
    expect(api.addSupplement).toHaveBeenCalledTimes(1);
  });

  it("anAddedReceiptSurvivesAPersonSwitch", async () => {
    vi.mocked(api.addSupplement).mockResolvedValue({ id: "s1" } as never);
    const { switchTo } = page();
    await userEvent.click(await screen.findByRole("button", { name: "Add medication" }));
    expect(await screen.findByText("Added")).toBeTruthy();

    // Another person's row is a different target: still offered.
    switchTo("m2");
    expect(await screen.findByRole("button", { name: "Add medication" })).toBeTruthy();
    expect(screen.queryByText("Added")).toBeNull();

    // Back to the first person: the receipt names them, so it is still there.
    switchTo("m1");
    expect(await screen.findByText("Added")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add medication" })).toBeNull();
    expect(api.addSupplement).toHaveBeenCalledTimes(1);
  });
});
