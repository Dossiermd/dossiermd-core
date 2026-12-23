import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/urgent_reading_v1.json";
import type { SeriesSummary } from "@/lib/types";
import {
  URGENT_MAX_AGE_HOURS,
  urgentEvidence,
  urgentPrompts,
  urgentReadingCopy,
  urgentReadingIsFresh,
} from "./urgentReading";

type Unit = "mg/dL" | "mmol/L";
type Urgency = NonNullable<SeriesSummary["urgency"]>;

// Twins: Android UrgentReadingTest.kt ↔ iOS UrgentReadingTests.swift, the same fixture.
describe("urgent reading", () => {
  it("prompts for 48 hours", () => expect(URGENT_MAX_AGE_HOURS).toBe(fixture.max_age_hours));

  it.each(fixture.copy)("words $trigger in $glucose_unit", (c) => {
    expect(urgentReadingCopy(c.trigger, c.glucose_unit as Unit)).toBe(c.text);
  });

  it.each(fixture.fresh)("age: $id", (c) => {
    expect(urgentReadingIsFresh(c.observed_at, Date.parse(c.now))).toBe(c.fresh);
  });

  it.each(fixture.evidence)("evidence: $id", (c) => {
    expect(urgentEvidence(c as Pick<Urgency, "trigger" | "value" | "value2">, c.glucose_unit as Unit, "WHEN")).toBe(c.text);
  });

  it("picks living people's fresh, complete, known prompts, newest first", () => {
    const summaries = fixture.prompts.summaries.map(({ trigger, observed_at, ...s }) => ({
      ...s,
      urgency: trigger ? { trigger, observed_at, value: 2.5, value2: null } : null,
    })) as unknown as SeriesSummary[];
    expect(urgentPrompts(summaries, new Set(fixture.prompts.eligible), Date.parse(fixture.prompts.now)).map((p) => p.id))
      .toEqual(fixture.prompts.expected);
  });
});
