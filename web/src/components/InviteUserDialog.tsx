import { friendlyClaimError } from "@/lib/invites";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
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
import { Input, Select } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { roleLabel } from "@/lib/roles";
import type { Invitation, Role } from "@/lib/types";

const NEW_PERSON = "__new__";

/**
 * Invite someone to the family with a login and a role. You pick an existing tracked
 * person (so their history attaches to their new login) or add a new person — either
 * way we set their name, so they never type it on accept. The result is an invite link to
 * share (InviteLinkResult), which also says truthfully whether an email went out.
 */
export function InviteUserDialog({
  familyId,
  canGrantOwner = false,
}: {
  familyId: string;
  canGrantOwner?: boolean;
}) {
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [person, setPerson] = useState(NEW_PERSON); // a member id, or NEW_PERSON
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  // The created invitation, kept whole: its one-time raw token and what happened to the email
  // (`email_delivery`) are both shown in the result, in memory only.
  const [created, setCreated] = useState<Invitation | null>(null);
  const [submittedName, setSubmittedName] = useState("");

  // Tracked people who don't yet have their own login — the claimable candidates.
  // A linked person (shared in from a connected account) already has their own
  // account, so they're never claimable here.
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: open,
  });
  const claimable = (members.data ?? []).filter((m) => !m.user_id && !m.linked_unit_name && !m.is_deceased);
  const roleHint: Record<Role, string> = {
    viewer: "Can read all non-private records in this family, but cannot add or change anything.",
    member: "Can read, add, and edit records for any family member.",
    admin: "Can manage users, settings, and records for any family member.",
    owner: "Full control, including managing owners, settings, and deleting this family.",
  };
  const addingNew = person === NEW_PERSON;

  const write = useFormWrite<Parameters<typeof api.inviteMember>[1], Invitation>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "invitations" },
    failureMessage: (error) => error instanceof ApiError && error.status === 409 ? friendlyClaimError(error.message) : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await withSharingAuth(snapshot.owner.familyId, (stepUp) => api.inviteMember(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key, stepUp },
    )) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      setCreated(ack.result);
      setSubmittedName(snapshot.body.name ?? "");
      qc.invalidateQueries({ queryKey: ["invitations", snapshot.owner.familyId] });
      qc.invalidateQueries({ queryKey: ["members", snapshot.owner.familyId] });
    },
  });

  const sendInvite = () => {
    const body: Parameters<typeof api.inviteMember>[1] = addingNew ? { email, role, name } : { email, role, member_id: person };
    write.correct(body);
    void write.submit(body);
  };

  // The person the saved invitation is for, never the form. Until the list has a new person, the
  // name that was sent; a whitespace-only one falls back to "them" (inviteDeliveryMessage).
  const invitedName = created
    ? members.data?.find((m) => m.id === created.member_id)?.display_name ?? (submittedName.trim() || null)
    : null;

  const reset = () => {
    setPerson(NEW_PERSON);
    setName("");
    setEmail("");
    setRole("member");
    setCreated(null);
    setSubmittedName("");
    write.clear();
    setReviewed(false);
  };

  const ownerScope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ownerScope]);
  useEffect(() => {
    const clear = () => { setEmail(""); setCreated(null); setSubmittedName(""); setConfirmLeave(false); setReviewed(false); setName(""); setPerson(NEW_PERSON); setRole("member"); };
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

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      <DialogTrigger asChild>
        <Button>
          <UserPlus /> Invite user
        </Button>
      </DialogTrigger>
      <DialogContent>
        {created ? (
          <InviteLinkResult
            token={created.token}
            email={created.email}
            name={invitedName}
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
              <DialogTitle>Invite a user</DialogTitle>
              <DialogDescription>
                {user?.email_configured === false
                  ? "Email isn't set up here, so you'll get an invite link to share with them. They set up their own login and join your family."
                  : "We'll email them an invite to set up their own login and join your family."}{" "}
                Their name will already be filled in.
              </DialogDescription>
            </DialogHeader>
            <div className="mt-4 space-y-4">
              <fieldset disabled={write.editsLocked} className="space-y-4">
              <Field label="Who" htmlFor="iu-person" hint="Pick someone you already track, or add a new person.">
                <Select id="iu-person" value={person} onChange={(e) => setPerson(e.target.value)}>
                  <option value={NEW_PERSON}>+ Add a new person…</option>
                  {claimable.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                    </option>
                  ))}
                </Select>
              </Field>
              {addingNew && (
                <Field label="Name" htmlFor="iu-name">
                  <Input
                    id="iu-name"
                    required
                    autoFocus
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Sam Carter"
                  />
                </Field>
              )}
              <Field label="Email" htmlFor="iu-email">
                <Input
                  id="iu-email"
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </Field>
              <Field label="Role" htmlFor="iu-role" hint={roleHint[role]}>
                <Select id="iu-role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  <option value="viewer">{roleLabel("viewer")}</option>
                  <option value="member">{roleLabel("member")}</option>
                  <option value="admin">{roleLabel("admin")}</option>
                  {canGrantOwner && <option value="owner">{roleLabel("owner")}</option>}
                </Select>
              </Field>
              <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                Invited logins can see all non-private records in this family (except private journals).
              </p>
              </fieldset>
              <FormWriteError id="invite-write-error" write={write} onRetry={write.retry} />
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
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
    </>
  );
}
