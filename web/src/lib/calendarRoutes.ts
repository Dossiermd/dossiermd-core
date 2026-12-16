/** Canonical calendar URL, optionally scoped to one person. */
export function calendarPath(memberId?: string | null): string {
  if (!memberId) return "/calendar";
  return `/calendar?${new URLSearchParams({ member: memberId }).toString()}`;
}

/** Canonical reminders URL, optionally scoped to one person. */
export function remindersPath(memberId?: string | null): string {
  if (!memberId) return "/reminders";
  return `/reminders?${new URLSearchParams({ member: memberId }).toString()}`;
}

/** Dedicated route for a single calendar event. */
export function calendarEventPath(eventId: string): string {
  return `/calendar/${encodeURIComponent(eventId)}`;
}

/** Dashboard reminder destination: exact event when possible, otherwise its person's list. */
export function calendarReminderPath(
  eventId: string | null | undefined,
  memberId: string | null | undefined,
): string {
  return eventId ? calendarEventPath(eventId) : calendarPath(memberId);
}
