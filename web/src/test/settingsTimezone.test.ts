import { describe, expect, it } from "vitest";
import { kathmanduTimezone } from "../../e2e/tests/settings-timezone";

describe("Settings browser acceptance timezone", () => {
  it.each(["Asia/Kathmandu", "Asia/Katmandu"])("selects and expects the offered alias %s", zone => {
    expect(kathmanduTimezone(["Europe/London", zone, "Asia/Kolkata"])).toBe(zone);
  });
  it("selects a real option from this runtime's picker list", () => {
    const zones = (Intl as unknown as {supportedValuesOf(key: string): string[]}).supportedValuesOf("timeZone");
    expect(zones).toContain(kathmanduTimezone(zones));
  });
  it("refuses a missing zone instead of skipping the acceptance journey", () => {
    expect(() => kathmanduTimezone(["Europe/London"])).toThrow("must offer a Kathmandu timezone");
  });
});
