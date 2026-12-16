/**
 * The decimal-entry widget. The functions come through the same `@/lib` alias the page uses; the
 * vector tables are read from the text of web/src/lib/parseNumber.test.ts (without running it),
 * so a preset can never disagree with the cases every client suite asserts; and each value the
 * page's prose states is computed here and looked for in the page.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { DECIMAL_HINT, formatDecimalInput, parseNumber } from "@/lib/utils";
import { STORED_PRESETS, STORED_START, TYPED_PRESETS, TYPED_START, numberLiteral, readStoredNumber, textLiteral, writeBack } from "./decimalLab";
import { DECIMAL_ENTRY } from "./decimalSources";

const REPO_ROOT = path.resolve(__dirname, "../../../../..");
const read = (p: string) => readFileSync(path.join(REPO_ROOT, p), "utf8");

/** A `String.raw` vector table from the web suite, parsed as the suite parses it. */
function vectorTable(name: string): unknown {
  const source = read("web/src/lib/parseNumber.test.ts");
  const match = source.match(new RegExp(`const ${name} = String\\.raw\`([\\s\\S]*?)\``));
  if (!match) throw new Error(`${name} not found in parseNumber.test.ts`);
  return JSON.parse(match[1]);
}

const PARSE_VECTORS = vectorTable("PARSE_NUMBER_VECTORS_V1") as [string, number | null][];
const FORMAT_VECTORS = vectorTable("FORMAT_DECIMAL_INPUT_VECTORS_V1") as string[];

/** The page's "Decimal entry" section, from its heading to the next one. */
function section(heading: string): string {
  const page = read("devdocs/docs/playground/logic-lab.mdx");
  const start = page.indexOf(`\n## ${heading}\n`);
  expect(start, `section "${heading}"`).toBeGreaterThan(-1);
  const end = page.indexOf("\n## ", start + 1);
  return page.slice(start, end < 0 ? undefined : end);
}

describe("the web suite's vectors, through the page's import", () => {
  it("reads both tables", () => {
    expect(PARSE_VECTORS.length).toBeGreaterThan(20);
    expect(FORMAT_VECTORS.length).toBeGreaterThan(5);
  });

  it.each(PARSE_VECTORS)("parseNumber(%j) = %s", (input, expected) => {
    expect(parseNumber(input)).toBe(expected);
  });

  it.each(FORMAT_VECTORS)("formatDecimalInput round-trips %s", (raw) => {
    const value = Number(raw);
    const back = writeBack(value);
    expect(back.text).toBe(formatDecimalInput(value));
    expect(back.text).toMatch(/^-?[0-9]+(?:\.[0-9]+)?$/);
    expect(back.same).toBe(true);
  });
});

describe("the widget's presets", () => {
  it("marks exactly the typed inputs that are in PARSE_NUMBER_VECTORS_V1, and agrees with them", () => {
    const table = new Map(PARSE_VECTORS);
    for (const p of TYPED_PRESETS) {
      expect(table.has(p.input), `${textLiteral(p.input)} pinned`).toBe(p.pinned);
      if (p.pinned) expect(parseNumber(p.input), p.input).toBe(table.get(p.input));
    }
  });

  it("offers the inputs the page discusses, each once", () => {
    expect(new Set(TYPED_PRESETS.map((p) => p.input)).size).toBe(TYPED_PRESETS.length);
    expect(TYPED_PRESETS.map((p) => p.input)).toEqual(["1,234", "1.234,5", "1e3", "٣", " 7 ", "-0", "inf", "12 kg"]);
    expect(TYPED_START).toBe("1,234");
  });

  it("starts on an input that parses, so nothing is refused on first load", () => {
    expect(parseNumber(TYPED_START)).not.toBeNull();
    expect(writeBack(readStoredNumber(STORED_START) as number).same).toBe(true);
  });

  it("takes every stored start value from FORMAT_DECIMAL_INPUT_VECTORS_V1", () => {
    for (const p of STORED_PRESETS) expect(FORMAT_VECTORS, p).toContain(p);
    expect(STORED_PRESETS).toContain(STORED_START);
  });
});

describe("the widget's glue", () => {
  it("prints numbers with negative zero kept", () => {
    expect(numberLiteral(-0)).toBe("-0");
    expect(numberLiteral(0)).toBe("0");
    expect(numberLiteral(1e-7)).toBe("1e-7");
    expect(numberLiteral(null)).toBe("null");
  });

  it("prints strings with every non-ASCII character escaped", () => {
    expect(textLiteral(" 7 ")).toBe('" 7 "');
    expect(textLiteral("٣")).toBe('"\\u0663"');
    expect(textLiteral(" 6,2\t")).toBe('"\\u00a06,2\\t"');
    expect(textLiteral("1,234")).toBe('"1,234"');
  });

  it("reads a stored value as a JSON number, and nothing else", () => {
    expect(readStoredNumber("1e-7")).toBe(1e-7);
    expect(Object.is(readStoredNumber("-0"), -0)).toBe(true);
    expect(readStoredNumber("")).toBeNull();
    expect(readStoredNumber("  ")).toBeNull();
    expect(readStoredNumber("0x10")).toBeNull();
    expect(readStoredNumber('"7"')).toBeNull();
    expect(readStoredNumber("1e400")).toBeNull();
  });

  it("writes back through the real functions, keepDecimalZero included", () => {
    expect(writeBack(70, true)).toEqual({ text: "70.0", reread: 70, same: true });
    expect(writeBack(-0)).toEqual({ text: "-0", reread: -0, same: true });
  });
});

describe("what the page's prose states", () => {
  const prose = section("Decimal entry");

  it("names the parser, the formatter and the hint constant", () => {
    for (const name of ["parseNumber", "formatDecimalInput", "DECIMAL_HINT"]) expect(prose).toContain(`\`${name}\``);
    expect(DECIMAL_HINT.length).toBeGreaterThan(0);
  });

  it("says 1,234 is 1.234, because it is", () => {
    expect(parseNumber("1,234")).toBe(1.234);
    expect(prose).toContain(`\`1,234\` is ${numberLiteral(parseNumber("1,234"))}`);
  });

  it("lists as refused only inputs the parser refuses", () => {
    for (const input of ["1.234,5", "1e3", "12 kg", "٣"]) {
      expect(parseNumber(input), input).toBeNull();
      expect(prose, input).toContain(`\`${input}\``);
    }
  });

  it("quotes the exponent forms the parser refuses and the plain decimal written instead", () => {
    expect(String(1e-7)).toBe("1e-7");
    expect(parseNumber("1e-7")).toBeNull();
    expect(prose).toContain("`1e-7`");
    expect(formatDecimalInput(1e-7)).toBe("0.0000001");
    expect(prose).toContain("0.0000001");
    // Kotlin's Double.toString(0.0001); the JVM cannot run here, the parser can.
    expect(parseNumber("1.0E-4")).toBeNull();
    expect(prose).toContain("`1.0E-4`");
    expect(formatDecimalInput(0.0001)).toBe("0.0001");
  });

  it("shows the widget", () => {
    expect(prose).toContain("<DecimalEntryLab />");
  });
});

describe("decimal sources", () => {
  it("links only to files that exist", () => {
    for (const p of Object.values(DECIMAL_ENTRY).flat()) expect(existsSync(path.join(REPO_ROOT, p)), p).toBe(true);
  });

  it("lists every file that defines the twin", () => {
    expect(read("web/src/lib/utils.ts")).toContain("export function parseNumber(");
    expect(read("android/app/src/main/java/com/dossiermd/ui/PersonScreen.kt")).toContain("fun parseNumber(");
    expect(read("ios/DossierMD/UI/MeasurementChart.swift")).toContain("func parseNumber(");
  });
});
