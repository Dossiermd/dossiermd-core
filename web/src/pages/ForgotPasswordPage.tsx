import { normalizeSigninCode } from "@/lib/authMessages";
import { ArrowLeft, KeyRound } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { RecoveryWaitingNotice } from "@/components/RecoveryWaitingNotice";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { FormError } from "@/components/ui/form-error";
import { useAuthRetry } from "@/lib/useAuthRetry";

/** Request a password-reset link. Always shows the same confirmation (no account
 *  enumeration); the emailed link lands on /reset. */
export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [priorCode, setPriorCode] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const retry = useAuthRetry(email.trim().toLowerCase());
  const action = normalizeSigninCode(priorCode) ? "owner-reset" : "request";

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry(action)) return;
    const code = priorCode ? normalizeSigninCode(priorCode) : undefined;
    if (priorCode && !code) { setError("Enter the sign-in code from your email."); return; }
    setBusy(true);
    setError(null);
    try {
      if (code) await api.requestPasswordReset(email, { prior_signin_code: code });
      else await api.requestPasswordReset(email);
      setPriorCode("");
      retry.clear(action);
      setSent(true);
    } catch (err) {
      if (!retry.record(action, err)) setError(err instanceof Error ? err.message : "Could not request a reset link. Try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthLayout
      icon={<KeyRound />}
      title="Reset your password"
      subtitle="We’ll email you a link to choose a new one."
      footer={
        <Link
          to="/login"
          className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline"
        >
          <ArrowLeft className="size-4" /> Back to sign in
        </Link>
      }
    >
      <Card>
        <CardContent className="pt-5">
          {sent ? (
            <p role="status" className="text-sm text-muted-foreground">
              If an account exists for <span className="font-medium text-foreground">{email}</span>,
              we’ve sent a reset link. It’s valid for 30 minutes — check your inbox (and spam).
            </p>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <Field label="Email" htmlFor="fp-email">
                <Input
                  id="fp-email"
                  type="email"
                  autoComplete="email"
                  required
                  autoFocus
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </Field>
              <Field
                label="Prior sign-in code (optional)"
                htmlFor="fp-code"
                hint="Only needed if you've been asked to wait after too many reset requests — leave this blank otherwise."
              >
                <Input id="fp-code" autoComplete="off" maxLength={64} value={priorCode} onChange={e => setPriorCode(e.target.value)} />
              </Field>
              <FormError message={retry.message(action) ?? error} />
              <Button type="submit" className="w-full" disabled={busy || !retry.canRetry(action)}>
                {busy && <Spinner className="size-4 text-primary-foreground" />}
                {retry.label(action, priorCode ? "Email me a new reset link" : "Send reset link")}
              </Button>
            </form>
          )}
          <p className="mt-4 border-t border-border pt-4 text-sm text-muted-foreground">
            Can’t receive the email?{" "}
            <Link to="/recover" className="font-medium text-primary hover:underline">
              Recover with your recovery phrase
            </Link>
            .
          </p>
          <div className="mt-4"><RecoveryWaitingNotice /></div>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
