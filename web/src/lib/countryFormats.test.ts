import { afterEach, describe, expect, it, vi } from "vitest";
import policy from "../../../app/data/country_formats.v1.json";
import fixture from "../../../tests/fixtures/account_format_v1.json";
import { COUNTRIES } from "./countries";
import { COUNTRY_FORMATS } from "./countryFormats";

describe("committed country policy and shared format fixture", () => {
  it("matches all 249 policy entries and the strict picker universe", () => {
    expect(policy.version).toBe(1);
    expect(policy.toolchain).toEqual({ node: "24.18.1", icu: "78.3", cldr: "48.0" });
    expect(Object.keys(COUNTRY_FORMATS).sort()).toEqual(COUNTRIES.map(row => row.code).sort());
    expect(Object.keys(COUNTRY_FORMATS)).toHaveLength(249);
    for (const [code, row] of Object.entries(policy.countries)) {
      expect(COUNTRY_FORMATS[code], code).toEqual([row.date_order, row.hour_cycle]);
    }
    expect(COUNTRY_FORMATS.GB).toEqual(["dmy", "h24"]);
    expect(COUNTRY_FORMATS.US).toEqual(["mdy", "h12"]);
  });

  it.each([
    ["CN", "ymd", "h24", "region_language"],
    ["BR", "dmy", "h24", "region_language"],
    ["RU", "dmy", "h24", "region_language"],
    ["MX", "dmy", "h12", "region_language"],
    ["KR", "ymd", "h12", "region_language"],
    ["TW", "ymd", "h12", "region_language"],
    ["IR", "ymd", "h24", "region_language"],
    ["SA", "dmy", "h12", "region_language"],
    ["GB", "dmy", "h24", "english_region"],
    ["US", "mdy", "h12", "english_region"],
  ])("keeps %s Automatic date order and clock regional", (country, order, cycle, source) => {
    expect(COUNTRY_FORMATS[country]).toEqual([order, cycle]);
    expect(policy.countries[country as keyof typeof policy.countries].date_order_source).toBe(source);
  });

  it.each(["KG", "PY"])("defaults %s to dmy when regional date data is unusable", country => {
    expect(COUNTRY_FORMATS[country][0]).toBe("dmy");
    const row = policy.countries[country as keyof typeof policy.countries];
    expect(row.date_order_source).toBe("default");
    expect(row.resolved_locale).toBeNull();
  });

  it("loads unique fixed vectors and every country into the shared renderer contract", () => {
    expect(fixture.version).toBe(1);
    expect(fixture.rows.length).toBeGreaterThan(498);
    const ids = fixture.rows.map(row => row.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const kind of ["date", "clock"]) {
      const rows = fixture.rows.filter(row => row.id.startsWith(`country-${kind}-`));
      expect(rows).toHaveLength(249);
      expect(rows.map(row => row.preferences.country).sort()).toEqual(Object.keys(COUNTRY_FORMATS).sort());
    }
    for (const row of fixture.rows) {
      const country = row.preferences.country ?? ({ "en-US": "US", "en-GB": "GB" }[row.runtime.locale] ?? "GB");
      const policy = COUNTRY_FORMATS[country] ?? COUNTRY_FORMATS.GB;
      const dateOrder = row.preferences.date_style === "long" ? "dmy"
        : ["dmy", "mdy", "ymd"].includes(row.preferences.date_style ?? "") ? row.preferences.date_style : policy[0];
      const hourCycle = ["h12", "h24"].includes(row.preferences.time_style ?? "") ? row.preferences.time_style : policy[1];
      expect([row.date_order, row.hour_cycle], row.id).toEqual([dateOrder, hourCycle]);
      expect(row.now).toMatch(/^2026-\d\d-\d\dT\d\d:\d\d:\d\dZ$/);
    }
    expect(fixture.rows.find(row => row.id === "invalid-nonleap")?.expected).toBe("Date unavailable");
    expect(fixture.rows.find(row => row.id === "invalid-clock-suffix")?.expected).toBe("Time unavailable");
  });
});

// Twins: Android TwinLogicTest ↔ iOS TwinLogicTests; one shared set of literal results.
import { clearUserFormatPreferences, formatClock, formatDate, formatDateTime, formatShortDay,
  resolveFormatContext, setUserFormatPreferences, today, type AccountFormatPreferences } from "./utils";

describe("account format renderer conformance", () => {
  afterEach(() => { vi.useRealTimers(); clearUserFormatPreferences(); });
  it.each(fixture.rows)("account format vector $id", row => {
    const context = resolveFormatContext(row.preferences as AccountFormatPreferences, row.runtime);
    expect(context.dateOrder).toBe(row.date_order);
    expect(context.hourCycle).toBe(row.hour_cycle);
    const value = row.value ?? "";
    let actual: string;
    switch (row.kind) {
      case "date": actual = formatDate(value, undefined, context); break;
      case "dateTime": actual = formatDateTime(value, context); break;
      case "clock": actual = formatClock(value, context); break;
      case "shortDay": actual = formatShortDay(value, row.now, context); break;
      case "today":
        vi.useFakeTimers(); vi.setSystemTime(new Date(row.now));
        setUserFormatPreferences(row.preferences as AccountFormatPreferences);
        actual = today(); break;
      default: throw new Error(`Unknown vector kind: ${row.kind}`);
    }
    expect(actual).toBe(row.expected);
  });
});
