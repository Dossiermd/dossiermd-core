import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { CalendarEvent } from "@/lib/types";

/** Beside a reminder that was turned off, on the page it belongs to: turns that one on again, so
 *  nobody has to set up a second. Nothing for one that is on.
 *  TWIN: Android ui/ReminderSchedules.kt ↔ iOS Screens/ReminderSchedules.swift. */
export function TurnOnReminder({ familyId, event }: { familyId: string; event: CalendarEvent }) {
  const qc = useQueryClient();
  const turnOn = useMutation({
    mutationFn: () => api.updateEvent(familyId, event.id, { remind: true }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["events", familyId] });
      void qc.invalidateQueries({ queryKey: ["notifications", familyId] });
    },
    onError: () => toast.error("Couldn’t turn this reminder on. Try again."),
  });
  if (event.remind !== false) return null;
  return (
    <Button variant="outline" size="sm" disabled={turnOn.isPending} onClick={() => turnOn.mutate()}>
      Turn on
    </Button>
  );
}
