import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/family_history_v1.json";
import { conditionGroups, conditionKey } from "@/lib/conditionIdentity";
import {
  alsoRecordedAsLabel,
  mergeHereditaryExposures,
  sharedConditionItems,
  sharedEntryDateLabel,
  sharedRelationLabel,
  sortSharedTimeline,
} from "@/lib/familyHistory";
import type { FamilyHistoryEntry, HereditaryRiskItem } from "@/lib/types";
import { formatDate } from "@/lib/utils";

const local = (over: Partial<HereditaryRiskItem> = {}): HereditaryRiskItem => ({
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

const shared = (over: Partial<FamilyHistoryEntry> = {}): FamilyHistoryEntry => ({
  shared_id: "sh_1",
  owner_family_id: "fam_smith",
  owner_family_name: "the Smiths",
  source_member_id: "src_1",
  source_member_name: "Nora",
  linked_member_id: null,
  degree: 1,
  relatedness_known: true,
  record_type: "condition",
  title: "Type 2 diabetes",
  body: null,
  occurred_on: null,
  occurred_on_approximate: false,
  inheritance_pattern: null,
  shared_at: "2024-02-03T10:00:00Z",
  ...over,
});

describe("mergeHereditaryExposures", () => {
  it("keeps two same-named relatives with the same condition as two rows", () => {
    // The old title|name key collapsed two different people called Nora.
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora_a" }), local({ relative_id: "mem_nora_b" })],
      [],
    );
    expect(rows).toHaveLength(2);
    expect(rows.map((r) => r.href)).toEqual(["/people/mem_nora_a", "/people/mem_nora_b"]);
  });

  it("merges a linked share of the same condition into the local row", () => {
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", degree: 2 })],
      [
        shared({
          linked_member_id: "mem_nora",
          title: "  type 2 DIABETES ",
          degree: 3,
          source_member_name: "Nora Smith",
        }),
      ],
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].source).toBe("Recorded here · Shared by the Smiths");
    expect(rows[0].href).toBe("/people/mem_nora");
    expect(rows[0].degree).toBe(2);
    // Local wording wins: the relation + the name recorded here.
    expect(rows[0].relativeName).toBe("Grandmother · Nora");
    expect(rows[0].title).toBe("Type 2 diabetes");
  });

  it("takes the lowest degree when the shared copy is the closer one", () => {
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", degree: 3 })],
      [shared({ linked_member_id: "mem_nora", degree: 2 })],
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].degree).toBe(2);
  });

  it("keeps a farther unlinked share of a same-named relative apart, nearer first", () => {
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", degree: 2 })],
      [shared({ linked_member_id: null, source_member_id: "src_nora", degree: 3 })],
    );
    expect(rows).toHaveLength(2);
    expect(rows.map((r) => r.degree)).toEqual([2, 3]);
    expect(rows[0].source).toBe("Recorded here");
    expect(rows[1].source).toBe("Shared by the Smiths");
    expect(rows[1].href).toBeNull();
  });

  it("keeps two same-named unlinked relatives shared by one family as two rows", () => {
    // The same rule for shares: an unlinked share is keyed by its source person, never by name.
    const rows = mergeHereditaryExposures(
      [],
      [
        shared({ shared_id: "sh_1", source_member_id: "src_nora_a", source_member_name: "Nora" }),
        shared({ shared_id: "sh_2", source_member_id: "src_nora_b", source_member_name: "Nora" }),
      ],
    );
    expect(rows).toHaveLength(2);
  });

  it("merges true duplicate shares of one person from one family", () => {
    const rows = mergeHereditaryExposures(
      [],
      [
        shared({ shared_id: "sh_1", source_member_id: "src_nora" }),
        shared({ shared_id: "sh_2", source_member_id: "src_nora", title: "type 2 diabetes" }),
      ],
    );
    expect(rows).toHaveLength(1);
  });

  it("drops the subject's own condition and non-blood relatives, keeps unknown relatedness", () => {
    const rows = mergeHereditaryExposures(
      [],
      [
        shared({ shared_id: "self", source_member_id: "s0", title: "Own", degree: 0 }),
        shared({
          shared_id: "inlaw",
          source_member_id: "s1",
          title: "In-law",
          degree: null,
          relatedness_known: true,
        }),
        shared({
          shared_id: "unknown",
          source_member_id: "s2",
          title: "Unknown",
          degree: null,
          relatedness_known: false,
        }),
        // Older payloads carry no relatedness_known: that reads as unknown, never "unrelated".
        shared({
          shared_id: "legacy",
          source_member_id: "s3",
          title: "Legacy",
          degree: null,
          relatedness_known: undefined,
        }),
      ],
    );
    expect(rows.map((r) => r.title)).toEqual(["Legacy", "Unknown"]);
    for (const r of rows) {
      expect(r.degree).toBeNull();
      expect(r.source).toBe("Shared by the Smiths · relationship unknown");
    }
  });

  it("never dates a shared condition by when it was shared", () => {
    const [row] = mergeHereditaryExposures([], [shared({ occurred_on: null })]);
    expect(row.date).toBeNull();
    expect(row.dateApproximate).toBe(false);
  });

  it("carries an approximate onset date, but a local exact date wins", () => {
    const [approx] = mergeHereditaryExposures(
      [],
      [shared({ occurred_on: "2019-03-12", occurred_on_approximate: true })],
    );
    expect(approx.date).toBe("2019-03-12");
    expect(approx.dateApproximate).toBe(true);

    const [merged] = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", occurred_on: "2018-06-01" })],
      [
        shared({
          linked_member_id: "mem_nora",
          occurred_on: "2019-03-12",
          occurred_on_approximate: true,
        }),
      ],
    );
    expect(merged.date).toBe("2018-06-01");
    expect(merged.dateApproximate).toBe(false);

    // An undated local row takes the linked share's date — and its "best guess" flag with it.
    const [filled] = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", occurred_on: null })],
      [
        shared({
          linked_member_id: "mem_nora",
          occurred_on: "2019-03-12",
          occurred_on_approximate: true,
        }),
      ],
    );
    expect(filled.date).toBe("2019-03-12");
    expect(filled.dateApproximate).toBe(true);

    const [localApprox] = mergeHereditaryExposures(
      [local({ occurred_on: "2017-01-01", occurred_on_approximate: true })],
      [],
    );
    expect(localApprox.dateApproximate).toBe(true);
  });

  it("sorts closest first (unknown last), then by condition, then by name", () => {
    const rows = mergeHereditaryExposures(
      [
        local({ relative_id: "a", relative_name: "Zed", relation: null, title: "Asthma", degree: 2 }),
        local({ relative_id: "b", relative_name: "Amy", relation: null, title: "Asthma", degree: 2 }),
        local({ relative_id: "c", relative_name: "Bob", relation: null, title: "Gout", degree: 1 }),
      ],
      [shared({ source_member_id: "u", title: "Aardvark", degree: null, relatedness_known: false })],
    );
    expect(rows.map((r) => `${r.degree}:${r.title}:${r.relativeName}`)).toEqual([
      "1:Gout:Bob",
      "2:Asthma:Amy",
      "2:Asthma:Zed",
      "null:Aardvark:Nora",
    ]);
  });
});

describe("sortSharedTimeline", () => {
  it("puts dated entries first (newest onset first), then undated by when shared", () => {
    const sorted = sortSharedTimeline([
      shared({ shared_id: "undated-old", occurred_on: null, shared_at: "2023-01-01T00:00:00Z" }),
      shared({ shared_id: "dated-2010", occurred_on: "2010-05-01", shared_at: "2025-01-01T00:00:00Z" }),
      shared({ shared_id: "undated-empty", occurred_on: null, shared_at: "" }),
      shared({ shared_id: "undated-new", occurred_on: null, shared_at: "2024-06-01T00:00:00Z" }),
      shared({ shared_id: "dated-2019", occurred_on: "2019-03-12", shared_at: "2020-01-01T00:00:00Z" }),
    ]);
    expect(sorted.map((e) => e.shared_id)).toEqual([
      "dated-2019",
      "dated-2010",
      "undated-new",
      "undated-old",
      "undated-empty",
    ]);
  });
});

describe("sharedEntryDateLabel", () => {
  it("says nothing when the onset date is known", () => {
    expect(sharedEntryDateLabel({ occurred_on: "2019-03-12", shared_at: "2024-02-03T10:00:00Z" })).toBeNull();
  });

  it("names the share date as a share date, never as the onset", () => {
    expect(sharedEntryDateLabel({ occurred_on: null, shared_at: "2024-02-03T10:00:00Z" })).toBe(
      `Date unknown · shared ${formatDate("2024-02-03T10:00:00Z")}`,
    );
  });

  it("falls back to plain 'Date unknown' without a usable share date", () => {
    expect(sharedEntryDateLabel({ occurred_on: null, shared_at: "" })).toBe("Date unknown");
    expect(sharedEntryDateLabel({ occurred_on: null, shared_at: "not a date" })).toBe("Date unknown");
  });
});

describe("sharedRelationLabel", () => {
  it("distinguishes a blood degree, a known non-blood relative and unknown relatedness", () => {
    expect(sharedRelationLabel({ degree: 2, relatedness_known: true })).toBe("2nd degree");
    expect(sharedRelationLabel({ degree: null, relatedness_known: true })).toBe(
      "Not a close blood relative",
    );
    expect(sharedRelationLabel({ degree: null, relatedness_known: false })).toBe(
      "Relationship unknown",
    );
    expect(sharedRelationLabel({ degree: null })).toBe("Relationship unknown");
  });
});

describe("sharedConditionItems", () => {
  const entries = [
    shared({ shared_id: "about-robin", linked_member_id: "mem_robin", occurred_on: null }),
    shared({
      shared_id: "about-robin-approx",
      linked_member_id: "mem_robin",
      occurred_on: "2019-03-12",
      occurred_on_approximate: true,
      owner_family_name: null,
    }),
    shared({ shared_id: "about-someone-else", linked_member_id: "mem_other" }),
    shared({ shared_id: "unlinked", linked_member_id: null }),
  ];

  it("keeps only conditions shared about that person", () => {
    expect(sharedConditionItems(entries, "mem_robin").map((i) => i.key)).toEqual([
      "share:about-robin",
      "share:about-robin-approx",
    ]);
  });

  it("never puts the share date in the condition date, and says so in the source", () => {
    const [undated, approx] = sharedConditionItems(entries, "mem_robin");
    expect(undated.date).toBeNull();
    expect(undated.dateApproximate).toBe(false);
    expect(undated.source).toBe(
      `Shared by the Smiths · Date unknown · shared ${formatDate("2024-02-03T10:00:00Z")}`,
    );
    expect(approx.date).toBe("2019-03-12");
    expect(approx.dateApproximate).toBe(true);
    expect(approx.source).toBe("Shared by another family");
  });
});

// Typed onset rides every adapter; merging never splices a connected age into a local
// unknown; relative links keep the family-history subject.
describe("onset and subject context", () => {
  it("carries onset from local and shared rows; missing reads as unknown", () => {
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "a", onset_age_years: 42, onset_age_precision: "approximate" })],
      [shared({ source_member_id: "s2", title: "Asthma" })],
    );
    const byTitle = Object.fromEntries(rows.map((r) => [r.title, r]));
    expect(byTitle["Type 2 diabetes"]).toMatchObject({ onsetAgeYears: 42, onsetAgePrecision: "approximate" });
    expect(byTitle["Asthma"]).toMatchObject({ onsetAgeYears: null, onsetAgePrecision: "unknown" });
  });

  it("keeps a local unknown onset over a connected known one", () => {
    const [row] = mergeHereditaryExposures(
      [local({ relative_id: "mem_nora", onset_age_years: null, onset_age_precision: "unknown" })],
      [shared({ linked_member_id: "mem_nora", onset_age_years: 50, onset_age_precision: "years" })],
    );
    expect(row).toMatchObject({ onsetAgeYears: null, onsetAgePrecision: "unknown" });
  });

  it("links relatives with the subject pinned when given one", () => {
    const rows = mergeHereditaryExposures(
      [local({ relative_id: "tom" })],
      [shared({ linked_member_id: "sam", title: "Asthma" }), shared({ shared_id: "x", source_member_id: "u", title: "Gout" })],
      "alex",
    );
    expect(rows.map((r) => r.href).sort()).toEqual([
      "/people/sam?historySubject=alex", "/people/tom?historySubject=alex", null,
    ].sort());
  });

  it("shared condition items carry onset", () => {
    const [item] = sharedConditionItems(
      [shared({ linked_member_id: "m1", onset_age_years: 3, onset_age_precision: "years" })], "m1");
    expect(item).toMatchObject({ onsetAgeYears: 3, onsetAgePrecision: "years" });
  });
});

// The vectors the Android and iOS twins read too: FamilyHistoryTwinTest.kt, FamilyHistoryTwinTests.swift.
describe("shared vectors", () => {
  const entry = (over: object) => over as FamilyHistoryEntry;

  it.each(fixture.condition_groups)("groups conditions: $name", ({ keys, first }) => {
    expect(conditionGroups(keys.map(([title, system, code]) => conditionKey(title!, system, code)))).toEqual(first);
  });

  it.each(fixture.merge)("merges: $name", ({ local: here, shared: connected, rows }) => {
    const merged = mergeHereditaryExposures(here as HereditaryRiskItem[], connected as unknown as FamilyHistoryEntry[]);
    expect(new Set(merged.map((r) => r.key)).size).toBe(merged.length);
    expect(
      merged.map((r) => ({
        title: r.title,
        also: r.alsoRecordedAs ?? [],
        who: r.relativeName,
        degree: r.degree ?? null,
        source: r.source,
        pattern: r.pattern ?? null,
        body: r.body ?? null,
        date: [r.date ?? null, r.dateYear ?? null, r.dateApproximate],
        onset_age_years: r.onsetAgeYears,
      })),
    ).toEqual(
      rows.map((r) => {
        const row = { also: [], pattern: null, body: null, onset_age_years: null, date: {}, ...r };
        const date = row.date as { occurred_on?: string; occurred_year?: number; occurred_on_approximate?: boolean };
        return { ...row, date: [date.occurred_on ?? null, date.occurred_year ?? null, date.occurred_on_approximate === true] };
      }),
    );
  });

  it.each(fixture.also_recorded_as)("names the other titles: $label", ({ titles, label }) => {
    expect(alsoRecordedAsLabel(titles)).toBe(label);
  });

  it("orders the shared timeline", () => {
    expect(sortSharedTimeline(fixture.timeline.entries.map(entry)).map((e) => e.shared_id)).toEqual(fixture.timeline.order);
  });

  it.each(fixture.date_labels)("labels an undated entry: $label", ({ entry: e, label }) => {
    expect(sharedEntryDateLabel(entry(e))).toBe(label && label.replace("{shared}", formatDate(e.shared_at)));
  });

  it.each(fixture.relation_labels)("labels the relation: $label", ({ entry: e, label }) => {
    expect(sharedRelationLabel(entry(e))).toBe(label);
  });
});
