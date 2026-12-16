import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { RECENT_AUTH_TITLE, RECENT_AUTH_DESCRIPTION, RECENT_AUTH_FACTOR } from "@/lib/recentAuth";
// Twins: Android ui/RecentAuthDialog.kt ↔ iOS Screens/RecentAuthDialog.swift.
// Retain credentials through admission refusals; clear when completion/cancellation closes the dialog.
// `preferPasskey`: a passkey-only account, or a `passkey_required` refusal, puts focus on
// "Use a passkey" instead of the password field.
export function RecentAuthDialog({ open, description = RECENT_AUTH_DESCRIPTION, factorRequired, busy, error, onPassword, onPasskey, onCancel, passwordDisabled = false, passkeyDisabled = false, ownerFields, preferPasskey = false }: {
  preferPasskey?: boolean;
  ownerFields?: ReactNode;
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
  const input = useRef<HTMLInputElement>(null);
  const passkeyButton = useRef<HTMLButtonElement>(null);
  const first = () => (preferPasskey && !passkeyButton.current?.disabled ? passkeyButton : input).current;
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
  } }, [open]);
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
    <Field label="Current password" htmlFor="recent-password"><Input ref={input} id="recent-password" type={visible ? "text" : "password"} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy}/></Field>
    <Button type="button" variant="ghost" disabled={busy} onClick={() => setVisible(!visible)}>{visible ? "Hide password" : "Show password"}</Button>
    {factorRequired && <><p>{RECENT_AUTH_FACTOR}</p><Field label="Authenticator or recovery code" htmlFor="recent-factor"><Input id="recent-factor" autoComplete="one-time-code" value={factor} onChange={(e) => setFactor(e.target.value)} disabled={busy}/></Field></>}
    {ownerFields}
    <div aria-live="polite" aria-atomic="true">{error}</div>
    <div className="flex flex-col gap-2">
     <Button type="submit" disabled={busy || passwordDisabled || !password || (factorRequired && !factor)}>Confirm</Button>
     <Button ref={passkeyButton} type="button" variant="outline" disabled={busy || passkeyDisabled || (factorRequired && !factor)} onClick={() => { onPasskey(factor || undefined); }}>Use a passkey</Button>
     <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
    </div>
   </form>
  </DialogContent>
 </Dialog>;
}
