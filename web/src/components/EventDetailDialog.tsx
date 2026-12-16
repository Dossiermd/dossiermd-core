import { useCallback, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { RegimenEventDisplayProvider, useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";
import { EventDetailBody } from "@/components/EventDetail";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import type { CalendarEvent } from "@/lib/types";

/**
 * Full details for one calendar event, shown as a modal when you click it
 * anywhere (SchedulePage, CalendarWidget, PersonTimeline). The body + all actions
 * live in the shared {@link EventDetailBody} so the dialog and the routable
 * {@link EventPage} stay identical. Title/description are visually-hidden here
 * (the body renders the visible heading) but kept for dialog accessibility.
 */
export function EventDetailDialog(props: { familyId: string; event: CalendarEvent | null; memberName: string; onOpenChange: (open: boolean) => void; returnFocus?: () => void }) {
  return <RegimenEventDisplayProvider familyId={props.familyId}><EventDialogContent {...props} /></RegimenEventDisplayProvider>;
}
function EventDialogContent({
  familyId,
  event,
  memberName,
  onOpenChange,
  returnFocus,
}: {
  familyId: string;
  event: CalendarEvent | null;
  memberName: string;
  onOpenChange: (open: boolean) => void;
  returnFocus?: () => void;
}) {
  const { user } = useAuth();
  return <RetainedEventDetails key={`${sessionEpoch()}|${user?.id}|${familyId}`} familyId={familyId}
    event={event} memberName={memberName} onOpenChange={onOpenChange} returnFocus={returnFocus} />;
}

function RetainedEventDetails({ familyId, event, memberName, onOpenChange, returnFocus }: Parameters<typeof EventDetailDialog>[0]) {
  const [entries, setEntries] = useState<{ event: CalendarEvent; memberName: string }[]>([]);
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    if (event) setEntries((old) => [...old.filter((e) => e.event.id !== event.id), { event, memberName }]);
  }, [event, memberName]);
  useEffect(() => {
    const clear = () => { setEntries([]); setPending({}); setConfirmLeave(false); setGeneration((n) => n + 1); onOpenChange(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, [onOpenChange]);
  const report = useCallback((id: string, value: boolean) => setPending((old) => old[id] === value ? old : { ...old, [id]: value }), []);
  const close = () => {
    if (event && pending[event.id]) setConfirmLeave(true);
    else onOpenChange(false);
  };
  const retained = entries.filter((entry) => entry.event.id === event?.id || pending[entry.event.id]);
  return <>
    {retained.map((entry) => <RetainedEventBody key={`${generation}|${entry.event.id}`} familyId={familyId}
      event={entry.event} memberName={entry.memberName} visible={entry.event.id === event?.id} report={report}
      close={close} returnFocus={returnFocus}
      onDone={() => {
        setEntries((old) => old.filter((e) => e.event.id !== entry.event.id));
        report(entry.event.id, false);
        if (event?.id === entry.event.id) onOpenChange(false);
      }} />)}
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. If you reload or leave the page, check your saved history before starting a new entry."
      confirmLabel="Leave form" onConfirm={() => { setConfirmLeave(false); onOpenChange(false); }} />
  </>;
}

function RetainedEventBody({ familyId, event, memberName, visible, report, onDone, close, returnFocus }: {
  familyId: string; event: CalendarEvent; memberName: string; visible: boolean;
  report: (id: string, pending: boolean) => void; onDone: () => void;
  close: () => void; returnFocus?: () => void;
}) {
  const onPendingChange = useCallback((pending: boolean) => report(event.id, pending), [event.id, report]);
  const { display, feedback } = useLiveRegimenDisplay();
  // Keep the submitting component outside the modal subtree: Radix unmounts that subtree
  // when closed. Only its controlled fields/presentation are rebuilt on reopening.
  return <EventDetailBody inDialog familyId={familyId} event={event} memberName={memberName}
    onDone={onDone} onPendingChange={onPendingChange} renderContent={(content) =>
      <Dialog open={visible} onOpenChange={(open) => !open && close()}>
        <DialogContent onCloseAutoFocus={returnFocus ? e => { e.preventDefault(); returnFocus(); } : undefined}>
          {feedback}
          <DialogTitle className="sr-only">{display(event).title}</DialogTitle>
          <DialogDescription className="sr-only">Event details and actions</DialogDescription>
          {content}
        </DialogContent>
      </Dialog>} />;
}
