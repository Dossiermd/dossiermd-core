import { afterEach, describe, expect, it, vi } from "vitest";
import { pearson } from "./analytics";
import { setUserTimeZone } from "./utils";
import {
  doseChangeStart,
  EPISODE_KINDS,
  type EpisodeItem,
  episodeDay,
  episodeDuration,
  episodeKindLabel,
  episodesPerMonth,
  episodeTriggerCorrelations,
  episodeWindow,
} from "./episodes";

// Twin of Android ui/Analytics.kt pearson + ui/EpisodesScreen.kt trigger math —
// keep the cases in sync.

function ep(startedAt: string, endedAt: string | null = null): EpisodeItem {
  return {
    id: startedAt,
    member_id: "p1",
    started_at: startedAt,
    ended_at: endedAt,
    kind: "migraine",
    severity: 5,
    notes: null,
    fields: null,
  };
}

describe("pearson", () => {
  it("returns null on tiny or flat inputs", () => {
    expect(pearson([1, 2], [1, 2])).toBeNull();
    expect(pearson([1, 1, 1], [1, 2, 3])).toBeNull();
  });
  it("detects perfect correlation both ways", () => {
    expect(pearson([1, 2, 3, 4], [2, 4, 6, 8])).toBeCloseTo(1);
    expect(pearson([1, 2, 3, 4], [8, 6, 4, 2])).toBeCloseTo(-1);
  });
});

describe("episodeDuration", () => {
  it("formats spans and flags ongoing", () => {
    expect(episodeDuration(ep("2026-06-01T10:00:00", "2026-06-01T13:30:00"))).toBe("3 h 30 m");
    expect(episodeDuration(ep("2026-06-01T10:00:00", "2026-06-01T10:45:00"))).toBe("45 m");
    expect(episodeDuration(ep("2026-06-01T10:00:00"))).toBe("ongoing");
  });
});

describe("episodesPerMonth", () => {
  it("buckets the trailing months, zero-filling empties", () => {
    const now = new Date();
    const thisMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    const out = episodesPerMonth([ep(`${thisMonth}-05T10:00:00`), ep(`${thisMonth}-20T10:00:00`)], 3);
    expect(out).toHaveLength(3);
    expect(out[2]).toEqual({ month: thisMonth, count: 2 });
    expect(out[0].count).toBe(0);
  });

  it("counts an episode in the month its day is shown in, in the account's zone", () => {
    vi.useFakeTimers({ now: new Date("2026-09-30T20:30:00Z") });
    setUserTimeZone("Pacific/Auckland");
    // 09:00 on 1 October in Auckland, still September in UTC.
    expect(episodesPerMonth([ep("2026-09-30T20:00:00Z")], 2)).toEqual([
      { month: "2026-09", count: 0 }, { month: "2026-10", count: 1 },
    ]);
    setUserTimeZone(undefined);
    vi.useRealTimers();
  });
});

describe("episodeTriggerCorrelations", () => {
  afterEach(() => setUserTimeZone(undefined));

  it("finds a prior-day factor that predicts next-day episodes, and gates small samples", () => {
    // 12 observed days; short sleep (5h) on the eve of each of the 4 episode days,
    // long sleep (8h) otherwise → strong NEGATIVE association with next-day episode.
    const byDay = new Map<string, number>();
    const episodes: EpisodeItem[] = [];
    for (let d = 1; d <= 12; d++) {
      const day = `2026-06-${String(d).padStart(2, "0")}`;
      const isEve = d % 3 === 0; // days 3,6,9,12 are eves of episodes
      byDay.set(day, isEve ? 5 : 8);
      if (isEve) {
        const next = `2026-06-${String(d + 1).padStart(2, "0")}`;
        episodes.push(ep(`${next}T09:00:00`));
      }
    }
    const out = episodeTriggerCorrelations(episodes, [{ label: "Sleep", byDay }]);
    expect(out).toHaveLength(1);
    expect(out[0].r).toBeLessThan(-0.9);
    expect(out[0].n).toBe(12);
    expect(out[0].episodeDays).toBe(4);

    // Fewer than 3 episode days in the window → gated out entirely.
    const few = episodeTriggerCorrelations(episodes.slice(0, 2), [{ label: "Sleep", byDay }]);
    expect(few).toHaveLength(0);
  });

  it("counts an evening episode on the day the person had it, not the UTC day", () => {
    setUserTimeZone("America/New_York");
    // 21:00 in New York on 4, 7, 10 and 13 June, each the evening after a short night.
    const episodes = ["05", "08", "11", "14"].map((d) => ep(`2026-06-${d}T01:00:00Z`));
    const byDay = new Map<string, number>();
    for (let d = 1; d <= 12; d++) byDay.set(`2026-06-${String(d).padStart(2, "0")}`, d % 3 === 0 ? 5 : 8);
    const out = episodeTriggerCorrelations(episodes, [{ label: "Sleep", byDay }]);
    expect(out).toHaveLength(1);
    expect(out[0].r).toBeCloseTo(-1);
    expect(out[0].episodeDays).toBe(4);
  });
});

describe("episodeDay", () => {
  // The account zone is module state in lib/utils — never leak it into later tests.
  afterEach(() => setUserTimeZone(undefined));

  it("falls back to the device calendar day when no account zone is set", () => {
    // Built from a local Date, so the expectation holds whatever the runner's timezone is.
    const start = new Date(2026, 5, 1, 23, 30); // 1 June 2026, 23:30 local
    expect(episodeDay(ep(start.toISOString()))).toBe("2026-06-01");
  });

  // The whole point of the helper: a late-evening episode must not be filed under the NEXT
  // day (which `started_at.slice(0, 10)` does) and sort ahead of what happened after it.
  // Pinned through the ACCOUNT zone rather than process.env.TZ so the assertion is
  // deterministic on any runner — and so it pins the same semantics the Android twin
  // asserts via displayZone(): the account decides the day, not the device.
  it("resolves the day in the account timezone, not UTC", () => {
    const iso = "2026-02-02T04:30:00Z"; // 1 Feb 2026, 23:30 in New York
    expect(iso.slice(0, 10)).toBe("2026-02-02"); // where the naive slice would file it

    setUserTimeZone("America/New_York");
    expect(episodeDay(ep(iso))).toBe("2026-02-01");

    setUserTimeZone("Europe/Berlin");
    expect(episodeDay(ep(iso))).toBe("2026-02-02");
  });
});

describe("EPISODE_KINDS", () => {
  it("offers the acute-illness kinds and keeps dose_change last", () => {
    const values = EPISODE_KINDS.map((k) => k.value);
    for (const v of [
      "flu",
      "cold",
      "covid",
      "fever",
      "sore_throat",
      "chest_infection",
      "stomach_bug",
      "food_poisoning",
      "uti",
      "sprain",
    ]) {
      expect(values).toContain(v);
    }
    expect(values[values.length - 1]).toBe("dose_change");
  });

  it("has no duplicate values", () => {
    const values = EPISODE_KINDS.map((k) => k.value);
    expect(new Set(values).size).toBe(values.length);
  });
});

describe("episodeKindLabel", () => {
  it("uses the curated label, and prettifies an unknown custom kind", () => {
    expect(episodeKindLabel("covid")).toBe("COVID-19");
    expect(episodeKindLabel("stomach_bug")).toBe("Stomach bug");
    expect(episodeKindLabel("cluster_headache")).toBe("Cluster headache");
  });
});

// TWIN: Android EpisodeCaptureWorkflowTest.kt, iOS EpisodeWindowTests.swift, the same instants.
describe("episodeWindow", () => {
  afterEach(() => setUserTimeZone(null));

  it("reads the typed time in the account zone and crosses midnight", () => {
    setUserTimeZone("Europe/Athens");
    expect(episodeWindow("2026-09-07", "23:30", 3)).toEqual({
      started: "2026-09-07T20:30:00.000Z", ended: "2026-09-07T23:30:00.000Z",
    });
    setUserTimeZone("America/New_York");
    expect(episodeWindow("2026-09-07", "08:30", 6.2)).toEqual({
      started: "2026-09-07T12:30:00.000Z", ended: "2026-09-07T18:42:00.000Z",
    });
  });

  it("adds a duration as elapsed time, and has no end without one", () => {
    // 01:30 happens twice that night: the first one is meant, and two hours stay two hours.
    expect(episodeWindow("2026-10-25", "01:30", 2, "Europe/London")).toEqual({
      started: "2026-10-25T00:30:00.000Z", ended: "2026-10-25T02:30:00.000Z",
    });
    expect(episodeWindow("2026-09-07", "09:15", null, "Europe/London").ended).toBeNull();
    expect(episodeWindow("2026-09-07", "09:15", 0, "Europe/London").ended).toBeNull();
  });

  it("keeps every minute of a typed duration", () => {
    // 8.2 * 60 and 4.1 * 60 fall just below a whole minute in floating point.
    for (const [hours, minutes] of [[8.2, 492], [4.1, 246]]) {
      const { started, ended } = episodeWindow("2026-06-22", "08:00", hours, "UTC");
      expect(Date.parse(ended!) - Date.parse(started)).toBe(minutes * 60_000);
    }
  });

  it("stamps a dose change at midday, or now when midday is still to come", () => {
    setUserTimeZone("Pacific/Auckland");
    const start = (now: string) => doseChangeStart("2026-12-07", new Date(now));
    expect(start("2026-12-20T00:00:00Z")).toBe("2026-12-06T23:00:00.000Z");
    expect(start("2026-12-06T20:30:00Z")).toBe("2026-12-06T20:30:00.000Z");
    expect(start("2026-12-07T01:00:00Z")).toBe("2026-12-06T23:00:00.000Z");
    setUserTimeZone("Pacific/Honolulu");
    expect(start("2026-12-20T00:00:00Z")).toBe("2026-12-07T22:00:00.000Z");
  });

  it("means noon in the account zone without a clock time", () => {
    expect(episodeWindow("2026-09-07", "", null, "Pacific/Auckland").started).toBe("2026-09-07T00:00:00.000Z");
    expect(episodeWindow("2026-09-07", "12:00", null, "Pacific/Honolulu").started).toBe("2026-09-07T22:00:00.000Z");
  });
});
