import { describe, expect, it } from "vitest";
import {
  activeConditionMatch, CONDITION_EXISTS_MESSAGE, conditionExistsCopy, conditionExistsRecordId, conditionKey, normaliseConditionName, sameCondition,
} from "./conditionIdentity";
import type { MedicalRecord } from "./types";

// Vectors shared with tests/test_condition_duplicates.py, ConditionIdentityTest.kt and
// ConditionIdentityTests.swift.
describe("condition identity", () => {
  it("treats canonically equivalent names as one", () => {
    expect(normaliseConditionName("Cafe\u0301")).toBe(normaliseConditionName("Caf\u00e9"));
  });
  it("normalises the name", () => {
    expect(normaliseConditionName("  Type  1   DIABETES ")).toBe("type 1 diabetes");
  });
  it("lets a shared code decide, else the name", () => {
    const a = conditionKey("Type 1 diabetes", "icd10", "E10");
    expect(sameCondition(a, conditionKey("Diabetes, type 1", "icd10", "e10"))).toBe(true);
    expect(sameCondition(a, conditionKey("Type 1 diabetes", "icd10", "E11"))).toBe(false);
    expect(sameCondition(a, conditionKey(" type 1  DIABETES", null, null))).toBe(true);
    expect(sameCondition(conditionKey("", null, null), conditionKey("", null, null))).toBe(false);
  });
  it("matches only an active condition", () => {
    const row = (over: Partial<MedicalRecord>) => ({ record_type: "condition", title: "Asthma", ended_on: null, code_system: null, code: null, ...over }) as MedicalRecord;
    expect(activeConditionMatch([row({ id: "1" })], "asthma")?.id).toBe("1");
    expect(activeConditionMatch([row({ ended_on: "2020-01-01" })], "asthma")).toBeUndefined();
    expect(activeConditionMatch([row({ record_type: "allergy" })], "asthma")).toBeUndefined();
  });
  it("counts an end date in the future as still active, and a resolved NEW record as no duplicate", () => {
    const row = (over: Partial<MedicalRecord>) => ({ record_type: "condition", title: "Asthma", ended_on: null, code_system: null, code: null, ...over }) as MedicalRecord;
    const today = "2026-11-04";
    expect(activeConditionMatch([row({ id: "1", ended_on: "2026-12-01" })], "asthma", null, null, null, today)?.id).toBe("1");
    expect(activeConditionMatch([row({ id: "1", ended_on: "2026-11-04" })], "asthma", null, null, null, today)).toBeUndefined();
    // The new record is itself resolved (past end date): a recurrence, never a duplicate.
    expect(activeConditionMatch([row({ id: "1" })], "asthma", null, null, "2015-06-01", today)).toBeUndefined();
    // ...but one ending in the future is still ongoing.
    expect(activeConditionMatch([row({ id: "1" })], "asthma", null, null, "2027-01-01", today)?.id).toBe("1");
  });
  it("picks the oldest copy by diagnosis date, not the first row of the newest-first list", () => {
    const row = (id: string, occurred_on: string | null) => ({ id, record_type: "condition", title: "Asthma", occurred_on, ended_on: null, code_system: null, code: null }) as MedicalRecord;
    const list = [row("new", "2024-01-01"), row("undated", null), row("old", "2010-05-05")];
    expect(activeConditionMatch(list, "Asthma")?.id).toBe("old");
    expect(activeConditionMatch([row("a", null), row("b", null)], "Asthma")?.id).toBe("b");
  });
  it("reads the server refusal and words it the same on every client", () => {
    expect(conditionExistsRecordId({ status: 409, detail: { code: "condition_exists", record_id: "r1" } })).toBe("r1");
    expect(conditionExistsRecordId({ status: 409, detail: { code: "other" } })).toBeNull();
    expect(conditionExistsCopy("Alex")).toBe("Alex already has this condition on their record.");
    expect(CONDITION_EXISTS_MESSAGE).toBe("That condition is already on this person's record.");
  });
});
