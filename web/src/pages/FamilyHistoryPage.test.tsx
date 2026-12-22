import { FeatureFlagProvider } from "@/lib/featureFlags";
/**
 * The Family history page used to ignore the person
 * picked in the header ("Your hereditary risk" for everyone), read the caller-rooted /tree plus
 * a 2000-row /records page, date shared conditions by when they were SHARED, and turn every
 * failed read into "No hereditary conditions…" / "No shared family history yet".
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { FamilyHistoryEntry, HereditaryRiskItem, Me, Member } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { ActiveMemberProvider, useActiveMember } from "@/providers/ActiveMemberProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { FamilyHistoryPage } from "./FamilyHistoryPage";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: {
    featureFlags: vi.fn().mockResolvedValue({family_history: true}),
    listMembers: vi.fn(),
    hereditaryRisk: vi.fn(),
    familyHistory: vi.fn(),
    tree: vi.fn(),
    listRecords: vi.fn(),
    listRelationships: vi.fn().mockResolvedValue([]),
  },
}));

const FID = "fam_demo";
const ROBIN = "mem_child"; // "Robin Doe" in the demo fixtures
const JAMIE = "mem_jamie";
const MEMBERS: Member[] = [
  ...demoMembers,
  { ...demoMembers[2], id: JAMIE, display_name: "Jamie Doe", birth_date: null },
];

const risk = (over: Partial<HereditaryRiskItem> = {}): HereditaryRiskItem => ({
  title: "Type 2 diabetes",
  relative_id: "mem_nora",
  relative_name: "Nora",
  relation: "Grandmother",
  degree: 2,
  inheritance_pattern: null,
  occurred_on: null,
  occurred_on_approximate: false,
  ...over,
});

const entry = (over: Partial<FamilyHistoryEntry> = {}): FamilyHistoryEntry => ({
  shared_id: "sh_1",
  owner_family_id: "fam_smith",
  owner_family_name: "the Smiths",
  source_member_id: "src_1",
  source_member_name: "Aunt May",
  linked_member_id: null,
  degree: 1,
  relatedness_known: true,
  record_type: "condition",
  title: "Coeliac disease",
  body: null,
  occurred_on: "2015-04-02",
  occurred_on_approximate: false,
  inheritance_pattern: null,
  shared_at: "2024-02-03T10:00:00Z",
  ...over,
});

/** The router location and the global selection, rendered for exact assertions. */
function Probes() {
  const location = useLocation();
  const { activeMemberId } = useActiveMember();
  return (
    <>
      <p data-testid="location">{location.pathname + location.search}</p>
      <p data-testid="active-person">{activeMemberId}</p>
    </>
  );
}

/** Switches the global person the way the header switcher does. */
function SwitchTo({ id }: { id: string }) {
  const { selectMember } = useActiveMember();
  return (
    <button type="button" onClick={() => selectMember(id)}>
      switch to {id}
    </button>
  );
}

function renderPage(
  route = "/family-history",
  opts: {
    switchTo?: string;
    user?: Me;
    /** Mirrors the app client (App.tsx) when a test needs seeded data to count as fresh. */
    staleTime?: number;
    seed?: (qc: QueryClient) => void;
  } = {},
) {
  const { switchTo, user = demoMe, staleTime = 0, seed } = opts;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime } } });
  seed?.(qc);
  const auth = {
    user,
    loading: false,
    sessionUnverified: false,
    login: async () => null,
    completeTwofa: async () => {},
    loginWithPasskey: async () => {},
    logout: () => {},
    refreshUser: async () => {},
  };
  const view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <AuthContext.Provider value={auth}>
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
          >
            <FeatureFlagProvider><ActiveMemberProvider>
              {switchTo && <SwitchTo id={switchTo} />}
              <Probes />
              <Routes>
                <Route path="/family-history" element={<FamilyHistoryPage />} />
                <Route path="/people/:memberId" element={<p>Person page</p>} />
              </Routes>
            </ActiveMemberProvider></FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, qc };
}

const EMPTY_COPY = [/No hereditary conditions among/, /No shared family history yet/];
function expectNoEmptyCopy() {
  for (const re of EMPTY_COPY) expect(screen.queryByText(re)).toBeNull();
}

afterEach(() => {
  cleanup();
  localStorage.clear();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listMembers).mockResolvedValue(MEMBERS);
  vi.mocked(api.hereditaryRisk).mockResolvedValue([]);
  vi.mocked(api.familyHistory).mockResolvedValue({ entries: [] });
  vi.mocked(api.tree).mockResolvedValue({ nodes: [], edges: [] } as never);
  vi.mocked(api.listRecords).mockResolvedValue([]);
});

describe("FamilyHistoryPage subject", () => {
  it("reads and labels the person picked in the header, from the server's own walk", async () => {
    vi.mocked(api.hereditaryRisk).mockResolvedValue([risk()]);
    renderPage(`/family-history?member=${ROBIN}`);

    expect(await screen.findByText(/Grandmother · Nora/)).toBeTruthy();
    expect(screen.getByText(/Robin Doe['’]s hereditary risk/)).toBeTruthy();
    expect(
      screen.getByText(
        /Degrees are counted from Robin Doe\. Switch person in the header to see someone else['’]s\./,
      ),
    ).toBeTruthy();
    expect(screen.getByText("2nd degree")).toBeTruthy();
    expect(screen.queryByText("1st degree")).toBeNull();
    expect(screen.queryByText(/Your hereditary risk/)).toBeNull();

    expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, ROBIN, expect.any(AbortSignal));
    expect(api.familyHistory).toHaveBeenCalledWith(FID, { root_member_id: ROBIN }, expect.any(AbortSignal));
    // Less plaintext: no caller-rooted tree and no 2000-row records page.
    expect(api.tree).not.toHaveBeenCalled();
    expect(api.listRecords).not.toHaveBeenCalled();
  });

  it("calls the signed-in person 'you'", async () => {
    vi.mocked(api.hereditaryRisk).mockResolvedValue([risk()]);
    renderPage();
    expect(await screen.findByText(/Grandmother · Nora/)).toBeTruthy();
    expect(screen.getByText("Your hereditary risk")).toBeTruthy();
    expect(
      screen.getByText(/Degrees are counted from you\. Switch person in the header/),
    ).toBeTruthy();
    expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, "mem_self", expect.any(AbortSignal));
  });

  it("never calls another login's person 'you', even the family's own (is_self) row", async () => {
    // A second login (John) viewing Jane: Jane's row is the family's is_self row, but it is
    // not the signed-in person's — "you" comes from the login, never from is_self.
    vi.mocked(api.listMembers).mockResolvedValue(
      MEMBERS.map((m) => (m.id === "mem_partner" ? { ...m, user_id: "usr_2" } : m)),
    );
    vi.mocked(api.hereditaryRisk).mockResolvedValue([risk()]);
    renderPage("/family-history?member=mem_self", {
      user: { ...demoMe, id: "usr_2", display_name: "John Doe" },
    });

    expect(await screen.findByText(/Grandmother · Nora/)).toBeTruthy();
    expect(screen.getByText(/Jane Doe['’]s hereditary risk/)).toBeTruthy();
    expect(screen.getByText(/Degrees are counted from Jane Doe\./)).toBeTruthy();
    expect(screen.queryByText(/Your hereditary risk/)).toBeNull();
    expect(screen.queryByText(/Degrees are counted from you/)).toBeNull();
  });

  it("refetches the person's family history on every visit, even when the cache looks fresh", async () => {
    // Kinship edits elsewhere don't invalidate these reads, so a visit must not trust the cache.
    vi.mocked(api.hereditaryRisk).mockResolvedValue([
      risk({ title: "Huntington disease", relative_id: "mem_mum", relative_name: "Mum", relation: "Mother", degree: 1 }),
    ]);
    renderPage("/family-history", {
      staleTime: 15_000, // the app client's default (App.tsx)
      seed: (qc) => {
        qc.setQueryData(["members", FID], MEMBERS);
        qc.setQueryData(["hereditary-risk", FID, "mem_self"], [risk({ title: "Gout" })]);
        qc.setQueryData(["family-history", FID, "mem_self"], { entries: [] });
      },
    });

    expect(await screen.findByText("Huntington disease")).toBeTruthy();
    expect(screen.queryByText("Gout")).toBeNull();
    expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, "mem_self", expect.any(AbortSignal));
    expect(api.familyHistory).toHaveBeenCalledWith(FID, { root_member_id: "mem_self" }, expect.any(AbortSignal));
  });

  it("shows a skeleton, never the previous person's rows, while the new person loads", async () => {
    vi.mocked(api.hereditaryRisk).mockImplementation((_fid, mid) =>
      mid === JAMIE
        ? Promise.resolve([risk({ title: "Gout", relative_id: "mem_pat", relative_name: "Pat" })])
        : new Promise(() => {}),
    );
    vi.mocked(api.familyHistory).mockImplementation((_fid, params) =>
      params?.root_member_id === JAMIE ? Promise.resolve({ entries: [] }) : new Promise(() => {}),
    );
    renderPage(`/family-history?member=${JAMIE}`, { switchTo: ROBIN });
    expect(await screen.findByText("Gout")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: `switch to ${ROBIN}` }));

    expect(await screen.findByText(/Robin Doe['’]s hereditary risk/)).toBeTruthy();
    expect(screen.queryByText("Gout")).toBeNull();
    expect(screen.getAllByRole("status", { name: "Loading" }).length).toBeGreaterThan(0);
    expectNoEmptyCopy();
  });

  it("lists a condition the server found even when no local record page holds it", async () => {
    vi.mocked(api.hereditaryRisk).mockResolvedValue([
      risk({ title: "Huntington disease", relative_id: "mem_mum", relative_name: "Mum", relation: "Mother", degree: 1 }),
    ]);
    renderPage();
    expect(await screen.findByText("Huntington disease")).toBeTruthy();
    expect(screen.getByText("1st degree")).toBeTruthy();
  });
});

describe("FamilyHistoryPage unavailable states", () => {
  it("hereditary-risk failing alone keeps the shared rows and says the list may be incomplete", async () => {
    vi.mocked(api.hereditaryRisk).mockRejectedValue(new Error("boom"));
    vi.mocked(api.familyHistory).mockResolvedValue({ entries: [entry()] });
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Some family history couldn['’]t be loaded/);
    expect(alert.textContent).toMatch(/This list may be incomplete\./);
    // The shared row is in the risk list AND in the timeline.
    expect(screen.getAllByText("Coeliac disease")).toHaveLength(2);
    expectNoEmptyCopy();
    expect(alert.textContent).not.toMatch(/boom/);

    const before = vi.mocked(api.hereditaryRisk).mock.calls.length;
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /Try again/, description: alert.textContent! }));
    await waitFor(() => expect(api.hereditaryRisk).toHaveBeenCalledTimes(before + 1));
  });

  it("family-history failing alone shows both unavailable panels, never the empty copy", async () => {
    vi.mocked(api.familyHistory).mockRejectedValue(new Error("boom"));
    renderPage();

    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    expect(screen.getByText(/Couldn['’]t load family history/)).toBeTruthy();
    expect(screen.getByText(/We couldn['’]t fetch these hereditary conditions just now\./)).toBeTruthy();
    expect(screen.getByText(/Couldn['’]t load shared family history/)).toBeTruthy();
    expect(
      screen.getByText(/Conditions shared by connected families are safe — we just couldn['’]t fetch them\./),
    ).toBeTruthy();
    expectNoEmptyCopy();

    const before = vi.mocked(api.familyHistory).mock.calls.length;
    fireEvent.click(screen.getAllByRole("button", { name: /Try again/ })[1]);
    await waitFor(() => expect(api.familyHistory).toHaveBeenCalledTimes(before + 1));
  });

  it("members failing shows one page-level panel and no sections", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("boom"));
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Couldn['’]t load the people in this family/);
    expect(alert.textContent).toMatch(/Their family history is safe — we just couldn['’]t fetch it\./);
    expect(screen.queryByText(/hereditary risk/)).toBeNull();
    expect(screen.queryByText("Shared family history")).toBeNull();
    expectNoEmptyCopy();

    const before = vi.mocked(api.listMembers).mock.calls.length;
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /Try again/, description: alert.textContent! }));
    await waitFor(() => expect(api.listMembers).toHaveBeenCalledTimes(before + 1));
  });

  it("keeps rows that loaded earlier when a refresh fails, and says so", async () => {
    vi.mocked(api.familyHistory).mockResolvedValueOnce({ entries: [entry()] });
    const { qc } = renderPage();
    expect(await screen.findAllByText("Coeliac disease")).toHaveLength(2);

    vi.mocked(api.familyHistory).mockRejectedValue(new Error("boom"));
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["family-history", FID] });
    });

    expect(await screen.findByText(/Couldn['’]t refresh shared family history/)).toBeTruthy();
    expect(screen.getByText(/Showing what was loaded earlier\./)).toBeTruthy();
    expect(screen.getByText(/Some family history couldn['’]t be loaded/)).toBeTruthy();
    expect(screen.getAllByText("Coeliac disease")).toHaveLength(2);
    expectNoEmptyCopy();
  });

  it("clears cached shared titles and notes after an unavailable response", async () => {
    vi.mocked(api.familyHistory).mockResolvedValueOnce({ entries: [entry({ body: "Private family notes" })] });
    const { qc } = renderPage();
    expect(await screen.findAllByText("Coeliac disease")).toHaveLength(2);
    vi.mocked(api.familyHistory).mockRejectedValue(new ApiError(404, "This shared item is unavailable."));
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["family-history", FID] });
    });
    await waitFor(() => expect(screen.queryByText("Private family notes")).toBeNull());
    expect(screen.queryByText("Coeliac disease")).toBeNull();
    expect(screen.queryByText(/Showing what was loaded earlier/)).toBeNull();
  });

  it("never shows the empty timeline after a failed refresh, even when nothing had loaded", async () => {
    // "Showing what was loaded earlier" over "No shared family history yet" would still be an
    // absence claim made next to a failed read.
    const { qc } = renderPage();
    expect(await screen.findByText("No shared family history yet")).toBeTruthy();

    vi.mocked(api.familyHistory).mockRejectedValue(new Error("boom"));
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["family-history", FID] });
    });

    expect(await screen.findByText(/Couldn['’]t load shared family history/)).toBeTruthy();
    expect(screen.queryByText(/Couldn['’]t refresh shared family history/)).toBeNull();
    expectNoEmptyCopy();
  });
});

describe("FamilyHistoryPage dates and relatedness", () => {
  it("never shows the share date as the onset; marks an approximate onset", async () => {
    vi.mocked(api.familyHistory).mockResolvedValue({
      entries: [
        entry({ shared_id: "undated", source_member_id: "s1", title: "Gout", occurred_on: null }),
        entry({
          shared_id: "approx",
          source_member_id: "s2",
          title: "Glaucoma",
          occurred_on: "2019-03-12",
          occurred_on_approximate: true,
        }),
      ],
    });
    renderPage();

    expect(
      await screen.findByText(new RegExp(`Date unknown · shared ${formatDate("2024-02-03T10:00:00Z")}`)),
    ).toBeTruthy();
    // The gutter shows no share-date year for the undated entry — just a labelled dash.
    expect(screen.queryByText("2024")).toBeNull();
    expect(screen.getByLabelText("Date unknown").textContent).toBe("—");
    expect(screen.getByText("~2019")).toBeTruthy();
    // The risk row carries the "~" marker on the full date too.
    const approxRow = `~${formatDate("2019-03-12", { year: "numeric", month: "short", day: "numeric" })}`;
    expect(screen.getByText(new RegExp(approxRow))).toBeTruthy();
  });

  it("files a known non-blood relative under the timeline only, an unknown one under the risk list", async () => {
    vi.mocked(api.familyHistory).mockResolvedValue({
      entries: [
        entry({
          shared_id: "inlaw",
          source_member_id: "s1",
          title: "Gout",
          degree: null,
          relatedness_known: true,
        }),
        entry({
          shared_id: "unknown",
          source_member_id: "s2",
          title: "Asthma",
          degree: null,
          relatedness_known: false,
        }),
      ],
    });
    renderPage();

    expect(await screen.findAllByText("Asthma")).toHaveLength(2); // risk list + timeline
    expect(screen.getAllByText("Gout")).toHaveLength(1); // timeline only
    expect(screen.getByText(/Not a close blood relative/)).toBeTruthy();
    expect(screen.getByText(/· Relationship unknown/)).toBeTruthy(); // timeline provenance
    expect(screen.getByText(/Shared by the Smiths · relationship unknown/)).toBeTruthy(); // risk row
  });

  it("names a condition shared about the subject themself as the subject, with no relation label", async () => {
    // Degree 0 = the other family's record of this very person: not a relative's condition, so
    // not under the other family's name for them, and not in the risk list.
    vi.mocked(api.familyHistory).mockResolvedValue({
      entries: [entry({ title: "Migraine", degree: 0, source_member_name: "Janie Smith" })],
    });
    renderPage();
    // A timeline row also states the age at onset (unknown on this older payload).
    expect(await screen.findByText("You · shared by the Smiths · Onset age unknown")).toBeTruthy();
    expect(screen.getAllByText("Migraine")).toHaveLength(1); // timeline only
    expect(screen.queryByText(/Janie Smith/)).toBeNull();
    cleanup();

    renderPage(`/family-history?member=${ROBIN}`);
    expect(await screen.findByText("Robin Doe · shared by the Smiths · Onset age unknown")).toBeTruthy();
  });
});

describe("FamilyHistoryPage narrow layout", () => {
  it("lets the two cards shrink below 330px instead of widening the page", async () => {
    const { container } = renderPage();
    await screen.findByText("Shared family history");
    expect(container.querySelector('[class*="minmax(min(100%,330px),1fr)"]')).not.toBeNull();
  });
});

// The subject is pinned in the URL and validated against the current roster before any
// read; inspecting a relative carries the subject and never changes the global selection.
describe("pinned family-history subject", () => {
  const location = () => screen.getByTestId("location").textContent;
  const activePerson = () => screen.getByTestId("active-person").textContent;

  it("writes the resolved subject into the URL once", async () => {
    renderPage("/family-history");
    await waitFor(() => expect(location()).toBe("/family-history?member=mem_self"));
    await waitFor(() => expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, "mem_self", expect.any(AbortSignal)));
    expect(vi.mocked(api.hereditaryRisk).mock.calls.every(([, id]) => id === "mem_self")).toBe(true);
  });

  it("opens a linked relative with the subject pinned, leaving the global selection alone", async () => {
    vi.mocked(api.familyHistory).mockResolvedValue({ entries: [entry({ title: "Asthma", degree: null, linked_member_id: JAMIE, source_member_name: "Jamie" })] });
    renderPage(`/family-history?member=${ROBIN}`);
    await waitFor(() => expect(activePerson()).toBe(ROBIN));
    fireEvent.click(await screen.findByRole("link", { name: /Asthma/ }));
    expect(await screen.findByText("Person page")).toBeTruthy();
    expect(location()).toBe(`/people/${JAMIE}?historySubject=${ROBIN}`);
    expect(activePerson()).toBe(ROBIN);
  });

  it("links a local relative's risk row with the subject pinned", async () => {
    vi.mocked(api.hereditaryRisk).mockResolvedValue([risk({ relative_id: JAMIE, relative_name: "Jamie" })]);
    renderPage(`/family-history?member=${ROBIN}`);
    const row = await screen.findByRole("link", { name: /Type 2 diabetes/ });
    expect(row.getAttribute("href")).toBe(`/people/${JAMIE}?historySubject=${ROBIN}`);
  });

  it.each([
    ["another family's person", "/family-history?member=foreign"],
    ["a duplicated selector", `/family-history?member=${ROBIN}&member=${JAMIE}`],
  ])("refuses %s without reading anyone's history", async (_label, route) => {
    renderPage(route);
    expect(await screen.findByText("This family history isn’t available")).toBeTruthy();
    expect(api.hereditaryRisk).not.toHaveBeenCalled();
    expect(api.familyHistory).not.toHaveBeenCalled();
    expect(location()).toBe(route);
    expect(activePerson()).toBe("mem_self");
  });

  it("a header choice on the history page changes the pinned subject", async () => {
    renderPage(`/family-history?member=${JAMIE}`, { switchTo: ROBIN });
    await waitFor(() => expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, JAMIE, expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole("button", { name: `switch to ${ROBIN}` }));
    await waitFor(() => expect(location()).toBe(`/family-history?member=${ROBIN}`));
    await waitFor(() => expect(api.hereditaryRisk).toHaveBeenCalledWith(FID, ROBIN, expect.any(AbortSignal)));
    expect(activePerson()).toBe(ROBIN);
  });

  it("offers Add a relative to a writer", async () => {
    renderPage(`/family-history?member=${ROBIN}`);
    expect(await screen.findByRole("button", { name: "Add a relative" })).toBeTruthy();
  });

  it("a timeline row is a link to the relative, and plain text when they have no profile here", async () => {
    vi.mocked(api.familyHistory).mockResolvedValue({ entries: [
      entry({ shared_id: "linked", title: "Asthma", linked_member_id: "relative-1", degree: null }),
      entry({ shared_id: "unlinked", title: "Gout", linked_member_id: null, degree: null }),
    ] });
    renderPage(`/family-history?member=${ROBIN}`);
    expect((await screen.findByRole("link", { name: /Asthma/ })).getAttribute("href")).toBe(
      `/people/relative-1?historySubject=${ROBIN}`,
    );
    expect(screen.getByText("Gout").closest("a, button")).toBeNull();
    expect(screen.queryByRole("button", { name: /Asthma/ })).toBeNull();
  });

  it("shows onset on a shared timeline row", async () => {
    vi.mocked(api.familyHistory).mockResolvedValue({ entries: [entry({ onset_age_years: 42, onset_age_precision: "approximate" })] });
    renderPage(`/family-history?member=${ROBIN}`);
    expect((await screen.findAllByText(/Onset around age 42/)).length).toBeGreaterThan(0);
  });
});
