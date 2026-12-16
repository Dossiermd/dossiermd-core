import { describe, expect, it } from "vitest";
import {
  conditionDateLabel,
  documentConditionOptions,
  linkedRecordOptions,
  validConditionSelection,
  visibleRecordDocuments,
} from "./documentLinks";
import { formatDate } from "./utils";

// Twins: Android ui/DocumentLinks.kt ↔ iOS UI/DocumentLinks.swift — same vectors.
const members = [
  { id: "alex", display_name: "Alex Morgan" },
  { id: "sam", display_name: "Sam Morgan" },
];
const rec = (
  id: string,
  member_id: string,
  title: string,
  occurred_on: string | null = null,
  record_type = "condition",
) => ({ id, member_id, record_type, title, occurred_on, occurred_on_approximate: false });

describe("documentConditionOptions", () => {
  it("scopes IDs and labels identical conditions without using titles as identity", () => {
    const records = [
      rec("11111111-0000", "alex", "Essential hypertension"),
      rec("22222222-0000", "sam", "Essential hypertension"),
      rec("33333333-0000", "alex", "Questions", null, "note"),
    ];
    expect(documentConditionOptions(records, members, null)).toEqual([
      { id: "11111111-0000", label: "Essential hypertension · Alex Morgan" },
      { id: "22222222-0000", label: "Essential hypertension · Sam Morgan" },
    ]);
    const sam = documentConditionOptions(records, members, "sam");
    expect(sam).toEqual([{ id: "22222222-0000", label: "Essential hypertension" }]);
    expect([...validConditionSelection(new Set(["11111111-0000"]), sam)]).toEqual([]);
    expect(
      visibleRecordDocuments([{ id: "slice", collection_id: "study" }, { id: "loose" }], [{ id: "study" }]),
    ).toEqual([{ id: "loose" }]);
  });

  it("dates same-person repeats, then adds stable ID suffixes only to remaining collisions", () => {
    const records = [
      rec("aaaaaaaa-1111-0000", "alex", "Asthma", "2020-04-03"),
      rec("bbbbbbbb-2222-0000", "alex", " asthma ", null),
      rec("cccccccc-3333-0000", "alex", "Asthma", "2021-05-06"),
      rec("dddddddd-4444-0000", "alex", "Migraine", null),
      rec("dddddddd-5555-0000", "alex", "Migraine", null),
      rec("eeeeeeee-6666-0000", "alex", "Eczema", null),
    ];
    const options = documentConditionOptions(records, members, "alex");
    expect(options).toEqual([
      { id: "aaaaaaaa-1111-0000", label: `Asthma · ${formatDate("2020-04-03")}` },
      { id: "bbbbbbbb-2222-0000", label: "asthma · Date unknown" },
      { id: "cccccccc-3333-0000", label: `Asthma · ${formatDate("2021-05-06")}` },
      // Same title AND no date: first 8 ID characters collide, so 12 are used for both.
      { id: "dddddddd-4444-0000", label: "Migraine · Date unknown · dddddddd-444" },
      { id: "dddddddd-5555-0000", label: "Migraine · Date unknown · dddddddd-555" },
      { id: "eeeeeeee-6666-0000", label: "Eczema" },
    ]);
    // Reversing the input keeps every label (suffixes never depend on response order).
    const reversed = documentConditionOptions([...records].reverse(), members, "alex");
    expect(new Map(reversed.map((o) => [o.id, o.label]))).toEqual(
      new Map(options.map((o) => [o.id, o.label])),
    );
    expect(reversed.map((o) => o.id)).toEqual([...records].reverse().map((r) => r.id));
  });

  it("disambiguates two people with the same display name by ID", () => {
    const twins = [
      { id: "m1", display_name: "Alex Morgan" },
      { id: "m2", display_name: "Alex Morgan" },
    ];
    const options = documentConditionOptions(
      [rec("12345678-aaaa", "m1", "Asthma"), rec("87654321-bbbb", "m2", "Asthma")],
      twins,
      null,
    );
    expect(options.map((o) => o.label)).toEqual([
      "Asthma · Alex Morgan · 12345678",
      "Asthma · Alex Morgan · 87654321",
    ]);
  });

  it("never names another person, even when a member read failed", () => {
    expect(documentConditionOptions([rec("r1", "ghost", "Asthma")], members, null)).toEqual([
      { id: "r1", label: "Asthma · Unknown person" },
    ]);
  });

  it("keeps a grouped file visible when its collection is not linked", () => {
    expect(
      visibleRecordDocuments(
        [{ id: "slice", collection_id: "other-study" }, { id: "loose", collection_id: null }],
        [{ id: "study" }],
      ),
    ).toEqual([
      { id: "slice", collection_id: "other-study" },
      { id: "loose", collection_id: null },
    ]);
  });

  // The native twins strip exactly what JavaScript's trim() strips.
  it("trims titles exactly as JavaScript does (U+FEFF, NBSP)", () => {
    const options = documentConditionOptions(
      [rec("aaaaaaaa-1", "alex", "﻿Asthma "), rec("bbbbbbbb-2", "alex", "Asthma")],
      members,
      "alex",
    );
    expect(options.map((o) => o.label)).toEqual([
      "Asthma · Date unknown · aaaaaaaa",
      "Asthma · Date unknown · bbbbbbbb",
    ]);
  });

  it("labels only the target person's linked records, any type, in input order", () => {
    const records = [
      rec("a1", "alex", "Asthma", "2020-04-03"),
      rec("a2", "alex", "asthma"),
      rec("n1", "alex", "Questions", null, "note"),
      rec("t1", "sam", "Eczema"),
      rec("u1", "alex", "Unlinked"),
    ];
    const linked = ["a2", "a1", "n1", "t1", "missing"];
    expect(linkedRecordOptions(records, linked, members[0], "alex").map((o) => [o.record.id, o.label])).toEqual([
      ["a1", `Asthma · ${formatDate("2020-04-03")} · Alex Morgan`],
      ["a2", "asthma · Date unknown · Alex Morgan"],
      ["n1", "Questions · Alex Morgan"],
    ]);
    expect(linkedRecordOptions(records, ["n1"], undefined, "alex").map((o) => o.label)).toEqual([
      "Questions · Unknown person",
    ]);
  });

  it("labels an approximate date with a tilde and a missing date honestly", () => {
    expect(conditionDateLabel({ occurred_on: null })).toBe("Date unknown");
    expect(conditionDateLabel({ occurred_on: "2020-04-03", occurred_on_approximate: true })).toBe(
      `~${formatDate("2020-04-03")}`,
    );
  });
});
