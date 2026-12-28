import type { ReminderNotification } from "@/lib/types";

/**
 * A notification enriched with a per-row collapse count. `count === 1` means "just this
 * one", `count > 1` means the client has folded N same-day dupes into this representative
 * row (see `collapseNotifications`).
 */
export type CollapsedNotification = ReminderNotification & { count: number };

/**
 * The grouping key: same kind + same "subject" (supplement / metric / event) + same
 * member + same calendar day. Rows sharing this key are almost certainly the same
 * reminder rendered twice (e.g. a race between the lazy generator and the cron), and
 * rendering them separately is confusing. A day's doses at different times are different
 * reminders, each answered by itself, so the time is part of a dose's key. We collapse at the render layer only — the underlying rows stay distinct.
 *
 * `due_on` is already day-granular server-side (`datetime.date`), so we use it as-is.
 */
function collapseKey(n: ReminderNotification): string {
  const subject = n.supplement_id ?? n.metric_type ?? n.event_id ?? "";
  const dose = n.event_type === "supplement" ? (n.scheduled_time ?? "") : "";
  return `${n.kind}|${subject}|${n.member_id}|${n.due_on}|${dose}`;
}

/**
 * Group same-day duplicates by `(kind, supplement_id ?? metric_type ?? event_id,
 * member_id, due_on, a dose's scheduled_time)` at the render layer. Keeps the FIRST occurrence as the
 * representative (preserving the caller's ordering) and stamps `count` = number of
 * rows folded in. Actions still target the representative's id; the client refetches
 * after a mutation and the collapse re-runs cleanly.
 */
export function collapseNotifications(
  items: readonly ReminderNotification[],
): CollapsedNotification[] {
  const byKey = new Map<string, CollapsedNotification>();
  const order: CollapsedNotification[] = [];
  for (const n of items) {
    const key = collapseKey(n);
    const existing = byKey.get(key);
    if (existing) {
      existing.count += 1;
    } else {
      const rep: CollapsedNotification = { ...n, count: 1 };
      byKey.set(key, rep);
      order.push(rep);
    }
  }
  return order;
}
