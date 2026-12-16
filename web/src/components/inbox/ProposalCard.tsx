import { useFormatPreferences } from "@/lib/formatPreferences";
import { Pencil } from "lucide-react";
import { useEffect, useState } from "react";
import { AddEventDialog } from "@/components/AddEventDialog";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import {
  proposalActionLabel,
  proposalActions,
  proposalDraft,
  proposalKindLabel,
  proposalZoneNote,
  type InboxProposal,
  type ProposalAction,
  type ProposalChoice,
} from "@/lib/inbox";
import type { Member } from "@/lib/types";
import { effectiveTimeZone, formatClock, formatDate } from "@/lib/utils";

/** One appointment found in a forwarded email: what to do with it, editable in the ONE event form. */
export function ProposalCard({
  familyId,
  members,
  memberId,
  proposal,
  choice,
  onChange,
  disabled = false,
}: {
  familyId: string;
  members: Member[];
  memberId: string;
  proposal: InboxProposal;
  choice: ProposalChoice;
  onChange: (choice: ProposalChoice) => void;
  disabled?: boolean;
}) {
  useFormatPreferences();
  const [editing, setEditing] = useState(false);
  // Disabled (the filing turned private) closes the editor rather than hiding it, so it doesn't
  // reopen by itself once private is off — as on Android and iOS.
  useEffect(() => {
    if (disabled) setEditing(false);
  }, [disabled]);
  const kind = proposalKindLabel(proposal.kind);
  const draft = choice.draft ?? proposalDraft(proposal, memberId);
  const zoneNote = proposalZoneNote(proposal.tz ?? null, effectiveTimeZone() ?? null);
  const when = [
    formatDate(draft.scheduled_for),
    draft.scheduled_time ? formatClock(draft.scheduled_time) : null,
    draft.scheduled_time ? zoneNote : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const details = [
    draft.title,
    draft.location,
    proposal.clinician !== draft.title ? proposal.clinician : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const editable = !disabled && (choice.action === "add" || choice.action === "update");

  return (
    <div className="rounded-xl border border-border p-3">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">{kind}</p>
          <p className="text-[13px]">{when}</p>
          {details && <p className="text-[12.5px] text-muted-foreground">{details}</p>}
        </div>
        {editable && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Edit event"
            onClick={() => setEditing(true)}
          >
            <Pencil />
          </Button>
        )}
      </div>
      <Select
        className="mt-2"
        aria-label={kind}
        value={choice.action}
        disabled={disabled}
        onChange={(e) => onChange({ ...choice, action: e.target.value as ProposalAction })}
      >
        {proposalActions(proposal.kind, proposal.match_event_id != null).map((a) => (
          <option key={a} value={a}>
            {proposalActionLabel(a, proposal.kind, proposal.match_event_id != null)}
          </option>
        ))}
      </Select>
      <AddEventDialog
        familyId={familyId}
        members={members}
        hideTrigger
        open={editing && !disabled}
        onOpenChange={setEditing}
        draft={draft}
        timeNote={zoneNote ?? undefined}
        onSubmitDraft={(d) => onChange({ ...choice, draft: { ...d, member_id: memberId } })}
      />
    </div>
  );
}
