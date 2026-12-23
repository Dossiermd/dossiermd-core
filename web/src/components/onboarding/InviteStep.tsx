import { useQueryClient } from "@tanstack/react-query";
import { useContext, useEffect, useRef, useState } from "react";
import { FormWriteError } from "@/components/FormWriteError";
import { InviteLinkResult } from "@/components/InviteLinkResult";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { friendlyClaimError } from "@/lib/invites";
import { roleLabel, useUnitRole } from "@/lib/roles";
import type { Invitation, Role } from "@/lib/types";
import { isDefiniteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, useReportDirty, useReportWritePending } from "./contexts";
import type { FollowUpProps } from "./followUps";

type Body = Parameters<typeof api.inviteMember>[1];

/** Follow-up step: give a partner or relative their own login (email + role), through the same
 *  call as `InviteUserDialog`, and show the shared invite result (link + truthful delivery line). */
export function InviteStep({ familyId, self, onDone }: FollowUpProps) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const { isOwner } = useUnitRole();
  const epoch = sessionEpoch();
  const addRecap = useContext(StarterRecapContext);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [created, setCreated] = useState<Invitation | null>(null);
  useReportDirty(email.trim() !== "" || role !== "member");

  const write = useFormWrite<Body, Invitation>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "invitations" },
    // Nothing was stored on a definite refusal: the typed values stay editable under the same key.
    correctable: isDefiniteRefusal,
    // The server's plain sentence (seat limit, permission, already a member, ...).
    failureMessage: (failure) =>
      failure instanceof ApiError && [400, 403, 409].includes(failure.status)
        ? friendlyClaimError(failure.message) : null,
    // An invite hands records to someone else: the sharing step-up wraps it, as in
    // GiveLoginAccessDialog / InviteUserDialog.
    send: async (snapshot) => ({ outcome: "confirmed", result: await withSharingAuth(snapshot.owner.familyId, (stepUp) => api.inviteMember(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key, stepUp },
    )) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      setCreated(ack.result);
      addRecap({ kind: "invite", id: ack.result.id, label: snapshot.body.email, href: "/users" });
      qc.invalidateQueries({ queryKey: ["invitations", snapshot.owner.familyId] });
      qc.invalidateQueries({ queryKey: ["members", snapshot.owner.familyId] });
      setEmail("");
    },
  });

  const reset = () => { setEmail(""); setRole("member"); setCreated(null); };
  const ownerScope = [familyId, self.id, user?.id, epoch].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset();
  }, [ownerScope]);
  useEffect(() => {
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useReportWritePending(write.snapshot !== null);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  if (created) {
    return (
      <div className="w-full text-left">
        <InviteLinkResult inline token={created.token} email={created.email} delivery={created.email_delivery} onDone={onDone} />
      </div>
    );
  }

  const submit = () => {
    if (write.editsLocked) return;
    const body: Body = { email: email.trim(), role };
    write.correct(body);
    void write.submit(body);
  };

  return (
    <div className="w-full space-y-3 text-left" aria-describedby={write.error ? "onboard-invite-error" : undefined}>
      <p className="text-sm text-muted-foreground">
        {user?.email_configured === false
          ? "Email isn't set up here, so you'll get an invite link to share with them. They set up their own login and join your family."
          : "We'll email them an invite to set up their own login and join your family."}
      </p>
      <fieldset disabled={write.busy} className="space-y-3">
        <Field label="Email" htmlFor="ob-inv-email">
          <Input id="ob-inv-email" type="email" placeholder="name@example.com" value={email}
            onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Role" htmlFor="ob-inv-role" hint="Admins can manage users and settings.">
          <Select id="ob-inv-role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
            <option value="viewer">{roleLabel("viewer")}</option>
            <option value="member">{roleLabel("member")}</option>
            <option value="admin">{roleLabel("admin")}</option>
            {isOwner && <option value="owner">{roleLabel("owner")}</option>}
          </Select>
        </Field>
      </fieldset>
      <Button className="w-full" onClick={submit} disabled={write.busy || !email.trim()}>
        {write.busy && <Spinner className="size-4 text-primary-foreground" />} Create invite
      </Button>
      <FormWriteError id="onboard-invite-error" write={write} onRetry={write.retry} />
    </div>
  );
}
