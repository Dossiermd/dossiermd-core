import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  SUPPLY_COPY,
  SUPPLY_UNITS,
  defaultSupplyUnit,
  formatQuantity,
  removeStockEventLabel,
  runningLow,
  runningLowRowLabel,
  stockDialogDescription,
  stockEventLine,
  stockQuantityError,
  supplyAlertTitle,
  supplyFormError,
  supplyHistoryCaption,
  supplyLine,
  supplyOsTitle,
  unitLabel,
  warnDaysLabel,
} from "./supply";

// Twin: Android ui/Supply.kt ↔ iOS UI/Supply.swift — all three read this ONE fixture.
const parsed = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/medication_supply_v1.json"), "utf8")) as {
  unit_order: string[];
  units: Record<string, [string, string]>;
  default_unit_for_form: [string | null, string][];
  format_quantity: [number, string][];
  unit_label: [string, number, string][];
  copy: Record<string, string>;
  supply_line: { supply: Parameters<typeof supplyLine>[0]; enough_until: string | null; expected: string }[];
  history_caption: { last_refill: string | null; counted: string | null; expected: string | null }[];
  event_line: { kind: Parameters<typeof stockEventLine>[0]; quantity: number; unit: string; expected: string }[];
  remove_event_label: { kind: "refill" | "count"; quantity: number; unit: string; date: string; expected: string }[];
  stock_dialog_description: { name: string; unit: string; expected: string }[];
  running_low_row: { name: string; supply: Parameters<typeof supplyLine>[0]; expected: string }[];
  alert_title: { kind: "supply_low" | "supply_out"; name: string | null; expected: string }[];
  warn_days_label: { n: number; expected: string }[];
  form_error: { fields: Parameters<typeof supplyFormError>[0]; require_on_hand: boolean; expected: string | null }[];
  stock_quantity_error: { kind: "refill" | "count"; raw: string; expected: string | null }[];
  running_low_order: {
    items: { id: string; status: string | null; days_left: number | null; on_hand: number | null }[];
    expected: string[];
  }[];
};

// Every table read goes through this proxy so the last test can prove none was skipped.
const consumed = new Set<string>();
const fixture = new Proxy(parsed, {
  get(target, key, receiver) {
    if (typeof key === "string") consumed.add(key);
    return Reflect.get(target, key, receiver);
  },
}) as typeof parsed;

describe("medication supply copy twin", () => {
  it("SUPPLY_COPY equals the fixture copy key for key", () => {
    expect(SUPPLY_COPY).toEqual(fixture.copy);
  });

  it("SUPPLY_UNITS is the fixture's unit order", () => {
    expect([...SUPPLY_UNITS]).toEqual(fixture.unit_order);
  });

  it("every unit's labels match the fixture", () => {
    for (const [unit, [one, many]] of Object.entries(fixture.units)) {
      expect(unitLabel(unit, 1)).toBe(one);
      expect(unitLabel(unit, 2)).toBe(many);
    }
  });

  it.each(fixture.default_unit_for_form)("defaultSupplyUnit(%j) is %s", (form, unit) => {
    expect(defaultSupplyUnit(form)).toBe(unit);
  });

  it.each(fixture.format_quantity)("formatQuantity(%s) is %s", (x, expected) => {
    expect(formatQuantity(x)).toBe(expected);
  });

  it.each(fixture.unit_label)("unitLabel(%s, %s) is %s", (unit, qty, expected) => {
    expect(unitLabel(unit, qty)).toBe(expected);
  });

  it.each(["constructor", "toString", "__proto__"])("an inherited property name %j is an unknown unit", (unit) => {
    expect(unitLabel(unit, 2)).toBe("doses");
  });

  it("supplyLine matches every fixture vector", () => {
    for (const v of fixture.supply_line) expect(supplyLine(v.supply, v.enough_until)).toBe(v.expected);
  });

  it("an out supply never carries a date, even when the server sent one", () => {
    const out = { status: "out", on_hand: 0, unit: "tablet", as_needed: false, days_left: 3, beyond_horizon: false } as const;
    expect(supplyLine(out, "Mon 17 Nov")).toBe("Out of supply · refill or update the count");
  });

  it("supplyHistoryCaption matches every fixture vector", () => {
    for (const v of fixture.history_caption) expect(supplyHistoryCaption(v.last_refill, v.counted)).toBe(v.expected);
  });

  it("stockEventLine matches every fixture vector", () => {
    for (const v of fixture.event_line) expect(stockEventLine(v.kind, v.quantity, v.unit)).toBe(v.expected);
  });

  it("removeStockEventLabel matches every fixture vector", () => {
    for (const v of fixture.remove_event_label) {
      expect(removeStockEventLabel(v.kind, v.quantity, v.unit, v.date)).toBe(v.expected);
    }
  });

  it("stockDialogDescription matches every fixture vector", () => {
    for (const v of fixture.stock_dialog_description) expect(stockDialogDescription(v.name, v.unit)).toBe(v.expected);
  });

  it("runningLowRowLabel matches every fixture vector", () => {
    for (const v of fixture.running_low_row) expect(runningLowRowLabel(v.name, v.supply)).toBe(v.expected);
  });

  it("supplyAlertTitle matches every fixture vector", () => {
    for (const v of fixture.alert_title) expect(supplyAlertTitle(v.kind, v.name)).toBe(v.expected);
  });

  it("supplyOsTitle names no item and no date", () => {
    expect(supplyOsTitle("supply_low")).toBe(fixture.copy.os_title_low);
    expect(supplyOsTitle("supply_out")).toBe(fixture.copy.os_title_out);
  });

  it("warnDaysLabel matches every fixture vector", () => {
    for (const v of fixture.warn_days_label) expect(warnDaysLabel(v.n)).toBe(v.expected);
  });

  it("supplyFormError matches every fixture vector", () => {
    for (const v of fixture.form_error) expect(supplyFormError(v.fields, v.require_on_hand)).toBe(v.expected);
  });

  it("stockQuantityError matches every fixture vector", () => {
    for (const v of fixture.stock_quantity_error) expect(stockQuantityError(v.kind, v.raw)).toBe(v.expected);
  });

  it("runningLow orders out first, then days left, then on hand, then id", () => {
    for (const v of fixture.running_low_order) {
      const items = v.items.map((i) => ({
        id: i.id,
        supply: i.status === null ? null : { status: i.status, days_left: i.days_left, on_hand: i.on_hand },
      }));
      expect(runningLow(items).map((i) => i.id)).toEqual(v.expected);
    }
  });

  it("runningLow breaks a full tie by id and does not mutate its input", () => {
    const items = [
      { id: "b", supply: { status: "low", days_left: 2, on_hand: 4 } },
      { id: "a", supply: { status: "low", days_left: 2, on_hand: 4 } },
    ];
    const copy = structuredClone(items);
    expect(runningLow(items).map((i) => i.id)).toEqual(["a", "b"]);
    expect(items).toEqual(copy);
  });

  // Keep LAST: a table added to the fixture later must be read by a test above, not skipped silently.
  it("consumes every fixture table", () => {
    const tables = Object.keys(parsed).filter((k) => k !== "version" && k !== "about");
    expect(tables.filter((k) => !consumed.has(k))).toEqual([]);
  });
});
