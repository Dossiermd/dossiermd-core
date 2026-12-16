/** Existing API end-date contract: blank means ongoing; other record types keep their prior behavior. */
export function recordEndDate(type: string, endedOn: string): string | null {
  return type === "condition" || type === "medication" ? endedOn.trim() || null : null;
}
