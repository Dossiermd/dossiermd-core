import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, CalendarClock } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";
import { EventDetailBody } from "@/components/EventDetail";
import { Button } from "@/components/ui/button";
import { EmptyState, LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { calendarPath } from "@/lib/calendarRoutes";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Dedicated page for a single calendar event — where the "reminder" notification
 * deep-links. Renders the shared {@link EventDetailBody} (full details + actions)
 * in a focused page layout rather than the calendar list.
 */
export function EventPage() {
  const { eventId } = useParams();
  const { activeUnit } = useUnit();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;

  const events = useQuery({
    // One that is turned off has a page too.
    queryKey: ["events", familyId, "with-off"],
    queryFn: () => api.listEvents(familyId!, { include_off: true }),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  if (!activeUnit) return <LoadingScreen />;
  const event = events.data?.find((e) => e.id === eventId);
  const calendarTarget = calendarPath(event?.member_id);
  const memberName =
    (event && members.data?.find((m) => m.id === event.member_id)?.display_name) ?? "Someone";

  return (
    <div className="mx-auto max-w-[760px]">
      {event && (
        <button
          type="button"
          onClick={() => navigate(calendarTarget)}
          className="mb-3 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground"
        >
          <ArrowLeft className="size-4" /> Back to Calendar
        </button>
      )}

      {events.isLoading || members.isLoading ? (
        <LoadingScreen />
      ) : event && familyId ? (
        <SectionCard className="p-[22px]">
          <EventDetailBody
            familyId={familyId}
            event={event}
            memberName={memberName}
            onDone={() => navigate(calendarTarget)}
          />
        </SectionCard>
      ) : (
        <EmptyState
          icon={<CalendarClock />}
          title="Event not found"
          description="This event may have been removed or already resolved. View all your events instead."
          action={
            <Button variant="outline" onClick={() => navigate("/calendar")}>
              All events
            </Button>
          }
        />
      )}
    </div>
  );
}
