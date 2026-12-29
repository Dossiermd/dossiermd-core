import { useRouteHeading } from "@/components/RouteFocus";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import { EmptyState, LoadingScreen } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { remindersPath } from "@/lib/calendarRoutes";
import { readState, sectionReadError } from "@/lib/readState";
import { useUnitRole } from "@/lib/roles";
import { metricLabel } from "@/lib/schedule";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Landing page for a "log a reading" reminder (tapped from a notification). It
 * resolves the reminder's person + metric and opens the shared
 * `AddMeasurementDialog` pre-filled — logging the reading auto-advances the
 * reminder server-side. Cancel, Done or an ordinary Save (the editor's own close) returns to the
 * Reminders page; "Save & add another" keeps the editor open here — an acknowledged
 * reading only notifies, it never navigates.
 */
export function LogMeasurementPage() {
  const headingRef = useRouteHeading();
  const { eventId } = useParams<{ eventId: string }>();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;

  const events = useQuery({
    queryKey: ["events", familyId],
    queryFn: () => api.listEvents(familyId!),
    enabled: !!familyId,
  });
  const event = events.data?.find((e) => e.id === eventId);
  const remindersTarget = remindersPath(event?.member_id);
  const member = useQuery({
    queryKey: ["member", familyId, event?.member_id],
    queryFn: () => api.getMember(familyId!, event!.member_id),
    enabled: !!familyId && !!event?.member_id,
  });

  // A custom series keeps the unit it was last logged in. A failed read only leaves the unit empty.
  const customName = event?.metric_type === "other" ? event.custom_metric : null;
  const customUnit = useQuery({
    queryKey: ["measurements", familyId, event?.member_id, "last-unit", customName],
    queryFn: async () =>
      (await api.listMeasurements(familyId!, {
        member_id: event!.member_id, metric_type: "other", custom_metric: customName!, limit: 1,
      }))[0]?.unit ?? "",
    enabled: !!familyId && !!event && !!customName,
  });

  // Queries do not retry, so a REJECTED read is not loading: a failed events read fell
  // through to "Reminder not found" — telling the user their reminder was gone — and a failed
  // person read left the spinner below up for good. Each gets its own answer and a way out.
  const reminders = readState(events);
  const person = readState(member);
  if (!activeUnit || reminders.state === "pending") return <LoadingScreen />;

  const back = (
    <Link
      to={remindersTarget}
      className="mb-4 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="size-4" /> Reminders
    </Link>
  );

  if (reminders.state === "unavailable")
    return (
      <div>
        {back}
        <PollReadError
          message={sectionReadError("this reminder")}
          onRetry={() => void events.refetch()}
          checking={false}
        />
      </div>
    );

  if (!event || event.event_type !== "measurement" || !event.metric_type) {
    return (
      <div>
        {back}
        <EmptyState
          title="Reminder not found"
          description="This reminder may have been removed, or isn’t a measurement reminder."
          action={
            <Button variant="outline" onClick={() => navigate("/reminders")}>
              Back to reminders
            </Button>
          }
        />
      </div>
    );
  }

  // Only the first read holds the page: a later one must not close a form that is being filled in.
  if (person.state === "pending" || (customUnit.isLoading && !customUnit.isFetched)) return <LoadingScreen />;
  if (person.state === "unavailable")
    return (
      <div>
        {back}
        <PollReadError
          message={sectionReadError("who this reminder is for")}
          onRetry={() => void member.refetch()}
          checking={false}
        />
      </div>
    );

  return (
    <div>
      {back}
      <h1 ref={headingRef} tabIndex={-1} className="font-serif text-[28px] font-semibold tracking-tight">
        Log {event.custom_metric || metricLabel(event.metric_type)}
      </h1>
      <p className="mt-1 text-sm text-muted-foreground">
        For {person.value.display_name}. Saving records the reading and ticks this reminder off —
        the next one is scheduled automatically.
      </p>
      {/* Logging is a write — viewers get a friendly hint instead of the dialog. */}
      {canEdit ? (
        <AddMeasurementDialog
          familyId={activeUnit.id}
          member={person.value}
          defaultMetric={event.metric_type}
          defaultCustom={event.custom_metric ?? ""}
          initialUnit={customUnit.data}
          open
          hideTrigger
          onOpenChange={(o) => {
            if (!o) navigate(remindersTarget);
          }}
        />
      ) : (
        <p className="mt-4 text-sm text-muted-foreground">
          You have view-only access — you can see reminders but not log readings.
        </p>
      )}
    </div>
  );
}
