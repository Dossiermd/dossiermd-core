import { test } from "vitest";
import { assertMeasurementSummaryContract } from "@/test/measurementSummaryContract";

// Contract handoff only. The archive adapter owns the complete archive reducer/policy snapshot adapter.
// TWIN: web measurementCanonicalContract.test.ts and native contract test suites.
test("viewer consumes shared resolved summary and condition-context vectors", assertMeasurementSummaryContract);
