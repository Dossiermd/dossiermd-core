import { beforeEach, describe, expect, it, vi } from "vitest";
import { getRegimenOverlay, setRegimenOverlay } from "./prefs";

describe("regimen overlay preference", () => {
  beforeEach(() => localStorage.clear());

  it("round-trips a per-scope selection of opaque ids", () => {
    setRegimenOverlay("measurements:mem1:blood_pressure", ["sup:a", "sup:b"]);
    expect(getRegimenOverlay("measurements:mem1:blood_pressure")).toEqual(["sup:a", "sup:b"]);
  });

  it("keeps scopes independent, so BP remembers BP meds and glucose remembers insulin", () => {
    setRegimenOverlay("measurements:mem1:blood_pressure", ["sup:a"]);
    expect(getRegimenOverlay("measurements:mem1:blood_glucose")).toBeNull();
  });

  it("distinguishes 'off' (null) from 'on with every lane' (empty array)", () => {
    // The caller relies on this difference: [] is stored when the toggle is switched on
    // before the lane queries resolve, so it means "all", not "none".
    expect(getRegimenOverlay("s")).toBeNull();
    setRegimenOverlay("s", []);
    expect(getRegimenOverlay("s")).toEqual([]);
  });

  it("clears with null", () => {
    setRegimenOverlay("s", ["sup:a"]);
    setRegimenOverlay("s", null);
    expect(getRegimenOverlay("s")).toBeNull();
  });

  it("survives a throwing localStorage (private mode, blocked site data)", () => {
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => getRegimenOverlay("s")).not.toThrow();
    expect(getRegimenOverlay("s")).toBeNull();
    spy.mockRestore();
  });

  it("does not throw when writing is blocked", () => {
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => setRegimenOverlay("s", ["sup:a"])).not.toThrow();
    spy.mockRestore();
  });

  it("survives corrupt stored JSON", () => {
    localStorage.setItem("mm-regimen-overlay:s", "{not json");
    expect(getRegimenOverlay("s")).toBeNull();
  });

  it("ignores non-string entries rather than trusting stored data", () => {
    localStorage.setItem("mm-regimen-overlay:s", JSON.stringify(["sup:a", 3, null]));
    expect(getRegimenOverlay("s")).toEqual(["sup:a"]);
  });
});
