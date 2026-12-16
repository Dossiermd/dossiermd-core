/**
 * The decimal-entry widget's inputs and how it prints them. Nothing here reads a number: every
 * value the widget shows comes from parseNumber or formatDecimalInput in web/src/lib/utils.ts.
 * decimal.test.ts checks each preset against the vector tables in web/src/lib/parseNumber.test.ts.
 */
import { formatDecimalInput, parseNumber } from "@/lib/utils";

export type TypedPreset = {
  /** Exactly what is put in the field. */
  input: string;
  /** What is shown on the button (visible spaces are quoted). */
  shown: string;
  /** Read by a screen reader after `shown`; describes the input, never the result. */
  describe: string;
  /** The input is one of the PARSE_NUMBER_VECTORS_V1 cases every client suite asserts. */
  pinned: boolean;
};

/** One-click inputs for the typed field. */
export const TYPED_PRESETS: TypedPreset[] = [
  { input: "1,234", shown: "1,234", describe: "a comma between digits", pinned: true },
  { input: "1.234,5", shown: "1.234,5", describe: "a dot for thousands and a comma for decimals", pinned: true },
  { input: "1e3", shown: "1e3", describe: "an exponent", pinned: true },
  { input: "٣", shown: "٣", describe: "the Arabic-Indic digit three", pinned: false },
  { input: " 7 ", shown: '" 7 "', describe: "7 with a space on each side", pinned: false },
  { input: "-0", shown: "-0", describe: "negative zero", pinned: false },
  { input: "inf", shown: "inf", describe: "the word inf", pinned: true },
  { input: "12 kg", shown: "12 kg", describe: "a number with a unit", pinned: false },
];

export const TYPED_START = TYPED_PRESETS[0].input;

/** Stored numbers, each one of the FORMAT_DECIMAL_INPUT_VECTORS_V1 cases, written as JSON. */
export const STORED_PRESETS: string[] = ["0.0001", "1e-7", "123456789012345680000", "-0", "5e-324"];

export const STORED_START = "1e-7";

/** A number as JavaScript holds it, with negative zero kept visible. */
export function numberLiteral(value: number | null): string {
  if (value === null) return "null";
  return Object.is(value, -0) ? "-0" : String(value);
}

/**
 * A string as it would print in source, with every character outside printable ASCII escaped,
 * so a non-breaking space or an Arabic-Indic digit is visible as what it is.
 */
export function textLiteral(text: string): string {
  return JSON.stringify(text).replace(/[^\x20-\x7e]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
}

/**
 * Reads a stored value the way it reaches a client: a JSON number. Anything else (blank, a
 * string, a number too large for a double) is null.
 */
export function readStoredNumber(text: string): number | null {
  if (text.trim() === "") return null;
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "number" && Number.isFinite(value) ? value : null;
  } catch {
    return null;
  }
}

export type WriteBack = {
  /** What formatDecimalInput puts in the edit field. */
  text: string;
  /** parseNumber of that text. */
  reread: number | null;
  /** The re-read value is the same double, negative zero included. */
  same: boolean;
};

/** Fill an edit field with formatDecimalInput, then read it back with parseNumber. */
export function writeBack(value: number, keepDecimalZero = false): WriteBack {
  const text = formatDecimalInput(value, keepDecimalZero);
  const reread = parseNumber(text);
  return { text, reread, same: reread !== null && Object.is(reread, value) };
}
