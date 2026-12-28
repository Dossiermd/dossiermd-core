import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
import { DataQualityPage } from "./DataQualityPage";

/**
 * N9 on the Data quality page. Queries do not retry, so a REJECTED read is not loading:
 * `if (!data) <LoadingScreen/>` spun for good over a failed quality read, and a failed people
 * read dropped every per-person check and still announced "Nothing needs attention."
 */
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/components/MemberAvatar", () => ({
  MemberAvatar: ({ name, decorative }: { name: string; decorative?: boolean }) => (decorative ? null : <span>{name}</span>),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMembers: vi.fn(), getDataQuality: vi.fn() } };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true } as Member;
/** Jane is missing her birth year — a per-person issue only the people read can name. */
const quality = {
  documents_failed: 0,
  documents_pending: 0,
  documents_skipped: 0,
  overdue_events: 0,
  members: [
    { member_id: "m1", is_deceased: false, missing_demographics: ["birth_year"], problems: [], domains: {} },
  ],
};

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DataQualityPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("DataQualityPage over failed reads", () => {
  it("offers Try again when the quality read failed, instead of a spinner that never ends", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.getDataQuality).mockRejectedValue(new Error("network unavailable"));
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByText("Loading…")).toBeNull();

    vi.mocked(api.getDataQuality).mockResolvedValue(quality as never);
    await userEvent.click(retry);
    expect(await screen.findByText("Jane Doe is missing birth year")).toBeTruthy();
  });

  it("never says 'Nothing needs attention.' when the people read failed", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    vi.mocked(api.getDataQuality).mockResolvedValue(quality as never);
    page();
    expect(await screen.findByRole("button", { name: "Try again" })).toBeTruthy();
    expect(screen.queryByText(/Nothing needs/)).toBeNull();
  });

  it("names the per-person issue once every read landed", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.getDataQuality).mockResolvedValue(quality as never);
    page();
    expect(await screen.findByText("Jane Doe is missing birth year")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("says when a counted domain has no date, instead of 'never'", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.getDataQuality).mockResolvedValue({
      ...quality,
      members: [{ ...quality.members[0], domains: { labs: { count: 3, last: null } } }],
    } as never);
    page();
    expect(await screen.findByText("3 · no date")).toBeTruthy();
    expect(screen.getByText(/“—” means not tracked yet/)).toBeTruthy();
  });

  it("links stored impossible dates and parent loops to the person, deceased or not", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    vi.mocked(api.getDataQuality).mockResolvedValue({
      ...quality,
      members: [
        {
          member_id: "m1",
          is_deceased: true,
          missing_demographics: ["birth_year"],
          problems: ["impossible_dates", "ancestry_loop"],
          domains: {},
        },
      ],
    } as never);
    page();
    for (const text of [
      "Jane Doe has dates of birth or passing that can't be right",
      "Jane Doe is recorded as their own ancestor",
    ])
      expect((await screen.findByRole("link", { name: text })).getAttribute("href")).toBe(
        "/people/m1",
      );
    expect(screen.queryByText(/is missing/)).toBeNull();
  });
});

it("reads each person's name once in their row's link", async () => {
  vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
  vi.mocked(api.getDataQuality).mockResolvedValue(quality as never);
  page();
  expect(await screen.findByRole("link", { name: "Jane Doe" })).toBeTruthy();
});
