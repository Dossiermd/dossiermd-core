import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { FIXTURE_MANIFEST, FIXTURES, MAYA } from "~/test/fixtures";
import { buildSearchIndex, searchIndex, SEARCH_DATASETS, type SearchEntry } from "./search";

const EXPORTED_ON = FIXTURE_MANIFEST.created_at.slice(0, 10);
const index = buildSearchIndex(FIXTURES, EXPORTED_ON);
const find = (query: string) => searchIndex(index, query);
const kinds = (entries: SearchEntry[]) => entries.map((e) => e.kind);
afterEach(clearUserFormatPreferences);

/** A regimen row as an archive written before `schedule` existed carries it. */
const withoutSchedule = <T extends object>(row: T): T =>
  Object.fromEntries(Object.entries(row).filter(([key]) => key !== "schedule")) as T;

describe("buildSearchIndex", () => {
  it("finds custom document names and original filenames with the same friendly title", () => {
    const doc = { ...FIXTURES.documents[0], display_name: "Sleep test results" };
    const entries = buildSearchIndex({ ...FIXTURES, documents: [doc] }, EXPORTED_ON);
    for (const query of ["Sleep test", doc.filename]) {
      expect(searchIndex(entries, query)).toEqual(expect.arrayContaining([
        expect.objectContaining({ kind: "document", title: "Sleep test results" }),
      ]));
    }
  });

  it("covers every findable kind in the archive", () => {
    expect(new Set(index.map((e) => e.kind))).toEqual(
      new Set([
        "record",
        "document",
        "journal",
        "lab_panel",
        "supplement",
        "provider",
        "event",
        "immunization",
        "genetic_variant",
        "workout",
        "episode",
        "assessment",
        "metric",
      ]),
    );
  });

  it("indexes measurements by series, not by reading", () => {
    const metrics = index.filter((e) => e.kind === "metric");
    // One entry per (person × series): Maya's glucose + weight, Theo's growth height +
    // weight — never one per reading.
    expect(metrics).toHaveLength(4);
    expect(metrics.map((m) => m.title).sort()).toEqual([
      "Blood glucose",
      "Height",
      "Weight",
      "Weight",
    ]);
    const glucose = metrics.find((m) => m.title === "Blood glucose")!;
    expect(glucose.sub).toMatch(/^20 readings · latest /);
    expect(glucose.route).toBe(`/measurements?member=${MAYA}&metric=blood_glucose`);
  });

  it("formats a measurement search result's latest date", () => {
    setUserFormatPreferences({ country: "GB", date_style: "dmy", time_style: "h24", timezone: "UTC" });
    const entries = buildSearchIndex(FIXTURES, EXPORTED_ON);
    const glucose = entries.find(entry => entry.kind === "metric" && entry.title === "Blood glucose");
    expect(glucose?.sub).toBe("20 readings · latest 20/07/2026");
  });

  it("formats original instants once while leaving civil days and series counts intact", () => {
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" });
    const entries = buildSearchIndex({
      measurements: [{ ...FIXTURES.measurements[0], measured_at: "2026-06-22T23:30:00Z" }],
      episodes: [{ ...FIXTURES.episodes[0], started_at: "2026-06-22T23:30:00Z" }],
      journal_entries: [{ ...FIXTURES.journal_entries[0], entry_date: "2026-06-22" }],
    }, EXPORTED_ON);
    expect(entries.find(entry => entry.kind === "metric")?.sub).toBe("1 reading · latest 23/06/2026");
    expect(entries.find(entry => entry.kind === "episode")?.sub).toContain("23/06/2026");
    expect(entries.find(entry => entry.kind === "journal")?.sub).toContain("22/06/2026");
    expect(entries.find(entry => entry.kind === "metric")?.at).toBe("2026-06-22T23:30:00Z");
  });

  it("routes each result at the page that owns it", () => {
    const routes = Object.fromEntries(index.map((e) => [e.kind, e.route.split("?")[0]]));
    expect(routes).toMatchObject({
      record: "/history",
      document: "/documents",
      journal: "/journal",
      lab_panel: "/labs",
      provider: "/care-team",
      event: "/calendar",
      immunization: "/immunizations",
      genetic_variant: "/genetics",
      workout: "/exercise",
      episode: "/episodes",
      assessment: "/assessments",
    });
    // Medications and supplements are one subsystem, two pages.
    const regimen = index.filter((e) => e.kind === "supplement");
    expect(regimen.map((e) => e.route.split("?")[0]).sort()).toEqual([
      "/medications",
      "/medications",
      "/medications",
      "/supplements",
    ]);
  });

  it("keeps whose row it is, so results can follow the selected person", () => {
    const eczema = index.find((e) => e.title === "Eczema")!;
    expect(eczema.memberId).toBe(FIXTURES.members[1].id);
  });
});

describe("a regimen result", () => {
  // Dose times go through the app's clock formatter; pin it to 24-hour so the expectations
  // don't depend on the test machine's locale (and build the index after pinning it).
  beforeEach(() => setUserFormatPreferences({ time_style: "h24" }));
  afterEach(() => localStorage.clear());

  it.each(["medication", "supplement"])("names the archived %s and person without a self association", (kind) => {
    const entries = buildSearchIndex({
      members: [{ ...FIXTURES.members[1], id: "p2", display_name: "Sam Rivera", is_self: false }],
      supplements: [{ ...FIXTURES.supplements[0], id: "item/2", member_id: "p2", kind,
        name: "Zinnia private name", dose: 7.5, dose_unit: "mg", exclude_from_processing: true, active: false }],
    }, "2026-09-07");
    const [hit] = searchIndex(entries, "Zinnia private name");
    expect(hit).toMatchObject({ kind: "supplement", memberId: "p2", title: "Zinnia private name",
      route: `/${kind === "medication" ? "medications" : "supplements"}?item=item%2F2` });
    expect(hit.sub).toContain(`${kind === "medication" ? "Medication" : "Supplement"} · Sam Rivera · 7.5 mg`);
    expect(hit.sub).toContain("Every day");
    expect(SEARCH_DATASETS).toContain("members");
  });

  it("describes the schedule the way the regimen card does", () => {
    const entries = buildSearchIndex(FIXTURES, EXPORTED_ON);
    expect(entries.find((e) => e.title === "Metformin")?.sub).toBe(
      "Medication · Maya Rivera · 500 mg · Every day · twice a day · with breakfast (08:00) and with dinner (18:30)",
    );
    expect(searchIndex(entries, "breakfast").map((e) => e.title)).toContain("Metformin");
  });

  it("takes a pre-schedule weekly row's weekday from the export date when it has no start", () => {
    const methotrexate = FIXTURES.supplements.find((s) => s.name === "Methotrexate")!;
    const legacy = { ...withoutSchedule(methotrexate), started_on: null };
    const [hit] = buildSearchIndex({ supplements: [legacy] }, EXPORTED_ON);
    // The export date, 2026-07-21, is a Tuesday.
    expect(hit.sub).toBe("Medication · 15 mg · Tue · once a day");
  });
});

describe("searchIndex", () => {
  it("finds a thing by its name", () => {
    const hits = find("metformin");
    expect(hits).toHaveLength(1);
    expect(hits[0]).toMatchObject({ kind: "supplement", title: "Metformin" });
  });

  it("ranks a title hit above a body hit", () => {
    const hits = find("hassan");
    // Two titles carry the name; the immunisation only mentions it as the provider.
    expect(kinds(hits.slice(0, 2)).sort()).toEqual(["event", "provider"]);
    expect(kinds(hits)).toContain("immunization");
  });

  it("requires every token to match somewhere", () => {
    // The appointment carries both words in its title; the GP's notes ("Asthma reviews
    // every spring") carry both too, so both match — and the title hit leads.
    const both = find("asthma review");
    expect(kinds(both)).toEqual(["event", "provider"]);
    expect(find("asthma unicorn")).toEqual([]);
  });

  it("searches the body of an entry, not just its title", () => {
    // "aura" appears only in the episode's notes and fields.
    const hits = find("aura");
    expect(kinds(hits)).toEqual(["episode"]);
  });

  it("breaks a tie by recency", () => {
    const hits = find("rivera lipid");
    expect(hits).toEqual([]);
    const journal = find("journal");
    expect(journal.map((e) => e.at)).toEqual([...journal.map((e) => e.at)].sort().reverse());
  });

  it("is empty for an empty query rather than returning everything", () => {
    expect(find("   ")).toEqual([]);
  });

  it("is case-insensitive", () => {
    expect(find("VITAMIN D3")).toHaveLength(1);
  });
});
