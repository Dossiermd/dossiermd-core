import { Eye, EyeOff } from "lucide-react";
import { useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { AuthContext } from "@/providers/AuthProvider";
import { RECENT_AUTH_TITLE, RECENT_AUTH_DESCRIPTION, RECENT_AUTH_FACTOR } from "@/lib/recentAuth";
// Twins: Android ui/RecentAuthDialog.kt ↔ iOS Screens/RecentAuthDialog.swift.
// Retain credentials through admission refusals; clear when completion/cancellation closes the dialog.
// `preferPasskey`: a passkey-only account, or a `passkey_required` refusal, puts focus on
// "Use a passkey" instead of the password field, and makes it the main button.
// `passkeyOffered`: false once the account is known to have no passkey.
// `ownerFields`: the emailed sign-in code lifts a wait after too many tries and never replaces the
// password, so with `ownerNeeded` it appears only when there is a wait, then stays until close.
export function RecentAuthDialog({ open, description = RECENT_AUTH_DESCRIPTION, factorRequired, busy, error, onPassword, onPasskey, onCancel, passwordDisabled = false, passkeyDisabled = false, ownerFields, ownerNeeded = true, preferPasskey = false, passkeyOffered = true }: {
  preferPasskey?: boolean;
  passkeyOffered?: boolean;
  ownerFields?: ReactNode;
  ownerNeeded?: boolean;
  open: boolean;
  description?: string;
  factorRequired: boolean;
  busy: boolean;
  error: string | null;
  onPassword: (password: string, totp_code?: string) => void;
  onPasskey: (totp_code?: string) => void;
  onCancel: () => void;
  passwordDisabled?: boolean;
  passkeyDisabled?: boolean;
}) {
  const [password, setPassword] = useState("");
  const [factor, setFactor] = useState("");
  const [visible, setVisible] = useState(false);
  const [ownerShown, setOwnerShown] = useState(false);
  const email = useContext(AuthContext)?.user?.email;
  const input = useRef<HTMLInputElement>(null);
  const passkeyButton = useRef<HTMLButtonElement>(null);
  const first = () => (preferPasskey && passkeyButton.current && !passkeyButton.current.disabled ? passkeyButton : input).current;
  const trigger = useRef<HTMLElement | null>(null);
  const focusObserver = useRef<MutationObserver | null>(null);
  useEffect(() => () => focusObserver.current?.disconnect(), []);
  useEffect(() => { if (open) {
    const active = document.activeElement as HTMLElement;
    // A typed 428 can reopen before its disabled trigger can receive focus.
    if (!trigger.current?.isConnected || (active !== document.body && !active.closest('[role="dialog"]'))) trigger.current = active;
  } else {
    setPassword("");
    setFactor("");
    setVisible(false);
    setOwnerShown(false);
  } }, [open]);
  useEffect(() => { if (open && ownerNeeded) setOwnerShown(true); }, [open, ownerNeeded]);
  useEffect(() => {
    if (open && !busy) first()?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, busy, preferPasskey]);
  return <Dialog open={open} onOpenChange={(next) => { if (!next)
    onCancel(); }}>
  <DialogContent className="max-h-[90dvh] overflow-y-auto" aria-busy={busy} onOpenAutoFocus={(event) => { event.preventDefault(); first()?.focus(); }} onCloseAutoFocus={(event) => {
      event.preventDefault();
      focusObserver.current?.disconnect();
      const target = trigger.current;
      if (!target)
        return;
      const restore = () => {
        if (!target.isConnected) {
          focusObserver.current?.disconnect();
          return;
        }
        if (!target.matches(":disabled")) {
          target.focus();
          focusObserver.current?.disconnect();
        }
      };
      // The admitted download keeps its trigger disabled until the body finishes.
      focusObserver.current = new MutationObserver(restore);
      focusObserver.current.observe(target, { attributes: true, attributeFilter: ["disabled"] });
      restore();
    }}>
   <DialogHeader><DialogTitle>{RECENT_AUTH_TITLE}</DialogTitle><DialogDescription>{description}</DialogDescription></DialogHeader>
   <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (!busy && !passwordDisabled) {
    onPassword(password, factor || undefined);
  } }}>
    {/* Tells a password manager which account this is, so it doesn't fill in another one's password. */}
    <input type="text" name="username" autoComplete="username" value={email ?? ""} readOnly hidden />
    <div>
     <div className="space-y-4">
      <Field label="Current password" htmlFor="recent-password">
       <div className="relative">
        <Input ref={input} id="recent-password" className="pr-10" type={visible ? "text" : "password"} autoComplete="current-password" aria-describedby="recent-auth-error" value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy}/>
        <button type="button" disabled={busy} onClick={() => setVisible(!visible)} aria-label={visible ? "Hide password" : "Show password"} className="absolute inset-y-0 right-0 grid w-10 place-items-center text-muted-foreground hover:text-foreground">
         {visible ? <EyeOff className="size-4"/> : <Eye className="size-4"/>}
        </button>
       </div>
      </Field>
      {factorRequired && <Field label="Authenticator or recovery code" htmlFor="recent-factor" hint={RECENT_AUTH_FACTOR}><Input id="recent-factor" autoComplete="one-time-code" value={factor} onChange={(e) => setFactor(e.target.value)} disabled={busy}/></Field>}
     </div>
     <div id="recent-auth-error" aria-live="polite" aria-atomic="true" className="text-sm text-destructive">{error && <p className="pt-2">{error}</p>}</div>
    </div>
    {ownerShown && ownerFields}
    <div className="flex flex-col gap-2">
     <Button type="submit" variant={preferPasskey ? "outline" : "default"} disabled={busy || passwordDisabled || !password || (factorRequired && !factor)}>Confirm</Button>
     {(passkeyOffered || preferPasskey) && <Button ref={passkeyButton} type="button" variant={preferPasskey ? "default" : "outline"} disabled={busy || passkeyDisabled || (factorRequired && !factor)} onClick={() => { onPasskey(factor || undefined); }}>Use a passkey</Button>}
     <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
    </div>
   </form>
  </DialogContent>
 </Dialog>;
}
