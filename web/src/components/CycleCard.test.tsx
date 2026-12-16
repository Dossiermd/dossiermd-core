import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";
import { CycleCard } from "./CycleCard";
import { historyPageOf } from "@/lib/historyPage";

/**
 * The web twin of Android `CycleScreen`'s status-card read error. A failed cycle read used to
 * hide the card (reading as "no cycle data"), and a failed pregnancy read was taken as "not
 * pregnant" — so the card predicted a next period over an active pregnancy.
 */
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listCycle: vi.fn(),
      listPregnancies: vi.fn(),
      getCyclePreference: vi.fn(),
    },
  };
});

const member = { id: "m1", display_name: "Jane Doe" } as Member;
const log = { id: "c1", member_id: "m1", logged_on: today(), flow: "medium" };
const offline = () => Promise.reject(new Error("network unavailable"));

function card() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CycleCard familyId="f1" member={member} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.listCycle).mockResolvedValue([log] as never);
  vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([] as never));
  vi.mocked(api.getCyclePreference).mockResolvedValue({} as never);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("CycleCard over failed reads", () => {
  it("says the cycle read failed instead of hiding the card", async () => {
    vi.mocked(api.listCycle).mockImplementation(offline);
    card();
    expect(await screen.findByText(/We can't tell you about this person's cycle yet/)).toBeTruthy();

    vi.mocked(api.listCycle).mockResolvedValue([log] as never);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/^Day \d+/)).toBeTruthy();
  });

  it("does not predict a period when the pregnancy read failed", async () => {
    vi.mocked(api.listPregnancies).mockImplementation(offline);
    card();
    expect(
      await screen.findByText(/can't tell you about this person's current cycle day/),
    ).toBeTruthy();
    expect(screen.queryByText(/^Day \d+/)).toBeNull();
    expect(screen.queryByText(/next period in/)).toBeNull();
  });

  it("renders nothing for a person whose cycle read landed empty", async () => {
    vi.mocked(api.listCycle).mockResolvedValue([] as never);
    card();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("Cycle")).toBeNull();
  });
});
