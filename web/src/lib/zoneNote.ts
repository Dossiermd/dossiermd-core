/** TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift ↔ this file. */
export function proposalZoneNote(tz: string | null, accountTz: string | null): string | null {
  if (!tz?.trim() || !accountTz?.trim() || tz === accountTz) return null;
  return `${tz.substring(tz.lastIndexOf("/") + 1).replace(/_/g, " ")} time`;
}
