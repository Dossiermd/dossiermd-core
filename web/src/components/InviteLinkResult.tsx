import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { CopyRow } from "@/components/ui/copy-row";
import { DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { invitationLink, inviteDeliveryMessage, inviteInboxRequirement } from "@/lib/invites";
import type { EmailDelivery } from "@/lib/types";

/**
 * The one "invite created" result panel, shared by every invite flow (invite a user, give a
 * person a login, graduation invite, resend). Renders INSIDE the caller's `DialogContent`, whose
 * title it is, or `inline` where there is no dialog above it: a setup step, which `FollowUpHost`
 * mounts outside the wizard's dialog, and a dialog title there throws.
 *
 * The description is `inviteDeliveryMessage` — it never claims an email was delivered — and the
 * link is the canonical CopyRow, so a refused copy says so instead of ticking. This is the ONLY
 * place the accept-invite URL is built. The token is the one-time raw token the API just returned
 * to this admin; it is shown, never stored or logged.
 */
export function InviteLinkResult({
  token,
  email,
  name,
  delivery,
  title = "Invite created",
  inline = false,
  children,
  onDone,
}: {
  /** Absent on a REPLAYED create (Idempotency-Key): the server stores only the token's
   *  hash, so the link of an invite a lost response already created can't be shown again. */
  token: string | null | undefined;
  email: string;
  name?: string | null;
  delivery?: EmailDelivery | null;
  title?: string;
  inline?: boolean;
  children?: ReactNode;
  onDone: () => void;
}) {
  const link = token ? invitationLink(window.location.origin, token) : null;
  const outcome = link
    ? inviteDeliveryMessage(delivery, name, email)
    : `The invite for ${email} was already created, but its link can't be shown again here — use Resend on their invite on the Users page for a fresh one.`;
  return (
    <>
      {inline ? (
        <div className="mb-2 min-w-0 space-y-1.5 [overflow-wrap:anywhere]">
          <h3 className="font-medium">{title}</h3>
          <p className="text-sm text-muted-foreground">{outcome}</p>
        </div>
      ) : (
        <DialogHeader className="min-w-0 [overflow-wrap:anywhere]">
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{outcome}</DialogDescription>
        </DialogHeader>
      )}
      <p className="text-sm text-muted-foreground">{inviteInboxRequirement()}</p>
      {children}
      {link && <CopyRow label="Invite link" value={link} wrap />}
      <Button className="mt-2 w-full" onClick={onDone}>
        Done
      </Button>
    </>
  );
}
