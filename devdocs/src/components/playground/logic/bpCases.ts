import { metricNormalRange, metricNormalRange2, type BandVerdict } from "@/lib/schedule";

export type Inputs = { sys: string; dia: string; low: string; high: string; low2: string; high2: string };

export const GENERAL = metricNormalRange("blood_pressure", "mmHg");
export const GENERAL2 = metricNormalRange2("blood_pressure", "mmHg");
const str = (n: number | null | undefined) => (n == null ? "" : String(n));
const GENERAL_BAND = { low: str(GENERAL?.low), high: str(GENERAL?.high), low2: str(GENERAL2?.low), high2: str(GENERAL2?.high) };

/**
 * Cases from the bpBandStatus suite in web/src/lib/schedule.test.ts, with the verdict that suite
 * expects. logic.test.ts runs each one through the real function.
 */
export const BP_CASES: { label: string; inputs: Inputs; expected: BandVerdict }[] = [
  { label: "118/95: only the diastolic is high", inputs: { sys: "118", dia: "95", ...GENERAL_BAND }, expected: "high" },
  { label: "130/55: one high, one low", inputs: { sys: "130", dia: "55", ...GENERAL_BAND }, expected: "high" },
  { label: "90/80: both on an edge", inputs: { sys: "90", dia: "80", ...GENERAL_BAND }, expected: "normal" },
  { label: "130 with no diastolic", inputs: { sys: "130", dia: "", ...GENERAL_BAND }, expected: "high" },
  { label: "110 with no diastolic", inputs: { sys: "110", dia: "", ...GENERAL_BAND }, expected: null },
  { label: "110/70 against a systolic-only range", inputs: { sys: "110", dia: "70", ...GENERAL_BAND, low2: "", high2: "" }, expected: null },
];
