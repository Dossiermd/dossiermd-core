import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/record_comparison_conformance_v1.json";
import type { Schemas } from "@/lib/schema";
import { buildRecordComparison } from "./recordComparison";

describe("record comparison conformance", () => {
  it.each(fixture.cases)("matches the backend for $name", ({ sources, expected }) => {
    expect(buildRecordComparison(sources as Schemas["SourceSnapshot"][])).toEqual(expected);
  });
});
