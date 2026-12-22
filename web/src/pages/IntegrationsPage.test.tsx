import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { api, ApiError, NetworkError } from "@/lib/api";
import { betaNote, DISCONTINUED_STATUS, FITBIT_RETIRED_NOTE, POLAR_HISTORY_NOTE, STRAVA_RETIRED_NOTE } from "@/lib/integrations";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import type { Integration } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";
import { IntegrationsPage } from "./IntegrationsPage";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));

/**
 * /integrations owns ONGOING, automated connections only — OAuth wearables, phone sync, and
 * the LibreView card, which is credential-free on web since an earlier change (the pull runs on the
 * user's own device; this page only points at the app and manages connections made before the
 * form was removed). Everything one-off and file-based moved to /import-data,
 * so this page must carry NO file-import entry point at all.
 *
 * Rendered directly rather than through a story because the story file is rewritten in a
 * separate unit of work; this is the durable guard that the two importer mounts stay gone.
 * jest-dom is NOT registered in this project's vitest setup, so assertions use plain
 * truthy/null checks (same as web/src/pages/HelpCenter.test.tsx).
 */
function renderPage(
  // null leaves the integrations list unseeded, so the page reads it (stub listIntegrations).
  integrations: Integration[] | null = [],
  options: { featureFlags?: Record<string, boolean>; role?: "owner" | "viewer"; healthSources?: object[] } = {},
) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  // Seed the complete current-user/family policy map; absent values never grant an offer.
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  if (integrations) qc.setQueryData(["integrations", "fam_demo"], integrations);
  qc.setQueryData(["health-sources", "fam_demo", "mem_self"], options.healthSources ?? []);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "fam_demo"], {
    integration_withings: true, integration_oura: true, integration_dexcom: true,
    integration_fitbit: true, integration_strava: true, integration_polar: false,
    integration_libreview: true, integration_health_connect: true, integration_samsung_health: true,
    integration_apple_health: true, integration_garmin: true, integration_whoop: true,
    ...options.featureFlags,
  });
  const unit = { ...demoUnit, role: options.role ?? "owner" };
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/integrations"]}>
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
          <UnitContext.Provider
            value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <ActiveMemberProvider>
              <IntegrationsPage />
            </ActiveMemberProvider>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  // ActiveMemberProvider persists the selected person per family — clear it so tests can't
  // leak a selection into each other.
  localStorage.clear();
});

describe("/integrations after file import moved to /import-data", () => {
  it("shows a phone that shares only sleep as synced, without a reading count", () => {
    renderPage([], { healthSources: [{ id: "src", member_id: "mem_self", kind: "apple_health",
      label: "iPhone", reading_count: 0, last_synced_at: "2026-06-23T10:00:00Z" }] });
    expect(screen.getByText(/^Synced/).textContent).toMatch(/^\s*Synced · /);
  });

  it("keeps policy-paused connections removable and retries only after an explicit tap", async () => {
    const row: Integration = { id: "paused", provider: "polar", beta: false, member_id: "mem_self",
      member_name: "Jane", status: "disabled", region: null, last_synced_at: null,
      last_error: "policy_denied", reading_count: 0 };
    const sync = vi.spyOn(api, "syncIntegration").mockRejectedValue(new ApiError(404, "feature not available"));
    renderPage([row], { featureFlags: { integration_polar: false } });
    expect(screen.getByText("This action is no longer available for this family.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove" })).toBeTruthy();
    expect(sync).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Sync now" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This action is no longer available for this family."));
    expect(sync).toHaveBeenCalledTimes(1);
    expect(toast.success).not.toHaveBeenCalled();
  });
  it("reports a manual Fitbit retirement in a neutral toast without claiming success", async () => {
    const fitbitRow: Integration = {
      id: "fitbit-1",
      provider: "fitbit",
      beta: true,
      member_id: "mem_self",
      member_name: "Jane Doe",
      status: "active",
      region: null,
      last_synced_at: "2026-10-20T08:30:00Z",
      last_error: null,
      reading_count: 7,
    };
    vi.spyOn(api, "syncIntegration").mockResolvedValue({
      ...fitbitRow,
      status: "discontinued",
      last_error: "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
    });
    renderPage([fitbitRow], { featureFlags: { integration_fitbit: true } });

    fireEvent.click(screen.getByRole("button", { name: "Sync now" }));

    await waitFor(() =>
      expect(toast.message).toHaveBeenCalledWith(
        "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
      ),
    );
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("titles itself Integrations, matching the nav label", () => {
    renderPage();
    expect(screen.getByRole("heading", { level: 1, name: "Integrations" })).toBeTruthy();
    expect(screen.queryByText(/Health & devices/)).toBeNull();
  });

  it("carries no file-import entry point at all", () => {
    renderPage();
    expect(screen.queryByRole("button", { name: /choose file & import/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /import libreview history/i })).toBeNull();
    expect(screen.queryByText("Import from a file")).toBeNull();
  });

  it("drops the Recent readings card — that belongs to measurements", () => {
    renderPage();
    expect(screen.queryByText("Recent readings")).toBeNull();
  });

  it("cross-links to /import-data", () => {
    const { container } = renderPage();
    expect(container.querySelector('a[href="/import-data"]')).toBeTruthy();
  });

  // Ratchet, not a red-first test: an earlier change already removed the web credential form, and
  // tests/test_libreview_client_policy.py fails any web source that reintroduces one. This is
  // the render-level half — the LibreView card must survive the edits below WITHOUT the
  // on-device note being lost and WITHOUT growing a connect form back. (This is a `.test.`
  // file, which that policy scan skips by design, so naming the strings here is safe.)
  it("keeps the LibreView card credential-free and app-pointing", () => {
    renderPage();
    expect(screen.getByText(/never reaches this server/i)).toBeTruthy();
    expect(screen.queryByLabelText(/LibreView password/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /connect libreview/i })).toBeNull();
  });

  // Fitbit stop-gap: the fixture leaves out the four worker-state fields.
  it("shows the Fitbit card without a connect action, and keeps a discontinued row removable", () => {
    const fitbitRow: Integration = {
      id: "fitbit-1",
      provider: "fitbit",
      beta: true,
      member_id: "mem_self",
      member_name: "Jane Doe",
      status: "discontinued",
      region: null,
      last_synced_at: "2026-10-20T08:30:00Z",
      last_error: "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
      reading_count: 7,
    };
    renderPage([fitbitRow], { featureFlags: { integration_fitbit: true } });
    const card = screen.getByText("Fitbit", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
    expect(within(card).getByText(FITBIT_RETIRED_NOTE)).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /connect/i })).toBeNull();
    expect(within(card).getByText("Not syncing")).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /sync now/i })).toBeNull();
    expect(within(card).getByRole("button", { name: "Remove" })).toBeTruthy();
  });
});

function polar(overrides: Partial<Integration> = {}): Integration {
  return { id: "polar-1", provider: "polar", beta: false, member_id: "mem_self", member_name: "Jane Doe",
    status: "active", region: null, last_synced_at: "2026-09-09T08:30:00Z",
    last_error: null, reading_count: 12, ...overrides };
}

describe("direct Polar", () => {
  it("renders the last completed time and partial failure on a direct error card", () => {
    renderPage([polar({status: "error", last_error: "partial: spo2", last_synced_at: "2026-10-05T12:00:00Z"})], {
      featureFlags: { integration_polar: true },
    });
    expect(screen.getByText("error")).toBeTruthy();
    expect(
      screen.getByText(`Last synced ${formatDateTime("2026-10-05T12:00:00Z")} · partial: spo2`),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sync now" })).toBeTruthy();
  });
  it("keeps Polar off until offered, with no obsolete history promise", () => {
    renderPage();
    expect(screen.queryByText("Heart rate, HRV, SpO₂, temperature, sleep and exercises")).toBeNull();
  });
  it("renders direct status and sync actions when offered", () => {
    renderPage([polar()], {featureFlags: {integration_polar: true}});
    expect(screen.getByText("active")).toBeTruthy();
    expect(screen.getByText(/Last synced/)).toBeTruthy();
    expect(screen.getByRole("button", {name: "Sync now"})).toBeTruthy();
    expect(screen.getByRole("button", {name: "Reconnect"})).toBeTruthy();
    expect(screen.queryByText(/latest two days/)).toBeNull();
    expect(screen.queryByText("Some data may be missing")).toBeNull();
  });
  it("keeps existing Polar visible to an owner with offers off", () => {
    renderPage([polar()], {featureFlags: {integration_polar: false}});
    expect(screen.getByText("Heart rate, HRV, SpO₂, temperature, sleep and exercises")).toBeTruthy();
    expect(screen.getByText("12 reading(s)")).toBeTruthy();
    expect(screen.getByRole("button", {name: "Remove"})).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Reconnect Polar"})).toBeNull();
  });
  it.each(["active", "error", "disabled"])("keeps a viewer's existing %s Polar readable with offers off", (status) => {
    renderPage([polar({status})], {featureFlags: {integration_polar: false}, role: "viewer"});
    expect(screen.getByText(status)).toBeTruthy();
    expect(screen.getByText("12 reading(s)")).toBeTruthy();
    expect(screen.queryByRole("button", {name: /sync now|reconnect|remove|connect polar/i})).toBeNull();
  });
  it.each(["withings", "oura", "fitbit", "dexcom", "strava"])("keeps existing %s readable to a viewer with offers off", (provider) => {
    renderPage([polar({provider})], {featureFlags: {[`integration_${provider}`]: false}, role: "viewer"});
    expect(screen.getByText("12 reading(s)")).toBeTruthy();
    expect(screen.queryByRole("button", {name: /sync now|reconnect|remove|connect /i})).toBeNull();
  });
  it("keeps existing Polar readable with its default-off offer for a viewer", () => {
    renderPage([polar()], {role: "viewer"});
    expect(screen.getByText("12 reading(s)")).toBeTruthy();
    expect(screen.queryByRole("button", {name: /sync now|reconnect|remove|connect polar/i})).toBeNull();
  });
  it("offers no mutations to a viewer when offers are on", () => {
    renderPage([polar()], {featureFlags: {integration_polar: true}, role: "viewer"});
    expect(screen.getByText("12 reading(s)")).toBeTruthy();
    expect(screen.queryByRole("button", {name: /sync now|reconnect|remove|connect polar/i})).toBeNull();
  });
  it("does not expose another member's Polar when the offer is off", () => {
    renderPage([polar({member_id: "another-member"})], {featureFlags: {integration_polar: false}});
    expect(screen.queryByText("Heart rate, HRV, SpO₂, temperature, sleep and exercises")).toBeNull();
    expect(screen.queryByText("12 reading(s)")).toBeNull();
  });
  it("reports the synchronous manual result", async () => {
    vi.spyOn(api, "syncIntegration").mockResolvedValue(polar());
    renderPage([polar()], {featureFlags: {integration_polar: true}});
    fireEvent.click(screen.getByRole("button", {name: "Sync now"}));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Synced"));
  });
  it("does not claim success for a partial-sync error", async () => {
    vi.spyOn(api, "syncIntegration").mockResolvedValue(polar({status: "error", last_error: "partial: spo2"}));
    renderPage([polar()], {featureFlags: {integration_polar: true}});
    fireEvent.click(screen.getByRole("button", {name: "Sync now"}));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("partial: spo2"));
    expect(toast.success).not.toHaveBeenCalled();
  });
  it("retries a failed first read explicitly", async () => {
    const list = vi.spyOn(api, "listIntegrations").mockRejectedValueOnce(new NetworkError()).mockResolvedValue([polar()]);
    renderPage(null, {featureFlags: {integration_polar: true}});
    expect(await screen.findByText(/Couldn't check connected apps and devices/)).toBeTruthy();
    expect(screen.getByText(/did not connect or disconnect anything/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", {name: "Try again"}));
    expect(await screen.findByRole("button", {name: "Sync now"})).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });
  it("lets a slow initial read settle without cancelling or polling it", async () => {
    vi.useFakeTimers();
    let finish!: (rows: Integration[]) => void;
    const list = vi.spyOn(api, "listIntegrations").mockImplementation(() =>
      new Promise<Integration[]>((resolve) => { finish = resolve; }));
    renderPage(null, {featureFlags: {integration_polar: true}});
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish([polar()]);
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(screen.getByRole("button", {name: "Sync now"})).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(list).toHaveBeenCalledTimes(1);
  });
  it("does not schedule an integration worker poll", async () => {
    vi.useFakeTimers();
    const list = vi.spyOn(api, "listIntegrations").mockResolvedValue([polar()]);
    renderPage([polar()], {featureFlags: {integration_polar: true}});
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(list).not.toHaveBeenCalled();
  });
});

describe("connector beta display", () => {
  function connection(provider: string, beta: boolean, status = "active"): Integration {
    return {
      id: `beta-${provider}`, provider, beta, member_id: "mem_self", member_name: "Jane Doe",
      status, region: null, last_synced_at: null, last_error: null, reading_count: 9,
    };
  }

  it.each([
    ["withings", "Withings"], ["dexcom", "Dexcom"], ["oura", "Oura"], ["polar", "Polar"],
  ])("labels the %s offer and connected error row", (key, label) => {
    renderPage([connection(key, true, "error")], {
      featureFlags: { integration_polar: true },
    });
    const title = screen.getByText(label, { selector: "p" });
    const offer = title.closest("div.rounded-xl")!;
    expect(within(offer as HTMLElement).getAllByRole("note", { name: "Beta" })).toHaveLength(2);
    expect(within(offer as HTMLElement).getByText(betaNote(label))).toBeTruthy();
    expect(within(offer as HTMLElement).getByText("error")).toBeTruthy();
  });

  // Whatever the Fitbit stop-gap does to the Fitbit offer card, the connected row keeps its
  // badge and no surface gives validation advice for the retired legacy connector.
  it("badges a connected Fitbit row but never shows the Fitbit validation note", () => {
    renderPage([connection("fitbit", true, "error")]);
    const row = screen.getByText("9 reading(s)").closest("div.rounded-xl")!;
    expect(within(row as HTMLElement).getAllByRole("note", { name: "Beta" })).toHaveLength(1);
    expect(screen.queryByText(betaNote("Fitbit"))).toBeNull();
  });

  // Android/iOS draw the offer badge only beside a live Connect button; a retired offer gets none.
  it("does not badge the retired Fitbit offer header", () => {
    renderPage();
    const title = screen.getByText("Fitbit", { selector: "p" });
    const header = title.parentElement!;
    expect(within(header).queryByRole("note", { name: "Beta" })).toBeNull();
    expect(screen.getByText(FITBIT_RETIRED_NOTE)).toBeTruthy();
  });

  // Strava is switched off on the server: an existing connection's card explains why, offers no
  // connect and gives no validation advice; the row reads "Not syncing".
  it("explains the switched-off Strava offer and keeps the stopped row removable", () => {
    renderPage([connection("strava", false, DISCONTINUED_STATUS)], {
      featureFlags: { integration_strava: false },
    });
    const title = screen.getByText("Strava", { selector: "p" });
    expect(within(title.parentElement!).queryByRole("note", { name: "Beta" })).toBeNull();
    expect(screen.getByText(STRAVA_RETIRED_NOTE)).toBeTruthy();
    expect(screen.queryByText(betaNote("Strava"))).toBeNull();
    expect(screen.getByText("Not syncing")).toBeTruthy();
    const row = screen.getByText("Not syncing").closest("div.rounded-xl")!;
    expect(within(row as HTMLElement).queryByRole("note", { name: "Beta" })).toBeNull();
  });

  // An operator with their own Strava app lifts the switch; the server then offers it.
  it("offers Strava as a Beta connector once the server offers it again", () => {
    renderPage([], { featureFlags: { integration_strava: true } });
    expect(screen.queryByText(STRAVA_RETIRED_NOTE)).toBeNull();
    expect(screen.getByText(betaNote("Strava"))).toBeTruthy();
  });

  it("reads connected beta from the API rather than the offer set", () => {
    renderPage([connection("withings", false)]);
    const row = screen.getByText("9 reading(s)").closest("div.rounded-xl")!;
    expect(within(row as HTMLElement).queryByRole("note", { name: "Beta" })).toBeNull();
    expect(screen.getByText(betaNote("Withings"))).toBeTruthy();
  });

  it("does not label LibreView's validated legacy row or phone guidance", () => {
    renderPage([connection("libreview", false)]);
    const guidance = screen.getByText("LibreView", { selector: "p" }).closest("div.rounded-lg")!;
    const row = screen.getByText("9 reading(s)").closest("div.rounded-xl")!;
    expect(within(row as HTMLElement).queryByRole("note", { name: "Beta" })).toBeNull();
    expect(screen.queryByText(betaNote("LibreView"))).toBeNull();
    expect(within(guidance as HTMLElement).queryByRole("note", { name: "Beta" })).toBeNull();
  });

  it("keeps a connected beta readable for a viewer with new offers off", () => {
    renderPage([connection("polar", true, "disabled")], {
      role: "viewer", featureFlags: { integration_polar: false },
    });
    const row = screen.getByText("9 reading(s)").closest("div.rounded-xl")!;
    expect(within(row as HTMLElement).getByRole("note", { name: "Beta" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /sync now|reconnect|remove|connect polar/i })).toBeNull();
  });
});

it("shows Polar's exercise history limit on the offered card", () => {
  renderPage([], { featureFlags: { integration_polar: true } });
  expect(screen.getByText(POLAR_HISTORY_NOTE)).toBeTruthy();
});

it("shows the history note once on a connected Polar row for the active member", () => {
  renderPage([
    polar(),
    polar({ id: "oura-1", provider: "oura" }),
    polar({ id: "polar-other", member_id: "another-member", member_name: "Other member" }),
  ], { featureFlags: { integration_polar: true, integration_oura: true } });
  expect(screen.getAllByText(POLAR_HISTORY_NOTE)).toHaveLength(1);
  const polarCard = screen.getByText("Polar", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
  expect(within(polarCard).getByText(POLAR_HISTORY_NOTE)).toBeTruthy();
  const ouraCard = screen.getByText("Oura", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
  expect(within(ouraCard).queryByText(POLAR_HISTORY_NOTE)).toBeNull();
  expect(screen.queryByText("Other member")).toBeNull();
});

it("does not show another member's Polar history note with the offer off", () => {
  renderPage([polar({ member_id: "another-member" })], { featureFlags: { integration_polar: false } });
  expect(screen.queryByText(POLAR_HISTORY_NOTE)).toBeNull();
});

it("explains precedence on an offered card and warns on a failing connection", () => {
  renderPage([polar({ status: "error" })], { featureFlags: { integration_polar: true, integration_oura: true } });
  expect(screen.getAllByText(
    "While Oura is connected here, it can supply heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts. In Health Connect / Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs.",
  ).length).toBeGreaterThan(0);
  expect(screen.getByText(
    "This connection is failing, so its heart rate, SpO₂, temperature, sleep and workouts may be missing for now. For the same Polar data in Health Connect / Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use Health Connect / Apple Health instead, remove this connection. Readings skipped meanwhile can be restored with Re-import.",
  )).toBeTruthy();
});

it("shows no precedence copy on a discontinued Fitbit row", () => {
  renderPage([polar({ id: "fitbit-1", provider: "fitbit", status: DISCONTINUED_STATUS })], {
    featureFlags: { integration_fitbit: true },
  });
  const card = screen.getByText("Fitbit", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
  expect(within(card).getByText("Not syncing")).toBeTruthy();
  expect(within(card).getByRole("button", { name: "Remove" })).toBeTruthy();
  expect(within(card).queryByRole("button", { name: /sync now/i })).toBeNull();
  expect(within(card).queryByText(/matching phone readings may be skipped/)).toBeNull();
  expect(within(card).queryByText(/This connection is failing/)).toBeNull();
});

it("keeps a retired Fitbit offer without connect or precedence copy", () => {
  renderPage([], { featureFlags: { integration_fitbit: true } });
  const card = screen.getByText("Fitbit", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
  expect(within(card).getByText(FITBIT_RETIRED_NOTE)).toBeTruthy();
  expect(within(card).queryByRole("button", { name: /connect/i })).toBeNull();
  expect(within(card).queryByText(/matching phone readings may be skipped/)).toBeNull();
});

it("shows no current precedence copy on a disabled connection", () => {
  renderPage([polar({ status: "disabled" })], { featureFlags: { integration_polar: true } });
  const card = screen.getByText("Polar", { selector: "p" }).closest(".rounded-xl") as HTMLElement;
  expect(within(card).getByText("disabled")).toBeTruthy();
  expect(within(card).queryByText(/matching phone readings may be skipped/)).toBeNull();
  expect(within(card).queryByText(/This connection is failing/)).toBeNull();
});
