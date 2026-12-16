import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { ingest } from "~/data/loader";
import { useMemberScope } from "~/data/scope";
import { sectionReadError } from "@/lib/readState";
import type { DatasetRows } from "~/data/datasets";
import { History } from "./History";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<History />, { route: "/history" });

describe("medical history", () => {
  it("renders actual corrected and legacy stored coding without a catalogue", () => {
    const network = vi.spyOn(globalThis, "fetch");
    const rows: DatasetRows["records"][] = ["Z91.018", "Z91.011"].map((code, index) => ({
      ...FIXTURES.records[0], id: `coding-${index}`, record_type: "allergy",
      title: "Tree nut allergy", code_system: "icd10", code, code_display: "Tree nut allergy",
      occurred_on: "2020-04-03", exclude_from_processing: index === 1,
    }));
    // Replace the dataset with emitter-shaped rows; no catalogue dataset/API exists offline.
    deliverFixtureArchive({}, ["records"]);
    ingest(["records", 0, { rows }]);
    show();
    expect(screen.getByText("Tree nut allergy · Z91.018")).toBeTruthy();
    expect(screen.getByText("Tree nut allergy · Z91.011")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Correct catalogue code" })).toBeNull();
    expect(screen.queryByText("This code may need review")).toBeNull();
    expect(screen.queryByText(/scanned|private.skipped|condition_catalog_tree_nut_v1/i)).toBeNull();
    expect(network).not.toHaveBeenCalled();
    network.mockRestore();
  });

  it("groups records the way the report and the person page group them", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Current conditions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Allergies & intolerances" })).toBeTruthy();
    expect(screen.getAllByText("Asthma").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Penicillin").length).toBeGreaterThan(0);
  });

  it("shows a Tier-2 record here — this is the reader's own copy — and marks it", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("Counselling notes").length).toBeGreaterThan(0);
    expect(screen.getByText("kept private")).toBeTruthy();
  });

  it("merges records, events, immunisations and pregnancies into one dated timeline", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Timeline" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "2016" })).toBeTruthy();
    // An immunisation is named from the catalog, not by its code.
    expect(screen.getByText("Influenza (flu)")).toBeTruthy();
    // A pregnancy lands on the year it started, and links to its own page.
    const pregnancy = screen.getByText(/Pregnancy, due/);
    expect(pregnancy.closest("a")?.getAttribute("href")).toBe("/pregnancy");
  });

  it("dates an episode on the timeline, in the app's own words", () => {
    deliverFixtureArchive();
    show();
    // Scoped to the row: the title is the KIND's label, the rail word is "Episode", and the
    // detail is `episodeDuration` — 05:40 → 16:10 is 10 h 30 m.
    const row = within(screen.getByText("Migraine").closest("li") as HTMLElement);
    expect(row.getByText("Episode")).toBeTruthy();
    expect(row.getByText("10 h 30 m")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["records", "events", "immunizations", "pregnancies", "episodes"]);
    show();
    expect(screen.getByText("No medical history in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getAllByText("Eczema").length).toBeGreaterThan(0);
    expect(screen.queryByText("Asthma")).toBeNull();
  });
});

// A record's documents, derived from the archive's own shards, and the
// person-addressed focus link the document and study pages use.
describe("a record's linked documents", () => {
  const study = FIXTURES.collections[0];
  const asthma = FIXTURES.records.find((r) => r.title === "Asthma")!;
  const eczema = FIXTURES.records.find((r) => r.title === "Eczema")!;
  const card = (record: { id: string }) => document.getElementById(`record-${record.id}`) as HTMLElement;

  it("lists the linked study once, its direct files and the private file in this own copy", () => {
    deliverFixtureArchive();
    show();
    const list = within(card(asthma)).getByRole("list", { name: "Documents linked to Asthma" });
    const links = within(list).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      `/collections/${study.id}`,
      `/documents/${FIXTURES.documents[0].id}`,
      "/documents/0a0b0204-0000-4000-8000-000000000204",
    ]);
    // The directly-linked slice is listed through its study, not again on its own.
    expect(within(list).queryByText("knee-mri-0001.dcm")).toBeNull();
    expect(within(list).getByText("private")).toBeTruthy();
  });

  it("skips missing and other-person references, and an older archive's study links nothing", () => {
    deliverFixtureArchive();
    const { linked_record_ids: _omitted, ...oldStudy } = study;
    void _omitted;
    ingest(["collections", 0, { rows: [oldStudy] }]);
    ingest(["documents", 0, { rows: [
      { ...FIXTURES.documents[0], linked_record_ids: ["no-such-record", eczema.id] },
      FIXTURES.documents[1],
      FIXTURES.documents[2],
    ] }]);
    showMember(null);
    show();
    const hrefs = (record: { title: string }) =>
      within(screen.getByRole("list", { name: `Documents linked to ${record.title}` }))
        .getAllByRole("link")
        .map((a) => a.getAttribute("href"));
    // No phantom study: the slice now shows as the record's own direct file.
    expect(hrefs(asthma)).toEqual([`/documents/${FIXTURES.documents[1].id}`]);
    // Maya's file naming Theo's record is not Theo's document; Theo's own file still is.
    expect(hrefs(eczema)).toEqual([`/documents/${FIXTURES.documents[2].id}`]);
  });

  it("says a failed shard read failed, and Retry reads it again", () => {
    // Every dataset arrives except the studies, whose script then fails.
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "collections" && rows.length) ingest([key, 0, { rows }]);
    }
    show();
    const failed = () => document.head.querySelector("script[src$='collections-000.js']");
    act(() => {
      failed()!.dispatchEvent(new Event("error"));
    });
    const alert = within(card(asthma)).getByRole("alert");
    expect(alert.textContent).toContain("Could not load linked documents.");
    act(() => {
      fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    });
    act(() => {
      ingest(["collections", 0, { rows: FIXTURES.collections }]);
    });
    expect(within(card(asthma)).queryByRole("alert")).toBeNull();
    expect(within(card(asthma)).getByRole("link", { name: /Left knee MRI/ })).toBeTruthy();
  });
});

describe("a person-addressed record link", () => {
  const asthma = FIXTURES.records.find((r) => r.title === "Asthma")!;

  it("opens that person's record while the picker shows someone else, without moving the picker", () => {
    deliverFixtureArchive();
    showMember(THEO);
    renderSection(<History />, {
      route: `/history?member=${asthma.member_id}&record=${asthma.id}`,
      path: "/history",
    });
    const target = document.getElementById(`record-${asthma.id}`);
    expect(target).toBeTruthy();
    expect(document.activeElement).toBe(target);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(localStorage.getItem("dmd.viewer.member")).toBe(THEO);
  });

  it("says the record is unavailable when the person doesn't match, and shows no one else's", () => {
    deliverFixtureArchive();
    showMember(null);
    renderSection(<History />, {
      route: `/history?member=${THEO}&record=${asthma.id}`,
      path: "/history",
    });
    expect(screen.getByRole("alert").textContent).toBe(
      "That record isn't available in this archive for that person.",
    );
    // The picker's own (everyone) history still renders, but nothing is focused as the target.
    expect(document.activeElement).not.toBe(document.getElementById(`record-${asthma.id}`));
  });

  it("drops the address when someone is picked afterwards, and shows the picked person", () => {
    deliverFixtureArchive();
    showMember(asthma.member_id);
    function PickTheo() {
      const { setMemberId } = useMemberScope();
      return <button type="button" onClick={() => setMemberId(THEO)}>Show Theo</button>;
    }
    renderSection(<><PickTheo /><History /></>, {
      route: `/history?member=${asthma.member_id}&record=${asthma.id}`,
      path: "/history",
    });
    expect(document.getElementById(`record-${asthma.id}`)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show Theo" }));
    expect(document.getElementById(`record-${asthma.id}`)).toBeNull();
    expect(screen.getAllByText("Eczema").length).toBeGreaterThan(0);
  });

  it("says a failed record read failed — never 'unavailable' — and Retry reads it again", () => {
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "records" && rows.length) ingest([key, 0, { rows }]);
    }
    renderSection(<History />, {
      route: `/history?member=${asthma.member_id}&record=${asthma.id}`,
      path: "/history",
    });
    act(() => {
      document.head.querySelector("script[src$='records-000.js']")!.dispatchEvent(new Event("error"));
    });
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain(sectionReadError("this record"));
    expect(screen.queryByText("That record isn't available in this archive for that person.")).toBeNull();
    act(() => {
      fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    });
    act(() => {
      ingest(["records", 0, { rows: FIXTURES.records }]);
    });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(document.getElementById(`record-${asthma.id}`)).toBeTruthy();
  });
});

// A hereditary record states its age at onset (unknown included); private originals
// stay visible in the reader's own History.
it("shows onset on hereditary records, private ones included", () => {
  deliverFixtureArchive();
  ingest(["records", 0, { rows: [
    { ...FIXTURES.records[0], onset_age_years: 42, onset_age_precision: "years" },
    { ...FIXTURES.records[0], id: "0a0b0199-0000-4000-8000-000000000199", title: "Private onset",
      exclude_from_processing: true, onset_age_years: null, onset_age_precision: "unknown" },
  ] }]);
  show();
  expect(screen.getByText("Onset at age 42")).toBeTruthy();
  expect(screen.getAllByText("Private onset").length).toBeGreaterThan(0);
  expect(screen.getByText("Onset age unknown")).toBeTruthy();
});
