// Shared literal entry cases; expectations are independent of the production parser.
export const VALID_DECIMAL_FORMS = [
  ["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", 0.5], [".5", 0.5],
  ["6,", 6], ["6.", 6], ["1,234", 1.234],
] as const;
export const INVALID_DECIMAL_FORMS = [
  "1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234",
  "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２",
] as const;
