import { describe, expect, it } from "vitest";
import { COUNTRIES, COUNTRY_ALIASES } from "./countries";
import { buildSearchIndex, foldForSearch, rankIndex, rankOptions } from "./optionSearch";

// TWIN: Android OptionSearchTest.kt ↔ iOS OptionSearchTests.swift — same vectors.
const options = COUNTRIES.map((c) => ({ value: c.code, label: c.name }));

describe("foldForSearch", () => {
  it.each([
    ["Côte d'Ivoire", "cote d ivoire"],
    ["Åland Islands", "aland islands"],
    ["Türkiye", "turkiye"],
    ["America/Sao_Paulo", "america sao paulo"],
    ["  Réunion ", "reunion"],
    ["Guinea-Bissau", "guinea bissau"],
    ["ΟΔΟΣ", "οδοσ"],
    ["οδος", "οδοσ"],
    ["", ""],
  ])("folds %j to %j", (input, expected) => {
    expect(foldForSearch(input)).toBe(expected);
  });

  it("removes Mn, Mc and Me marks and keeps Unicode letters and numbers", () => {
    expect(foldForSearch("A\u0301B\u0903C\u20dd 你好 １２٣")).toBe("abc 你好 １２٣");
  });
});

describe("rankOptions", () => {
  it.each([
    ["UK", ["GB", "UA"], true],
    ["us", ["US"], true],
    ["gb", ["GB"], true],
    ["germ", ["DE"], false],
    ["aland", ["AX", "NZ"], false],
    ["cote", ["CI"], false],
    ["holland", ["NL"], false],
    ["turkey", ["TR"], false],
    ["england", ["GB"], false],
    ["korea", ["KR", "KP"], false],
    ["congo", ["CG", "CD"], true],
    ["in", ["IN", "ID"], true],
    ["zz", ["CG"], false],
  ] as const)("ranks country query %j", (query, expected, prefix) => {
    const codes = rankOptions(options, query, COUNTRY_ALIASES).map((o) => o.value);
    expect(prefix ? codes.slice(0, expected.length) : codes).toEqual(expected);
  });

  it("returns all 249 countries in list order for an empty query", () => {
    expect(rankOptions(options, "", COUNTRY_ALIASES)).toEqual(options);
    expect(options).toHaveLength(249);
  });

  it("uses the lowest matching tier and preserves original order within tiers", () => {
    const choices = [
      { value: "contains", label: "Notalpha" },
      { value: "word", label: "The Alpha" },
      { value: "prefix", label: "Alphabet" },
      { value: "alias", label: "Other" },
      { value: "exact", label: "Alpha" },
      { value: "prefix2", label: "Alphanumeric" },
      { value: "aliasPrefix", label: "Elsewhere" },
      { value: "aliasContains", label: "Somewhere" },
    ];
    expect(rankOptions(choices, "alpha", {
      alias: ["Alpha"], aliasPrefix: ["Alphabet"], aliasContains: ["Notalpha"],
    }).map((o) => o.value)).toEqual([
      "alias", "exact", "prefix", "prefix2", "word", "aliasPrefix", "contains", "aliasContains",
    ]);
  });

  it("searches values only by exact folded code and browses a punctuation-only query", () => {
    const choices = [{ value: "id-123", label: "Other" }];
    expect(rankOptions(choices, "123", {})).toEqual([]);
    expect(rankOptions(choices, " ID-123 ", {})).toEqual(choices);
    expect(rankOptions(choices, "id 123", {})).toEqual(choices);
    expect(rankOptions(choices, "---", {})).toEqual(choices);
  });

  it("matches an exact code through the same fold as the query, whatever the invisible padding", () => {
    const gb = [{ value: "GB", label: "Britannia" }];
    expect(rankOptions(gb, "\uFEFFGB", {})).toEqual(gb);
    expect(rankOptions(gb, "\u0085gb", {})).toEqual(gb);
  });

  it("prefix-matches decomposed scripts the same way on every platform", () => {
    expect(rankOptions([{ value: "K", label: "한글" }], "하", {}).map((o) => o.value)).toEqual(["K"]);
  });

  it("matches either Greek sigma spelling", () => {
    expect(rankOptions([{ value: "X", label: "ΟΔΟΣ" }], "οδος", {}).map((o) => o.value)).toEqual(["X"]);
  });

  it.each(["UK", "us", "gb", "germ", "aland", "cote", "holland", "turkey", "england", "korea", "congo", "in", "zz", "", "---"])(
    "ranks the cached country index identically for %j", (query) => {
      expect(rankIndex(buildSearchIndex(options, COUNTRY_ALIASES), query)).toEqual(rankOptions(options, query, COUNTRY_ALIASES));
    },
  );
});
