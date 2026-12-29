/** TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift ↔ this file. */
export function proposalZoneNote(tz: string | null, accountTz: string | null): string | null {
  if (!tz?.trim() || !accountTz?.trim() || tz === accountTz) return null;
  return `${zoneCity(tz)} time`;
}

const zoneCity = (tz: string) => tz.substring(tz.lastIndexOf("/") + 1).replace(/_/g, " ");

/** The editor's switch that gives a reminder without a zone the account's.
 *  TWIN: Android ui/CalendarScreen.kt ↔ iOS Screens/CalendarScreen.swift. */
export function adoptZoneLabel(accountTz: string): string {
  return `Use ${zoneCity(accountTz)} time`;
}

/** The dose schedule editor's line under that switch: it moves the whole family's reminders.
 *  TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift. */
export function adoptZoneHint(accountTz: string): string {
  return `Everyone's reminders for this will come at these times in ${zoneCity(accountTz)}. After you save, check which of today's doses are marked as taken.`;
}
