import { todayIn } from "./doseSchedule";
import type { ReminderNotification, Supplement } from "./types";

/** The day a dose is filed on when its reminder's day has already ended on the schedule's own clock;
 *  undefined while that day lasts, when the server files it by the time taken.
 *  TWIN: Android ui/NotificationsScreen.kt and iOS Screens/DueDoseSheet.swift `lateDoseDay`. */
export function lateDoseDay(item: Supplement | undefined, dueOn: string | null | undefined, now: Date): string | undefined {
  const tz = item?.schedule?.tz;
  return tz && dueOn && dueOn < todayIn(tz, now) ? dueOn : undefined;
}

/** The reminder a dose of `item` taken now answers: today's earliest open one.
 *  TWIN: Android ui/DueDoseSheet.kt and iOS Screens/DueDoseSheet.swift `openReminder`. */
export function openReminder(item: Supplement, notes: ReminderNotification[], now: Date): ReminderNotification | undefined {
  return notes
    .filter((n) => n.kind === "reminder" && n.event_type === "supplement" && n.supplement_id === item.id
      && n.member_id === item.member_id && !lateDoseDay(item, n.due_on, now))
    .sort((a, b) => `${a.due_on} ${a.scheduled_time ?? ""}`.localeCompare(`${b.due_on} ${b.scheduled_time ?? ""}`))[0];
}
