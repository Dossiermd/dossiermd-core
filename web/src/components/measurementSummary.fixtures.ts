import type { SeriesBand, SeriesSummary } from "@/lib/types";

/** Server defaults, checked against the generated contract rather than cast around it. */
export function summaryFixture(over: Partial<SeriesSummary> = {}): SeriesSummary {
  return {
    metric_type: "blood_glucose", start: null, end: null, n: 0, mixed_units: false,
    analytics_count: 0, analytics_tier: "hidden", assumed_utc: false, complete: false,
    covered_seconds: 0, histogram_basis: "per_reading", latest_observation_excluded: false,
    patterns_basis: "per_reading", range_method: "unavailable", tz: "UTC",
    ...over,
  };
}

export function bandFixture(over: Partial<SeriesBand> = {}): SeriesBand {
  return { count: 0, seconds: 0, lo_inclusive: false, hi_inclusive: false, ...over };
}
