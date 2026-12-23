import { useMutation } from "@tanstack/react-query";
import { useContext, useState } from "react";
import { toast } from "sonner";
import { reauthErrorMessage } from "@/components/ReauthFields";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { REAUTH_NOT_SETTLED } from "@/lib/api";
import { shareFamilyKeyWithMember } from "@/lib/opaqueAccount";
import { formatDate } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";

export const SHARE_KEY_TITLE = "Share access to this family's records?";
export const SHARE_KEY_CHECK =
  "Only continue if this is the person you invited. Their sign-in details come from this server, so check the name and email before you share.";
/** The limit, stated before the click: a shared key cannot be taken back. */
export const SHARE_KEY_LIMIT =
  "Sharing gives this person the family's key. It can't be taken back: removing them later stops their sign-in, but the only way to lock out a copy of the key is to change it, which the app can't do yet.";
/** Shown when the person is waiting because they reset their password, not because they are new. */
export const SHARE_KEY_RESET_CHECK =
  "This person reset their password, so they need the key again. Check with them in person or by phone that it was them before you share.";
export const shareKeyResetLine = (day: string) => `Reset on ${formatDate(day)}`;

/**
 * An owner or admin shares the family's key with ONE member who is waiting for it. Nothing is
 * shared automatically: the dialog names the person (name and email), and only the explicit
 * button sends. The sharer's password opens their own keys on this device; it is not sent.
 */
export function ShareFamilyKeyDialog({ familyId, member, resetOn, open, onOpenChange, onShared }: {
  familyId: string;
  member: { user_id: string; display_name: string; email: string };
  /** The day this member reset their password (YYYY-MM-DD), when that is why they wait. */
  resetOn?: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onShared: () => void;
}) {
  const email = useContext(AuthContext)?.user?.email;
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const share = useMutation({
    mutationFn: () => {
      if (!email) throw new Error("Sign in again to continue.");
      return shareFamilyKeyWithMember({ familyId, memberUserId: member.user_id, email, password });
    },
    onMutate: () => setError(null),
    onSuccess: ({ settled }) => {
      setPassword("");
      toast.success(`Access shared with ${member.display_name}`);
      // Shared, but the password check could not be confirmed with the server: say so.
      if (!settled) toast.warning(REAUTH_NOT_SETTLED);
      onShared();
      onOpenChange(false);
    },
    onError: (err) => setError(reauthErrorMessage(err) ?? (err instanceof Error ? err.message : "Could not share access.")),
  });
  const close = (next: boolean) => {
    if (share.isPending) return;
    if (!next) { setPassword(""); setError(null); }
    onOpenChange(next);
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="sm:max-w-md" aria-busy={share.isPending}>
        <DialogHeader>
          <DialogTitle>{SHARE_KEY_TITLE}</DialogTitle>
          <DialogDescription>{SHARE_KEY_CHECK}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (!share.isPending && password) share.mutate(); }}>
          <dl className="rounded-lg border bg-muted/40 p-3 text-sm">
            <dt className="text-xs font-medium text-muted-foreground">You are sharing with</dt>
            <dd className="font-semibold">{member.display_name}</dd>
            <dd className="break-all text-muted-foreground">{member.email}</dd>
            {resetOn && <dd className="mt-1 font-medium">{shareKeyResetLine(resetOn)}</dd>}
          </dl>
          {resetOn && <p className="text-sm">{SHARE_KEY_RESET_CHECK}</p>}
          <p className="text-sm text-muted-foreground">{SHARE_KEY_LIMIT}</p>
          <Field label="Your password" htmlFor="share-key-password" hint="Used on this device to open your keys. It is not sent.">
            <Input id="share-key-password" type="password" autoComplete="current-password" required
              value={password} onChange={(e) => setPassword(e.target.value)} disabled={share.isPending} />
          </Field>
          <FormError message={error} />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" disabled={share.isPending} onClick={() => close(false)}>Cancel</Button>
            <Button type="submit" disabled={share.isPending || !password}>
              {share.isPending && <Spinner decorative className="size-4 text-primary-foreground" />}
              Share access
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
