import { useMutation, useQueryClient } from "@tanstack/react-query";
import { UserCheck } from "lucide-react";
import { useState } from "react";
import { ConnectionScopeNotice } from "@/components/ConnectionScopeNotice";
import { InviteLinkResult } from "@/components/InviteLinkResult";
import { BRIDGE_REQUEST_HINT, BRIDGE_REQUEST_LABEL } from "@/components/MoveOutDialog";
import { type Retention, RetentionChooser } from "@/components/RetentionChooser";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { friendlyClaimError } from "@/lib/invites";
import type { Invitation, Member } from "@/lib/types";

/**
 * Invite a MANAGED person (no login) to set up their OWN account and take their health
 * record with them. The mirror image of `GiveLoginAccessDialog` — that gives them a login
 * *in this family*, sharing its records; this hands the record over and lets them leave
 * with it. The result is an invite link to share (InviteLinkResult, which also says truthfully
 * whether an email went out); nothing moves until they accept, and the new family's recovery
 * phrase is shown ONCE to THEM, never here.
 */
export function GraduateDialog({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [retention, setRetention] = useState<Retention>("full_copy");
  const [keepConnected, setKeepConnected] = useState(true);
  // The created invitation, kept whole: its one-time raw token and what happened to the email
  // (`email_delivery`) are both shown in the result, in memory only.
  const [created, setCreated] = useState<Invitation | null>(null);

  const mutation = useMutation({
    mutationFn: () =>
      withSharingAuth(familyId, (stepUp) => api.createGraduationInvite(familyId, member.id, {
        email,
        retention,
        create_connection: keepConnected,
      }, { stepUp })),
    onSuccess: (inv) => {
      setCreated(inv);
      void qc.invalidateQueries({ queryKey: ["invitations", familyId] });
    },
  });
  // A 409 `person_reserved:` (their journal is sealed to an earlier login) becomes plain
  // language — never the machine code. Shown in the form: a refusal says what to change first.
  const error = mutation.error &&
    (mutation.error instanceof ApiError ? friendlyClaimError(mutation.error.message) : "Could not create the invite.");

  const reset = () => {
    setEmail("");
    setRetention("full_copy");
    setKeepConnected(true);
    setCreated(null);
    mutation.reset();
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="h-auto flex-wrap whitespace-normal py-1">
          <UserCheck /> Set up their own account
        </Button>
      </DialogTrigger>
      <DialogContent>
        {created ? (
          <InviteLinkResult
            token={created.token}
            linkKey={created.link_key}
            email={created.email}
            name={member.display_name}
            delivery={created.email_delivery}
            onDone={() => {
              setOpen(false);
              reset();
            }}
          >
            <p className="text-sm text-muted-foreground">Nothing here changes until they accept.</p>
          </InviteLinkResult>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              mutation.mutate();
            }}
          >
            <DialogHeader>
              <DialogTitle>Set {member.display_name} up with their own account</DialogTitle>
              <DialogDescription>
                You'll get a link to send {member.display_name}. It lets them start their own family
                with a copy of their records, which they can keep private. Nothing changes until they accept.
              </DialogDescription>
            </DialogHeader>
            <div className="mt-4 space-y-4">
              <Field label="Their email" htmlFor="graduate-email">
                <Input
                  id="graduate-email"
                  type="email"
                  required
                  autoFocus
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </Field>
              <RetentionChooser value={retention} onChange={setRetention} handover />
              <label
                htmlFor="graduate-keep-connected"
                className="flex items-start justify-between gap-4 rounded-lg border p-4"
              >
                <div className="min-w-0">
                  <p className="text-sm font-medium">{BRIDGE_REQUEST_LABEL}</p>
                  <p className="mt-0.5 text-sm text-muted-foreground">
                    {BRIDGE_REQUEST_HINT}
                  </p>
                </div>
                <Switch
                  id="graduate-keep-connected"
                  aria-label={BRIDGE_REQUEST_LABEL}
                  checked={keepConnected}
                  onCheckedChange={setKeepConnected}
                />
              </label>
              {/* Accepting with this on sends a pending request and person suggestion.
                  The scope previews sharing after both confirmations.
                  Kept outside the <label>, so
                  clicking or selecting the notice never flips the switch. */}
              {keepConnected && (
                <ConnectionScopeNotice stage="link" otherFamilyName="their new family" />
              )}
              <FormError message={error} />
              <Button type="submit" className="w-full" disabled={mutation.isPending}>
                {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
                Create invite
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
