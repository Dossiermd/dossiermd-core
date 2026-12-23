import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { RouteFocusProvider, RouteFocusFallback, useRouteFocus } from "@/components/RouteFocus";
/**
 * The home merges Me, What changed and the Dashboard, so it inherits all three pages' honesty
 * rules: nothing-logged is never "all clear", a failed read is never
 * "nothing needs you", and a dose that isn't due today never reads as a 0/1 miss.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoFeatureFlags, demoMe, demoMembers, demoSupplements, demoUnit } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { DoseSchedule } from "@/lib/doseSchedule";
import type { CalendarEvent, Me, Member, Supplement } from "@/lib/types";
import { addDaysIso, setUserTimeZone, today } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HomePage } from "./HomePage";
import { DocumentPage } from "./DocumentPage";
import { historyPageOf } from "@/lib/historyPage";

const SELF = demoMembers[0]; // mem_self, the signed-in Jane Doe

function renderHome({ onboarding, flags = demoFeatureFlags, role = "owner", routed = false }: { onboarding?: Me["onboarding"]; flags?: Record<string, boolean>; role?: "owner" | "viewer"; routed?: boolean } = {}) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { labs: true, ...flags });
  const rendered = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><RouteFocusProvider><RouteFocusFallback /><FocusPageHeading />
        <AuthContext.Provider
          value={{
            user: { ...demoMe, onboarding: onboarding ?? demoMe.onboarding },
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
            value={{ units: [demoUnit], activeUnit: { ...demoUnit, role }, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            {routed ? <Routes>
              <Route path="/" element={<HomePage />} />
              <Route path="/documents/:documentId" element={<DocumentPage />} />
            </Routes> : <HomePage />}
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </RouteFocusProvider></MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...rendered, qc };
}

function event(over: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: "e1",
    member_id: "mem_partner",
    record_id: null,
    event_type: "appointment",
    scheduled_for: addDaysIso(today(), -3),
    scheduled_time: null,
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 1,
    title: "Cardiology",
    notes: null,
    location: null,
    metric_type: null,
    custom_metric: null,
    questionnaire_key: null,
    created_at: `${addDaysIso(today(), -60)}T00:00:00Z`,
    ...over,
  } as CalendarEvent;
}

const panel = (flag: string) => ({
  id: "l1",
  member_id: "mem_self",
  panel_type: "lipid",
  panel_name: "Lipid panel",
  lab_name: null,
  collected_on: today(),
  results: [{ id: "a", analyte: "LDL", flag, value: 2, unit: "mmol/L", ref_low: 0, ref_high: 3 }],
});

const dailyOf = (days: unknown[]) =>
  ({ days, coverage: { complete: true, rebuilding: false } }) as unknown as Awaited<ReturnType<typeof api.getMeasurementsDaily>>;

let members: Member[];

beforeEach(() => {
  members = demoMembers;
  // Every read not mocked below stays pending — nothing here may reach the network.
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
  vi.spyOn(api, "listMembers").mockImplementation(async () => members);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "getMeasurementsDaily").mockResolvedValue(dailyOf([]));
  vi.spyOn(api, "listMetricRanges").mockResolvedValue([]);
  vi.spyOn(api, "listSupplements").mockResolvedValue([]);
  vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([]));
  vi.spyOn(api, "listDocuments").mockResolvedValue([]);
  vi.spyOn(api, "listRecords").mockResolvedValue([]);
  vi.spyOn(api, "listCollections").mockResolvedValue([]);
  vi.spyOn(api, "auditLog").mockResolvedValue(historyPageOf([]));
  // The vitals and the window comparison also read the complete-data summary and the plan usage.
  vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({ default_private: false, preferred_taxonomy: "icd10" } as Awaited<ReturnType<typeof api.unitUsage>>);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("HomePage — the one-line answer", () => {
  it("requests six recent changes under a separate cache key and renders the server page", async () => {
    vi.mocked(api.auditLog).mockResolvedValue(historyPageOf(Array.from({ length: 6 }, (_, i) => ({
      id: `audit-${i}`, created_at: "2026-10-16T09:00:00Z", actor_type: "user",
      actor_label: `Actor ${i}`, action: "record_create", resource: null, reason: "Action recorded.",
    }))));
    const { qc } = renderHome();
    expect(await screen.findByText(/Actor 2/)).toBeTruthy();
    expect(api.auditLog).toHaveBeenCalledWith(demoUnit.id, { view: "recent_changes" }, { limit: 6 });
    expect(qc.getQueryData(["audit", demoUnit.id, "recent_changes", 6])).toHaveLength(6);
    expect(qc.getQueryData(["audit", demoUnit.id, 6])).toBeUndefined();
  });

  it("takes an unavailable extraction prompt to linked manual entry without a redirect loop or saving", async () => {
    const doc = { id: "d1", member_id: SELF.id, filename: "Blood test.pdf", document_type: "lab_report",
      content_type: "application/pdf", size_bytes: 20, document_date: today(), created_at: `${today()}T12:00:00Z`,
      parse_status: "parsed", extracted_count: 6, exclude_from_processing: false, linked_record_ids: [], tags: [],
      // An unknown scan status is unavailable now: manual entry needs a clean, present file.
      scan_status: "clean", file_available: true };
    vi.mocked(api.listDocuments).mockResolvedValue([doc] as never);
    vi.spyOn(api, "getDocument").mockResolvedValue(doc as never);
    vi.spyOn(api, "getLabCatalog").mockResolvedValue({ analytes: [], panels: [] });
    const extract = vi.spyOn(api, "extractDocument");
    const labExtract = vi.spyOn(api, "labExtractDocument");
    const save = vi.spyOn(api, "createLabPanel");
    renderHome({ flags: { documents: true, labs: true, lab_extraction: false }, routed: true });
    const waiting = await screen.findByRole("region", { name: "Waiting on you" });
    const entry = within(waiting).getByRole("link", { name: /Add lab results/ });
    expect(entry.getAttribute("href")).toBe("/documents/d1");
    expect(within(waiting).queryByText(/waiting for you to confirm/)).toBeNull();
    fireEvent.click(entry);
    fireEvent.click(await screen.findByRole("button", { name: "Add lab results by hand" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(extract).not.toHaveBeenCalled();
    expect(labExtract).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
  });
  it("admits there isn't enough logged rather than calling an empty account clear", async () => {
    renderHome();
    // Said in the lead line and again in What needs you — never a green all-clear.
    expect((await screen.findAllByText("Not enough logged to check yet.")).length).toBe(2);
    expect(screen.queryByText(/Nothing needs you/)).toBeNull();
    expect(screen.queryByText(/All clear/i)).toBeNull();
  });

  it("names what was checked when nothing is flagged", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([panel("normal")] as never));
    renderHome();
    expect(
      await screen.findByText(
        "Nothing needs you right now. Nothing flagged in lab results from the last 120 days.",
      ),
    ).toBeTruthy();
  });

  it("says it couldn't check when a read failed, makes no clear claim, and retries", async () => {
    vi.mocked(api.listLabPanels).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(await screen.findByText("We couldn't check everything just now.")).toBeTruthy();
    const alert = (await screen.findByText(/We couldn['’]t load your lab results just now/)).closest(
      "[role=alert]",
    ) as HTMLElement;
    expect(alert).toBeTruthy();
    expect(screen.queryByText(/Not enough logged/i)).toBeNull();
    expect(screen.queryByText(/Nothing needs you/)).toBeNull();
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /try again/i, description: alert.textContent! }));
    await vi.waitFor(() => expect(api.listLabPanels).toHaveBeenCalledTimes(2));
  });

  it("leads with what needs you and lists it, attributed to the person", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([event({})]);
    renderHome();
    expect(await screen.findByText("One thing needs you, new this week. Nothing is urgent.")).toBeTruthy();
    const needs = screen.getByRole("region", { name: "What needs you" });
    expect(within(needs).getByText("Cardiology was due 3 days ago")).toBeTruthy();
    expect(within(needs).getByText(/John Doe/)).toBeTruthy();
  });

  it("keeps a finding but says the list may be incomplete when another read failed", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([panel("high")] as never));
    vi.mocked(api.listDocuments).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(
      await screen.findByText("One thing needs you, new this week. Some records couldn't be checked."),
    ).toBeTruthy();
    expect(screen.getAllByText(/outside the reference range on Lipid panel/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Some records couldn['’]t be loaded \(documents\)\./)).toBeTruthy();
  });
});

// Ported from the old Me / Dashboard / What changed pages: queries do not retry, so a
// REJECTED read is not loading — each read that backs a claim says when it didn't land.
describe("HomePage — a failed read is said where its answer would be", () => {
  it("answers a failed people read with an error and a retry, not a loader that never ends", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(await screen.findByText("Couldn't load your family.")).toBeTruthy();
    vi.mocked(api.listMembers).mockImplementation(async () => members);
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByRole("heading", { level: 1, name: /Jane/ })).toBeTruthy();
  });

  it("does not say nothing is due when the medications read failed", async () => {
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(await screen.findByText("Couldn't load your doses")).toBeTruthy();
    expect(screen.queryByText("Nothing due today")).toBeNull();
  });

  it("does not say nothing is scheduled when the calendar read failed", async () => {
    vi.mocked(api.listEvents).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(await screen.findByText("Appointments couldn't be loaded just now.")).toBeTruthy();
    expect(screen.queryByText(/Nothing scheduled/)).toBeNull();
  });

  it("neither shows nor counts a reading judged against a summary that did not load", async () => {
    const daysAgo = (n: number) => addDaysIso(today(), -n);
    vi.mocked(api.getMeasurementsDaily).mockResolvedValue(dailyOf(
      [12.4, 13.1, 11.8, 14.2].map((mean, i) => ({
        member_id: "mem_self",
        metric_type: "blood_glucose",
        custom_metric: null,
        unit: "mmol/L",
        day: daysAgo(4 - i),
        n: 1,
        mean,
        min: mean,
        max: mean,
      })),
    ));
    // The verdicts now come from the server's summary (it resolves the person's ranges and the
    // reference policy); when that read fails nothing is judged, counted or called "all clear".
    vi.mocked(api.getMeasurementsSummary).mockRejectedValue(new Error("boom"));
    renderHome();
    expect(await screen.findByText("We couldn't check everything just now.")).toBeTruthy();
    expect(screen.queryByText(/out of range/i)).toBeNull();
    expect(screen.queryByText(/Nothing needs you/)).toBeNull();
  });

  it("never shows a resolved allergy as a current severe-allergy chip", async () => {
    const rec = (id: string, title: string, ended_on: string | null) =>
      ({ id, member_id: SELF.id, record_type: "allergy", title, details: { severity: "severe" }, ended_on }) as never;
    vi.mocked(api.listRecords).mockResolvedValue([
      rec("a1", "Penicillin", "2020-01-01"),
      rec("a2", "Peanuts", null),
    ]);
    renderHome();
    expect(await screen.findByText(/Peanuts allergy/)).toBeTruthy();
    expect(screen.queryByText(/Penicillin allergy/)).toBeNull();
  });

  it("says the allergies didn't load rather than showing no allergy chip", async () => {
    vi.mocked(api.listRecords).mockRejectedValue(new Error("boom"));
    renderHome();
    const alert = (await screen.findByText("Couldn't load your allergies.")).closest(
      "[role=alert]",
    ) as HTMLElement;
    expect(alert).toBeTruthy();
    // "Keep diagnostics and button outside the live message."
    fireEvent.click(screen.getByRole("button", { name: /try again/i, description: alert.textContent! }));
    await vi.waitFor(() => expect(api.listRecords).toHaveBeenCalledTimes(2));
  });
});

describe("HomePage — the timeline", () => {
  it("draws the line once there's enough on it, and a marker selects its card", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([
      event({ id: "a", member_id: "mem_partner", title: "Cardiology" }),
      event({ id: "b", member_id: "mem_child", title: "Dentist", scheduled_for: addDaysIso(today(), 4) }),
      event({ id: "c", member_id: "mem_self", title: "GP review", scheduled_for: addDaysIso(today(), 9) }),
    ]);
    renderHome();
    expect(await screen.findByRole("heading", { name: "Everyone, over time" })).toBeTruthy();
    expect(screen.getByRole("img", { name: /Timeline from/ })).toBeTruthy();

    const marker = screen.getByRole("button", { name: /Cardiology was due 3 days ago/ });
    expect(marker.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(marker);
    expect(marker.getAttribute("aria-pressed")).toBe("true");
    const needs = screen.getByRole("region", { name: "What needs you" });
    const selected = needs.querySelector("[data-selected=true]");
    expect(selected?.textContent).toContain("Cardiology was due 3 days ago");
  });

  it("says it in a sentence when there's too little to draw", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([event({})]);
    renderHome();
    await screen.findByText("One thing needs you, new this week. Nothing is urgent.");
    expect(screen.queryByRole("img", { name: /Timeline from/ })).toBeNull();
  });

  it("splits a one-person record by kind of record, with no person lanes", async () => {
    members = [SELF];
    vi.mocked(api.listEvents).mockResolvedValue([
      event({ id: "a", member_id: "mem_self", title: "Cardiology" }),
      event({ id: "b", member_id: "mem_self", title: "Dentist", scheduled_for: addDaysIso(today(), 4) }),
      event({ id: "c", member_id: "mem_self", title: "GP review", scheduled_for: addDaysIso(today(), 9) }),
    ]);
    renderHome();
    expect(await screen.findByRole("heading", { name: "Your last few weeks" })).toBeTruthy();
    expect(screen.getByText("Appointments")).toBeTruthy();
    expect(screen.getByText("Nothing in Readings, Regimen and Labs yet.")).toBeTruthy();
  });
});

describe("HomePage — day one", () => {
  it("replaces the answer and the line with getting started on a brand-new account", async () => {
    members = [SELF];
    renderHome({ onboarding: {} });
    expect(await screen.findByRole("heading", { name: "Welcome, Jane." })).toBeTruthy();
    expect(screen.getByText(/1 of 5 steps done/)).toBeTruthy();
    expect(screen.getByText("Log a measurement")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /over time|last few weeks/ })).toBeNull();
  });
});

const weekdaysOnly: DoseSchedule = {
  pattern: "weekdays",
  every: 1,
  weekdays: [0, 1, 2, 3, 4],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [{ time: "08:00", label: null }],
  remind: true,
  tz: "Europe/London",
};

describe("HomePage — today's doses", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-26T12:00:00Z")); // a Saturday in Europe/London
  });
  afterEach(() => vi.useRealTimers());

  it.each(["owner", "viewer"] as const)("omits empty dose separators in %s dose rows", async role => {
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...demoSupplements[0], name: "No amount",
      dose: null, dose_unit: null, doses_today: 0, taken_today: false }]);
    renderHome({ role });
    const card = await screen.findByRole("region", { name: "Your doses today" });
    const row = within(card).getByRole("link", { name: "No amount" }).parentElement!;
    expect(row.textContent).not.toMatch(/·\s*·/);
    expect(row.textContent).toMatch(/No amount · /);
  });


  it("shows a dose taken on an as-needed item, not just \"As needed\"", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...demoSupplements[0], name: "Ibuprofen",
      frequency: "as_needed", doses_today: 2, target_per_day: null,
      schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false } }]);
    renderHome();
    const card = await screen.findByRole("region", { name: "Your doses today" });
    const row = within(card).getByRole("link", { name: "Ibuprofen" }).parentElement!;
    expect(row.textContent).toMatch(/2 logged today/);
    expect(row.textContent).not.toMatch(/As needed/);
  });

  it("links to the regimen for rows past the fifth, so a logged dose cannot just vanish", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue(Array.from({ length: 8 }, (_, i) => ({
      ...demoSupplements[0], id: `s${i}`, name: `Item ${i}`, schedule: weekdaysOnly, frequency: "custom" as const,
      target_per_day: 1, doses_today: 0 })));
    renderHome();
    const card = await screen.findByRole("region", { name: "Your doses today" });
    expect(within(card).getByRole("link", { name: "3 more supplements" }).getAttribute("href"))
      .toBe("/supplements/mem_self");
  });

  it("links hidden supplements to Supplements even when a medication is listed", async () => {
    // A review found that one "more" link went to Medications whenever any row was a medication, so
    // a hidden supplement (here one not due today) was not on the page the link opened.
    const daily = { ...weekdaysOnly, pattern: "daily" as const, weekdays: [] };
    vi.mocked(api.listSupplements).mockResolvedValue([
      { ...demoSupplements[0], id: "med", name: "Metformin", kind: "medication", schedule: daily,
        frequency: "daily" as const, target_per_day: 1, doses_today: 0, taken_today: false },
      { ...demoSupplements[0], id: "prn", name: "Ibuprofen", frequency: "as_needed", doses_today: 1,
        target_per_day: null, schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false } },
      ...Array.from({ length: 5 }, (_, i) => ({
        ...demoSupplements[0], id: `s${i}`, name: `Item ${i}`, schedule: weekdaysOnly, frequency: "custom" as const,
        target_per_day: 1, doses_today: 0 })),
    ]);
    renderHome();
    const card = await screen.findByRole("region", { name: "Your doses today" });
    expect(within(card).getByRole("link", { name: "1 more supplement" }).getAttribute("href"))
      .toBe("/supplements/mem_self");
    expect(within(card).queryByRole("link", { name: /more medication/ })).toBeNull();
  });

  it.each(["2026-09-26T12:00:00Z", "2026-09-07T06:00:00Z"])("keeps long non-daily names and next due visible on Home at %s", async at => {
    vi.setSystemTime(new Date(at));
    const name = "FictionalLongUnbreakableMedicationName".repeat(4);
    vi.mocked(api.listSupplements).mockResolvedValue([{...demoSupplements[0], name,
      kind: "medication", frequency: "custom", schedule: {...weekdaysOnly, weekdays: [0]},
      doses_today: 0, taken_today: false}]);
    renderHome();
    const card = await screen.findByRole("region", {name: "Your doses today"});
    const label = within(card).getByText(name);
    expect(label.parentElement?.className).not.toContain("truncate");
    expect(within(card).getByText(/^Next due:/)).toBeTruthy();
    expect(within(card).getByRole("button", {name: "Log a dose"})).toBeTruthy();
  });

  // TWIN: native RegimenPresentationTest / RegimenPresentationTests, shared legacy-server-next-day vector.
  it("withholds a zoneless Sunday prediction with Monday's server count on Home", async () => {
    vi.setSystemTime(new Date("2026-09-07T00:30:00Z"));
    setUserTimeZone("America/Los_Angeles");
    const name = "Fictional Sunday medication";
    vi.mocked(api.listSupplements).mockResolvedValue([{...demoSupplements[0], name,
      kind: "medication", started_on: "2026-09-01", frequency: "weekly", doses_today: 0, taken_today: false,
      schedule: {...weekdaysOnly, weekdays: [6], slots: [{time: null, label: null}], tz: null}}]);
    try {
      renderHome();
      const card = await screen.findByRole("region", {name: "Your doses today"});
      expect(within(card).getByText(name)).toBeTruthy();
      expect(within(card).queryByText(/^Next due:/)).toBeNull();
    } finally { setUserTimeZone(null); }
  });

  it("lists a not-due item as Not due today instead of 0/1, and leaves it out of the ring", async () => {
    const notDue: Supplement = {
      ...demoSupplements[0],
      id: "supp_weekdays",
      name: "Metformin",
      kind: "medication",
      frequency: "custom",
      schedule: weekdaysOnly,
      target_per_day: 1,
      doses_today: 0,
      taken_today: false,
    };
    const daily: Supplement = { ...demoSupplements[0], doses_today: 1, taken_today: true };
    vi.mocked(api.listSupplements).mockResolvedValue([notDue, daily]);
    renderHome();
    const doses = await screen.findByRole("region", { name: "Your doses today" });
    expect(within(doses).getByText("Metformin")).toBeTruthy();
    expect(within(doses).getByText("Not due today")).toBeTruthy();
    expect(within(doses).queryByText("0 of 1 today")).toBeNull();
    expect(within(doses).getByText("1 of 1 doses logged")).toBeTruthy();
  });
});

describe("HomePage — forwarded email waiting", () => {
  it("adds the Inbox line to Waiting on you when email in is on", async () => {
    vi.spyOn(api, "inboxCounts").mockResolvedValue({ ready: 2, held: 1, failed: 0, processing: 4, paused: 0 });
    renderHome({ flags: { email_in: true } });
    const link = await screen.findByRole("link", { name: /3 forwarded emails to file/ });
    expect(link.getAttribute("href")).toBe("/inbox");
    expect(screen.getByRole("heading", { name: "Waiting on you" })).toBeTruthy();
  });

  it("never asks for Inbox counts when email in is off", async () => {
    const counts = vi.spyOn(api, "inboxCounts");
    renderHome();
    await screen.findAllByText(/./);
    expect(counts).not.toHaveBeenCalled();
    expect(screen.queryByText(/forwarded email/)).toBeNull();
  });
});

describe("HomePage — Inbox reads remain honest", () => {
  it("keeps the Inbox link inside Waiting on you", async () => {
    vi.spyOn(api, "inboxCounts").mockResolvedValue({ ready: 1, held: 0, failed: 0, processing: 4, paused: 0 });
    renderHome({ flags: { email_in: true } });
    const card = await screen.findByRole("region", { name: "Waiting on you" });
    expect((await within(card).findByRole("link", { name: "1 forwarded email to file" })).getAttribute("href")).toBe("/inbox");
  });

  it("shows a failed count read where waiting would be and retries", async () => {
    const counts = vi.spyOn(api, "inboxCounts").mockRejectedValue(new Error("Unavailable"));
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([panel("normal")] as never));
    renderHome({ flags: { email_in: true } });
    const card = await screen.findByRole("region", { name: "Waiting on you" });
    expect(await within(card).findByText("Couldn't load your Inbox.")).toBeTruthy();
    expect(screen.queryByText(/Nothing needs you/)).toBeNull();
    counts.mockResolvedValue({ ready: 1, held: 0, failed: 0, processing: 0, paused: 0 });
    fireEvent.click(within(card).getByRole("button", { name: "Try again" }));
    expect(await within(card).findByRole("link", { name: "1 forwarded email to file" })).toBeTruthy();
  });

  it("shows loading while counts are pending instead of treating them as zero", async () => {
    vi.spyOn(api, "inboxCounts").mockImplementation(() => new Promise(() => {}));
    renderHome({ flags: { email_in: true } });
    const card = await screen.findByRole("region", { name: "Waiting on you" });
    expect(within(card).getByRole("status", { name: "Loading" })).toBeTruthy();
  });

  it("does not create waiting from processing counts alone", async () => {
    vi.spyOn(api, "inboxCounts").mockResolvedValue({ ready: 0, held: 0, failed: 0, processing: 4, paused: 0 });
    renderHome({ flags: { email_in: true } });
    await screen.findAllByText("Not enough logged to check yet.");
    expect(screen.queryByRole("region", { name: "Waiting on you" })).toBeNull();
  });

  it("never reads counts for a viewer", async () => {
    const counts = vi.spyOn(api, "inboxCounts");
    renderHome({ flags: { email_in: true }, role: "viewer" });
    await screen.findByRole("heading", { level: 1, name: /Jane/ });
    expect(counts).not.toHaveBeenCalled();
  });
});


function FocusPageHeading() {
  const { requestHeadingFocus } = useRouteFocus();
  return <button onClick={requestHeadingFocus}>Focus page heading</button>;
}
it.each(["dashboard", "first-run"] as const)("registers its real h1 for route focus instead of the shell fallback on %s Home", async branch => {
  if (branch === "first-run") members = [SELF];
  renderHome({ onboarding: branch === "first-run" ? {} : demoMe.onboarding });
  if (branch === "first-run") await screen.findByRole("heading", { name: "Welcome, Jane.", level: 1 });
  await waitFor(() => expect(screen.queryByRole("heading", {name: "Health record"})).toBeNull());
  const heading = screen.getByRole("heading", {level: 1});
  expect(heading.tabIndex).toBe(-1);
  fireEvent.click(screen.getByRole("button", {name: "Focus page heading"}));
  await waitFor(() => expect(document.activeElement).toBe(heading));
});

// Aggregate names require the signed-in person's association, not roster order.
describe("private regimen display", () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-09-07T07:00:00Z")); setUserTimeZone("Europe/London"); });
  afterEach(() => vi.useRealTimers());
  it("names a private self dose with its amount, badge and exact link", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...demoSupplements[0], id: "m-private", member_id: SELF.id,
      kind: "medication", name: "Zinnia private name", dose: 7.5, dose_unit: "mg", exclude_from_processing: true }]);
    renderHome();
    expect((await screen.findAllByText("Kept private")).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/7.5 mg/).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link").some(link => link.getAttribute("href") === `/medications/${SELF.id}?item=m-private`)).toBe(true);
  });
  it.each(["owner", "viewer"] as const)("withholds another person's private course from %s and missing-self aggregates", async role => {
    members = demoMembers.map(m => ({ ...m, is_self: false, user_id: null }));
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...demoSupplements[0], id: "m-private", member_id: SELF.id,
      kind: "medication", name: "Zinnia other private", dose: 7.5, dose_unit: "mg", exclude_from_processing: true,
      ended_on: "2026-09-08", is_course: true, course_complete: false }]);
    const { container } = renderHome({ role });
    await screen.findByText("Coming up");
    expect(container.innerHTML).not.toContain("Zinnia other private");
    expect(container.innerHTML).not.toContain("item=m-private");
  });
});

// Home is itself a live display-adapter owner, including current denial UI.
it.each([401, 403])("Home private display routes current JSON %s to denial", async status => {
  vi.mocked(api.listSupplements).mockRejectedValue(new ApiError(status, "refused", undefined, true));
  renderHome();
  expect(await screen.findByText("Access to this record was rejected.")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Your doses today" })).toBeNull();
});

it("opens with exactly these requests", async () => {
  // Every request here is a wait on a slow connection and work for the server. If you add one, or
  // ask for more, say in the pull request what it buys. Dates read as days from today.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-09-07T12:00:00Z"));
  setUserTimeZone("UTC");
  try {
    vi.mocked(api.getMeasurementsDaily).mockResolvedValue(dailyOf([6, 7].map((mean, i) => ({
      member_id: SELF.id, metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
      day: addDaysIso(today(), i - 2), n: 96, mean, min: mean, max: mean,
    }))));
    renderHome();
    const requests = () => [
      ...Object.entries(api).flatMap(([name, read]) =>
        vi.isMockFunction(read) ? read.mock.calls.map((args) => `${name} ${JSON.stringify(args)}`) : []),
      ...vi.mocked(fetch).mock.calls.map(([url]) => String(url)),
    ].map((request) => request.replace(/\d{4}-\d\d-\d\d(?:T[\d:.]+Z)?/g, (date) =>
      `${(Date.parse(date.slice(0, 10)) - Date.parse(today())) / 86_400_000}d`)).sort();
    const expected = [
      "/api/families/fam_demo/measurements/latest?member_id=mem_self&active_days=90",
      'auditLog ["fam_demo",{"view":"recent_changes"},{"limit":6}]',
      'getMeasurementsDaily ["fam_demo",{"grain":"day","start":"-14d","end":"1d"}]',
      'getMeasurementsDaily ["fam_demo",{"member_id":"mem_self","grain":"day","start":"-90d","end":"0d"}]',
      'getMeasurementsSummary ["fam_demo",{"start":"-13d","end":"1d","tz":"UTC","hist_bins":12,"agp_slots":0}]',
      'getMeasurementsSummary ["fam_demo",{"start":"-27d","end":"-13d","tz":"UTC","hist_bins":12,"agp_slots":0}]',
      'listDocuments ["fam_demo",null,{}]',
      'listEvents ["fam_demo"]',
      'listLabPanels ["fam_demo",null,{"cursor":null,"signal":{}}]',
      'listMembers ["fam_demo"]',
      'listMembers ["fam_demo"]',
      'listMetricRanges ["fam_demo","mem_self"]',
      'listRecords ["fam_demo",{"member_id":"mem_self"},{}]',
      'listSupplements ["fam_demo",{"member_id":"mem_self","include_inactive":true},{}]',
      'listSupplements ["fam_demo",{}]',
      'unitUsage ["fam_demo"]',
    ];
    const changed = "Home's requests changed. If that is intended, edit `expected` in " +
      "web/src/pages/HomePage.test.tsx to match and say why in the pull request.";
    await waitFor(() => expect(requests(), changed).toEqual(expected));
    // Nothing more may follow once they have answered.
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(requests(), changed).toEqual(expected);
  } finally {
    vi.useRealTimers();
  }
});
