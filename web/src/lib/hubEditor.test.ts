import { describe, expect, it } from "vitest";
import type { HubTile } from "@/lib/hubTypes";
import {
  DEFAULT_HUB_WINDOW,
  defaultWidth,
  draftProblem,
  draftToTile,
  hubPath,
  hubWindowKey,
  hubWindowToSel,
  isHubFavorite,
  legacyFavoriteRecordId,
  moveTile,
  moveTileTo,
  newTileId,
  parseHubWindowKey,
  removeTile,
  sameRef,
  savedHubRedirect,
  selToHubWindow,
  seriesAllowed,
  shareWindowDays,
  tileToDraft,
  toggleHubFavorite,
  virtualRecordId,
  type TileDraft,
} from "./hubEditor";

const REC = "0a0b0101-0000-4000-8000-000000000101";
const weight = { domain: "measurement" as const, key: "weight", field: "value" };
const glucose = { domain: "measurement" as const, key: "blood_glucose", field: "value" };

/** A tile exactly as HubOut serialises it (every field of its kind present). */
const serverStat = {
  id: "t1",
  kind: "stat",
  width: "quarter",
  height: "short",
  title: "Weight",
  window: null,
  ref: weight,
  stat: "latest",
  compare: "previous_period",
} as unknown as HubTile;

describe("draftToTile / tileToDraft", () => {
  it("round-trips a server tile unchanged", () => {
    expect(draftToTile(tileToDraft(serverStat))).toEqual(serverStat);
  });

  it("drops fields that belong to another kind (the server 422s them)", () => {
    const d: TileDraft = { id: "t1", kind: "stat", ref: weight, x: glucose, series: [], text: "stray" };
    const tile = draftToTile(d) as unknown as Record<string, unknown>;
    expect(Object.keys(tile).sort()).toEqual(
      ["compare", "height", "id", "kind", "ref", "stat", "title", "width", "window"].sort(),
    );
    expect(tile.stat).toBe("latest");
  });

  it("never sends the editor-only title flag, and blanks an empty title", () => {
    const tile = draftToTile({ id: "n", kind: "note", text: "hi", title: "  ", _titleTouched: true });
    expect(tile).toEqual({
      id: "n",
      kind: "note",
      width: "half",
      height: "short",
      title: null,
      window: null,
      text: "hi",
    });
  });

  it("defaults compare's stat to mean, not latest", () => {
    const tile = draftToTile({ id: "c", kind: "compare", refs: [weight] }) as unknown as Record<string, unknown>;
    expect(tile.stat).toBe("mean");
    expect(tile.mode).toBe("previous_period");
  });
});

describe("draftProblem", () => {
  it("accepts a complete draft", () => {
    expect(draftProblem({ id: "t1", kind: "stat", ref: weight })).toBeNull();
  });

  it("names what is missing", () => {
    expect(draftProblem({ id: "t1", kind: "stat" })).toBe("Choose a series.");
    expect(draftProblem({ id: "t1", kind: "chart", ref: { domain: "sleep", key: "night" } })).toBe(
      "A chart shows a measurement series.",
    );
    expect(draftProblem({ id: "t1", kind: "note", text: "x".repeat(2001) })).toBe(
      "Keep notes under 2000 characters.",
    );
    expect(draftProblem({ id: "t1", kind: "overlay", series: [] })).toBe("Add at least one series.");
    expect(draftProblem({ id: "t1", kind: "compare", refs: [weight], mode: "custom" })).toBe(
      "Choose both periods.",
    );
    expect(
      draftProblem({
        id: "t1",
        kind: "compare",
        refs: [weight],
        mode: "custom",
        a: { preset: null, start: "2026-01-01", end: null },
        b: { preset: null, start: "2026-02-01", end: "2026-02-28" },
      }),
    ).toBe("Choose both periods.");
    expect(draftProblem({ id: "t1", kind: "appointments", days_ahead: 120 })).toBe(
      "Look ahead between 1 and 90 days.",
    );
  });

  it("refuses x = y even when one side leaves the field implicit", () => {
    expect(
      draftProblem({ id: "t1", kind: "correlation", x: { domain: "measurement", key: "weight" }, y: weight }),
    ).toBe("Choose two different series.");
  });
});

describe("sameRef / seriesAllowed", () => {
  it("treats the domain's implicit field as equal to the explicit one", () => {
    expect(sameRef({ domain: "measurement", key: "weight" }, weight)).toBe(true);
    expect(sameRef(weight, { ...weight, field: "value2" })).toBe(false);
  });

  it("greys out impossible combinations", () => {
    const sleep = { ref: { domain: "sleep" as const, key: "night", field: "duration" } };
    expect(seriesAllowed("chart", undefined, sleep)).toBe(false);
    expect(seriesAllowed("stat", "in_range_pct", sleep)).toBe(false);
    expect(seriesAllowed("stat", "mean", sleep)).toBe(true);
    expect(seriesAllowed("chart", undefined, { ref: weight })).toBe(true);
  });
});

describe("tile ids and ordering", () => {
  it("mints the smallest unused id", () => {
    expect(newTileId([])).toBe("t1");
    expect(newTileId(["t1", "t2", "t4"])).toBe("t3");
  });

  it("moves, drops and removes", () => {
    const tiles = [{ id: "a" }, { id: "b" }, { id: "c" }];
    expect(moveTile(tiles, "c", -1).map((t) => t.id)).toEqual(["a", "c", "b"]);
    expect(moveTile(tiles, "a", -1).map((t) => t.id)).toEqual(["a", "b", "c"]);
    expect(moveTileTo(tiles, "c", "a").map((t) => t.id)).toEqual(["c", "a", "b"]);
    expect(moveTileTo(tiles, "a", "c").map((t) => t.id)).toEqual(["b", "c", "a"]);
    expect(removeTile(tiles, "b").map((t) => t.id)).toEqual(["a", "c"]);
  });

  it("gives analysis and glucose tiles the full width", () => {
    expect(defaultWidth("overlay")).toBe("full");
    expect(defaultWidth("stat")).toBe("quarter");
    expect(defaultWidth("mood")).toBe("half");
  });
});

describe("windows", () => {
  it("normalises a backwards custom range", () => {
    expect(selToHubWindow({ preset: "custom", start: "2026-03-01", end: "2026-01-01" })).toEqual({
      preset: null,
      start: "2026-01-01",
      end: "2026-03-01",
    });
  });

  it("maps presets both ways and falls back to 90 days", () => {
    expect(selToHubWindow({ preset: "30d" })).toEqual({ preset: "30d", start: null, end: null });
    expect(selToHubWindow({ preset: "custom" })).toEqual(DEFAULT_HUB_WINDOW);
    expect(hubWindowToSel({ preset: "1y", start: null, end: null })).toEqual({ preset: "1y" });
    expect(hubWindowToSel({ preset: null, start: "2026-01-01", end: "2026-02-01" })).toEqual({
      preset: "custom",
      start: "2026-01-01",
      end: "2026-02-01",
    });
  });

  it("keys and parses windows for print links", () => {
    expect(hubWindowKey({ preset: "90d", start: null, end: null })).toBe("90d");
    expect(hubWindowKey({ preset: null, start: "2026-01-01", end: "2026-02-01" })).toBe("2026-01-01..2026-02-01");
    expect(parseHubWindowKey("2026-01-01..2026-02-01")).toEqual({
      preset: null,
      start: "2026-01-01",
      end: "2026-02-01",
    });
    expect(parseHubWindowKey("all")).toEqual({ preset: "all", start: null, end: null });
    expect(parseHubWindowKey("weight")).toBeNull();
  });

  it("sends window_days only when the view differs from the hub's saved window (null = saved)", () => {
    const saved90 = { preset: "90d", start: null, end: null } as const;
    const savedAll = { preset: "all", start: null, end: null } as const;
    // The saved window itself — including All or a custom range — is null: the server uses it exactly.
    expect(shareWindowDays(saved90, saved90)).toBeNull();
    expect(shareWindowDays(savedAll, savedAll)).toBeNull();
    expect(shareWindowDays({ preset: "30d", start: null, end: null }, saved90)).toBe(30);
    // "All" on a hub saved at 90D can't be expressed in days: it falls back to the saved window.
    expect(shareWindowDays(savedAll, saved90)).toBeNull();
    // A custom range is sent as its length, clamped to the report link's 7–365.
    expect(shareWindowDays({ preset: null, start: "2026-01-01", end: "2026-01-03" }, saved90)).toBe(7);
    expect(shareWindowDays({ preset: null, start: "2024-01-01", end: "2026-01-01" }, saved90)).toBe(365);
  });
});

describe("hub ids, links and favourites", () => {
  const virtual = `r:${REC}:0`;

  it("encodes a virtual id so its colons survive a URL", () => {
    expect(hubPath(virtual)).toBe(`/hubs/r%3A${REC}%3A0`);
    expect(decodeURIComponent(hubPath(virtual).slice("/hubs/".length))).toBe(virtual);
  });

  it("reads the record behind a virtual id", () => {
    expect(virtualRecordId(virtual)).toBe(REC);
    expect(virtualRecordId(`r:${REC}:2`)).toBe(REC);
    expect(virtualRecordId("3f2c8a1e-0000-4000-8000-000000000001")).toBeNull();
    expect(legacyFavoriteRecordId(virtual)).toBe(REC);
    expect(legacyFavoriteRecordId(`r:${REC}:1`)).toBeNull();
  });

  it("honours a legacy record-id star and clears both on toggle", () => {
    expect(isHubFavorite([REC], virtual)).toBe(true);
    expect(toggleHubFavorite([REC, "x"], virtual)).toEqual(["x"]);
    expect(toggleHubFavorite(["x"], virtual)).toEqual(["x", virtual]);
  });

  it("clears every resolved alias of a customised hub in either direction", () => {
    const saved = "8d0f5c2a-1111-4000-8000-000000000001";
    const ids = [REC, virtual, saved, "other"];
    expect(isHubFavorite([REC, virtual], saved, [REC, virtual])).toBe(true);
    expect(toggleHubFavorite(ids, saved, [REC, virtual])).toEqual(["other"]);
    expect(toggleHubFavorite(ids, virtual, [REC, saved])).toEqual(["other"]);
  });

  it("sends the page to the new id after a virtual hub's first save", () => {
    expect(savedHubRedirect(virtual, "8d0f5c2a-1111-4000-8000-000000000001")).toBe(
      "/hubs/8d0f5c2a-1111-4000-8000-000000000001",
    );
    expect(savedHubRedirect("abc", "abc")).toBeNull();
  });
});
