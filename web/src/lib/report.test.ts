import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  availableReportSections,
  DEFAULT_OFF_REPORT_SECTIONS,
  initialReportSections,
  OPTIONAL_REPORT_SECTIONS,
  REPORT_SECTION_FEATURES,
  REPORT_SECTION_KEYS,
  REPORT_SECTIONS,
  reportNeedsHereditaryAcknowledgment,
  SAFE_REPORT_SECTIONS,
  SENSITIVE_REPORT_SECTIONS,
  sendableReportSections,
} from "./report";
import type { ReportSection } from "./types";

// Twin vectors, shared with the backend, Android and iOS.
const fixture = JSON.parse(
  readFileSync(resolve(process.cwd(), "../tests/fixtures/report_sections_doctor_v1.json"), "utf8"),
) as {
  sections: { key: string; label: string }[];
  safe: string[];
  optional: string[];
  sensitive: string[];
  initial: { name: string; available: ReportSection[]; preset: string[] | null; expected: string[] }[];
  features: Record<string, string[]>;
  available: { name: string; on: string[]; expected: string[] }[];
};

// Independently literal — never read from the fixture — so a regenerated fixture cannot bless a
// broader default.
const SAFE = [
  "profile",
  "records",
  "measurements",
  "labs",
  "supplements",
  "treatments",
  "lifestyle",
  "exercise",
  "sleep",
  "documents",
];

describe("report section policy (doctor-v1)", () => {
  it("pins the 15-key registry, labels and groups", () => {
    expect(REPORT_SECTIONS).toEqual(fixture.sections);
    expect(REPORT_SECTION_KEYS.filter((k) => k === "treatments")).toHaveLength(1);
    expect(REPORT_SECTION_KEYS.filter((k) => k === "documents")).toHaveLength(1);
    expect(SAFE_REPORT_SECTIONS).toEqual(SAFE);
    expect(fixture.safe).toEqual(SAFE);
    expect(OPTIONAL_REPORT_SECTIONS).toEqual(fixture.optional);
    expect(SENSITIVE_REPORT_SECTIONS).toEqual(fixture.sensitive);
    expect(DEFAULT_OFF_REPORT_SECTIONS).toEqual(["hereditary", "nutrition", "assessments", "cycle", "triggers"]);
  });

  it("opens with the safe defaults and never ticks an off-default section", () => {
    expect(initialReportSections(REPORT_SECTION_KEYS)).toEqual(SAFE);
    expect(initialReportSections(["profile"], [])).toEqual([]);
    expect(initialReportSections(["records", "cycle"], ["cycle", "records"])).toEqual(["records"]);
  });

  it.each(fixture.initial)("matches the shared vector: $name", ({ available, preset, expected }) => {
    expect(initialReportSections(available, preset)).toEqual(expected);
  });

  it("asks for the relatives acknowledgment only when relatives' rows are present", () => {
    expect(reportNeedsHereditaryAcknowledgment({ hereditary: [] })).toBe(false);
    expect(reportNeedsHereditaryAcknowledgment({})).toBe(false);
    expect(reportNeedsHereditaryAcknowledgment({ hereditary: [{ title: "Familial condition" }] })).toBe(true);
  });

  it("shares the server's availability map and never sends an unavailable section", () => {
    expect(REPORT_SECTION_FEATURES).toEqual(fixture.features);
    for (const c of fixture.available) {
      expect(availableReportSections((flag) => c.on.includes(flag)), c.name).toEqual(c.expected);
    }
    const defaultInstall = availableReportSections((flag) => flag !== "treatments");
    // The builder's opening list on a default install: never treatments (the server 404s it).
    expect(initialReportSections(defaultInstall)).toEqual(SAFE.filter((k) => k !== "treatments"));
    // A saved template holding a now-off section never sends it.
    expect(sendableReportSections(["treatments", "records"], defaultInstall)).toEqual(["records"]);
  });
});

// The staged renderer boundary shared by the web review and the viewer hold.
import { reportIsEmpty as _reportIsEmpty, reportRendererComplete as _reportRendererComplete } from "./report";
describe("reportRendererComplete / reportIsEmpty", () => {
  it("holds any nonempty documents array, whatever was selected, and passes an empty one", () => {
    expect(_reportRendererComplete({ documents: [{ filename: "a.pdf" }] })).toBe(false);
    expect(_reportRendererComplete({ documents: [] })).toBe(true);
    expect(_reportRendererComplete({})).toBe(true);
  });
  it("calls a report empty only when every section is", () => {
    expect(_reportIsEmpty({ records: [], hereditary: [], profile: null, documents: [] })).toBe(true);
    expect(_reportIsEmpty({ records: [{}] })).toBe(false);
    expect(_reportIsEmpty({ profile: { sex: "female" } })).toBe(false);
    expect(_reportIsEmpty({ hub: { title: "x" } })).toBe(false);
  });
});
