import { useUnitRole } from "@/lib/roles";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Bell,
  BedDouble,
  CalendarClock,
  ClipboardCheck,
  ClipboardList,
  Clock,
  FlaskConical,
  Heart,
  Inbox,
  LifeBuoy,
  Network,
  Pill,
  Share2,
  ShieldAlert,
  Stethoscope,
  Syringe,
  UserCheck,
  UserPlus,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { SupplementReminderDialog } from "@/components/SupplementReminderDialog";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Tone } from "@/components/ui/section";
import { resetHoldNotice, securityNoticeCopy } from "@/lib/authMessages";
import { holdBanner } from "@/lib/recoveryEscrow";
import { KEY_CHANGE_NOTICES } from "@/lib/familyKeyChange";
import { FILE_BLOCKED_NOTIFICATION, FILE_BLOCKED_TITLE } from "@/lib/fileScan";
import { inboxNotificationTitle } from "@/lib/inbox";
import { api } from "@/lib/api";
import { calendarPath } from "@/lib/calendarRoutes";
import { regimenItemPath } from "@/lib/linkedItem";
import { collapseNotifications } from "@/lib/notifications";
import { ownWrite } from "@/lib/realtime";
import { eventTypeLabel, relativeDay } from "@/lib/schedule";
import { supplyAlertTitle } from "@/lib/supply";
import type { ReminderNotification } from "@/lib/types";
import { cn, formatClock, formatDateTime } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Icon for a reminder, by the kind of event it nudges. */
function reminderIcon(eventType: string | null): ReactNode {
  switch (eventType) {
    case "measurement":
      return <Activity />;
    case "test":
    case "screening":
      return <FlaskConical />;
    case "vaccination":
      return <Syringe />;
    case "supplement":
      return <Pill />;
    case "sleep":
      return <BedDouble />;
    case "assessment":
      return <ClipboardList />;
    case "checkin":
      return <ClipboardCheck />;
    case "medication":
    case "treatment":
    case "review":
      return <Stethoscope />;
    default:
      return <CalendarClock />;
  }
}

/** Category colour for a reminder's icon tile, by the kind of event it nudges. */
function reminderTone(eventType: string | null): Tone {
  switch (eventType) {
    case "measurement":
      return "teal";
    case "sleep":
      return "plum";
    case "assessment":
      return "plum";
    case "checkin":
      return "plum";
    case "supplement":
    case "medication":
    case "treatment":
    case "review":
      return "sage";
    case "test":
    case "screening":
    case "vaccination":
      return "ochre";
    default:
      return "teal";
  }
}

export interface NotificationMeta {
  icon: ReactNode;
  /** Category colour for the leading icon tile. */
  tone: Tone;
  heading: string;
  subtitle: string;
  /** Route to navigate to on click (supplement reminders open a dialog instead). */
  target: string;
  /** Whether the subtitle wraps (longer informational copy) vs truncates. */
  wide: boolean;
}

/** `/me`'s waiting hold as the `security_reset_hold` row words it: its kind and the Security
 *  banner's own sentence (`holdBanner`). One bell row serves a password reset AND a 72-hour
 *  recovery, so the row cannot word itself from its kind alone. */
export interface HeldNotice {
  kind: string | null;
  banner: string | null;
}

export function useHeldNotice(): HeldNotice {
  const { user } = useAuth();
  const release = user?.reset_hold_release_at ?? null;
  // An older server sends no kind; a release time alone is a reset hold (SecurityCards does the same).
  const kind = user?.reset_hold_kind ?? (release ? "reset" : null);
  return { kind, banner: holdBanner(kind, release ? formatDateTime(release) : null)?.text ?? null };
}

/** The canonical per-notification presentation — heading/subtitle/icon/tone/target —
 *  shared by the header bell and the standalone Notifications page so the two never drift. */
export function notificationMeta(n: ReminderNotification, held?: HeldNotice): NotificationMeta {
  const connTarget = n.connection_id ? `/connections/${n.connection_id}` : "/connections";
  const memberId = encodeURIComponent(n.member_id);
  switch (n.kind) {
    case "link_request":
      return {
        icon: <Network />,
        tone: "steel",
        heading: "Family link request",
        subtitle:
          "A connected family wants to link a relative to one of your people — open to review and confirm the match.",
        target: connTarget,
        wide: true,
      };
    case "link_confirmed":
      return {
        icon: <Network />,
        tone: "steel",
        heading: "Member link confirmed",
        subtitle:
          "The other family confirmed your link — your shared family tree is now updated.",
        target: connTarget,
        wide: true,
      };
    case "connection_accepted":
      return {
        icon: <Network />,
        tone: "steel",
        heading: "Connection accepted",
        subtitle:
          "Your connection request was accepted — you can now link relatives across your family and theirs.",
        target: connTarget,
        wide: true,
      };
    case "connection_request":
      return {
        icon: <Network />,
        tone: "steel",
        heading: "Connection request",
        subtitle:
          "A family wants to connect with yours — open Connections to accept or decline.",
        target: connTarget,
        wide: true,
      };
    case "teen_handover":
      return {
        icon: <UserPlus />,
        tone: "sage",
        heading: "Ready for their own login?",
        subtitle: `${n.member_name} is old enough to hold their own records — from their page you can give them a login in your family, or hand the record over so they set up their OWN account. Their history comes with them either way; note that everyone in a family shares access to that family's records.`,
        target: `/people/${n.member_id}`,
        wide: true,
      };
    case "moved_out":
      return {
        icon: <UserCheck />,
        tone: "sage",
        heading: "Now managing their own account",
        subtitle: `${n.member_name} moved out to their own family and now manages their own records.`,
        target: `/people/${n.member_id}`,
        wide: true,
      };
    case "family_history":
      return {
        icon: <Heart />,
        tone: "clay",
        heading: "Family history update",
        subtitle:
          "A close relative recorded a hereditary condition — consider discussing your family history with your doctor.",
        target: "/family-history",
        wide: true,
      };
    case "break_glass":
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: "Emergency access",
        subtitle: `An emergency-access request or release involving ${n.member_name} — review it in Connections.`,
        target: "/connections",
        wide: true,
      };
    case "key_change":
    case "emergency_key_change": {
      // Fixed copy. TWIN: lib/familyKeyChange.ts.
      const copy = KEY_CHANGE_NOTICES[n.kind];
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: copy.title,
        subtitle: copy.body,
        target: n.kind === "key_change" ? "/security" : "/connections",
        wide: true,
      };
    }
    case "support":
      return {
        icon: <LifeBuoy />,
        tone: "teal",
        heading: "Support replied",
        subtitle: "An operator replied to your support ticket.",
        target: n.ticket_id ? `/support?ticket=${n.ticket_id}` : "/support",
        wide: true,
      };
    case "inbox":
    case "inbox_held":
      return {
        icon: <Inbox />,
        tone: n.kind === "inbox" ? "teal" : "ochre",
        heading: inboxNotificationTitle(n.kind) ?? "",
        subtitle: "Inbox",
        target: n.inbound_message_id ? `/inbox/${n.inbound_message_id}` : "/inbox",
        wide: true,
      };
    case "security_api_token":
      // TWIN: Android NotificationsScreen.kt ↔ iOS NotificationRoutes.swift.
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: "API token added",
        subtitle: "Review your API tokens in Settings → Advanced → Developer.",
        target: "/developer",
        wide: true,
      };
    case "security_reset_hold": {
      // TWIN: Android ui/NotificationsScreen.kt ↔ iOS Screens/NotificationsScreen.swift.
      const copy = resetHoldNotice(held?.kind, held?.banner);
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: copy.title,
        subtitle: copy.body,
        target: "/security",
        wide: true,
      };
    }
    case "security_export":
      // A full export tells every owner. Fixed copy, no member name.
      // TWIN: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift.
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: "A copy of your family's data was requested",
        subtitle: "If you didn't expect this, change your password and review your devices in Settings → Security.",
        target: "/security",
        wide: true,
      };
    case "share_used":
      // Fixed copy: one unread row per link, naming neither the link nor who opened it.
      return {
        icon: <Share2 />,
        tone: "ochre",
        heading: "Someone opened a link you shared",
        subtitle: "If you didn't expect this, revoke the link in Sharing & access.",
        target: "/sharing",
        wide: true,
      };
    case "sharing_policy":
      // A widening of automatic sharing, told to every owner. Fixed copy, no member name.
      // TWIN: Android ui/NotificationsScreen.kt ↔ iOS Screens/NotificationsScreen.swift.
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: "Automatic family sharing changed",
        subtitle: "Someone in your family let automatic sharing reach further. Check it in Settings.",
        target: "/sharing",
        wide: true,
      };
    case "session_reuse":
    case "twofa_enable":
    case "twofa_disable":
    case "twofa_reissue":
    case "emergency_changed": {
      // Account security notices: fixed copy, no member name. TWIN: Android
      // ui/NotificationsScreen.kt + notify/Reminders.kt ↔ iOS Screens/NotificationsScreen.swift.
      const copy = securityNoticeCopy(n.kind)!;
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: copy.title,
        subtitle: copy.body,
        target: n.kind === "emergency_changed" ? "/connections" : "/security",
        wide: true,
      };
    }
    case "security":
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: "New sign-in to your account",
        subtitle:
          "Your account was signed in from a device we haven't seen before. If this was you, no action is needed — otherwise change your password and review your devices.",
        target: "/security",
        wide: true,
      };
    case "file_blocked":
      return {
        icon: <ShieldAlert />,
        tone: "clay",
        heading: FILE_BLOCKED_TITLE,
        subtitle: FILE_BLOCKED_NOTIFICATION,
        // A blocked document deep-links to it; a member photo has no page, so the row stays here.
        target: n.document_id ? `/documents/${n.document_id}` : "/notifications",
        wide: true,
      };
    case "adherence_drop":
      return {
        icon: <Pill />,
        tone: "ochre",
        heading: "Doses being missed",
        subtitle: `${n.member_name} has missed several recent doses of a supplement or medication — check their regimen in the caregiver overview.`,
        target: "/caregiver",
        wide: true,
      };
    // A refill alert is a standing state, not an event: one raised late in the evening carries
    // that evening's due date but surfaces the next morning, so it is never worded with a date.
    case "supply_low":
    case "supply_out":
      return {
        icon: <Pill />,
        tone: n.kind === "supply_low" ? "ochre" : "clay",
        heading: supplyAlertTitle(n.kind, n.title),
        subtitle: n.member_name,
        target: regimenItemPath({ kind: n.regimen_kind ?? "medication", member_id: n.member_id, id: n.supplement_id ?? "" }),
        wide: false,
      };
    default:
      return {
        icon: reminderIcon(n.event_type),
        tone: reminderTone(n.event_type),
        heading: n.title ?? "Reminder",
        subtitle: `${n.event_type ? eventTypeLabel(n.event_type) : "Reminder"} for ${n.member_name}${
          n.scheduled_for ? ` · ${relativeDay(n.scheduled_for)}` : ""
        }${n.scheduled_time ? ` · ${formatClock(n.scheduled_time)}` : ""}`,
        // A "log a reading" reminder jumps straight to the pre-filled logging form; a
        // sleep reminder opens the Sleep page; a supplement reminder opens an in-place
        // log dialog (handled by the caller, target unused); other reminders open the
        // calendar.
        target:
          n.event_type === "measurement" && n.event_id
            ? `/log/${n.event_id}`
            : n.event_type === "sleep"
              ? `/sleep/${memberId}?do=log-sleep`
              : n.event_type === "journal"
                ? `/journal/${memberId}`
              : n.event_type === "cycle"
                ? `/cycle/${memberId}`
                : n.event_type === "assessment" && n.questionnaire_key
                  ? `/assessments?member=${n.member_id}&take=${n.questionnaire_key}`
                  : n.event_type === "checkin" && n.record_id
                    ? `/condition/${n.record_id}?do=checkin`
                    : n.event_id
                      ? `/calendar/${n.event_id}`
                      : calendarPath(n.member_id),
        wide: false,
      };
  }
}

/**
 * Mark-read / snooze mutations — the canonical pair, shared by the header bell and the
 * Notifications page so the two never drift. For a demo session they NEVER POST:
 * `read_at`/`snoozed_until` live on notification rows SHARED by every visitor (visitor A
 * acking a nudge must not hide it from visitor B) and the server denies demo writes
 * anyway — so the react-query cache is updated locally instead, keeping the bell feeling
 * alive. A later refetch simply restores the shared state.
 */
export function useNotificationActions(familyId: string | undefined) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const isDemo = !!user?.is_demo;
  const key = ["notifications", familyId];

  const markRead = useMutation({
    mutationFn: async (id: string) => {
      if (isDemo) return;
      await api.markNotificationRead(familyId!, id);
    },
    onSuccess: (_res, id) => {
      if (isDemo) {
        qc.setQueryData<ReminderNotification[]>(key, (old) =>
          old?.map((n) => (n.id === id ? { ...n, read: true } : n)),
        );
      } else {
        qc.invalidateQueries({ queryKey: key });
      }
    },
  });

  const snooze = useMutation({
    mutationFn: async ({ id, minutes }: { id: string; minutes: number }) => {
      if (isDemo) return;
      await ownWrite(qc, familyId!, "notifications", () =>
        api.snoozeNotification(familyId!, id, minutes),
      );
    },
    onSuccess: (_res, { id }) => {
      if (isDemo) {
        // The server hides a snoozed notification from the list; mirror that locally.
        qc.setQueryData<ReminderNotification[]>(key, (old) => old?.filter((n) => n.id !== id));
      }
      toast.success("Snoozed");
    },
    onError: () => toast.error("Could not set the reminder. Try again."),
  });

  return { markRead, snooze };
}

export function NotificationsBell() {
  const held = useHeldNotice();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;
  // A supplement reminder opens an in-place log dialog instead of navigating. We
  // open it after the dropdown closes (setTimeout 0) so Radix's focus return to the
  // trigger doesn't immediately steal focus back from the dialog.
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
    refetchInterval: 5 * 60_000, // safety net; real-time push handles the rest
  });

  const { markRead, snooze } = useNotificationActions(familyId);

  // Collapse same-day dupes (same supplement/metric/event for the same person on the
  // same day) at the render layer so the bell doesn't show "Take Propranolol · Maya"
  // twice; each dose time keeps its own row. The unread badge counts collapsed rows so it matches what's shown.
  const items = collapseNotifications(notifications.data ?? []);
  const unread = items.filter((n) => !n.read).length;
  const markAllRead = () => {
    items.filter((n) => !n.read).forEach((n) => markRead.mutate(n.id));
  };

  if (!activeUnit) return null;

  return (
    <>
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          className="relative flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border border-border bg-card text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          // "Notifications", not "Reminders": the Assessments page header carries a visible
          // *Reminders* button doing something entirely different, and two controls with the
          // same accessible name on one screen are indistinguishable to a screen-reader user
          //. The panel's own heading still says Notifications.
          aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`}
        >
          <Bell className="size-5" />
          {unread > 0 && (
            <span
              className="absolute right-2 top-2 size-2.5 rounded-full bg-clay ring-2 ring-card"
              aria-hidden
            />
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80">
        <div className="flex items-center justify-between gap-2 px-2 py-1.5">
          <DropdownMenuLabel className="p-0">Notifications</DropdownMenuLabel>
          {unread > 0 && (
            <DropdownMenuItem
              className="h-auto px-2 py-1 text-[12px] font-semibold text-primary focus:text-primary"
              onSelect={(e) => {
                e.preventDefault();
                markAllRead();
              }}
            >
              Mark all read
            </DropdownMenuItem>
          )}
        </div>
        <DropdownMenuSeparator />
        {items.length === 0 ? (
          <p className="px-2.5 py-6 text-center text-sm text-muted-foreground">
            Nothing to see here
          </p>
        ) : (
          items.slice(0, 12).map((n) => {
            const meta = notificationMeta(n, held);
            return (
              <div key={n.id} className="flex items-start gap-1">
                <DropdownMenuItem
                  className="min-w-0 flex-1 items-start gap-2"
                  onSelect={() => {
                    // Supplement reminders open an in-place dialog (mark read on action,
                    // inside the dialog) rather than navigating. Defer to after the
                    // dropdown closes so focus return doesn't fight the dialog.
                    if (n.event_type === "supplement" && n.supplement_id) {
                      const supplementId = n.supplement_id;
                      const notificationId = n.id;
                      const memberName = n.member_name ?? "";
                      setTimeout(
                        () => setSupplementReminder({ supplementId, notificationId, dueOn: n.due_on, reminderTime: n.scheduled_time, memberName, memberId: n.member_id }),
                        0,
                      );
                      return;
                    }
                    if (!n.read) markRead.mutate(n.id);
                    navigate(meta.target);
                  }}
                >
                  <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-accent text-muted-foreground [&_svg]:size-4" aria-hidden="true">
                    {meta.icon}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      {!n.read && (
                        <>
                          <span className="size-2 shrink-0 rounded-full bg-primary" aria-hidden="true" />
                          <span className="sr-only">Unread: </span>
                        </>
                      )}
                      <span id={`notif-heading-${n.id}`} className={cn("truncate text-sm", !n.read && "font-medium")}>
                        {meta.heading}
                      </span>
                      {n.count > 1 && (
                        <Badge variant="secondary" className="shrink-0 px-1.5 py-0 text-[10px]">
                          ×{n.count} today
                        </Badge>
                      )}
                    </div>
                    <span
                      className={cn("text-xs text-muted-foreground", meta.wide && "whitespace-normal")}
                    >
                      {meta.subtitle}
                    </span>
                  </div>
                </DropdownMenuItem>
                {n.kind === "reminder" && (
                  <DropdownMenuItem
                    title={`Snooze ${meta.heading} for 1 hour`}
                    aria-label="Snooze 1 hour"
                    aria-describedby={`notif-heading-${n.id}`}
                    className="flex size-11 min-h-[44px] min-w-[44px] shrink-0 items-center justify-center p-0 text-muted-foreground"
                    onSelect={(e) => {
                      e.preventDefault(); // Stay open, for the next reminder.
                      snooze.mutate({ id: n.id, minutes: 60 });
                    }}
                  >
                    <Clock className="size-4" aria-hidden="true" />
                  </DropdownMenuItem>
                )}
              </div>
            );
          })
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className="justify-center text-[12px] font-semibold text-primary"
          onSelect={() => navigate("/notifications")}
        >
          View all →
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>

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
    </>
  );
}
