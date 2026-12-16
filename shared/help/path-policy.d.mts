export function helpPathDecision(rawTarget: string, slugs: readonly string[]):
  | { kind: "pass" }
  | { kind: "redirect"; location: string }
  | { kind: "missing" };
