import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useNavigate } from "react-router-dom";
import { useMemberScope } from "~/data/scope";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DoseSchedule } from "@/lib/doseSchedule";
import { formatDate, formatDateTime, formatTime, setUserFormatPreferences } from "@/lib/utils";
import { SUPPLY_COPY } from "@/lib/supply";
import { setDatasetState } from "~/data/store";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, FIXTURE_MANIFEST, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Medications, Supplements } from "./Regimen";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  // Dose times go through the app's clock formatter; pin it to 24-hour so the expectations
  // don't depend on the test machine's locale.
  setUserFormatPreferences({ time_style: "h24" });
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const meds = () => renderSection(<Medications />, { route: "/medications" });
const supps = () => renderSection(<Supplements />, { route: "/supplements" });

/** The fixture archive with its regimen (and intake log) swapped for these rows. */
function deliverRegimen(supplements: object[], intakes: object[] = FIXTURES.supplement_intakes) {
  deliverFixtureArchive({}, ["supplements", "supplement_intakes"]);
  ingest(["supplements", 0, { rows: supplements }]);
  ingest(["supplement_intakes", 0, { rows: intakes }]);
}

/** A regimen row as an archive written before `schedule` existed carries it. */
function withoutSchedule(row: object): object {
  return Object.fromEntries(Object.entries(row).filter(([key]) => key !== "schedule"));
}

const schedule = (s: Partial<DoseSchedule>): DoseSchedule => ({
  pattern: "daily",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-07-01",
  slots: [],
  remind: false,
  tz: null,
  ...s,
});

describe("the regimen's two doors", () => {
  it("reports an unavailable item only when its id is absent from the archive", () => {
    deliverFixtureArchive();
    const absent = "absent-item";
    expect(FIXTURES.supplements.some((row) => row.id === absent)).toBe(false);
    renderSection(<Medications />, { route: `/medications?item=${absent}`, path: "/medications" });
    expect(screen.getByText("This item is no longer available.")).toBeTruthy();
    expect(document.querySelector('[data-testid^="regimen-history-"]')).toBeNull();
  });

  it.each(["medication", "supplement"])("keeps exact %s history scoped across item, missing and person changes", (kind) => {
    const person = THEO;
    const otherPerson = FIXTURES.members[0].id;
    const kindRows = ["first", "target"].map(id => ({ ...FIXTURES.supplements[0], id,
      member_id: person, kind, name: "Same name", active: id === "first", exclude_from_processing: true }));
    const otherRows = ["maya-first", "maya-second"].map((id) => ({ ...FIXTURES.supplements[0], id,
      member_id: otherPerson, kind, name: id, active: true, exclude_from_processing: true }));
    const allRows = [...kindRows, ...otherRows];
    deliverRegimen(allRows, allRows.map((row, i) => ({ id: `intake-${row.id}`, supplement_id: row.id,
      member_id: row.member_id, taken_on: `2026-09-0${i + 6}`, taken_at: null, source: "manual" })));
    ingest(["members", 0, { rows: FIXTURES.members.map((member) => member.id === person
      ? { ...member, display_name: "Sam Rivera" } : member) }]);
    showMember(person);
    function Page() {
      const navigate = useNavigate();
      const { setMemberId } = useMemberScope();
      return <><button onClick={() => navigate("?item=first")}>First item</button>
        <button onClick={() => navigate("?item=missing")}>Missing item</button>
        <button onClick={() => setMemberId(otherPerson)}>Other person</button>
        {kind === "medication" ? <Medications /> : <Supplements />}</>;
    }
    renderSection(<Page />, { route: "/regimen?item=target", path: "/regimen" });
    const card = document.getElementById("item-target")!;
    expect(card.getAttribute("aria-current")).toBe("true");
    const history = screen.getByTestId("regimen-history-target");
    expect(within(history).getAllByRole("button", { name: /Inspect/ })).toHaveLength(1);
    fireEvent.click(within(history).getByRole("button", { name: /Inspect/ }));
    expect(screen.getByRole("dialog", { name: "Dose history" })).toBeTruthy();
    // Same mounted section: a new item must dismiss the old day sheet.
    fireEvent.click(screen.getByText("First item"));
    expect(screen.queryByRole("dialog", { name: "Dose history" })).toBeNull();
    expect(screen.getByTestId("regimen-history-first")).toBeTruthy();
    expect(screen.queryByTestId("regimen-history-target")).toBeNull();
    fireEvent.click(screen.getByText("Missing item"));
    expect(screen.getByText("This item is no longer available.")).toBeTruthy();
    expect(document.querySelector('[data-testid^="regimen-history-"]')).toBeNull();
    expect(screen.queryByRole("button", { name: /Inspect/ })).toBeNull();
    fireEvent.click(screen.getByText("First item"));
    fireEvent.click(screen.getByText("Other person"));
    expect(screen.queryByText("This item is no longer available.")).toBeNull();
    expect(document.getElementById("item-first")?.getAttribute("aria-current")).toBeUndefined();
    const otherHistory = screen.getByRole("region", { name: "Dose history" });
    expect(within(otherHistory).getAllByRole("button", { name: /Inspect/ })).toHaveLength(2);
    expect(otherHistory.textContent).toContain("maya-first");
    expect(otherHistory.textContent).toContain("maya-second");
  });
  it("splits medications from supplements on `kind`, as the app does", () => {
    deliverFixtureArchive();
    meds();
    // Metformin appears twice on this page — as a regimen card and in the intake history.
    expect(screen.getAllByText("Metformin").length).toBeGreaterThan(0);
    expect(screen.queryByText("Vitamin D3")).toBeNull();
    cleanup();
    supps();
    expect(screen.getAllByText("Vitamin D3").length).toBeGreaterThan(0);
    expect(screen.queryByText("Metformin")).toBeNull();
  });

  it("labels dose, schedule and food timing with the app's own vocabulary", () => {
    deliverFixtureArchive();
    meds();
    const card = screen.getAllByText("Metformin")[0].closest("div")?.parentElement;
    expect(card?.textContent).toContain("500 mg");
    expect(card?.textContent).toContain(
      "Every day · twice a day · with breakfast (08:00) and with dinner (18:30)",
    );
    expect(card?.textContent).toContain("With food");
  });

  it("shows a “keep private” row — this is the reader's own copy — and marks it", () => {
    deliverFixtureArchive();
    meds();
    // The report drops it (`~/data/report`); a person's own record must not.
    expect(screen.getByText("Combined oral contraceptive")).toBeTruthy();
    expect(screen.getAllByText("Kept private").length).toBeGreaterThan(0);
    expect(screen.getByText(/never rode a report, a share or the assistant/)).toBeTruthy();
  });

  it("measures adherence over the archive's own window, not against today", () => {
    deliverFixtureArchive();
    meds();
    // The server's own formula (`compute_adherence`): doses logged / the doses the schedule
    // expected on the days it was active. Metformin ran 2026-07-15 → the 2026-07-21 export,
    // so 6 dose days × 2 slots = 12 expected, against the single logged intake: the doses of
    // the export day were still due.
    expect(
      screen.getByRole("img", {
        name: "Metformin: 8% of the doses expected over the 7 days this archive covers were logged",
      }),
    ).toBeTruthy();
  });

  it("reads a weekly medication at its weekly rate, not a daily one", () => {
    deliverFixtureArchive();
    meds();
    // Methotrexate is scheduled for Wednesdays, so the fixture's three doses over the 21 days
    // from 2026-07-01 to the export ARE the schedule — 100%. Measured against one-a-day it
    // would read 14%, and a perfectly adherent person would be told they had missed six doses
    // in seven.
    expect(screen.getAllByText(/Wed · 20:00/).length).toBeGreaterThan(0);
    expect(
      screen.getByRole("img", {
        name: "Methotrexate: 100% of the doses expected over the 21 days this archive covers were logged",
      }),
    ).toBeTruthy();
  });

  it("says it cannot tell yet rather than scoring a regimen the archive barely covers", () => {
    // The regression this pins: a medication the archive covers for two days has
    // a denominator of two doses, so one logged intake reads 100% and none reads 0%. The
    // server grew the same two floors (`_MIN_ACTIVE_DAYS` / `_MIN_EXPECTED_DOSES`); this file
    // re-derives the ratio, so it needs them too or an archive contradicts the live app.
    deliverRegimen(
      FIXTURES.supplements.map((s) =>
        s.name === "Methotrexate"
          ? {
              ...s,
              frequency: "daily",
              started_on: "2026-07-20",
              schedule: schedule({
                anchor_date: "2026-07-20",
                slots: [{ time: "08:00", label: null }],
              }),
            }
          : s,
      ),
    );
    meds();
    expect(screen.queryByRole("img", { name: /Methotrexate/ })).toBeNull();
    // And it must NOT be called "As needed" — it has a daily schedule, we just can't score it.
    const card = screen.getAllByText("Methotrexate")[0].closest("div")?.parentElement
      ?.parentElement;
    // The frozen archive says what it covers (07-20…07-21 export), never a promise.
    expect(card?.textContent).toContain(
      "Not enough history at export — this archive covers 2 days and 1 expected doses.",
    );
    expect(card?.textContent).not.toContain("As needed");
    expect(card?.textContent).not.toContain("adherence appears after");
  });

  // a weekly regimen two Mondays into the archive — the live projection would
  // say "after 15 days"; a frozen archive states its own 8 days / 2 doses, identically however
  // long after export it is opened.
  it.each(["2035-01-01T12:00:00Z", "2040-06-30T12:00:00Z"])("H7 frozen history reads the same at %s", (at) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(at));
    try {
      const id = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!.id;
      deliverRegimen(FIXTURES.supplements.map((s) => s.id === id ? {
        ...s, frequency: "weekly", started_on: "2026-07-14", ended_on: null,
        schedule: schedule({ pattern: "weekdays", weekdays: [1], anchor_date: "2026-07-14", slots: [{ time: "08:00", label: null }] }),
      } : s));
      meds();
      const card = document.getElementById(`item-${id}`);
      expect(card?.textContent).toContain(
        "Not enough history at export — this archive covers 8 days and 1 expected doses.",
      );
      expect(card?.textContent).not.toContain("adherence appears after");
    } finally {
      vi.useRealTimers();
    }
  });

  // a monthly regimen started long before the 400-day projection horizon still
  // scores over the archive's whole span — the actual window is checked before any projection.
  it("scores a monthly regimen over the archive's whole span", () => {
    const id = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!.id;
    deliverRegimen(
      FIXTURES.supplements.map((s) => s.id === id ? {
        ...s, frequency: "custom", started_on: "2024-01-01", ended_on: null,
        schedule: schedule({ pattern: "monthly", month_day: 7, anchor_date: "2024-01-01", slots: [{ time: "08:00", label: null }] }),
      } : s),
      FIXTURES.supplement_intakes.filter((i) => i.supplement_id !== id),
    );
    meds();
    // 2024-01-01 … the 2026-07-21 export: 933 active days, 31 expected doses, none logged.
    expect(screen.getByRole("img", {
      name: "Methotrexate: 0% of the doses expected over the 933 days this archive covers were logged",
    })).toBeTruthy();
    expect(document.getElementById(`item-${id}`)?.textContent).not.toContain("Not enough history");
  });

  it("an archived regimen without a start date asks for one", () => {
    const id = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!.id;
    deliverRegimen(FIXTURES.supplements.map((s) => (s.id === id ? { ...s, started_on: null } : s)));
    meds();
    expect(document.getElementById(`item-${id}`)?.textContent).toContain("Add a start date to show adherence.");
  });

  it("describes a specific-days schedule and expects doses on those days only", () => {
    // Mon/Wed/Fri at 08:00 from Wednesday 2026-07-01 to the Tuesday 2026-07-21 export: nine
    // dose days, nine doses logged — 100%. Spread over every day it would read 43%.
    const mwf = schedule({
      pattern: "weekdays",
      weekdays: [0, 2, 4],
      slots: [{ time: "08:00", label: null }],
      remind: true,
      tz: "Europe/London",
    });
    const id = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!.id;
    const days = ["01", "03", "06", "08", "10", "13", "15", "17", "20"];
    deliverRegimen(
      FIXTURES.supplements.map((s) =>
        s.id === id ? { ...s, frequency: "custom", schedule: mwf } : s,
      ),
      [
        ...FIXTURES.supplement_intakes.filter((i) => i.supplement_id !== id),
        ...days.map((d, n) => ({
          id: `bb000000-0000-4000-8000-0000000000${10 + n}`,
          member_id: FIXTURES.supplements[0].member_id,
          supplement_id: id,
          taken_on: `2026-07-${d}`,
          taken_at: `2026-07-${d}T08:05:00+00:00`,
          source: "manual",
        })),
      ],
    );
    meds();
    expect(screen.getAllByText(/Mon, Wed, Fri · 08:00/).length).toBeGreaterThan(0);
    expect(
      screen.getByRole("img", {
        name: "Methotrexate: 100% of the doses expected over the 21 days this archive covers were logged",
      }),
    ).toBeTruthy();
  });

  // An archived 'At night' at 08:00 reads as saved, with the review sentence — the
  // viewer is read-only, so neither reconciliation choice is offered.
  it("shows a stored label/time conflict as saved, with its warning and no choices", () => {
    const id = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!.id;
    const conflict = schedule({ slots: [{ time: "08:00", label: "night" }], tz: "Europe/London" });
    deliverRegimen(
      FIXTURES.supplements.map((s) => (s.id === id ? { ...s, frequency: "daily", schedule: conflict } : s)),
    );
    meds();
    const card = document.getElementById(`item-${id}`);
    expect(card?.textContent).toContain("Every day · at night (08:00)");
    expect(within(card!).getByText("Check timing: ‘At night’ is saved with 08:00.")).toBeTruthy();
    for (const choice of ["Use 21:00", "Keep 08:00 without a label", "Use time only", "Keep label time", "Review timing"]) {
      expect(screen.queryByRole("button", { name: choice })).toBeNull();
    }
  });

  it("falls back to the frequency's legacy schedule for an archive that predates it", () => {
    deliverRegimen(FIXTURES.supplements.map(withoutSchedule));
    meds();
    // twice_daily → every day, two (untimed) doses; weekly → the start date's weekday, so the
    // same 7% and 100% as the archive that carries the schedule.
    const card = screen.getAllByText("Metformin")[0].closest("div")?.parentElement;
    expect(card?.textContent).toContain("Every day · twice a day");
    expect(
      screen.getByRole("img", {
        name: "Metformin: 8% of the doses expected over the 7 days this archive covers were logged",
      }),
    ).toBeTruthy();
    expect(
      screen.getByRole("img", {
        name: "Methotrexate: 100% of the doses expected over the 21 days this archive covers were logged",
      }),
    ).toBeTruthy();
  });

  it("shows a legacy time of day only while no dose says when", () => {
    // The live app's rule (web `slotsCarryWhen`, Android/iOS twins): Metformin's doses carry
    // times and labels, so its stored "morning" would only contradict "with dinner (18:30)";
    // Vitamin D3's one dose says nothing about when, so "Morning" is still the only answer —
    // through the app's own label map (`SUPPLEMENT_TIMES_OF_DAY`), not the stored token.
    deliverFixtureArchive();
    meds();
    const metformin = screen.getAllByText("Metformin")[0].closest("div")?.parentElement;
    expect(metformin?.textContent).toContain("with dinner (18:30)");
    expect(metformin?.textContent).not.toMatch(/morning/i);
    cleanup();
    supps();
    const vitaminD = screen.getAllByText("Vitamin D3")[0].closest("div")?.parentElement;
    expect(vitaminD?.textContent).toContain("Every day · once a day · Morning");
  });

  it("shows no ring for an as-needed regimen — there is no schedule to miss", () => {
    // An as-needed schedule expects nothing (`expectedDoses` is null), so the server returns
    // null adherence and the app shows a muted pill. Mirrored here rather than reporting 100%
    // off a single dose.
    deliverRegimen(
      FIXTURES.supplements.map((s) =>
        s.name === "Methotrexate"
          ? { ...s, frequency: "as_needed", schedule: schedule({ pattern: "as_needed" }) }
          : s,
      ),
    );
    meds();
    expect(screen.getByText("As needed")).toBeTruthy();
    expect(screen.queryByRole("img", { name: /Methotrexate/ })).toBeNull();
  });

  it("lists the intakes and the one-off doses", () => {
    deliverFixtureArchive();
    meds();
    expect(screen.getByRole("heading", { name: "Dose history" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "One-off doses" })).toBeTruthy();
    expect(screen.getByText("Ibuprofen")).toBeTruthy();
    expect(screen.getByText("Headache after the run.")).toBeTruthy();
  });

  it("shows the dose recorded with an intake, and the usual dose otherwise", () => {
    const [first, ...rest] = FIXTURES.supplement_intakes;
    deliverRegimen(FIXTURES.supplements, [{ ...first, dose: "2.5 mg" }, ...rest]);
    meds();
    const taken = screen.getByRole("region", { name: "Dose history" });
    expect(within(taken).getByRole("columnheader", { name: "Dose" })).toBeTruthy();
    expect(within(taken).getByText("2.5 mg")).toBeTruthy();
    expect(within(taken).getAllByText("Usual dose").length).toBeGreaterThan(0);
  });

  it("shows a skipped dose as skipped, and as not taken", () => {
    const [first, ...rest] = FIXTURES.supplement_intakes;
    const figures = () => screen.queryAllByRole("img", { name: /% of the doses expected/ }).map((r) => r.getAttribute("aria-label"));
    deliverRegimen(FIXTURES.supplements, rest);
    meds();
    const missed = figures();
    cleanup();
    deliverRegimen(FIXTURES.supplements, [{ ...first, status: "skipped" }, ...rest]);
    meds();
    expect(within(screen.getByRole("region", { name: "Dose history" })).getAllByText("Skipped")).toHaveLength(1);
    expect(figures()).toEqual(missed);
  });

  it("keeps the one-off dose log off the supplements door", () => {
    deliverFixtureArchive();
    supps();
    expect(screen.queryByRole("heading", { name: "One-off doses" })).toBeNull();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["supplements"]);
    meds();
    expect(screen.getByText("No medications in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    meds();
    expect(screen.getByText("No medications in this archive")).toBeTruthy();
  });
});

describe("kind-aware archived classes", () => {
  it.each([["ace_inhibitor", "ACE inhibitor"], ["vitamin", "Other medicine"], ["future_code", "Other medicine"], [null, "Other medicine"]])("renders medication %s safely", (code, label) => {
    deliverRegimen([{...FIXTURES.supplements[0], kind: "medication", name: "Vitamin D", supplement_class: code}]);
    meds();
    expect(screen.getByText(new RegExp(label!))).toBeTruthy();
  });
  it("renders an unknown supplement class safely", () => {
    deliverRegimen([{...FIXTURES.supplements[0], kind: "supplement", supplement_class: "future_code"}]);
    supps();
    expect(screen.getByText(/Other supplement/)).toBeTruthy();
  });
});

describe("every archived registry entry has its human label", () => {
  it.each([["analgesic", "Pain relief"], ["nsaid", "Anti-inflammatory medicine"], ["antiplatelet", "Antiplatelet"], ["antibiotic", "Antibiotic"], ["ace_inhibitor", "ACE inhibitor"], ["arb", "Angiotensin receptor blocker"], ["calcium_channel_blocker", "Calcium channel blocker"], ["beta_blocker", "Beta blocker"], ["statin", "Statin"], ["antidiabetic", "Diabetes medicine"], ["insulin", "Insulin"], ["thyroid", "Thyroid medicine"], ["ppi", "Proton pump inhibitor"], ["h2_antagonist", "H2 blocker"], ["bronchodilator", "Bronchodilator"], ["corticosteroid", "Corticosteroid"], ["leukotriene_antagonist", "Leukotriene blocker"], ["antihistamine", "Antihistamine"], ["ssri", "SSRI antidepressant"], ["antidepressant", "Antidepressant"], ["anticonvulsant", "Anticonvulsant"], ["benzodiazepine", "Benzodiazepine"], ["anticoagulant", "Anticoagulant"], ["diuretic", "Diuretic"], ["supplement_rx", "Prescribed vitamin or mineral"], ["other", "Other medicine"]])("renders medication %s as %s", (code, label) => {
    deliverRegimen([{...FIXTURES.supplements[0], kind: "medication", supplement_class: code}]);
    meds();
    expect(screen.getByText((text) => text.split(" · ").includes(label))).toBeTruthy();
  });
  it.each([["vitamin", "Vitamin"], ["mineral", "Mineral"], ["botanical", "Botanical / herb"], ["enzyme", "Enzyme"], ["probiotic", "Probiotic"], ["amino_acid", "Amino acid"], ["fatty_acid", "Fatty acid"], ["protein", "Protein"], ["other", "Other"]])("renders supplement %s as %s", (code, label) => {
    deliverRegimen([{...FIXTURES.supplements[0], kind: "supplement", supplement_class: code}]);
    supps();
    expect(screen.getByText((text) => text.split(" · ").includes(label))).toBeTruthy();
  });
});

it.each(["medication", "supplement"])("uses the shared stopped copy for an archived %s", (kind) => {
  deliverRegimen([{...FIXTURES.supplements[0], kind, active: false}]);
  if (kind === "medication") meds(); else supps();
  expect(screen.getByText("Stopped taking")).toBeTruthy();
});


describe("B frozen next scheduled", () => {
  afterEach(() => vi.useRealTimers());
  it("uses export time identically in 2035 and 2040, including legacy schedules", () => {
    const labels: string[] = [];
    for (const year of [2035, 2040]) {
      vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date(`${year}-01-01T12:00:00Z`));
      deliverRegimen([withoutSchedule({...FIXTURES.supplements.find(s => s.name === "Methotrexate")!,
        frequency: "weekly", started_on: "2026-07-01", reminder_times: ["20:00"]})], []);
      meds();
      labels.push(screen.getByText(/^Next scheduled at export:/).textContent!);
      cleanup(); resetArchive();
    }
    expect(labels[0]).toBe(labels[1]);
    expect(labels[0]).toContain(formatTime("2026-07-22T20:00:00Z"));
  });
  it("does not fabricate an export instant when the timestamp is missing", () => {
    deliverFixtureArchive({manifest: {...FIXTURE_MANIFEST, created_at: ""}});
    meds();
    expect(screen.queryByText(/^Next scheduled at export:/)).toBeNull();
  });
});


it.each(["error", "loading", "partial"])("withholds a frozen next scheduled when intake history is %s", state => {
  deliverRegimen(FIXTURES.supplements, []);
  meds();
  act(() => setDatasetState("supplement_intakes", state === "partial"
    ? {status: "ready", rows: [], truncated: true} : {status: state as "error" | "loading", rows: []}));
  expect(screen.queryByText(/^Next scheduled at export:/)).toBeNull();
});

it("renders the frozen finished-course state", () => {
  const row = FIXTURES.supplements.find(s => s.name === "Methotrexate")!;
  deliverRegimen([{...row, active: true, ended_on: "2026-07-20"}], []);
  meds();
  expect(screen.getByText("Course finished")).toBeTruthy();
  expect(screen.queryByText(/^Next scheduled at export:/)).toBeNull();
});

it("keeps an untimed frozen next scheduled as a civil date without a midnight", () => {
  const row = FIXTURES.supplements.find(s => s.name === "Methotrexate")!;
  deliverRegimen([withoutSchedule({...row, reminder_times: [], started_on: "2026-07-01"})], []);
  meds();
  expect(screen.getByText(/^Next scheduled at export:/).textContent).toBe(`Next scheduled at export: ${formatDate("2026-07-22")}`);
});

it("opens an archived dated sheet with unknown time and no mutation controls", async () => {
  const row = FIXTURES.supplements.find(s => s.name === "Metformin")!;
  deliverRegimen([row], [{id: "date-only", member_id: row.member_id, supplement_id: row.id, taken_on: "2026-07-20", taken_at: null, source: "manual"}]);
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  meds();
  const entry = screen.getByRole("button", {name: /Inspect.*Metformin/});
  entry.focus(); fireEvent.click(entry);
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Time not recorded");
  expect(dialog.textContent).toContain("Metformin");
  expect(screen.queryByRole("button", {name: "Remove this entry"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Go back"}));
  await waitFor(() => expect(document.activeElement).toBe(entry));
  expect(fetchSpy).not.toHaveBeenCalled(); fetchSpy.mockRestore();
});

it("inspects archived doses older than 366 days without a live history window", async () => {
  const row = FIXTURES.supplements.find(s => s.name === "Metformin")!;
  deliverRegimen([{...row, started_on: "2024-01-01"}], [{id: "old-dose", member_id: row.member_id,
    supplement_id: row.id, taken_on: "2024-02-03", taken_at: null, dose: "Historic amount", source: "manual"}]);
  meds();
  fireEvent.click(screen.getByRole("button", {name: /Inspect.*Metformin/}));
  const sheet = await screen.findByRole("dialog");
  expect(sheet.textContent).toContain("1 of 2 doses taken");
  expect(sheet.textContent).toContain("Historic amount");
  expect(screen.queryByLabelText("Choose date")).toBeNull();
});

describe("medication supply, as of the export", () => {
  const metformin = () => FIXTURES.supplements.find((s) => s.name === "Metformin")!;
  const card = () => document.getElementById(`item-${metformin().id}`)!;

  it("states the supply as of the export, with the server's own numbers", () => {
    deliverFixtureArchive();
    meds();
    const line = screen.getByTestId(`supply-line-${metformin().id}`);
    expect(line.textContent).toBe(
      `${SUPPLY_COPY.archive_prefix.replace("{date}", formatDate("2026-07-21"))}23 tablets left · enough until ${formatDate("2026-08-13")}`,
    );
  });

  it("lists the ledger newest first, each entry in its OWN unit", () => {
    deliverFixtureArchive();
    meds();
    const history = screen.getByTestId(`supply-history-${metformin().id}`);
    const rows = within(history).getAllByRole("listitem").map((li) => li.textContent);
    expect(rows).toEqual([
      `Refilled +5 tablets · ${formatDateTime("2026-07-18T09:00:00+00:00")}`,
      `Counted 30 tablets · ${formatDateTime("2026-07-15T09:00:00+00:00")}`,
      `Each dose uses 1 tablet · ${formatDateTime("2026-07-15T09:00:00+00:00")}`,
      // The item changed unit since: this entry still reads as it was recorded.
      `Counted 120 ml · ${formatDateTime("2026-07-10T09:00:00+00:00")}`,
    ]);
    expect(history.textContent).toContain(SUPPLY_COPY.history_note);
  });

  it("reads an entry with no unit (an older archive) in the item's own unit", () => {
    const row = { ...metformin(), stock_events: [{ kind: "count", quantity: 12, recorded_at: "2026-07-15T09:00:00+00:00" }] };
    deliverRegimen([row]);
    meds();
    const history = screen.getByTestId(`supply-history-${row.id}`);
    expect(within(history).getByRole("listitem").textContent).toContain("Counted 12 tablets");
  });

  it("words an out supply without a date and never promises an end", () => {
    const row = { ...metformin(), supply: { ...metformin().supply, status: "out", on_hand: 0, days_left: 0, enough_until: "2026-07-21" } };
    deliverRegimen([row]);
    meds();
    expect(screen.getByTestId(`supply-line-${row.id}`).textContent).toBe(
      `${SUPPLY_COPY.archive_prefix.replace("{date}", formatDate("2026-07-21"))}Out of supply · refill or update the count`,
    );
  });

  it("draws nothing for an item that never tracked supply", () => {
    deliverRegimen([{ ...metformin(), supply: null, stock_events: [] }]);
    meds();
    expect(document.querySelector('[data-testid^="supply-"]')).toBeNull();
    expect(card().textContent).not.toContain("At export");
  });

  it("still shows the ledger of an item whose tracking was turned off", () => {
    const row = { ...metformin(), supply: null };
    deliverRegimen([row]);
    meds();
    expect(screen.queryByTestId(`supply-line-${row.id}`)).toBeNull();
    expect(screen.getByTestId(`supply-history-${row.id}`)).toBeTruthy();
  });

  it("an archive that predates supply (no keys at all) renders as before", () => {
    const { supply: _s, stock_events: _e, ...old } = metformin() as Record<string, unknown>;
    deliverRegimen([old]);
    meds();
    expect(document.querySelector('[data-testid^="supply-"]')).toBeNull();
  });

  it("orders by instant, not text: a whole second, a fraction and a Z suffix", () => {
    const base = metformin();
    const row = {
      ...base,
      stock_events: [
        { kind: "count", quantity: 1, unit: "tablet", recorded_at: "2026-07-15T09:00:00+00:00" },
        { kind: "refill", quantity: 2, unit: "tablet", recorded_at: "2026-07-15T09:00:00.500000+00:00" },
        { kind: "refill", quantity: 3, unit: "tablet", recorded_at: "2026-07-15T09:00:01Z" },
        // The same instant as the first, written with Z: kind breaks the tie (count before dose_size).
        { kind: "dose_size", quantity: 4, unit: "tablet", recorded_at: "2026-07-15T09:00:00Z" },
      ],
    };
    deliverRegimen([row]);
    meds();
    const rows = within(screen.getByTestId(`supply-history-${row.id}`)).getAllByRole("listitem").map((li) => li.textContent);
    expect(rows.map((t) => t!.split(" · ")[0])).toEqual([
      "Refilled +3 tablets",
      "Refilled +2 tablets",
      "Counted 1 tablet",
      "Each dose uses 4 tablets",
    ]);
  });

  it("skips malformed ledger entries and a non-array ledger instead of failing the section", () => {
    const base = metformin();
    const good = { kind: "refill", quantity: 5, unit: "tablet", recorded_at: "2026-07-18T09:00:00+00:00" };
    deliverRegimen([
      {
        ...base,
        stock_events: [
          good,
          null,
          { kind: "count", quantity: "12", recorded_at: "2026-07-15T09:00:00+00:00" },
          { kind: 7, quantity: 1, recorded_at: "2026-07-15T09:00:00+00:00" },
          { kind: "count", quantity: 1 },
          { kind: "count", quantity: 1, recorded_at: "not a date" },
        ],
      },
    ]);
    meds();
    const items = within(screen.getByTestId(`supply-history-${base.id}`)).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(items[0].textContent).toContain("Refilled +5 tablets");
    cleanup();
    resetArchive();
    deliverRegimen([{ ...base, stock_events: "oops" }]);
    meds();
    expect(screen.getByTestId(`supply-line-${base.id}`)).toBeTruthy();
    expect(screen.queryByTestId(`supply-history-${base.id}`)).toBeNull();
  });

  it("skips an entry of a kind this viewer does not know, rather than an empty row", () => {
    const base = metformin();
    const good = { kind: "count", quantity: 12, unit: "tablet", recorded_at: "2026-07-15T09:00:00+00:00" };
    deliverRegimen([
      { ...base, stock_events: [good, { kind: "future_kind", quantity: 2, unit: "tablet", recorded_at: "2026-07-16T09:00:00+00:00" }] },
    ]);
    meds();
    const items = within(screen.getByTestId(`supply-history-${base.id}`)).getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual([`Counted 12 tablets · ${formatDateTime(good.recorded_at)}`]);
  });

  it("states a supply only with a number on hand, or as unknown when it needs a count", () => {
    const base = metformin();
    const line = () => screen.queryByTestId(`supply-line-${base.id}`);
    for (const broken of [{ on_hand: null }, { on_hand: undefined }, { on_hand: "23" }]) {
      deliverRegimen([{ ...base, supply: { ...base.supply, status: "ok", ...broken } }]);
      meds();
      expect(line()).toBeNull();
      expect(card().textContent).not.toContain("NaN");
      cleanup();
      resetArchive();
    }
    deliverRegimen([{ ...base, supply: { ...base.supply, status: "needs_count", on_hand: null } }]);
    meds();
    expect(line()!.textContent).toBe(
      `${SUPPLY_COPY.archive_prefix.replace("{date}", formatDate("2026-07-21"))}Supply unknown · count what you have`,
    );
  });
});
