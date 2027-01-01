import { useUnitRole } from "@/lib/roles";
import { useQuery } from "@tanstack/react-query";
import { Bell, ChevronRight, Clock } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { notificationMeta, useHeldNotice, useNotificationActions } from "@/components/NotificationsBell";
import { PageHeader } from "@/components/PageHeader";
import { SupplementReminderDialog } from "@/components/SupplementReminderDialog";
import { Badge } from "@/components/ui/badge";
import { EmptyState } from "@/components/ui/feedback";
import { IconTile, SectionLabel, type Tone } from "@/components/ui/section";
import { api } from "@/lib/api";
import { collapseNotifications, type CollapsedNotification } from "@/lib/notifications";
import type { ReminderNotification } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/** Text colour per tone — used for the surface-backed icon tile on (tinted) unread rows,
 *  where a tinted IconTile would blend into the card. */
const TONE_TEXT: Record<Tone, string> = {
  teal: "text-primary",
  sage: "text-sage",
  clay: "text-clay",
  ochre: "text-ochre",
  plum: "text-plum",
  steel: "text-steel",
  muted: "text-muted-foreground",
};

export function NotificationsPage() {
  const held = useHeldNotice();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;
  const [supplementReminder, setSupplementReminder] = useState<{
    supplementId: string;
    memberId: string;
    notificationId: string;
    dueOn: string;
    reminderTime?: string | null;
    memberName: string;
  } | null>(null);

  const notifications = useQuery({
    queryKey: ["notifications", familyId],
    queryFn: () => api.listNotifications(familyId!),
    enabled: !!familyId,
    refetchInterval: 5 * 60_000,
  });

  // Shared with the header bell — demo-aware (cache-local acks for a demo session).
  const { markRead, snooze } = useNotificationActions(familyId);

  if (!activeUnit) return null;

  // Collapse same-day dupes (same supplement/metric/event for the same person on the
  // same day) at the render layer — matches the header bell so the two never drift.
  const items = collapseNotifications(notifications.data ?? []);
  const unread = items.filter((n) => !n.read);
  const earlier = items.filter((n) => n.read);
  const hasUnread = unread.length > 0;

  const markAllRead = () => {
    unread.forEach((n) => markRead.mutate(n.id));
  };

  /** Open a notification — supplement reminders open an in-place dialog; everything else
   *  marks read and navigates to its target (shared with the header bell via meta). */
  const open = (n: ReminderNotification) => {
    if (n.event_type === "supplement" && n.supplement_id) {
      setSupplementReminder({
        supplementId: n.supplement_id,
        memberId: n.member_id,
        notificationId: n.id,
        dueOn: n.due_on,
        reminderTime: n.scheduled_time,
        memberName: n.member_name ?? "",
      });
      return;
    }
    if (!n.read) markRead.mutate(n.id);
    navigate(notificationMeta(n).target);
  };

  const Row = ({ n }: { n: CollapsedNotification }) => {
    const meta = notificationMeta(n, held);
    const isReminder = n.kind === "reminder";
    return (
      <div
        className={cn(
          "flex items-center gap-3 rounded-xl p-[13px]",
          n.read
            ? "border border-border bg-card shadow-card"
            : "border border-primary/20 bg-accent",
        )}
      >
        <button
          onClick={() => open(n)}
          className="flex min-w-0 flex-1 items-center gap-3 text-left"
        >
          {n.read ? (
            <IconTile tone={meta.tone} size={38}>
              {meta.icon}
            </IconTile>
          ) : (
            <span
              className={cn(
                "grid size-[38px] shrink-0 place-items-center rounded-[10px] bg-card [&_svg]:size-[18px]",
                TONE_TEXT[meta.tone],
              )}
            >
              {meta.icon}
            </span>
          )}
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <p className="truncate text-sm font-semibold">{meta.heading}</p>
              {n.count > 1 && (
                <Badge variant="secondary" className="shrink-0 px-1.5 py-0 text-[10px]">
                  ×{n.count} today
                </Badge>
              )}
            </div>
            <p className="line-clamp-2 text-[12px] font-medium text-muted-foreground">
              {meta.subtitle}
            </p>
          </div>
        </button>
        {isReminder ? (
          <button
            aria-label="Snooze 1 hour"
            onClick={() => snooze.mutate({ id: n.id, minutes: 60 })}
            className="flex shrink-0 items-center gap-1 rounded-[10px] border border-primary/30 bg-card px-2.5 py-1.5 text-[11px] font-semibold text-primary transition-colors hover:bg-accent"
          >
            <Clock className="size-3.5" />
            Snooze
          </button>
        ) : (
          <ChevronRight className="size-5 shrink-0 text-ink-3" />
        )}
      </div>
    );
  };

  return (
    <div>
      <PageHeader
        title="Notifications"
        actions={
          hasUnread ? (
            <button
              onClick={markAllRead}
              className="text-[12.5px] font-semibold text-primary hover:underline"
            >
              Mark all read
            </button>
          ) : undefined
        }
      />

      {items.length === 0 ? (
        <EmptyState
          icon={<Bell />}
          title="Nothing to see here"
          description="Reminders and family updates will show up here."
        />
      ) : (
        <>
          {hasUnread && (
            <section className="mb-[18px]">
              <SectionLabel className="mb-2.5 ml-0.5">Unread</SectionLabel>
              <div className="flex flex-col gap-2.5">
                {unread.map((n) => (
                  <Row key={n.id} n={n} />
                ))}
              </div>
            </section>
          )}
          {earlier.length > 0 && (
            <section>
              <SectionLabel className="mb-2.5 ml-0.5">Earlier</SectionLabel>
              <div className="flex flex-col gap-2.5">
                {earlier.map((n) => (
                  <Row key={n.id} n={n} />
                ))}
              </div>
            </section>
          )}
        </>
      )}

      {supplementReminder && familyId && (
        <SupplementReminderDialog
          familyId={familyId}
          supplementId={supplementReminder.supplementId}
        memberId={supplementReminder.memberId}
        canEdit={canEdit}
          memberName={supplementReminder.memberName}
          notificationId={supplementReminder.notificationId}
          dueOn={supplementReminder.dueOn}
          reminderTime={supplementReminder.reminderTime}
          onSnooze={() => snooze.mutateAsync({ id: supplementReminder.notificationId, minutes: 60 })}
          open
          onOpenChange={(o) => !o && setSupplementReminder(null)}
        />
      )}
    </div>
  );
}
