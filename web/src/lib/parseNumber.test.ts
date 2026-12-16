import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { DECIMAL_HINT, formatDecimalInput, parseNumber } from "./utils";

// Literal JSON copied verbatim in Android TwinLogicTest.kt and iOS TwinLogicTests.swift.
const PARSE_NUMBER_VECTORS_V1 = String.raw`
[
  ["6,2", 6.2],
  ["6.2", 6.2],
  [" -0,5 ", -0.5],
  [".5", 0.5],
  [",5", 0.5],
  ["5.", 5],
  ["5,", 5],
  ["1,234", 1.234],
  ["+6,2", 6.2],
  ["+.5", 0.5],
  ["-,5", -0.5],
  ["0", 0],
  ["0006,20", 6.2],
  ["\t\n6,2\r ", 6.2],
  ["\u00a06,2\u202f", 6.2],
  ["\ufeff6,2\ufeff", 6.2],
  ["1.234,5", null],
  ["1,234.5", null],
  ["1 000", null],
  ["1\u00a0000", null],
  ["1\u202f000", null],
  ["1'000", null],
  ["6\t2", null],
  ["6\n2", null],
  ["1e3", null],
  ["1E3", null],
  ["1e-3", null],
  ["0x10", null],
  ["0x1p3", null],
  ["1d", null],
  ["1f", null],
  ["inf", null],
  ["nan", null],
  ["0b10", null],
  ["NaN", null],
  ["Infinity", null],
  ["-Infinity", null],
  ["+", null],
  ["-", null],
  [",", null],
  [".", null],
  ["+.", null],
  ["-,", null],
  ["", null],
  ["   ", null],
  ["6,,2", null],
  ["6..2", null],
  ["6,2,", null],
  ["++6", null],
  ["+ 6", null],
  ["6kg", null],
  ["６", null],
  ["٦", null],
  ["−6", null],
  ["6\u200b", null],
  ["9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999", null]
]
`;

// Stored/computed Doubles must survive an unchanged edit, including signed zero and subnormals.
const FORMAT_DECIMAL_INPUT_VECTORS_V1 = String.raw`
[
  "0.0001",
  "1e-7",
  "123456789012345680000",
  "75.5",
  "-0.5",
  "0",
  "-0",
  "5e-324",
  "1.7976931348623157e308",
  "-1.7976931348623157e308"
]
`;

describe("formatDecimalInput", () => {
  it.each(JSON.parse(FORMAT_DECIMAL_INPUT_VECTORS_V1) as string[])("round-trips %s losslessly", (raw) => {
    const value = Number(raw);
    const text = formatDecimalInput(value);
    expect(text).toMatch(/^-?[0-9]+(?:\.[0-9]+)?$/);
    expect(parseNumber(text)).toBe(value);
  });

  it("keeps ordinary decimals clean and preserves a call site's decimal zero when requested", () => {
    expect(formatDecimalInput(75.5)).toBe("75.5");
    expect(formatDecimalInput(70)).toBe("70");
    expect(formatDecimalInput(70, true)).toBe("70.0");
    expect(formatDecimalInput(-0)).toBe("-0");
    expect(formatDecimalInput(1e-7)).toBe("0.0000001");
    expect(formatDecimalInput(123456789012345680000)).toBe("123456789012345680000");
  });

  it.each([
    "../../../android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "../../../ios/DossierMDTests/TwinLogicTests.swift",
  ])("keeps the formatter vectors identical in %s", (path) => {
    const source = readFileSync(new URL(path, import.meta.url), "utf8");
    const table = source.match(/FORMAT_DECIMAL_INPUT_VECTORS_V1 = #?"""\r?\n([\s\S]*?)\r?\n\s*"""#?/);
    expect(table?.[1]).toBe(FORMAT_DECIMAL_INPUT_VECTORS_V1.trim());
  });
});

describe("parseNumber", () => {
  it.each(JSON.parse(PARSE_NUMBER_VECTORS_V1) as [string, number | null][])(
    "parseNumber(%j) = %s",
    (input, expected) => expect(parseNumber(input)).toBe(expected),
  );

  it("freezes the decimal hint", () => {
    expect(DECIMAL_HINT).toBe("Use a dot or comma for decimals. Don't use thousands separators.");
  });

  it.each([
    "../../../android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "../../../ios/DossierMDTests/TwinLogicTests.swift",
  ])("keeps the literal vectors identical in %s", (path) => {
    const source = readFileSync(new URL(path, import.meta.url), "utf8");
    const table = source.match(/PARSE_NUMBER_VECTORS_V1 = #?"""\r?\n([\s\S]*?)\r?\n\s*"""#?/);
    expect(table?.[1]).toBe(PARSE_NUMBER_VECTORS_V1.trim());
  });
});
