/**
 * The chart-grain widget's pinned cases. Each label names the inputs, never the result; the
 * result the case is there to show is in `shows`, and grain.test.ts runs every case through the
 * real functions and checks it, so a changed rule fails the docs tests instead of leaving a case
 * that no longer shows what it claims.
 */
import { HOUR_MAX_DAYS, RAW_PROMOTE_MAX_READINGS, type FallbackReason, type Grain } from "@/lib/rollup";
import type { GrainInputs } from "./grainModel";

export type GrainCase = {
  label: string;
  inputs: GrainInputs;
  shows: { grain: Grain; reason: FallbackReason | null; promoted: boolean | null };
};

const base: Omit<GrainInputs, "sel" | "readings" | "total"> = { coverage: "complete", fetchFailed: false, mixedUnits: false };

export const GRAIN_CASES: GrainCase[] = [
  {
    // The regression in rollup.test.ts: one mood reading at 90D
    // rendered as "hourly mean · shaded hourly range · n = 1 hour".
    label: "One mood reading in 90 days",
    inputs: { ...base, sel: { preset: "90d" }, readings: 1, total: 1 },
    shows: { grain: "raw", reason: null, promoted: true },
  },
  {
    label: "A fortnight of glucose every 5 minutes",
    inputs: { ...base, sel: { preset: "14d" }, readings: 14 * 288, total: null },
    shows: { grain: "raw", reason: null, promoted: null },
  },
  {
    label: `${HOUR_MAX_DAYS} days of glucose every 5 minutes`,
    inputs: { ...base, sel: { preset: "90d" }, readings: HOUR_MAX_DAYS * 288, total: null },
    shows: { grain: "hour", reason: null, promoted: false },
  },
  {
    label: `${RAW_PROMOTE_MAX_READINGS + 1} readings in a year`,
    inputs: { ...base, sel: { preset: "1y" }, readings: RAW_PROMOTE_MAX_READINGS + 1, total: null },
    shows: { grain: "day", reason: null, promoted: false },
  },
  {
    label: "A year, summary never built",
    inputs: { ...base, coverage: "not-built", sel: { preset: "1y" }, readings: 365 * 288, total: null },
    shows: { grain: "raw", reason: "not-built", promoted: false },
  },
  {
    label: "A year, summary being rebuilt",
    inputs: { ...base, coverage: "rebuilding", sel: { preset: "1y" }, readings: 365 * 288, total: null },
    shows: { grain: "raw", reason: "rebuilding", promoted: false },
  },
  {
    label: "All time, weight in kg and lb",
    inputs: { ...base, mixedUnits: true, sel: { preset: "all" }, readings: 2400, total: 2400 },
    shows: { grain: "raw", reason: "mixed-units", promoted: false },
  },
];
