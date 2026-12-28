import { sectionReadError } from "@/lib/readState";
import { FeatureFlagProvider } from "@/lib/featureFlags";
// The hub share dialog: the share-preview drop list and the private-condition block come from
// GET …/share-preview (a read → fetch spy); minting is a mutation (→ the harness's mutation log).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import type { HubTile } from "@/lib/hubTypes";
import axe from "axe-core";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError } from "@/lib/api";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { historyPageOf } from "@/lib/historyPage";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { Button } from "@/components/ui/button";
import { ReportShareDialog } from "./ReportShareDialog";
import { FINAL_ACTION, passPersonStep, reachReportDelivery, stubReportPreview } from "@/test/reportReviewHarness";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";

const mutations = () =>
  (globalThis as unknown as { __storyMutations: { method: string; body?: Record<string, unknown> }[] }).__storyMutations;

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

const tiles = [
  { id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "x" },
  { id: "t2", kind: "mood", width: "half", height: "short", title: null, window: null },
] as unknown as HubTile[];

function mount(preview?: unknown) {
  stubReportPreview();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const path = fetchUrl(input).pathname;
    if (path.endsWith("/feature-flags")) return json({documents: true, labs: true});
    if (path.endsWith("/share-preview")) return json(preview);
    if (path.endsWith("/report-links")) return json([]);
    if (path.endsWith("/records")) return json([]);
    return new Promise<Response>(() => {});
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <FeatureFlagProvider><ReportShareDialog
              familyId="fam_demo"
              member={demoMembers[0]}
              presetSections={preview === undefined ? ["profile"] : undefined}
              hub={preview === undefined ? undefined : {
                id: "h1",
                title: "Diabetes",
                tiles,
                window: { preset: "30d", start: null, end: null },
                savedWindow: { preset: "90d", start: null, end: null },
              }}
              trigger={<Button>Share</Button>}
            /></FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share" }));
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ReportShareDialog — hub mode", () => {
  it("lists what the link will leave out, then mints a hub link over the hub's window", async () => {
    mount({
      blocked: false,
      included: ["t1"],
      dropped: [
        { tile_id: "t2", tile_title: null, series_label: null, reason: "journal" },
        { tile_id: "t1", tile_title: "Plan", series_label: "Birth control", reason: "private_item" },
      ],
    });
    const dialog = await screen.findByRole("dialog");
    await passPersonStep(dialog);
    expect(await within(dialog).findByText("Left out of the shared view")).toBeTruthy();
    // No tile_title from the server → the owner's own heading for that tile ("Mood").
    expect(within(dialog).getByText("Mood — Journals are never shared")).toBeTruthy();
    expect(within(dialog).getByText("Birth control — Marked private")).toBeTruthy();
    expect(within(dialog).queryByText("Sections to include")).toBeNull();
    expect(within(dialog).getByText(/The link shows the last 30 days\./)).toBeTruthy();
    await reachReportDelivery(dialog);
    // The review asked for exactly the hub scope.
    expect(vi.mocked(api.previewReport).mock.calls[0][2]).toMatchObject({ hub_ref: "h1", window_days: 30, sections: [] });
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.link }));
    await waitFor(() => expect(mutations().slice(-1)[0]?.method).toBe("createReportLink"));
    // hub links send sections [] (the server ignores them); 30D differs from the saved 90D.
    expect(mutations().slice(-1)[0]?.body).toMatchObject({ hub_ref: "h1", window_days: 30, sections: [], review_token: "receipt-1" });
  });

  it("refuses to share a hub linked to a private condition", async () => {
    mount({ blocked: true, included: [], dropped: [] });
    const dialog = await screen.findByRole("dialog");
    await passPersonStep(dialog);
    expect(
      await within(dialog).findByText("This hub contains information from a private condition and cannot be shared."),
    ).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }) as HTMLButtonElement).disabled).toBe(true);
    expect(api.previewReport).not.toHaveBeenCalled();
  });
});

// --- A report refusal withdraws a shown link + password, in both modes ---------

// Captured before any spy: spying on the harness proxy replaces the actual method in place.
const realCreateReportLink = (await vi.importActual<typeof import("@/lib/api")>("@/lib/api")).api
  .createReportLink;
const CREATED = {
  id: "l1",
  token: "tok-secret",
  url: "https://app.test/report/tok-secret",
  password: "pw-secret-123",
  password_protected: true,
  sections: ["profile"],
  hub_ref: null,
  member_id: demoMembers[0].id,
  expires_at: "2026-11-15T00:00:00Z",
  created_at: "2026-11-01T00:00:00Z",
  revoked_at: null,
  last_accessed_at: null,
  access_count: 0,
  emailed: false,
};
const REFUSALS = [
  [404, null, "This report is unavailable."],
  [410, null, "This report is unavailable."],
  [503, "restore_replay_pending", "Your records are being restored. Please try again shortly."],
  [503, "restore_gate_busy", "The service is busy. Please try again shortly."],
] as const;

function respond(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

function refusal(status: number, code: string | null, retryAfter?: string) {
  const detail = code ? { code, message: "server copy" } : "This report is unavailable.";
  return respond(status, { detail }, retryAfter ? { "retry-after": retryAfter } : {});
}

/** Real fetch + the real ApiError parser for both the list read and the mint. */
function mountRefusing(opts: {
  hub: boolean;
  links: () => Response | Promise<Response>;
  mint: () => Response | Promise<Response>;
  preview?: () => Response | Promise<Response>;
}) {
  const posts: string[] = [];
  stubReportPreview();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = fetchUrl(input).pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    if (path.endsWith("/feature-flags")) return json({ documents: true, labs: true });
    if (path.endsWith("/share-preview"))
      return opts.preview ? opts.preview() : json({ blocked: false, included: ["t1"], dropped: [] });
    if (path.endsWith("/report-links") && method === "POST") {
      posts.push(path);
      return opts.mint();
    }
    if (path.endsWith("/report-links")) return opts.links();
    if (path.endsWith("/records")) return json([]);
    return new Promise<Response>(() => {});
  });
  vi.spyOn(api, "createReportLink").mockImplementation((...args) => realCreateReportLink(...args));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <FeatureFlagProvider>
              <ReportShareDialog
                familyId="fam_demo"
                member={demoMembers[0]}
                presetSections={opts.hub ? undefined : ["profile"]}
                hub={
                  opts.hub
                    ? {
                        id: "h1",
                        title: "Diabetes",
                        tiles,
                        window: { preset: "30d", start: null, end: null },
                        savedWindow: { preset: "90d", start: null, end: null },
                      }
                    : undefined
                }
                trigger={<Button>Share</Button>}
              />
            </FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share" }));
  return { qc, posts };
}

function expectCredentialsGone() {
  expect(document.body.textContent).not.toContain(CREATED.url);
  expect(document.body.textContent).not.toContain(CREATED.password);
  expect(screen.queryByText("Link created.")).toBeNull();
  expect(screen.queryByText("Link created and emailed.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Create another" })).toBeNull();
}

describe("ReportShareDialog — report refusals withdraw shown credentials", () => {
  it.each(REFUSALS.flatMap((r) => [[...r, false], [...r, true]] as const))(
    "a %s %s list refetch refusal (%s) clears the result; hub mode %s",
    async (status, code, message, hub) => {
      let reads = 0;
      let refuse!: () => void;
      const refused = new Promise<void>((resolve) => (refuse = resolve));
      mountRefusing({
        hub,
        links: () => (reads++ === 0 ? json([]) : refused.then(() => refusal(status, code))),
        mint: () => respond(201, CREATED),
      });
      const dialog = await screen.findByRole("dialog");
      await reachReportDelivery(dialog);
      const create = await within(dialog).findByRole("button", { name: FINAL_ACTION.link });
      await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(create);
      // Visible before the refusal …
      expect(await within(dialog).findByText(CREATED.password)).toBeTruthy();
      // … in full, wrapped, never cut off with an ellipsis.
      expect(within(dialog).getByText(CREATED.url).className).toContain("break-all");
      expect(within(dialog).getByText(CREATED.url).className).not.toContain("truncate");
      // … the post-mint list refetch refuses while the result panel is mounted.
      await act(async () => refuse());
      expect(await within(dialog).findByText(message)).toBeTruthy();
      expectCredentialsGone();
      if (!hub) {
        expect((screen.getByRole("checkbox", { name: "Profile & demographics" }) as HTMLInputElement).checked).toBe(
          true,
        );
      }
    },
  );

  it.each(REFUSALS)("a %s %s mint refusal shows the fixed copy and no credentials", async (status, code, message) => {
    const { posts } = mountRefusing({ hub: false, links: () => json([]), mint: () => refusal(status, code) });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(await within(dialog).findByRole("button", { name: FINAL_ACTION.link }));
    expect(await within(dialog).findByText(message)).toBeTruthy();
    expectCredentialsGone();
    expect(posts).toHaveLength(1);
    // The draft (and its still-current review) is kept; editing returns to the same selection.
    fireEvent.click(within(dialog).getByRole("button", { name: REPORT_REVIEW_COPY.EDIT_SECTIONS }));
    expect((screen.getByRole("checkbox", { name: "Profile & demographics" }) as HTMLInputElement).checked).toBe(true);
  });

  it("a hub preview refusal clears a shown hub link", async () => {
    let previews = 0;
    const { qc } = mountRefusing({
      hub: true,
      links: () => json([]),
      mint: () => respond(201, CREATED),
      preview: () =>
        previews++ === 0 ? json({ blocked: false, included: ["t1"], dropped: [] }) : refusal(404, null),
    });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    const create = await within(dialog).findByRole("button", { name: FINAL_ACTION.link });
    await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(create);
    expect(await within(dialog).findByText(CREATED.password)).toBeTruthy();
    await act(() => qc.invalidateQueries({ queryKey: ["hubs", "fam_demo", "share-preview"] }));
    expect(await within(dialog).findByText("This report is unavailable.")).toBeTruthy();
    expectCredentialsGone();
  });

  it("an older mint success never repopulates credentials after a newer refusal", async () => {
    let release!: (r: Response) => void;
    let reads = 0;
    const { qc } = mountRefusing({
      hub: false,
      links: () => (reads++ === 0 ? json([]) : refusal(404, null)),
      mint: () => new Promise<Response>((resolve) => (release = resolve)),
    });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(await within(dialog).findByRole("button", { name: FINAL_ACTION.link }));
    await waitFor(() => expect(release).toBeTypeOf("function"));
    await act(() => qc.invalidateQueries({ queryKey: ["report-links"] }));
    expect(await within(dialog).findByText("This report is unavailable.")).toBeTruthy();
    await act(async () => release(respond(201, CREATED)));
    await waitFor(() => expect(api.createReportLink).toHaveBeenCalledTimes(1));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expectCredentialsGone();
  });

  it.each([
    [503, "restore_gate_busy", "7", 7],
    [503, "restore_replay_pending", "7", 7],
    [503, "restore_gate_busy", undefined, 1],
    [503, "restore_replay_pending", "Wed, 21 Oct 2026 07:28:00 GMT", 5],
  ] as const)("%s %s waits Retry-After %s (%ss) and never retries by itself", async (status, code, header, wait) => {
    const { posts } = mountRefusing({ hub: false, links: () => json([]), mint: () => refusal(status, code, header) });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    const create = await within(dialog).findByRole("button", { name: FINAL_ACTION.link });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      fireEvent.click(create);
      for (let i = 0; i < 20 && !within(dialog).queryByRole("button", { name: "Try again" }); i++) {
        await act(() => vi.advanceTimersByTimeAsync(1));
      }
      const retry = within(dialog).getByRole("button", { name: "Try again" }) as HTMLButtonElement;
      expect(retry.disabled).toBe(true);
      expect((create as HTMLButtonElement).disabled).toBe(true);
      await act(() => vi.advanceTimersByTimeAsync(wait * 1000 - 100));
      expect(retry.disabled).toBe(true);
      expect(posts).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(200));
      expect((within(dialog).getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(false);
      expect(posts).toHaveLength(1); // the timer only enables the control
      fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
      for (let i = 0; i < 20 && posts.length < 2; i++) await act(() => vi.advanceTimersByTimeAsync(1));
      expect(posts).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("ReportShareDialog — profile errors", () => {
  it.each([
    [404, "This report is unavailable."],
    [422, "Check the expiry"],
    [409, "Your family access changed. Please try again."],
  ] as const)("shows a %s failure and keeps the profile draft", async (status, message) => {
    vi.spyOn(api, "createReportLink").mockRejectedValueOnce(new ApiError(status, message));
    mount();
    await reachReportDelivery();
    const button = await screen.findByRole("button", { name: FINAL_ACTION.link });
    fireEvent.click(button);
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText("This hub is unavailable.")).toBeNull(); // the retired hub-only copy
    expect((button as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText("Link created.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: REPORT_REVIEW_COPY.EDIT_SECTIONS }));
    expect((screen.getByRole("checkbox", { name: "Profile & demographics" }) as HTMLInputElement).checked).toBe(true);
  });
});

describe("ReportShareDialog — section availability", () => {
  // A default install: every operator flag at its shipped default, treatments OFF.
  const DEFAULT_FLAGS = {
    measurements: true, labs: true, family_history: true, supplements: true, medications: true,
    treatments: false, nutrition: true, exercise: true, sleep: true, assessments: true,
    documents: true, cycle: true, trigger_finder: true, reports: true,
  };

  function mountOrdinary(flags: Record<string, boolean>) {
    stubReportPreview();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = fetchUrl(input).pathname;
      if (path.endsWith("/feature-flags")) return json(flags);
      if (path.endsWith("/report-links")) return json([]);
      if (path.endsWith("/records")) return json([]);
      return new Promise<Response>(() => {});
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthContext.Provider
            value={{
              user: demoMe,
              loading: false,
              sessionUnverified: false,
              login: async () => null,
              completeTwofa: async () => {},
              loginWithPasskey: async () => {},
              logout: () => {},
              refreshUser: async () => {},
            }}
          >
            <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
              <FeatureFlagProvider>
                <ReportShareDialog familyId="fam_demo" member={demoMembers[0]} trigger={<Button>Share</Button>} />
              </FeatureFlagProvider>
            </UnitContext.Provider>
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("never offers or sends treatments on a default install", async () => {
    mountOrdinary(DEFAULT_FLAGS);
    // Open once the flags have resolved (the dialog re-applies its defaults on every open).
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    const dialog = await screen.findByRole("dialog");
    await passPersonStep(dialog);
    await within(dialog).findByRole("checkbox", { name: "Conditions & records" });
    expect(within(dialog).queryByRole("checkbox", { name: "Treatment cycles" })).toBeNull();
    await reachReportDelivery(dialog);
    const create = within(dialog).getByRole("button", { name: FINAL_ACTION.link });
    await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(create);
    await waitFor(() => expect(mutations().slice(-1)[0]?.method).toBe("createReportLink"));
    expect(mutations().slice(-1)[0]?.body).toMatchObject({
      sections: ["profile", "records", "measurements", "labs", "supplements", "lifestyle", "exercise", "sleep", "documents"],
    });
  });
});

// --- The doctor flow's own cases --------------------------------------------
describe("ReportShareDialog — the doctor flow", () => {
  const AXE = { rules: { "color-contrast": { enabled: false }, region: { enabled: false }, "heading-order": { enabled: false } } };
  const amina = { ...demoMembers[1], id: "mem-1", display_name: "Dr Amina 長谷川" };
  const robin = { ...demoMembers[2], id: "mem-2", display_name: "Robin" };

  function mountFlow(opts: {
    member?: typeof amina;
    roster?: (typeof amina)[];
    links?: () => ReturnType<typeof api.listReportLinks>;
  } = {}) {
    vi.spyOn(api, "listMembers").mockResolvedValue(opts.roster ?? [amina, robin]);
    const links = vi.spyOn(api, "listReportLinks");
    if (opts.links) links.mockImplementation(opts.links);
    else links.mockResolvedValue([]);
    vi.spyOn(api, "listRecords").mockResolvedValue([]);
    vi.spyOn(api, "listCareProviders").mockResolvedValue(historyPageOf([]) as never);
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = fetchUrl(input).pathname;
      if (path.endsWith("/feature-flags")) return json({ documents: true, labs: true });
      return new Promise<Response>(() => {});
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const tree = (familyId: string) => (
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthContext.Provider
            value={{
              user: demoMe, loading: false, sessionUnverified: false, login: async () => null,
              completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
            }}
          >
            <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
              <FeatureFlagProvider>
                <ReportShareDialog familyId={familyId} member={opts.member} trigger={<Button>Share</Button>} />
              </FeatureFlagProvider>
            </UnitContext.Provider>
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>
    );
    const view = render(tree("fam_demo"));
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    return { rerender: (familyId: string) => view.rerender(tree(familyId)) };
  }

  it("refuses a supplied person who is no longer in the roster, without a review", async () => {
    stubReportPreview();
    mountFlow({ member: amina, roster: [robin] });
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(within(dialog).getByRole("combobox", { name: "Person" })).toHaveProperty("value", ""));
    fireEvent.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
    expect(await within(dialog).findByText(DOCTOR_SHARING_COPY.PERSON_REQUIRED)).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION })).toBeNull();
    expect(api.previewReport).not.toHaveBeenCalled();
  });

  it("says when the conditions couldn't be read, and reads them again on retry", async () => {
    stubReportPreview();
    mountFlow({ member: amina });
    const read = vi.spyOn(api, "listRecords").mockRejectedValue(new Error("offline"));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
    const failed = await within(dialog).findByText(sectionReadError("this person's conditions"));
    expect(within(dialog).queryByText("Limit to conditions (optional)")).toBeNull();
    read.mockResolvedValue([{ id: "c1", member_id: "mem-1", record_type: "condition", title: "Asthma" }] as never);
    fireEvent.click(within(dialog).getByRole("button", { name: /try again|retry/i }));
    expect(await within(dialog).findByText("Asthma")).toBeTruthy();
    expect(failed.isConnected).toBe(false);
  });

  it("never offers a person shared in from a connected account", async () => {
    stubReportPreview();
    mountFlow({ member: { ...amina, linked_unit_name: "Smith" }, roster: [{ ...amina, linked_unit_name: "Smith" }] });
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(DOCTOR_SHARING_COPY.NO_PERSON)).toBeTruthy();
    expect(api.previewReport).not.toHaveBeenCalled();
  });

  it("changing the expiry at delivery re-reviews with it and submits nothing", async () => {
    const preview = stubReportPreview();
    const create = vi.spyOn(api, "createReportLink");
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    expect((await axe.run(dialog, AXE)).violations).toEqual([]);
    fireEvent.change(within(dialog).getByRole("combobox", { name: "Link expires after" }), { target: { value: "30" } });
    await within(dialog).findByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING });
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(2));
    expect(preview.mock.calls[1][2]).toMatchObject({ expires_in_days: 30 });
    expect(within(dialog).queryByRole("button", { name: FINAL_ACTION.link })).toBeNull();
    fireEvent.click(await within(dialog).findByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }));
    expect(await within(dialog).findByRole("button", { name: FINAL_ACTION.link })).toBeTruthy();
    expect(create).not.toHaveBeenCalled();
  });

  it("emails only from a plausible address; the address, label and password never re-review", async () => {
    const preview = stubReportPreview();
    const create = vi.spyOn(api, "createReportLink").mockResolvedValue({ ...CREATED, password: null, password_protected: false, emailed: true } as never);
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog, { delivery: "email" });
    const field = within(dialog).getByLabelText("Email to recipient");
    fireEvent.change(field, { target: { value: "doctor@" } });
    fireEvent.change(within(dialog).getByLabelText(REPORT_REVIEW_COPY.LABEL_FIELD), { target: { value: "GP visit" } });
    fireEvent.click(within(dialog).getByRole("switch", { name: "Password protect (recommended)" }));
    const summary = within(dialog).getByRole("region", { name: DOCTOR_SHARING_COPY.SUMMARY_HEADING });
    expect(within(summary).getByText(DOCTOR_SHARING_COPY.PROTECTION_NONE)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.email }));
    expect(await within(dialog).findByText("Enter an email address, such as doctor@example.com.")).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(within(dialog).getByLabelText("Email to recipient")));
    expect(create).not.toHaveBeenCalled();
    expect((await axe.run(dialog, AXE)).violations).toEqual([]);
    fireEvent.change(within(dialog).getByLabelText("Email to recipient"), { target: { value: "doctor@example.test" } });
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.email }));
    expect(await within(dialog).findByText("Link created and emailed.")).toBeTruthy();
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0][2]).toMatchObject({ recipient_email: "doctor@example.test", password_protect: false, label: "GP visit", review_token: "receipt-1" });
    expect(preview).toHaveBeenCalledTimes(1);
    expect((await axe.run(dialog, AXE)).violations).toEqual([]);
  });

  it("maps the server's recipient 422 to the field and shows none of its text", async () => {
    stubReportPreview();
    const create = vi.spyOn(api, "createReportLink").mockRejectedValue(
      new ApiError(422, "RAW_SENTINEL", [{ loc: ["body", "recipient_email"], input: "SECRET_SENTINEL" }], true));
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog, { delivery: "email" });
    fireEvent.change(within(dialog).getByLabelText("Email to recipient"), { target: { value: "doctor@example.test" } });
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.email }));
    expect(await within(dialog).findByText("Enter an email address, such as doctor@example.com.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("SECRET_SENTINEL");
    expect(document.body.textContent).not.toContain("RAW_SENTINEL");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("an ambiguous mint explains the uncertainty and never mints again by itself", async () => {
    stubReportPreview();
    const create = vi.spyOn(api, "createReportLink").mockRejectedValue(new NetworkError("lost"));
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.link }));
    expect(await within(dialog).findByText(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED)).toBeTruthy();
    expect(within(dialog).queryByText(UNCONFIRMED_WRITE_MESSAGE)).toBeNull();
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(create).toHaveBeenCalledTimes(1);
    expect(api.listReportLinks).toHaveBeenCalledTimes(2); // refreshed what is listed
  });

  // The mint route has no Idempotency-Key replay, so after an unknown outcome
  // the final action is latched OFF — a second tap would mint a second live link (or email).
  for (const [kind, error] of [
    ["network", new NetworkError("lost")],
    ["5xx", new ApiError(502, "Bad gateway")],
  ] as const) {
    for (const via of ["link", "email"] as const) {
      it(`latches the ${via} action after an unknown (${kind}) mint until the list is refreshed`, async () => {
        stubReportPreview();
        const create = vi.spyOn(api, "createReportLink").mockRejectedValue(error);
        mountFlow({ member: amina });
        const dialog = await screen.findByRole("dialog");
        await reachReportDelivery(dialog, via === "email" ? { delivery: "email" } : undefined);
        if (via === "email") {
          fireEvent.change(within(dialog).getByLabelText("Email to recipient"), { target: { value: "doctor@example.test" } });
        }
        const final = () => within(dialog).getByRole("button", { name: FINAL_ACTION[via] }) as HTMLButtonElement;
        fireEvent.click(final());
        const notice = await within(dialog).findByRole("alert");
        expect(notice.textContent).toContain(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED);
        await waitFor(() => expect(final().disabled).toBe(true));
        fireEvent.click(final());
        await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
        expect(create).toHaveBeenCalledTimes(1);
        // The automatic re-read alone does not release the latch: only a deliberate refresh does.
        expect(final().disabled).toBe(true);
        const reads = vi.mocked(api.listReportLinks).mock.calls.length;
        fireEvent.click(within(notice).getByRole("button", { name: DOCTOR_SHARING_COPY.REFRESH_LINKS }));
        await waitFor(() => expect(final().disabled).toBe(false));
        expect(vi.mocked(api.listReportLinks).mock.calls.length).toBe(reads + 1);
        expect(within(dialog).queryByText(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED)).toBeNull();
        expect(create).toHaveBeenCalledTimes(1);
      });
    }
  }

  it("keeps the latch when the deliberate refresh itself fails", async () => {
    stubReportPreview();
    vi.spyOn(api, "createReportLink").mockRejectedValue(new NetworkError("lost"));
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.link }));
    const notice = await within(dialog).findByRole("alert");
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    vi.mocked(api.listReportLinks).mockRejectedValue(new NetworkError("still offline"));
    fireEvent.click(within(notice).getByRole("button", { name: DOCTOR_SHARING_COPY.REFRESH_LINKS }));
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect((within(dialog).getByRole("button", { name: FINAL_ACTION.link }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(dialog).getByText(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED)).toBeTruthy();
  });

  it("restarting the review releases the latch (Edit sections, then review again)", async () => {
    stubReportPreview();
    const create = vi.spyOn(api, "createReportLink").mockRejectedValue(new NetworkError("lost"));
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.link }));
    await within(dialog).findByText(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED);
    fireEvent.click(within(dialog).getByRole("button", { name: REPORT_REVIEW_COPY.EDIT_SECTIONS }));
    expect(within(dialog).queryByText(DOCTOR_SHARING_COPY.MINT_UNCONFIRMED)).toBeNull();
    await reachReportDelivery(dialog);
    await waitFor(() =>
      expect((within(dialog).getByRole("button", { name: FINAL_ACTION.link }) as HTMLButtonElement).disabled).toBe(false));
    expect(create).toHaveBeenCalledTimes(1);
  });

  // Found by the doctor-sharing browser journey: with a caller's person preselected, the picker took the
  // dialog's first focus and its suggestion list covered Continue.
  it("starts on Continue, with no suggestion list open, when the caller supplies the person", async () => {
    mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    const proceed = within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE });
    await waitFor(() => expect(document.activeElement).toBe(proceed));
    expect(within(dialog).queryByRole("listbox")).toBeNull();
  });

  // "No active links." only from a list read that actually landed.
  it("shows loading, never the empty state, while the link list is still being read", async () => {
    stubReportPreview();
    mountFlow({ member: amina, links: () => new Promise(() => {}) });
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Loading active links…")).toBeTruthy();
    expect(within(dialog).queryByText("No active links.")).toBeNull();
  });

  // A member revokes only their own links; the server's per-caller can_revoke decides.
  it("offers Revoke only on links the caller may revoke", async () => {
    stubReportPreview();
    const link = (id: string, label: string, can_revoke?: boolean) => ({
      id, token: null, url: null, sections: ["records" as const], member_id: amina.id, label,
      expires_at: "2099-01-01T00:00:00Z", created_at: "2026-11-01T00:00:00Z", revoked_at: null,
      last_accessed_at: null, access_count: 0, ...(can_revoke === undefined ? {} : { can_revoke }),
    });
    mountFlow({
      member: amina,
      links: async () => [link("l1", "Theirs", false), link("l2", "Mine", true), link("l3", "Older server")],
    });
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Theirs")).toBeTruthy();
    // Mine, and the older server's row (no can_revoke: it still let any member revoke).
    expect(within(dialog).getAllByRole("button", { name: "Revoke link" })).toHaveLength(2);
  });

  for (const [kind, error] of [
    ["500", new ApiError(500, "Server error")],
    ["network", new NetworkError("offline")],
  ] as const) {
    it(`a failed (${kind}) link list read is a retryable error, never "No active links."`, async () => {
      stubReportPreview();
      mountFlow({ member: amina, links: () => Promise.reject(error) });
      const dialog = await screen.findByRole("dialog");
      expect(await within(dialog).findByText("Couldn't load the active links")).toBeTruthy();
      expect(within(dialog).queryByText("No active links.")).toBeNull();
      vi.mocked(api.listReportLinks).mockResolvedValue([]);
      fireEvent.click(within(dialog).getByRole("button", { name: /try again|retry/i }));
      expect(await within(dialog).findByText("No active links.")).toBeTruthy();
    });
  }

  it("a late preview after a person change can neither review nor enable a final action", async () => {
    let release!: () => void;
    let first = true;
    vi.spyOn(api, "previewReport").mockImplementation(async (_f, memberId, body) => {
      const answer = {
        review_token: `receipt-${memberId}`, review_expires_at: "2026-11-01T12:10:00Z",
        report: { member_name: memberId, generated_at: "2026-11-01T12:00:00Z", sections: body.sections, window_days: null,
          records: [], documents: [], hereditary: [], hub: null },
      } as never;
      if (first) { first = false; await new Promise<void>((r) => (release = r)); }
      return answer;
    });
    mountFlow();
    const dialog = await screen.findByRole("dialog");
    const person = await within(dialog).findByRole("combobox", { name: "Person" });
    expect(person).toHaveProperty("value", "");
    expect((await axe.run(dialog, AXE)).violations).toEqual([]);
    fireEvent.focus(person);
    fireEvent.mouseDown(await within(dialog).findByRole("option", { name: amina.display_name }));
    fireEvent.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
    fireEvent.click(await within(dialog).findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }));
    await waitFor(() => expect(api.previewReport).toHaveBeenCalledTimes(1));
    fireEvent.click(within(dialog).getByRole("button", { name: REPORT_REVIEW_COPY.EDIT_SECTIONS }));
    fireEvent.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.BACK }));
    const again = await within(dialog).findByRole("combobox", { name: "Person" });
    fireEvent.focus(again);
    fireEvent.mouseDown(await within(dialog).findByRole("option", { name: robin.display_name }));
    await act(async () => release());
    expect(within(dialog).queryByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING })).toBeNull();
    expect(within(dialog).queryByRole("button", { name: FINAL_ACTION.link })).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
    fireEvent.click(await within(dialog).findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }));
    await waitFor(() => expect(api.previewReport).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.previewReport).mock.calls[1][1]).toBe("mem-2");
  });

  it.each(["family", "session"])("a %s change clears the shown link and password", async (change) => {
    stubReportPreview();
    vi.spyOn(api, "createReportLink").mockResolvedValue(CREATED as never);
    const flow = mountFlow({ member: amina });
    const dialog = await screen.findByRole("dialog");
    await reachReportDelivery(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: FINAL_ACTION.link }));
    expect(await within(dialog).findByText(CREATED.password)).toBeTruthy();
    expect((await axe.run(dialog, AXE)).violations).toEqual([]);
    if (change === "family") flow.rerender("fam_other");
    else act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
    await waitFor(() => expect(document.body.textContent).not.toContain(CREATED.password));
    expect(document.body.textContent).not.toContain(CREATED.url);
    expect(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE })).toBeTruthy();
  });
});
