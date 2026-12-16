import { describe, expect, it } from "vitest";
import { deviceIpLine, deviceReference, deviceRowReference, deviceSoftwareLine } from "./deviceIdentity";

describe("device provenance copy (Kotlin/Swift twins)", () => {
  it.each([
    ["203.0.113.7", "direct", "IP 203.0.113.7"],
    ["2001:db8:1:2::7", "caddy", "IP 2001:db8:1:2::7"],
    ["203.0.113.8", "app_platform", "IP 203.0.113.8"],
    ["100.101.102.103", "tailnet", "Tailnet IP 100.101.102.103"],
    [null, "unavailable", "IP unavailable"],
    ["172.18.0.9", null, "IP unavailable"],
    ["172.18.0.9", "future-source", "IP unavailable"],
    ["", "direct", "IP unavailable"],
  ])("formats %s / %s", (ip, source, line) => {
    expect(deviceIpLine(ip, source)).toBe(line);
  });
});

describe("device history identity (Kotlin/Swift twins)", () => {
  it("uses the public row UUID and nullable software metadata", () => {
    expect(deviceReference("00000000-0000-4000-8000-1234ABCDEF01")).toBe("abcdef01");
    expect(deviceSoftwareLine("Linux", "Firefox")).toBe("Firefox on Linux");
    expect(deviceSoftwareLine(null, "Safari")).toBe("Safari");
    expect(deviceSoftwareLine("Android", null)).toBe("Android");
    expect(deviceSoftwareLine(null, null)).toBe("OS/browser unavailable");
  });

  it("only disambiguates exact duplicate labels and falls back on suffix collision", () => {
    const rows = [
      { id: "00000000-0000-4000-8000-1234ABCDEF01", label: "Laptop" },
      { id: "00000000-0000-4000-8000-1234ABCDEF02", label: "Laptop" },
      { id: "00000000-0000-4000-8000-1234ABCDEF03", label: "laptop" },
    ];
    expect(rows.map((d) => deviceRowReference(d, rows))).toEqual(["abcdef01", "abcdef02", null]);
    expect(rows.map((d) => deviceRowReference(d, [...rows].reverse()))).toEqual(["abcdef01", "abcdef02", null]);
    const collision = { id: "11111111-0000-4000-8000-1234ABCDEF01", label: "Laptop" };
    const colliding = [...rows, collision];
    expect(deviceRowReference(rows[0], colliding)).toBe(rows[0].id.toLowerCase());
    expect(deviceRowReference(collision, colliding)).toBe(collision.id.toLowerCase());
    expect(deviceRowReference(rows[1], colliding)).toBe("abcdef02");
  });
});
