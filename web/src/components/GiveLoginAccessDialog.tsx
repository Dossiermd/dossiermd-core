import { familyAccessNote, friendlyClaimError, giveLoginIntro } from "@/lib/invites";
import { UserCog } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { InviteLinkResult } from "@/components/InviteLinkResult";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useAuth } from "@/providers/AuthProvider";
import type { Invitation, Member } from "@/lib/types";

/**
 * Invite a managed person to claim their record and get their own login. The result is an
 * invite link to share (InviteLinkResult, which also says truthfully whether an email went
 * out); with it they create their account (or log in) and join in one step. Their existing
 * history stays attached to them.
 */
export function GiveLoginAccessDialog({ familyId, member, open: controlledOpen, onOpenChange }: {
  familyId: string;
  member: Member;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(controlledOpen ?? false);
  const open = uncontrolledOpen;
  const setOpen = (next: boolean) => {
    onOpenChange?.(next);
    setUncontrolledOpen(next);
  };
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [email, setEmail] = useState("");
  // The created invitation, kept whole: its one-time raw token and what happened to the email
  // (`email_delivery`) are both shown in the result, in memory only. Its `email` is the address
  // the invite actually went to — a replay ignores the retry's body, so an email corrected after
  // a lost response is not the one that was sent.
  const [created, setCreated] = useState<Invitation | null>(null);


  const write = useFormWrite<Parameters<typeof api.inviteMember>[1], Invitation>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: member.id, endpoint: "invitations" },
    failureMessage: (error) => error instanceof ApiError && error.status === 409 ? friendlyClaimError(error.message) : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await withSharingAuth(snapshot.owner.familyId, (stepUp) => api.inviteMember(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key, stepUp },
    )) }),
    onAcknowledged: (ack) => {
      if (ack.outcome !== "confirmed") return;
      setCreated(ack.result);
    },
  });

  const sendInvite = () => {
    const body: Parameters<typeof api.inviteMember>[1] = { email, role: "member", member_id: member.id };
    write.correct(body);
    void write.submit(body);
  };

  const reset = () => {
    setEmail("");
    setCreated(null);
    write.clear();
    setReviewed(false);
  };

  const ownerScope = [familyId, user?.id, epoch, member.id].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ownerScope]);
  useEffect(() => {
    const clear = () => { setEmail(""); setCreated(null); setConfirmLeave(false); setReviewed(false);  };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);
  const requestOpen = (next: boolean) => {
    if (!next && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next) reset();
  };

  useEffect(() => {
    if (controlledOpen !== undefined && controlledOpen !== open) requestOpen(controlledOpen);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      {controlledOpen === undefined && (
        <DialogTrigger asChild>
          <Button variant="outline" size="sm">
            <UserCog /> Give login access
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        {created ? (
          <InviteLinkResult
            token={created.token}
            email={created.email}
            name={member.display_name}
            delivery={created.email_delivery}
            onDone={() => {
              setOpen(false);
              reset();
            }}
          />
        ) : (
          <form aria-describedby={write.error ? "invite-write-error" : undefined}
            onSubmit={(e) => {
              e.preventDefault();
              if (!write.editsLocked) sendInvite();
            }}
          >
            <DialogHeader>
              <DialogTitle>Give {member.display_name} login access</DialogTitle>
              <DialogDescription>{giveLoginIntro(member.display_name, user?.email_configured !== false)}</DialogDescription>
              <p className="text-sm text-muted-foreground">{familyAccessNote(member.display_name)}</p>
            </DialogHeader>
            <div className="mt-4 space-y-4">
              <fieldset disabled={write.editsLocked} className="space-y-4">
              <Field label="Their email" htmlFor="claim-email">
                <Input
                  id="claim-email"
                  type="email"
                  required
                  autoFocus
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </Field>
              </fieldset>
              <FormWriteError id="invite-write-error" write={write} onRetry={write.editsLocked ? write.retry : sendInvite} />
              {write.snapshot && !write.canRetry && !write.busy && <>
                <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked invitations</Button>
                {reviewed && <>
                  <p>Starting a new invite could send another email if the earlier save completed.</p>
                  <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); }}>Start a new invite</Button>
                </>}
              </>}
              <Button type="submit" className="w-full" disabled={write.editsLocked}>
                {write.busy && <Spinner className="size-4 text-primary-foreground" />}
                Create invite
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      confirmLabel="Leave" cancelLabel="Keep editing"
      onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
