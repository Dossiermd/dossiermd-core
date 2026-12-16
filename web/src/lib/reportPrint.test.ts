// The print route's full-selection transport.
import { describe, expect, it } from "vitest";
import type { Schemas } from "@/lib/schema";
import { isFullScopePrintUrl, readReportPrintScope, reportPrintUrl } from "./reportPrint";

const CONDITION = "11111111-1111-4111-8111-111111111111";

describe("reportPrintUrl ↔ readReportPrintScope", () => {
  it.each([
    { sections: ["records"], condition_ids: [CONDITION], hub_ref: null, window_days: 30, expires_in_days: 14 },
    { sections: [], condition_ids: [], hub_ref: `r:${CONDITION}:0`, window_days: null, expires_in_days: 14 },
    { sections: [], condition_ids: [], hub_ref: "hub-1", window_days: 30, expires_in_days: 30 },
    { sections: ["profile", "records", "labs"], condition_ids: [], hub_ref: null, window_days: null, expires_in_days: 7 },
  ] satisfies Schemas["ReportPreviewRequest"][])("preserves the full print selection: %j", (selection) => {
    const scope = { familyId: "family-1", memberId: "mem-1", selection };
    const url = new URL(reportPrintUrl(scope), "https://example.test");
    expect(url.pathname).toBe("/reports/print");
    expect(isFullScopePrintUrl(url.searchParams)).toBe(true);
    expect(readReportPrintScope(url.searchParams)).toEqual(scope);
    for (const forbidden of ["review_token", "report", "recipient_email", "password", "label", "token"]) {
      expect(url.searchParams.has(forbidden)).toBe(false);
    }
  });

  it("keeps an ordinary all-ticked selection explicit instead of compacting it to omission", () => {
    const url = new URL(reportPrintUrl({ familyId: "f", memberId: "m", selection: {
      sections: ["profile", "records"], condition_ids: [], hub_ref: null, window_days: null, expires_in_days: 14,
    } }), "https://example.test");
    expect(url.searchParams.get("sections")).toBe("profile,records");
    expect(url.searchParams.has("window")).toBe(false);
  });

  it("tells a legacy ordinary print URL from a full-scope one", () => {
    expect(isFullScopePrintUrl(new URLSearchParams("member=person&sections=records&window=30"))).toBe(false);
    expect(isFullScopePrintUrl(new URLSearchParams(`member=person&sections=records&condition_ids=${CONDITION}`))).toBe(true);
    expect(isFullScopePrintUrl(new URLSearchParams("member=person&hub_ref=hub-1"))).toBe(true);
  });

  const base = `family=family-1&member=mem-1&expires_in_days=14`;
  it.each([
    ["missing sections without a hub", `${base}`],
    ["empty sections without a hub", `${base}&sections=`],
    ["an unknown section", `${base}&sections=unknown`],
    ["a duplicated section", `${base}&sections=records,records`],
    ["records mixed with a hub", `${base}&sections=records&hub_ref=hub-1`],
    ["conditions mixed with a hub", `${base}&sections=&hub_ref=hub-1&condition_ids=${CONDITION}`],
    ["a condition that is not a uuid", `${base}&sections=records&condition_ids=not-a-uuid`],
    ["window 6", `${base}&sections=records&window=6`],
    ["window 366", `${base}&sections=records&window=366`],
    ["window 30.5", `${base}&sections=records&window=30.5`],
    ["window NaN", `${base}&sections=records&window=NaN`],
    ["an empty window", `${base}&sections=records&window=`],
    ["expiry 0", `family=family-1&member=mem-1&sections=records&expires_in_days=0`],
    ["expiry 366", `family=family-1&member=mem-1&sections=records&expires_in_days=366`],
    ["a missing expiry", `family=family-1&member=mem-1&sections=records`],
    ["a missing family", `member=mem-1&sections=records&expires_in_days=14`],
    ["a missing person", `family=family-1&sections=records&expires_in_days=14`],
    ["a repeated person", `${base}&member=mem-2&sections=records`],
    ["a receipt riding along", `${base}&sections=records&review_token=receipt-1`],
    ["an unknown parameter", `${base}&sections=records&tz=UTC`],
    ["a malformed hub reference", `${base}&sections=&hub_ref=${encodeURIComponent("<script>")}`],
  ])("rejects %s", (_name, query) => {
    expect(readReportPrintScope(new URLSearchParams(query))).toBeNull();
  });
});
