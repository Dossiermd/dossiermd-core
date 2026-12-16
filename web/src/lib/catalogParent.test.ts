import { describe, expect, it } from "vitest";
import { nextCatalogParentKey } from "./catalogParent";

// TWIN: Android
// CatalogParentKeyTest / iOS CreateSubmitStoreTests testCatalogParentKeyIsReusedOnlyForAnIdenticalBody
// — same vectors.
describe("nextCatalogParentKey", () => {
  const body = { kind: "medication", name: "Fictional medicine", default_dose: 10, default_unit: "mg" };
  let n = 0;
  const mint = () => `minted-${++n}`;

  it("mints a key for the first save", () => {
    expect(nextCatalogParentKey(null, body, null, mint)).toMatch(/^minted-/);
  });
  it("reuses the parked key for a byte-identical body (a retry or Start new of the same item)", () => {
    expect(nextCatalogParentKey({ key: "parent-1", body: { ...body } }, body, null, mint)).toBe("parent-1");
  });
  it("mints a new key for an edited body, so the edit is never replaced by the old item", () => {
    expect(nextCatalogParentKey({ key: "parent-1", body }, { ...body, name: "Edited medicine" }, null, mint)).not.toBe("parent-1");
    expect(nextCatalogParentKey({ key: "parent-1", body }, { ...body, default_dose: 8 }, null, mint)).not.toBe("parent-1");
  });
  it("mints a new key after a definitive refusal, even for the same body", () => {
    expect(nextCatalogParentKey({ key: "parent-1", body, refused: true }, body, null, mint)).not.toBe("parent-1");
  });
  it("keeps a confirmed parent for the SAME entry attempt, even for an edited body (no second row)", () => {
    const confirmed = { key: "parent-1", body, confirmedId: "item-1", entryKey: "entry-1" };
    expect(nextCatalogParentKey(confirmed, { ...body, name: "Edited medicine" }, "entry-1", mint)).toBe("parent-1");
  });
  it("gives a confirmed parent a new key for a new entry (Start new, another item)", () => {
    const confirmed = { key: "parent-1", body, confirmedId: "item-1", entryKey: "entry-1" };
    expect(nextCatalogParentKey(confirmed, body, "entry-2", mint)).not.toBe("parent-1");
    expect(nextCatalogParentKey(confirmed, body, null, mint)).not.toBe("parent-1");
  });
  it("lets a refusal win over a confirmation", () => {
    const refused = { key: "parent-1", body, confirmedId: "item-1", entryKey: "entry-1", refused: true };
    expect(nextCatalogParentKey(refused, body, "entry-1", mint)).not.toBe("parent-1");
  });
  it("compares bodies key-sorted: reordered nutrient keys are the same body", () => {
    const food = { name: "Fictional oats", nutrients: { calories: 100, protein_g: 4, carbs_g: 17 } };
    const reordered = { nutrients: { carbs_g: 17, calories: 100, protein_g: 4 }, name: "Fictional oats" };
    expect(nextCatalogParentKey({ key: "parent-1", body: food }, reordered, null, mint)).toBe("parent-1");
  });
});
