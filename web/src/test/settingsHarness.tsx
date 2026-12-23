import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, vi } from "vitest";
import { createMemoryRouter, Outlet, RouterProvider, type RouteObject } from "react-router-dom";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { api, clearTokens } from "@/lib/api";
import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import type { Me } from "@/lib/types";
import { AuthProvider, useAuth } from "@/providers/AuthProvider";
import { UnitProvider, useUnit } from "@/providers/UnitProvider";
import { ActiveMemberProvider, useActiveMember } from "@/providers/ActiveMemberProvider";
import { ThemeProvider } from "@/providers/ThemeProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { SettingsPage } from "@/pages/SettingsPage";
import { SettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { demoMe, demoMembers, demoTree } from "../../.storybook/withApp";
import { APP_ROUTES } from "@/App";
import { readFileSync } from "node:fs";

/** A terminal history page: the history reads answer pages, not arrays. */
const EMPTY_PAGE = { items: [], nextCursor: null };

export const fixture = JSON.parse(readFileSync("../tests/fixtures/settings_navigation_v1.json", "utf8")) as {
  sections: {id: string; label: string}[];
  leaves: {id: string; web: string | null; journey: string; web_steps?: string[]; web_destination?: string}[];
  hideable_keys: string[]; existing_hidden: string[];
  usage_cases: {id: string; member_seats: number; members_used: number; user_seats: number; users_used: number; soloMembers: boolean; soloUsers: boolean}[];
};

type Replies = Partial<Record<keyof typeof api, unknown>>;
type Options = { width?: number; path?: string; routes?: RouteObject[]; replies?: Replies; loadingUsage?: boolean; storage?: Record<string, string> };
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const opened = new Set<() => void>();
afterEach(() => { for (const close of [...opened]) close(); cleanup(); });

export async function renderSettings(profilePatch: Partial<Me>, options: Options = {}) {
  localStorage.clear();
  for (const [key, value] of Object.entries(options.storage ?? {})) localStorage.setItem(key, value);
  await saveTokens({access_token: "synthetic.access", refresh_token: "synthetic.refresh", token_type: "bearer"});
  let serverMe: Me = {...demoMe, country: "GB", timezone: "Europe/London", ...profilePatch};
  let usage: Record<string, unknown> = {
    member_seats: 5, members_used: 2, user_seats: 3, users_used: 2,
    nutrition_units: "metric", preferred_taxonomy: "icd10", digest_email_enabled: false,
    caregiver_digest_enabled: false, hide_past_reminders: true, storage_used_bytes: 0,
    ...options.replies?.unitUsage as Record<string, unknown> | undefined,
  };
  let gate: ReturnType<typeof deferred<Partial<Me>>> | undefined;
  let auth: ReturnType<typeof useAuth> | undefined;
  let selected = "";
  let unit: ReturnType<typeof useUnit> | undefined;
  const calls: {name: string; args: unknown[]}[] = [];
  const unmatched: string[] = [];
  const replies: Replies = {
    listMembers: demoMembers, updateMember: demoMembers[0], featureFlags: {...Object.fromEntries(fixture.hideable_keys.map(key => [key, true])), email_in: true, support: true, billing: false},
    listNotifications: [], listEvents: [],
    inboxCounts: {ready: 0, held: 0, failed: 0, processing: 0},
    getInboundAddress: {
      enabled: false, address: null, address_id: null, setup_available: true,
      consent_current: false, consent_required: true,
      processor_policy: {version: "test-policy-v1", fingerprint: "a".repeat(64), processor: "postmark",
        processing_region: "us", retention_days: 7, disclosure: "Email processing in the United States.", privacy_url: null},
    }, listTrustedSenders: [],
    logout: undefined, accountPolicy: {...accountPolicy, terms_url: null, privacy_url: null},
    twofaStatus: {enabled: false}, securityActivity: [], getCloseAccountPreview: {erase: [], shared: []},
    // The Security and Devices screens read the server's mode and the login's key kind before
    // offering any password form: by default a password-era server and a password-hash account
    // (`src/test/accountMode.ts` describes the same two answers).
    vaultEpoch: {epoch: {}, tno_mode: "compat", recovery_escrow_enabled: false, pub_recovery: null},
    vaultKeys: {user_id: demoMe.id, has_secret_key: false, wrapped_user_keys: null, family_keys: [],
      pending_family_keys: [], demo_bundles: [], vault_epoch: {}},
    ...options.replies,
  };
  const transport = api as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>;
  const spies = Object.keys(api).map(name => vi.spyOn(transport, name)
    .mockImplementation(async (...args: unknown[]) => {
      calls.push({name, args});
      if (name === "me") return structuredClone(serverMe);
      if (name === "updateProfile") {
        const pending = gate; gate = undefined;
        const override = pending ? await pending.promise : {};
        serverMe = {...serverMe, ...args[0] as Partial<Me>, ...override};
        return structuredClone(serverMe);
      }
      if (name === "unitUsage") {
        if (options.loadingUsage) return new Promise<never>(() => {});
        return structuredClone(usage);
      }
      if (name === "updateUnit") {
        const familyId = args[0] as string;
        const {name: familyName, ...preferences} = args[1] as Parameters<typeof api.updateUnit>[1];
        const unit = serverMe.units.find(unit => unit.id === familyId);
        if (!unit) throw new Error(`Missing unit fixture: ${familyId}`);
        const updated = {...unit, name: familyName ?? unit.name};
        serverMe = {...serverMe, units: serverMe.units.map(unit => unit.id === familyId ? updated : unit)};
        usage = {...usage, ...preferences};
        return structuredClone(updated); // UnitOut never echoes family preferences.
      }
      if (Object.prototype.hasOwnProperty.call(replies, name)) return structuredClone(replies[name as keyof typeof api]);
      unmatched.push(name);
      throw new Error(`Missing API fixture: ${name}`);
    }));
  const profilePatchSpy = vi.mocked(api.updateProfile);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}, mutations: {retry: false}}});
  let width = options.width ?? 1280;
  const mediaQueries = new Set<{media: string; matches: boolean; listeners: Set<() => void>}>();
  const matches = (query: string) => query.includes("max-width") ? width < 768 : query.includes("min-width") ? width >= 768 : false;
  vi.stubGlobal("innerWidth", width);
  vi.stubGlobal("matchMedia", (query: string) => {
    const media = {media: query, matches: matches(query), listeners: new Set<() => void>(),
      onchange: null, addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: () => true,
      addEventListener: (_: string, callback: () => void) => media.listeners.add(callback),
      removeEventListener: (_: string, callback: () => void) => media.listeners.delete(callback),
    };
    mediaQueries.add(media);
    return media;
  });
  function Probe() {
    auth = useAuth();
    unit = useUnit();
    selected = useActiveMember().activeMemberId;
    return null;
  }
  function Ready() { return useAuth().user ? <Outlet /> : null; }
  const router = createMemoryRouter([{
    id: "settings-test-root",
    element: <><Probe />{options.routes === APP_ROUTES ? <Ready /> : <SettingsDraftGuard><Ready /></SettingsDraftGuard>}</>,
    children: options.routes ?? [{path: "*", element: <SettingsPage />}],
  }], {initialEntries: [options.path ?? "/settings"]});
  const mounted = render(<QueryClientProvider client={qc}><ThemeProvider><AuthProvider>
    <UnitProvider><FeatureFlagProvider><ActiveMemberProvider><LeaveFamilyResultProvider>
      <RouterProvider router={router} />
    </LeaveFamilyResultProvider></ActiveMemberProvider></FeatureFlagProvider></UnitProvider>
  </AuthProvider></ThemeProvider></QueryClientProvider>);
  const close = () => {
    if (!opened.delete(close)) return;
    mounted.unmount(); router.dispose(); qc.clear();
    spies.forEach(spy => spy.mockRestore());
    vi.unstubAllGlobals(); clearTokens();
    expect(unmatched, "Every visited screen has an explicit API fixture").toEqual([]);
  };
  opened.add(close);
  await waitFor(() => expect(auth?.user?.id).toBe(serverMe.id));
  await waitFor(() => expect(selected).toBe("mem_self"));
  const group = (label: string) => within(screen.getByRole("group", {name: label}));
  const click = async (name: string) => {
    const nodes = [
      ...screen.queryAllByRole("button", {name}),
      ...screen.queryAllByRole("link", {name}),
    ];
    expect(nodes, `Exactly one visible actionable ${name}`).toHaveLength(1);
    await act(async () => { fireEvent.click(nodes[0]); });
  };
  return {
    calls, profilePatch: profilePatchSpy, router, close, click, qc,
    async resize(next: number) {
      await act(async () => {
        width = next;
        vi.stubGlobal("innerWidth", width);
        for (const media of mediaQueries) {
          media.matches = matches(media.media);
          for (const listener of media.listeners) listener();
        }
      });
    },
    auth: () => auth!,
    switchFamily: async (id: string) => { await act(async () => unit!.setActiveUnitId(id)); },
    get confirmedHidden() { return auth?.user?.hidden_features ?? []; },
    selectedPerson: () => selected,
    location: () => { const l = router.state.location; return l.pathname + l.search + l.hash; },
    async pick(label: string, choice: string) {
      const field = group(label);
      const node = field.queryByRole("tab", {name: choice}) ??
        field.queryByRole("radio", {name: choice}) ?? field.getByRole("combobox");
      await act(async () => {
        if (node instanceof HTMLSelectElement) {
          const option = within(node).getByRole("option", {name: choice}) as HTMLOptionElement;
          fireEvent.change(node, {target: {value: option.value}});
        } else fireEvent.click(node);
      });
    },
    value(label: string) {
      const field = group(label);
      const selected = field.queryByRole("tab", {selected: true}) ??
        field.queryByRole("radio", {checked: true}) ?? field.getByRole("option", {selected: true});
      return selected.textContent?.trim();
    },
    receipt: (label: string) => group(label).getByRole("status"),
    retryChoice: (label: string) => group(label).getByText(/^Retry: /),
    deferProfilePatch() {
      if (gate) throw new Error("An undispatched profile gate already exists");
      const pending = deferred<Partial<Me>>(); gate = pending;
      return {
        confirm: async (partial: Partial<Me>) => { await act(async () => pending.resolve(partial)); },
        reject: async (error: Error) => { await act(async () => pending.reject(error)); },
      };
    },
    failNextProfilePatch: () => profilePatchSpy.mockRejectedValueOnce(new Error("offline")),
    async receiveProfile(patch: Partial<Me>) {
      serverMe = {...serverMe, ...patch};
      await act(async () => { await auth!.refreshUser(); });
    },
    async edit(label: string, value: string) {
      await act(async () => { fireEvent.change(screen.getByLabelText(label), {target: {value}}); });
    },
    navigate: async (path: string) => { await act(async () => { void router.navigate(path); }); },
    back: async () => { await act(async () => { void router.navigate(-1); }); },
    forward: async () => { await act(async () => { void router.navigate(1); }); },
    async openSection(label: string) {
      if (screen.queryByRole("button", {name: "Back to settings"})) await click("Back to settings");
      await click(label);
    },
    sectionLabels: () => within(screen.getByRole("navigation", {name: "Settings sections"}))
      .getAllByRole("link").map(a => a.textContent!.trim()),
  };
}

/** Real routes/providers/screens; only the API transport and viewport are substituted. */
export async function renderNavigationFixture(row: {hidden: string[]; profile?: Partial<Me>}, usageCase: string, options: Omit<Options, "routes"> = {}) {
  const usage = fixture.usage_cases.find(item => item.id === usageCase);
  if (!usage && usageCase !== "loading") throw new Error(`Unknown usage case ${usageCase}`);
  const h = await renderSettings({hidden_features: row.hidden, ...row.profile}, {
    ...options, routes: APP_ROUTES, loadingUsage: usageCase === "loading",
    replies: {
      listRelationships: [], getMeasurementReference: {version: "fixture", metrics: []},
      listLabPanels: EMPTY_PAGE, listEpisodes: EMPTY_PAGE, listIntegrations: [], listHealthSources: [], listImportRuns: [],
      listRecords: [], listMeasurements: [], getMeasurementIndex: {complete: true, readings: []},
      listDocuments: [], listCollections: [],
      getMeasurementsDaily: {days: [], coverage: {complete: false, rebuilding: false}},
      auditLog: [],
      familyHistory: {entries: []},
      hereditaryRisk: [],
      listAnnotations: [],
      listApiTokens: [],
      listAssessments: [],
      listAssistantThreads: [],
      listBreakGlassRequests: [],
      listCareProviders: EMPTY_PAGE,
      listConnections: [],
      listCycle: [],
      listDevices: [],
      listFoodEntries: EMPTY_PAGE,
      listGeneticVariants: EMPTY_PAGE,
      listHubTemplates: [],
      listImmunizations: [],
      listInbox: [],
      listInsuranceClaims: EMPTY_PAGE,
      listInsurancePolicies: EMPTY_PAGE,
      listInvitations: [],
      listJournalEntries: [],
      listMedicalExpenses: EMPTY_PAGE,
      listMemberHubs: [],
      listMemberships: [],
      listMetricRanges: [],
      listNewbornLogs: EMPTY_PAGE,
      listPasskeys: [],
      listPlans: [],
      listPregnancies: EMPTY_PAGE,
      listReportSchedules: [],
      listReportTemplates: [],
      listRoutines: [],
      listSleep: [],
      listSupplementIntakes: [],
      listSupplements: [],
      listTreatmentCycles: [],
      listWorkouts: EMPTY_PAGE,
      searchExerciseCatalog: { items: [], scope: "full" },
      searchSupplementCatalog: { items: [], scope: "full" },
      tree: demoTree, connectedTree: {nodes: [], edges: [], units: []},
      assistantStatus: {configured: false, reachable: false, chat_provider: "none", embed_model: null},
      caregiverOverview: {members: []}, connectionCodeStatus: {active: false},
      getWeightGoal: null, getNutritionGoal: null, getWorkoutGoal: null,
      getCyclePreference: {mode: "off", cycle_length: 28, period_length: 5},
      getQuestionnaireCatalog: {questionnaires: []}, getLabCatalog: {panels: [], analytes: []},
      getTravelCatalog: {destinations: [], disclaimer: "Fictional test catalog"},
      getDataQuality: {members: [], documents_failed: 0, documents_pending: 0, documents_skipped: 0, overdue_events: 0},
      getMeasurementsSummary: [],
      getMemberReport: {member_name: "Jane Doe", generated_at: "2026-10-19T12:00:00Z", expires_at: "2026-10-20T12:00:00Z", sections: [], records: [], measurements: [], labs: [], immunizations: [], hereditary: [], supplements: [], treatments: [], nutrition: [], sleep: [], assessments: [], lifestyle: null},
      getPolicy: {enabled: false, max_degree: 2, only_hereditary: true, receive_history_alerts: false},
      sharesOverview: {items: [], report_schedules: []},
      unitUsage: {...usage, preferred_taxonomy: "icd10", nutrition_units: "metric"},
      listMembers: usage?.soloMembers ? demoMembers.slice(0, 1) : demoMembers,
      ...options.replies,
    },
  });
  if (usageCase !== "loading") await waitFor(() => expect(h.qc.getQueryData(["usage", "fam_demo"])).toBeDefined());
  return {
    ...h,
    get confirmedHidden() { return h.confirmedHidden; },
    async followJourney(steps: string[]) {
      for (const step of steps) {
        const [scope, label] = step.includes(":") ? [step.slice(0, step.indexOf(":")), step.slice(step.indexOf(":") + 1)] : ["", step];
        if (!scope) { await h.click(label); continue; }
        const root = scope === "nav" ? screen.getByRole("navigation", {name: "Primary"}) :
          scope === "page" ? screen.getByRole("main") :
          scope === "section" ? screen.getByRole("navigation", {name: "Settings sections"}) : document.getElementById(scope)!;
        expect(root, `Journey scope ${scope}`).toBeTruthy();
        const query = within(root);
        const find = () => [...query.queryAllByRole("link", {name: label}), ...query.queryAllByRole("button", {name: label})];
        // A page's code loads when it is first opened, so its links can come a moment later.
        await waitFor(() => expect(find(), `Exactly one actionable ${step}`).toHaveLength(1), {timeout: 5000});
        await act(async () => { fireEvent.click(find()[0]); });
      }
      await waitFor(() => expect(h.router.state.navigation.state).toBe("idle"));
      await waitFor(() => expect(h.qc.isFetching({predicate: query => usageCase !== "loading" || query.queryKey[0] !== "usage"})).toBe(0));
    },
    primaryMenuLabels() {
      const nav = screen.getByRole("navigation", {name: "Primary"});
      const labels = [...nav.querySelectorAll<HTMLElement>(".nav-row")]
        .filter(node => !node.classList.contains("ml-3"))
        .map(node => node.querySelector(".truncate")?.textContent?.trim() ?? node.getAttribute("aria-label") ?? node.textContent!.trim());
      for (const name of ["Settings", "Help center", "More features"]) {
        const node = screen.queryByRole("link", {name});
        if (node && !nav.contains(node)) labels.push(name);
      }
      return labels;
    },
  };
}
