import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { setDatasetState } from "~/data/store";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { FamilyHistory } from "./FamilyHistory";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<FamilyHistory />, { route: "/family-history" });

// Maya's partner: in the tree, but not a blood relative — their conditions aren't her family
// history (the app and the backend count blood relatives only).
const SAM = "33333333-3333-4333-8333-333333333333";
const SAM_ROW = {
  ...FIXTURES.members[1],
  id: SAM,
  display_name: "Sam Rivera",
  slug: "sam-rivera",
  relationship_label: "Partner",
  birth_year: 1987,
  birth_date: null,
};
const PARTNER_EDGE = {
  ...FIXTURES.relationships[0],
  id: "0a0b0010-0000-4000-8000-000000000010",
  from_member_id: MAYA,
  to_member_id: SAM,
  relation_type: "partner",
};
const SAM_RECORD = {
  ...FIXTURES.records[0], // hereditary, not Tier-2
  id: "0a0b0105-0000-4000-8000-000000000105",
  member_id: SAM,
  title: "Polycystic kidney disease",
};

/** The fixture archive plus Sam (partnered with Maya), with `records` as its records shard. */
function deliverWithPartner(records = [...FIXTURES.records, SAM_RECORD]) {
  deliverFixtureArchive();
  ingest(["members", 0, { rows: [...FIXTURES.members, SAM_ROW] }]);
  ingest(["relationships", 0, { rows: [...FIXTURES.relationships, PARTNER_EDGE] }]);
  ingest(["records", 0, { rows: records }]);
}

describe("family history", () => {
  it("lists hereditary conditions from the ported tree walk", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.getByText(/Maya Rivera \(you\)/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "family tree" })).toBeTruthy();
  });

  it("carries the app's own disclaimer, not a risk claim", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/not a diagnosis or a genetic-risk assessment/)).toBeTruthy();
  });

  it("reads the family from whoever the shell is showing", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    // The same asthma record, seen from Theo — a first-degree relative's, not his own.
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.getByText(/Maya Rivera/)).toBeTruthy();
    expect(screen.queryByText(/\(you\)/)).toBeNull();
  });

  it("lists one condition recorded under two titles once, and names both", () => {
    const coded = { ...FIXTURES.records[0], code_system: "icd10" as const, code: "J45", title: "Asthma" };
    const again = { ...coded, id: "0a0b0106-0000-4000-8000-000000000106", title: "Childhood asthma" };
    deliverWithPartner([again, coded]); // the title order decides, not the archive's
    show();
    expect(screen.getAllByText("Asthma")).toHaveLength(1);
    expect(screen.queryByText("Childhood asthma")).toBeNull();
    expect(screen.getByText("Also recorded as Childhood asthma")).toBeTruthy();
  });

  it("says so plainly when nothing is marked hereditary", () => {
    deliverFixtureArchive({}, ["records"]);
    show();
    expect(screen.getByText("Nothing marked hereditary")).toBeTruthy();
  });

  it("marks an approximate onset date with the app's ~", () => {
    deliverFixtureArchive();
    ingest([
      "records",
      0,
      {
        rows: FIXTURES.records.map((r) =>
          r.title === "Asthma" ? { ...r, occurred_on_approximate: true } : r,
        ),
      },
    ]);
    show();
    expect(screen.getByText(/Maya Rivera \(you\).*~[^·]*2016/)).toBeTruthy();
  });
});

describe("family history — blood relatives only", () => {
  it("leaves out a partner's hereditary condition", () => {
    deliverWithPartner();
    show();
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.queryByText("Polycystic kidney disease")).toBeNull();
    expect(screen.queryByText(/Sam Rivera/)).toBeNull();
  });

  it("says none qualify, rather than 'nothing marked hereditary', when only non-relatives have one", () => {
    deliverWithPartner([SAM_RECORD]);
    show();
    expect(screen.getByText(/None among Maya Rivera['’]s blood relatives/)).toBeTruthy();
    expect(screen.queryByText("Nothing marked hereditary")).toBeNull();
    expect(screen.queryByText("Polycystic kidney disease")).toBeNull();
  });

  it("keeps every hereditary record, and says why there are no degrees, when the archive carries no relationships", () => {
    deliverWithPartner();
    // An archive whose boot lists no relationships dataset at all: relatedness can't be
    // worked out, so hiding records would under-report — list them and say so.
    const boot = fixtureBoot();
    ingest([
      "boot",
      0,
      { ...boot, datasets: boot.datasets.filter((d) => d.key !== "relationships") },
    ]);
    show();
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.getByText("Polycystic kidney disease")).toBeTruthy();
    expect(screen.getByText(/couldn['’]t be worked out/)).toBeTruthy();
    expect(screen.getByText(/Sam Rivera · Relationship unknown/)).toBeTruthy();
    expect(screen.queryByText(/· Relative\b/)).toBeNull();
    expect(screen.queryByText(/The relationships behind these degrees/)).toBeNull();
    // The heading can't promise "blood relatives, closest first" either.
    expect(screen.getByText("Conditions marked hereditary in this archive.")).toBeTruthy();
    expect(screen.queryByText(/blood relatives, closest first/)).toBeNull();
  });

  it("keeps the blood-relatives subtitle when relationships are known (guard)", () => {
    deliverWithPartner();
    show();
    expect(
      screen.getByText("Conditions recorded for Maya Rivera's blood relatives, closest first."),
    ).toBeTruthy();
  });

  it("never lets a private (Tier-2) hereditary record change what the page says (guard)", () => {
    // The archive's only hereditary record is kept out of processing. "None among … blood
    // relatives" would announce that a hereditary record exists — so it must read as none.
    deliverFixtureArchive();
    ingest([
      "records",
      0,
      {
        rows: FIXTURES.records.map((r) =>
          r.title === "Asthma" ? { ...r, exclude_from_processing: true } : r,
        ),
      },
    ]);
    show();
    expect(screen.getByText("Nothing marked hereditary")).toBeTruthy();
    expect(screen.queryByText(/None among/)).toBeNull();
    expect(screen.queryByText("Asthma")).toBeNull();
  });
});

describe("family history — unreadable shards", () => {
  // Set AFTER render: the section's own load (ensureDataset in an effect) would otherwise
  // overwrite a state set beforehand.
  it.each(["records", "relationships"])(
    "says part of the archive couldn't be read when %s fails",
    (key) => {
      deliverFixtureArchive();
      show();
      act(() => setDatasetState(key, { status: "error", error: `${key}: unreadable`, rows: [] }));
      expect(screen.getByText(/Couldn['’]t read part of this archive/)).toBeTruthy();
      expect(screen.queryByText("Nothing marked hereditary")).toBeNull();
      expect(screen.queryByText("Asthma")).toBeNull();
      expect(screen.queryByText(/unreadable/)).toBeNull();
    },
  );
});

// Typed onset from the emitted record fields, a locally pinned subject, and relative
// links that keep it.
describe("family history — onset and subject", () => {
  it("the fixture archive carries an emitted onset row", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/Onset around age 42/)).toBeTruthy();
  });

  it("renders onset from emitted record fields without inferring a DOB", () => {
    deliverFixtureArchive();
    ingest(["records", 0, { rows: [{
      ...FIXTURES.records[0], onset_age_years: 42, onset_age_precision: "approximate",
    }] }]);
    show();
    expect(screen.getByText(/Onset around age 42/)).toBeTruthy();
    expect(screen.queryByText(/1968-04-03/)).toBeNull();
  });

  it("reads an older archive without onset fields as unknown", () => {
    deliverFixtureArchive();
    const legacy: Record<string, unknown> = { ...FIXTURES.records[0], details: null };
    delete legacy.onset_age_years;
    delete legacy.onset_age_precision;
    ingest(["records", 0, { rows: [legacy] }]);
    show();
    expect(screen.getByText(/Onset age unknown/)).toBeTruthy();
  });

  it("keeps a private record out even with a known onset", () => {
    deliverFixtureArchive();
    ingest(["records", 0, { rows: [{
      ...FIXTURES.records[0], exclude_from_processing: true, onset_age_years: 42, onset_age_precision: "years",
    }] }]);
    show();
    expect(screen.queryByText(/Onset at age 42/)).toBeNull();
    expect(screen.getByText("Nothing marked hereditary")).toBeTruthy();
  });

  it("pins ?member= locally and links relatives with the subject kept", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    renderSection(<FamilyHistory />, { route: `/family-history?member=${THEO}`, path: "/family-history" });
    expect(screen.queryByText(/\(you\)/)).toBeNull();
    const row = screen.getByRole("link", { name: /Asthma/ });
    expect(row.getAttribute("href")).toBe(`/person/${MAYA}?historySubject=${THEO}`);
    // The shell's own choice is untouched.
    expect(localStorage.getItem("dmd.viewer.member")).toBe(MAYA);
  });

  it("refuses a ?member= this archive doesn't list", () => {
    deliverFixtureArchive();
    renderSection(<FamilyHistory />, { route: "/family-history?member=foreign", path: "/family-history" });
    expect(screen.getByText("This family history isn't in this archive")).toBeTruthy();
    expect(screen.queryByText("Asthma")).toBeNull();
  });
});
