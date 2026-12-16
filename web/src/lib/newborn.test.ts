import { describe, expect, it } from "vitest";

import {
  feedGapLabel,
  minutesSinceLastFeed,
  newbornDaySummary,
  newbornEntryLine,
  newbornKindLabel,
  type NewbornLogItem,
} from "./newborn";

function entry(partial: Partial<NewbornLogItem>): NewbornLogItem {
  return {
    id: "x",
    member_id: "m",
    kind: "nursing",
    started_at: "2026-07-01T06:00:00Z",
    ended_at: null,
    side: null,
    volume_ml: null,
    diaper: null,
    notes: null,
    ...partial,
  };
}

describe("newbornDaySummary", () => {
  it("totals feeds, volumes, nursing minutes and nappies", () => {
    const s = newbornDaySummary([
      entry({ kind: "nursing", ended_at: "2026-07-01T06:25:00Z", side: "left" }),
      entry({ kind: "bottle", started_at: "2026-07-01T09:00:00Z", volume_ml: 90 }),
      entry({ kind: "bottle", started_at: "2026-07-01T12:00:00Z", volume_ml: 60.4 }),
      entry({ kind: "pump", started_at: "2026-07-01T13:00:00Z", volume_ml: 80 }),
      entry({ kind: "diaper", started_at: "2026-07-01T07:00:00Z", diaper: "wet" }),
      entry({ kind: "diaper", started_at: "2026-07-01T15:00:00Z", diaper: "both" }),
    ]);
    expect(s.feeds).toBe(3);
    expect(s.bottleMl).toBe(150);
    expect(s.pumpedMl).toBe(80);
    expect(s.nursingMinutes).toBe(25);
    expect(s.diapers).toBe(2);
  });

  it("ignores a running nursing timer's duration but counts it as a feed", () => {
    const s = newbornDaySummary([entry({ kind: "nursing", ended_at: null })]);
    expect(s.feeds).toBe(1);
    expect(s.nursingMinutes).toBe(0);
  });
});

describe("minutesSinceLastFeed", () => {
  const now = new Date("2026-07-01T12:00:00Z");
  it("anchors on the most recent feed START, skipping nappies/pumping", () => {
    const mins = minutesSinceLastFeed(
      [
        entry({ kind: "nursing", started_at: "2026-07-01T06:00:00Z" }),
        entry({ kind: "bottle", started_at: "2026-07-01T09:30:00Z" }),
        entry({ kind: "pump", started_at: "2026-07-01T11:00:00Z" }),
        entry({ kind: "diaper", started_at: "2026-07-01T11:30:00Z" }),
      ],
      now,
    );
    expect(mins).toBe(150);
  });
  it("returns null with no feeds", () => {
    expect(minutesSinceLastFeed([entry({ kind: "diaper" })], now)).toBeNull();
  });
  it("ignores future-dated feeds (clock skew)", () => {
    expect(
      minutesSinceLastFeed([entry({ kind: "bottle", started_at: "2026-07-01T13:00:00Z" })], now),
    ).toBeNull();
  });
});

describe("labels", () => {
  it("formats entry lines", () => {
    expect(
      newbornEntryLine(
        entry({ kind: "nursing", side: "left", ended_at: "2026-07-01T06:25:00Z" }),
      ),
    ).toBe("Nursing · Left · 25 m");
    expect(newbornEntryLine(entry({ kind: "bottle", volume_ml: 90 }))).toBe("Bottle · 90 ml");
    expect(newbornEntryLine(entry({ kind: "diaper", diaper: "wet" }))).toBe("Nappy · Wet");
    expect(newbornEntryLine(entry({ kind: "nursing" }))).toBe("Nursing · running");
  });
  it("falls back for unknown kinds and formats gaps", () => {
    expect(newbornKindLabel("solid_food")).toBe("Solid food");
    expect(feedGapLabel(45)).toBe("45 m ago");
    expect(feedGapLabel(135)).toBe("2 h 15 m ago");
    expect(feedGapLabel(120)).toBe("2 h ago");
  });
});
