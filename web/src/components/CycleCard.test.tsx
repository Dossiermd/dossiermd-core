import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { addDaysIso } from "@/lib/cycle";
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
  vi.clearAllMocks();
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

describe("CycleCard and the fertile window", () => {
  // Day 12 of a 28-day cycle: inside the fertile window unless something rules it out.
  const start = addDaysIso(today(), -11);
  const history = [0, 1, 2].map((i) => ({ ...log, id: `c${i}`, logged_on: addDaysIso(start, i) })).reverse();
  beforeEach(() => vi.mocked(api.listCycle).mockResolvedValue(history as never));

  it("names the fertile window when nothing rules it out", async () => {
    card();
    expect(await screen.findByText("Fertile window")).toBeTruthy();
  });

  it("never names it for someone whose contraception suppresses ovulation", async () => {
    vi.mocked(api.getCyclePreference).mockResolvedValue({ suppresses_ovulation: true } as never);
    card();
    expect(await screen.findByText("Day 12")).toBeTruthy();
    expect(screen.queryByText("Fertile window")).toBeNull();
  });

  it("waits for the contraception setting, and says so when it can't be read", async () => {
    let fail!: (e: Error) => void;
    vi.mocked(api.getCyclePreference).mockReturnValue(new Promise((_, no) => { fail = no; }) as never);
    card();
    expect(await screen.findByText("Checking…")).toBeTruthy();
    expect(screen.queryByText("Fertile window")).toBeNull();
    fail(new Error("network unavailable"));
    expect(await screen.findByText(/can't tell you about this person's current cycle day/)).toBeTruthy();
    expect(screen.queryByText("Fertile window")).toBeNull();

    // Retry asks only for what is missing.
    vi.mocked(api.getCyclePreference).mockResolvedValue({ suppresses_ovulation: true } as never);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Day 12")).toBeTruthy();
    expect(api.listPregnancies).toHaveBeenCalledTimes(1);
  });

  it("pauses predictions after a birth until a period is logged", async () => {
    vi.mocked(api.listPregnancies).mockResolvedValue(
      historyPageOf([{ id: "p1", active: false, ended_on: today() }] as never),
    );
    card();
    expect(await screen.findByText("Postpartum")).toBeTruthy();
    expect(screen.getByText("predictions paused")).toBeTruthy();
    expect(screen.queryByText(/^Day \d+/)).toBeNull();
  });
});
