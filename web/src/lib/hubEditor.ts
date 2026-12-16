/**
 * Hub editor, window and navigation helpers — web-only and PURE (the offline viewer imports
 * `hubPath`). Not a twin: Android/iOS keep their own editor state. What IS shared is the wire
 * rule enforced here. A tile carries ONLY its own kind's fields (the server's per-kind
 * `extra="forbid"` 422s a stray one), so every tile leaving the editor goes through
 * `draftToTile`.
 */
import type { HubSeries, HubTile, HubWindow, SeriesRef, TileKind } from "@/lib/hubTypes";
import { HubCopy, type TileWidth } from "@/lib/hubs";
import type { TimeRangeSel } from "@/lib/timeRange";

export type TileHeight = "short" | "tall";
export type StatKind = "latest" | "mean" | "min" | "max" | "count" | "in_range_pct";
export type CompareStat = Exclude<StatKind, "latest">;
export type MarkerKind = "episodes" | "regimen_changes" | "annotations";
export type WindowPresetKey = "7d" | "14d" | "30d" | "90d" | "1y" | "all";
export type SeriesDomain = SeriesRef["domain"];

/** Mirrors web/src/lib/timeRange.ts TIME_RANGE_PRESETS and app/schemas/hubs.py WINDOW_PRESET_DAYS. */
export const HUB_WINDOW_PRESETS: { key: WindowPresetKey; days: number | null }[] = [
  { key: "7d", days: 7 },
  { key: "14d", days: 14 },
  { key: "30d", days: 30 },
  { key: "90d", days: 90 },
  { key: "1y", days: 365 },
  { key: "all", days: null },
];

export const DEFAULT_HUB_WINDOW: HubWindow = { preset: "90d", start: null, end: null };

/** Stat kind → its T6 label (the strings live in `HubCopy`). */
export const STAT_LABELS: Record<StatKind, string> = {
  latest: HubCopy.statLatest,
  mean: HubCopy.statAverage,
  min: HubCopy.statLowest,
  max: HubCopy.statHighest,
  count: HubCopy.statCount,
  in_range_pct: HubCopy.statInRange,
};

/** One flat editing shape for every kind — like the mobile DTO. Only `draftToTile` turns it
 *  into a wire tile. `_titleTouched` is editor state (never sent). */
export interface TileDraft {
  id: string;
  kind: TileKind;
  width?: TileWidth;
  height?: TileHeight;
  title?: string | null;
  window?: HubWindow | null;
  ref?: SeriesRef | null;
  stat?: StatKind;
  compare?: "none" | "previous_period";
  regimen?: boolean;
  annotations?: boolean;
  supplement_ids?: string[];
  item_kind?: "supplement" | "medication" | null;
  analyte?: string;
  days_ahead?: number;
  text?: string;
  series?: { ref: SeriesRef; axis: "left" | "right" }[];
  markers?: MarkerKind[];
  x?: SeriesRef | null;
  y?: SeriesRef | null;
  lag_days?: 0 | 1;
  refs?: SeriesRef[];
  mode?: "previous_period" | "custom" | "regimen_change";
  a?: HubWindow | null;
  b?: HubWindow | null;
  supplement_id?: string | null;
  edge?: "start" | "stop" | null;
  days?: number | null;
  pack?: string;
  kinds?: string[];
  questionnaire_key?: string;
  keys?: string[];
  _titleTouched?: boolean;
}

/** The kind-specific fields each tile kind may carry (app/schemas/hubs.py `<Kind>TileConfig`). */
export const KIND_FIELDS: Record<TileKind, readonly (keyof TileDraft)[]> = {
  stat: ["ref", "stat", "compare"],
  chart: ["ref", "regimen", "annotations"],
  adherence: ["supplement_ids", "item_kind"],
  lab_trend: ["analyte"],
  sleep: [],
  mood: [],
  appointments: ["days_ahead"],
  note: ["text"],
  overlay: ["series", "markers"],
  correlation: ["x", "y", "lag_days"],
  compare: ["refs", "stat", "mode", "a", "b", "supplement_id", "edge", "days"],
  glucose: [],
  insulin: [],
  carbs: [],
  triggers: ["pack"],
  stand_test: [],
  episodes: ["kinds"],
  assessment: ["questionnaire_key"],
  documents: [],
  screening: ["keys"],
  medications: ["supplement_ids"],
};

const COMMON_FIELDS = ["width", "height", "title", "window"] as const;

/** Server defaults (app/schemas/hubs.py); `undefined` = required, no default. */
function defaultFor(kind: TileKind, field: keyof TileDraft): unknown {
  switch (field) {
    case "width":
      return "half";
    case "height":
      return "short";
    case "title":
    case "window":
    case "item_kind":
    case "a":
    case "b":
    case "supplement_id":
    case "edge":
    case "days":
      return null;
    case "stat":
      return kind === "compare" ? "mean" : "latest";
    case "compare":
      return "none";
    case "regimen":
      return false;
    case "annotations":
      return true;
    case "supplement_ids":
    case "markers":
    case "kinds":
    case "keys":
      return [];
    case "days_ahead":
      return 30;
    case "text":
      return "";
    case "lag_days":
      return 0;
    case "mode":
      return "previous_period";
    default:
      return undefined;
  }
}

/** The wire tile: id + kind + common fields + exactly this kind's fields, defaults filled. */
export function draftToTile(d: TileDraft): HubTile {
  const out: Record<string, unknown> = { id: d.id, kind: d.kind };
  for (const field of [...COMMON_FIELDS, ...KIND_FIELDS[d.kind]]) {
    const given = d[field];
    const value = given === undefined ? defaultFor(d.kind, field) : given;
    if (value === undefined) continue;
    out[field] = field === "title" && typeof value === "string" ? value.trim() || null : value;
  }
  return out as HubTile;
}

/** A wire tile as an editable draft. The double cast is deliberate: the generated tile union
 *  and the flat draft describe the same object from two sides. A tile that arrives with a
 *  title counts as titled by hand, so picking a new series never overwrites it. */
export function tileToDraft(tile: HubTile): TileDraft {
  return { ...(tile as unknown as TileDraft), _titleTouched: !!tile.title };
}

/** Each domain's implicit field (app/schemas/hubs.py DOMAIN_FIELDS[domain][0]). */
export const DOMAIN_DEFAULT_FIELD: Record<SeriesDomain, string | null> = {
  measurement: "value",
  lab: null,
  supplement: "intakes",
  dose: "amount",
  sleep: "duration",
  mood: "mood",
  nutrition: null,
  exercise: "active_minutes",
  episode: "count",
  checkin: null,
  assessment: "score",
};

export function refKey(ref: SeriesRef): string {
  return `${ref.domain}|${ref.key}|${ref.field ?? DOMAIN_DEFAULT_FIELD[ref.domain] ?? ""}`;
}

export function sameRef(a: SeriesRef | null | undefined, b: SeriesRef | null | undefined): boolean {
  return !!a && !!b && refKey(a) === refKey(b);
}

/** Whether a series makes sense for this tile — the picker greys the rest out. */
export function seriesAllowed(
  kind: TileKind,
  stat: StatKind | undefined,
  s: Pick<HubSeries, "ref">,
): boolean {
  if (kind === "chart") return s.ref.domain === "measurement";
  if ((kind === "stat" || kind === "compare") && stat === "in_range_pct") return s.ref.domain === "measurement";
  return true;
}

/** The first problem that would make the server refuse this tile, in the words the form shows. */
export function draftProblem(d: TileDraft): string | null {
  if ((d.title ?? "").length > 120) return "Keep the title under 120 characters.";
  switch (d.kind) {
    case "stat":
      if (!d.ref) return "Choose a series.";
      if (d.stat === "in_range_pct" && d.ref.domain !== "measurement") {
        return "In-range share needs a measurement series.";
      }
      return null;
    case "chart":
      if (!d.ref) return "Choose a series.";
      return d.ref.domain === "measurement" ? null : "A chart shows a measurement series.";
    case "lab_trend":
      return d.analyte ? null : "Choose a lab test.";
    case "appointments": {
      const days = d.days_ahead ?? 30;
      return days >= 1 && days <= 90 ? null : "Look ahead between 1 and 90 days.";
    }
    case "note":
      if ((d.text ?? "").length > 2000) return "Keep notes under 2000 characters.";
      return (d.text ?? "").trim() ? null : "Write the note.";
    case "overlay": {
      const n = d.series?.length ?? 0;
      if (n === 0) return "Add at least one series.";
      return n > 4 ? "An overlay holds up to 4 series." : null;
    }
    case "correlation":
      if (!d.x || !d.y) return "Choose both series.";
      return sameRef(d.x, d.y) ? "Choose two different series." : null;
    case "compare": {
      const n = d.refs?.length ?? 0;
      if (n === 0) return "Add at least one series.";
      if (n > 4) return "Compare up to 4 series.";
      // The form stores half-typed ranges as {start|null, end|null}; both ends of both are needed.
      if (d.mode === "custom" && (!d.a?.start || !d.a.end || !d.b?.start || !d.b.end)) return "Choose both periods.";
      if (d.mode === "regimen_change") {
        if (!d.supplement_id || !d.edge || d.days == null) {
          return "Choose the medication, whether it started or stopped, and how many days.";
        }
        if (d.days < 7 || d.days > 365) return "Compare between 7 and 365 days each side.";
      }
      return null;
    }
    case "triggers":
      return d.pack ? null : "Choose a condition pack.";
    case "assessment":
      return d.questionnaire_key ? null : "Choose a questionnaire.";
    default:
      return null;
  }
}

/** A new tile's starting width: numbers are small, analysis and glucose need the room. */
export function defaultWidth(kind: TileKind): TileWidth {
  if (kind === "stat") return "quarter";
  if (kind === "overlay" || kind === "correlation" || kind === "compare" || kind === "glucose" || kind === "triggers") {
    return "full";
  }
  return "half";
}

export function newTileId(existing: readonly string[]): string {
  const taken = new Set(existing);
  for (let n = 1; ; n++) if (!taken.has(`t${n}`)) return `t${n}`;
}

export function moveTile<T extends { id: string }>(tiles: T[], id: string, delta: -1 | 1): T[] {
  const from = tiles.findIndex((t) => t.id === id);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= tiles.length) return tiles;
  const next = [...tiles];
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}

/** Drag-and-drop: `fromId` takes `toId`'s slot. */
export function moveTileTo<T extends { id: string }>(tiles: T[], fromId: string, toId: string): T[] {
  const from = tiles.findIndex((t) => t.id === fromId);
  const to = tiles.findIndex((t) => t.id === toId);
  if (from < 0 || to < 0 || from === to) return tiles;
  const next = [...tiles];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

export function removeTile<T extends { id: string }>(tiles: T[], id: string): T[] {
  return tiles.filter((t) => t.id !== id);
}

const WIDTH_LABEL: Record<TileWidth, string> = {
  quarter: HubCopy.quarterWidth,
  half: HubCopy.halfWidth,
  full: HubCopy.fullWidth,
};
const HEIGHT_LABEL: Record<TileHeight, string> = { short: HubCopy.short, tall: HubCopy.tall };

/** Every width × height, labelled from the T6 strings ("Quarter width · Short"). */
export const SIZE_OPTIONS: { width: TileWidth; height: TileHeight; label: string }[] = (
  ["quarter", "half", "full"] as const
).flatMap((width) =>
  (["short", "tall"] as const).map((height) => ({
    width,
    height,
    label: `${WIDTH_LABEL[width]} · ${HEIGHT_LABEL[height]}`,
  })),
);

export function sizeKey(w: TileWidth, h: TileHeight): string {
  return `${w}:${h}`;
}

// --- windows --------------------------------------------------------------------------------

function isPreset(key: string): key is WindowPresetKey {
  return HUB_WINDOW_PRESETS.some((p) => p.key === key);
}

/** The shared TimeRangeChips selection as a wire window. A backwards custom range is flipped
 *  (the server 422s start > end); an incomplete custom one falls back to 90 days. */
export function selToHubWindow(sel: TimeRangeSel): HubWindow {
  if (sel.preset === "custom") {
    if (!sel.start || !sel.end) return DEFAULT_HUB_WINDOW;
    const [start, end] = sel.start <= sel.end ? [sel.start, sel.end] : [sel.end, sel.start];
    return { preset: null, start, end };
  }
  return isPreset(sel.preset) ? { preset: sel.preset, start: null, end: null } : DEFAULT_HUB_WINDOW;
}

export function hubWindowToSel(w: HubWindow | null | undefined): TimeRangeSel {
  if (w?.preset) return { preset: w.preset };
  if (w?.start && w.end) return { preset: "custom", start: w.start, end: w.end };
  return { preset: "90d" };
}

/** Stable text form of a window — query keys and the print link's `?window=`. */
export function hubWindowKey(w: HubWindow): string {
  return w.preset ?? `${w.start}..${w.end}`;
}

export function parseHubWindowKey(key: string | null | undefined): HubWindow | null {
  if (!key) return null;
  if (isPreset(key)) return { preset: key, start: null, end: null };
  const m = /^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/.exec(key);
  return m ? selToHubWindow({ preset: "custom", start: m[1], end: m[2] }) : null;
}

/** `window_days` for a hub link (`null` = the hub's SAVED window, All included;
 *  otherwise 7–365 trailing days). The saved window is always sent as null so the server uses
 *  it exactly. A custom range is sent as its LENGTH — a link carries no fixed dates — and "All"
 *  on a hub saved at another window can't be said in days, so it falls back to the saved one
 *  (the share dialog says which window the link will show). */
export function shareWindowDays(w: HubWindow, saved: HubWindow): number | null {
  if (hubWindowKey(w) === hubWindowKey(saved)) return null;
  if (w.preset) return HUB_WINDOW_PRESETS.find((p) => p.key === w.preset)?.days ?? null;
  if (!w.start || !w.end) return null;
  const days =
    Math.round((Date.parse(`${w.end}T12:00:00Z`) - Date.parse(`${w.start}T12:00:00Z`)) / 86_400_000) + 1;
  return Math.min(365, Math.max(7, days));
}

// --- ids, links, favourites -----------------------------------------------------------------

const VIRTUAL_ID = /^r:([0-9a-fA-F-]{36}):(\d+)$/;

/** The condition record behind a virtual (never-customised template) hub id. */
export function virtualRecordId(hubId: string): string | null {
  return VIRTUAL_ID.exec(hubId)?.[1] ?? null;
}

/** A pre-hubs favourite stored the RECORD id; it resolves to that record's FIRST hub. */
export function legacyFavoriteRecordId(hubId: string): string | null {
  const m = VIRTUAL_ID.exec(hubId);
  return m && m[2] === "0" ? m[1] : null;
}

export function isHubFavorite(favs: readonly string[], hubId: string, aliases: readonly string[] = []): boolean {
  const legacy = legacyFavoriteRecordId(hubId);
  return favs.includes(hubId) || (legacy != null && favs.includes(legacy)) || favs.some((id) => aliases.includes(id));
}

/** Twin: Android/iOS HubShortcuts toggledFavoriteHubs — clear every resolved alias together. */
export function toggleHubFavorite(favs: readonly string[], hubId: string, aliases: readonly string[] = []): string[] {
  if (!isHubFavorite(favs, hubId, aliases)) return [...new Set([...favs, hubId])].slice(0, 50);
  const legacy = legacyFavoriteRecordId(hubId);
  return [...new Set(favs.filter((id) => id !== hubId && id !== legacy && !aliases.includes(id)))].slice(0, 50);
}

/** The ONE way to link to a hub: a virtual id carries colons. */
export function hubPath(hubId: string): string {
  return `/hubs/${encodeURIComponent(hubId)}`;
}

/** Saving a virtual hub creates a row with a NEW id; the page must move to it. */
export function savedHubRedirect(currentId: string, savedId: string): string | null {
  return savedId !== currentId ? hubPath(savedId) : null;
}
