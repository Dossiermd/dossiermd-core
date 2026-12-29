import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { CopyRow } from "@/components/ui/copy-row";
import { DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { invitationLink, inviteDeliveryMessage, inviteInboxRequirement } from "@/lib/invites";
import type { EmailDelivery } from "@/lib/types";

/**
 * The one "invite created" result panel, shared by every invite flow (invite a user, give a
 * person a login, graduation invite, resend). Renders INSIDE the caller's `DialogContent`, whose
 * title it is.
 *
 * The description is `inviteDeliveryMessage` — it never claims an email was delivered — and the
 * link is the canonical CopyRow, so a refused copy says so instead of ticking. This is the ONLY
 * place the accept-invite URL is built. The token is the one-time raw token the API just returned
 * to this admin; it is shown, never stored or logged.
 */
export function InviteLinkResult({
  token,
  linkKey,
  email,
  name,
  delivery,
  title = "Invite created",
  children,
  onDone,
}: {
  /** Absent on a REPLAYED create (Idempotency-Key): the server stores only the token's
   *  hash, so the link of an invite a lost response already created can't be shown again. */
  token: string | null | undefined;
  /** A handover link's key (`link_key`), which no email carries. */
  linkKey?: string | null;
  email: string;
  name?: string | null;
  delivery?: EmailDelivery | null;
  title?: string;
  children?: ReactNode;
  onDone: () => void;
}) {
  const link = token ? invitationLink(window.location.origin, token, linkKey) : null;
  const outcome = link
    ? inviteDeliveryMessage(delivery, name, email, !!linkKey)
    : `The invite for ${email} was already created, but its link can't be shown again here — use Resend on their invite on the Users page for a fresh one.`;
  return (
    <>
      <DialogHeader className="min-w-0 [overflow-wrap:anywhere]">
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{outcome}</DialogDescription>
      </DialogHeader>
      <p className="text-sm text-muted-foreground">{inviteInboxRequirement()}</p>
      {children}
      {link && <CopyRow label="Invite link" value={link} wrap />}
      <Button className="mt-2 w-full" onClick={onDone}>
        Done
      </Button>
    </>
  );
}
