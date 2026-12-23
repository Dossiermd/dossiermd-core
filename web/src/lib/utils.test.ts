import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import {
  addDaysIso,
  formatClock,
  formatClockMinutes,
  formatDateTime,
  getDateStyle,
  listOf,
  localDaysAgo,
  setUserFormatPreferences,
  clearUserFormatPreferences,
  setUserTimeZone,
  today,
  zonedIso,
  zonedOffsetMinutes,
} from "./utils";

// Regression for the timezone bug class: several call sites hand-rolled
// `new Date(iso + "T00:00:00")` (local parse) + `.toISOString()` (UTC format), which under a
// positive-offset timezone returns the wrong day — a day-early course end (AddSupplementDialog),
// off-by-one dashboard counts, and, in a `for (d=…; d<=end; d=…)` loop, an infinite loop. The
// shared helpers parse and format in the SAME calendar. We force a UTC+ zone so this fails
// regardless of the CI runner's own timezone.
describe("utils date helpers are timezone-safe", () => {
  const orig = process.env.TZ;
  beforeAll(() => {
    process.env.TZ = "Asia/Kolkata"; // UTC+5:30
  });
  afterAll(() => {
    process.env.TZ = orig;
  });

  it("addDaysIso advances by whole calendar days", () => {
    expect(addDaysIso("2026-07-04", 1)).toBe("2026-07-05");
    expect(addDaysIso("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDaysIso("2026-03-01", -1)).toBe("2026-02-28");
    // The AddSupplementDialog case: a 7-day course starting Jul 4 ends Jul 10 (start + 6),
    // not Jul 9 as the old local-parse/UTC-format mix produced under UTC+.
    expect(addDaysIso("2026-07-04", 7 - 1)).toBe("2026-07-10");
  });

  it("a date-walk loop terminates in a bounded number of steps", () => {
    let d = "2026-07-01";
    let steps = 0;
    while (d <= "2026-07-10" && steps < 1000) {
      d = addDaysIso(d, 1);
      steps++;
    }
    expect(steps).toBe(10); // 1000 (the guard) if addDaysIso failed to advance
  });

  it("today() and localDaysAgo() return YYYY-MM-DD dates a fixed span apart", () => {
    // today() reads the display zone and localDaysAgo() the device's; the two only agree on the
    // day when they are the same zone (UTC+5:30 is already "tomorrow" for 5½ hours of every UTC
    // day, so an unpinned display zone made this fail from 18:30 UTC).
    setUserTimeZone("Asia/Kolkata");
    try {
      expect(today()).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      // localDaysAgo(30) is 30 days before today; advancing it 30 days returns today.
      expect(addDaysIso(localDaysAgo(30), 30)).toBe(today());
    } finally {
      clearUserFormatPreferences();
    }
  });
});

// Regression: Chrome `file://` (opaque origin) and some private-browsing modes throw on
// localStorage access, which would otherwise crash every date/time render app-wide.
describe("date/time formatters never read preference storage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps confirmed styles when localStorage access throws", () => {
    setUserFormatPreferences({ country: "GB", date_style: "ymd" });
    const storage = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("The operation is insecure.");
    });
    expect(getDateStyle()).toBe("ymd");
    expect(storage).not.toHaveBeenCalled();
    clearUserFormatPreferences();
  });
});

// The write-side counterpart of formatDate/formatDateTime. Logging a night built its
// timestamps with `new Date("<date>T<time>")`, which parses in the DEVICE zone — so a night
// logged while travelling read back hours out at home, and the same form's date field was
// already account-aware, meaning the two halves of one dialog disagreed.
describe("zonedIso writes wall-clock times in the ACCOUNT timezone", () => {
  const orig = process.env.TZ;
  beforeAll(() => {
    process.env.TZ = "Asia/Tokyo"; // device is UTC+9 — deliberately not the account zone
  });
  afterAll(() => {
    process.env.TZ = orig;
    setUserTimeZone(null);
  });
  afterEach(() => setUserTimeZone(null));

  it("resolves a wall time against the account zone, not the device", () => {
    setUserTimeZone("Europe/Zurich"); // UTC+2 in August
    expect(zonedIso("2026-08-24", "23:15")).toBe("2026-08-24T21:15:00.000Z");
  });

  it("handles a winter offset in the same zone", () => {
    setUserTimeZone("Europe/Zurich"); // UTC+1 in January
    expect(zonedIso("2026-01-24", "23:15")).toBe("2026-01-24T22:15:00.000Z");
  });

  it("round-trips a UTC account zone unchanged", () => {
    setUserTimeZone("UTC");
    expect(zonedIso("2026-08-24", "07:00")).toBe("2026-08-24T07:00:00.000Z");
  });

  it("handles a negative offset", () => {
    setUserTimeZone("America/New_York"); // UTC-4 in August
    expect(zonedIso("2026-08-24", "23:00")).toBe("2026-08-25T03:00:00.000Z");
  });

  it("falls back to the device zone when the account has none set", () => {
    // Device is Asia/Tokyo (UTC+9) for this block.
    expect(zonedIso("2026-08-24", "09:00")).toBe("2026-08-24T00:00:00.000Z");
  });

  it("reports the account zone's offset for that wall time", () => {
    setUserTimeZone("Europe/Zurich");
    expect(zonedOffsetMinutes("2026-08-24", "23:15")).toBe(120);
    expect(zonedOffsetMinutes("2026-01-24", "23:15")).toBe(60);
  });

  it("has no offset to report without an account zone", () => {
    expect(zonedOffsetMinutes("2026-08-24", "23:15")).toBeNull();
  });
});

// One clock format per page. The twin helpers (lib/sleep.ts `fmtClock` and its Kotlin/Swift
// counterparts) always emit 24-hour "HH:mm"; localising happens at the display layer, so a
// page can't show "23:15" on one card and "10:00 PM" in the input below it.
describe("clock display honours the 12/24-hour preference", () => {
  afterEach(() => clearUserFormatPreferences());

  it("renders minutes-after-midnight in 24-hour when that's the preference", () => {
    setUserFormatPreferences({ time_style: "h24" });
    expect(formatClockMinutes(23 * 60 + 15)).toBe("23:15");
    expect(formatClockMinutes(7 * 60)).toBe("07:00");
  });

  it("renders the same value in 12-hour when that's the preference", () => {
    setUserFormatPreferences({ time_style: "h12" });
    expect(formatClockMinutes(23 * 60 + 15)).toMatch(/^11:15\s?PM$/i);
    expect(formatClockMinutes(7 * 60)).toMatch(/^7:00\s?AM$/i);
  });

  it("agrees with the time-input face for the same clock reading", () => {
    // The schedule card (minutes) and a `type="time"` input (an "HH:mm" string) must not
    // disagree — that was two formats on one page.
    setUserFormatPreferences({ time_style: "h24" });
    expect(formatClockMinutes(22 * 60)).toBe(formatClock("22:00"));
    setUserFormatPreferences({ time_style: "h12" });
    expect(formatClockMinutes(22 * 60)).toBe(formatClock("22:00"));
  });

  it("wraps past a full day and handles negatives", () => {
    setUserFormatPreferences({ time_style: "h24" });
    expect(formatClockMinutes(25 * 60)).toBe("01:00");
    expect(formatClockMinutes(-60)).toBe("23:00");
  });
});

describe("listOf", () => {
  it("listOfJoinsWithoutAnOxfordComma", () => {
    expect(listOf([])).toBe("");
    expect(listOf(["a"])).toBe("a");
    expect(listOf(["a", "b"])).toBe("a and b");
    expect(listOf(["a", "b", "c"])).toBe("a, b and c");
  });
});

it("zonedIso picks the first of a repeated time and moves a skipped time on, like the phones", () => {
  expect(zonedIso("2026-10-25", "01:30", "Europe/London")).toBe("2026-10-25T00:30:00.000Z");
  expect(zonedIso("2026-11-01", "01:30", "America/New_York")).toBe("2026-11-01T05:30:00.000Z");
  expect(zonedIso("2026-03-29", "01:30", "Europe/London")).toBe("2026-03-29T01:30:00.000Z");
  expect(zonedIso("2026-03-08", "02:30", "America/New_York")).toBe("2026-03-08T07:30:00.000Z");
});

it("zonedIso accepts an explicit zone without changing the account preference", () => {
  setUserTimeZone("Pacific/Auckland");
  expect(zonedIso("2026-10-16", "00:00", "Asia/Kathmandu")).toBe("2026-10-15T18:15:00.000Z");
  expect(zonedIso("2026-10-16", "00:00")).toBe("2026-10-15T11:00:00.000Z");
  setUserTimeZone(undefined);
});

import { formatDate, formatTime, getFormatContext, getUserTimeZone, resolveFormatContext, subscribeFormatPreferences } from "./utils";
describe("immutable account context boundary", () => {
  afterEach(clearUserFormatPreferences);
  it("uses validated device/UTC fallback for an absent locale and preserves styles when only zone changes", () => {
    const context = resolveFormatContext({}, { locale: "", timezone: "invalid" });
    expect([context.dateOrder, context.hourCycle, context.timezone]).toEqual(["dmy", "h24", "UTC"]);
    setUserFormatPreferences({ country: "US", date_style: "dmy", time_style: "h12", timezone: "UTC" });
    setUserTimeZone("invalid");
    expect(getUserTimeZone()).toBeUndefined();
    expect(getFormatContext()).toMatchObject({ country: "US", dateStyle: "dmy", hourCycle: "h12" });
    expect(formatDate("2026-06-22")).toBe("22/06/2026");
  });
  it("keeps a stable subscription snapshot for unchanged preferences", () => {
    const prefs = { country: "GB", timezone: "UTC" };
    setUserFormatPreferences(prefs);
    const context = getFormatContext(), listener = vi.fn(), unsubscribe = subscribeFormatPreferences(listener);
    setUserFormatPreferences(prefs);
    expect(getFormatContext()).toBe(context); expect(listener).not.toHaveBeenCalled();
    setUserFormatPreferences({ ...prefs, country: "US" });
    expect(listener).toHaveBeenCalledTimes(1); unsubscribe();
  });
  it("rejects invalid instants and prevents field options from replacing the context zone", () => {
    const context = resolveFormatContext({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "UTC" });
    expect(formatDate("2026-06-22T23:30:00Z", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "UTC" }, context)).toBe("23/06/2026");
    expect(formatTime("2026-02-29T08:05:00Z", context)).toBe("Time unavailable");
    expect(formatClock("8:05")).toBe("Time unavailable");
  });
});

// Twins: Android AccountFormatPreferencesTest ↔ iOS AccountFormatPreferencesTests.
it.each(["constructor", "__proto__", "us", ""])("formats malformed offline country %j safely", country => {
  const context = resolveFormatContext({ country, timezone: "UTC" }, { locale: "en-GB", timezone: "UTC" });
  expect(context.dateOrder).toBe("dmy");
  expect(context.hourCycle).toBe("h24");
  expect(formatDate("2026-06-22", undefined, context)).toBe("22/06/2026");
  expect(formatClock("08:05", context)).toBe("08:05");
});

describe("one date formatter per time zone", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    clearUserFormatPreferences();
  });

  it("builds a formatter once for each zone, and each zone keeps its own time", () => {
    // Zones no other test in this file uses, so neither has a formatter yet.
    const zones = ["Pacific/Chatham", "America/St_Johns"];
    const instant = "2026-06-15T12:00:00Z";
    const build = vi.spyOn(Intl, "DateTimeFormat");
    const show = (timezone: string) => {
      setUserFormatPreferences({ country: "GB", date_style: null, time_style: null, timezone });
      return formatDateTime(instant);
    };
    const first = zones.map(show);
    expect(first[0]).toContain("00:45");
    expect(first[1]).toContain("09:30");
    build.mockClear();
    for (let i = 0; i < 20; i++) expect(zones.map(show)).toEqual(first);
    const parts = build.mock.calls.filter(([, options]) => options?.hour !== undefined);
    expect(parts).toHaveLength(0);
  });
});
