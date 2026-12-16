import { useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { Button } from "./ui/button";
import { Field } from "./ui/label";
import { Input } from "./ui/input";
import { FormError } from "./ui/form-error";

/** An expired link is evidence for new mail, never renewed reset authority. */
export function InboxResetRequest({ token, initialEmail = "" }: { token: string; initialEmail?: string }) {
  const [email, setEmail] = useState(initialEmail);
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  const [message, setMessage] = useState<string | null>(null);
  const retry = useAuthRetry(token);
  return <div className="space-y-3">
    <Field label="Email for a new reset link" htmlFor="inbox-reset-email"><Input id="inbox-reset-email" type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} /></Field>
    <FormError message={retry.message("resend")} />
    {message && <p role="status" className="text-sm">{message}</p>}
    <Button type="button" variant="outline" disabled={busy || !email.trim() || !retry.canRetry("resend")} onClick={async () => {
      if (flight.current || !retry.canRetry("resend")) return;
      flight.current = true; setBusy(true); setMessage(null);
      try {
        await api.requestPasswordReset(email.trim(), { prior_mail_token: token });
        setMessage("If that email has an account, we've sent a reset link. Open it to choose a new password.");
      } catch (e) { if (!retry.record("resend", e)) setMessage(e instanceof Error ? e.message : "Could not request a reset link. Try again."); }
      finally { flight.current = false; setBusy(false); }
    }}>{retry.label("resend", "Email me a new reset link")}</Button>
  </div>;
}
