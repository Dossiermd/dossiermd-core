import { ArrowLeft, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { OpaqueResetFlow } from "@/components/OpaqueResetFlow";
import { PasswordResetOutcome, passwordResetError } from "@/components/PasswordResetOutcome";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordPolicyError } from "@/lib/authMessages";
import { api, ApiError, clearTokens } from "@/lib/api";
import { useServerPasswordMode } from "@/lib/useServerPasswordMode";
import { useAuthRetry } from "@/lib/useAuthRetry";

/** Last-resort password reset with the one-time recovery phrase shown at registration — for when
 *  the password is lost AND the email link is unreachable. The phrase authenticates you and
 *  sets a new password; the family key is unaffected (a phrase-wrapped copy already exists).
 *  On a server whose logins never send their password (or for such an account on a server with
 *  both kinds) it is the reset that never sends the password, with the phrase as its authority. */
export function RecoverAccountPage() {
  const [done, setDone] = useState(false);
  const [opaque, setOpaque] = useState(false);
  const [email, setEmail] = useState("");
  const [phrase, setPhrase] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const retry = useAuthRetry();
  // Read before the form exists: on a server whose logins never send their password the new
  // password must not be posted, so the form is the reset that never sends it.
  const server = useServerPasswordMode();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("recover") || server.mode !== false) return;
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    try {
      await api.recoverAccount({
        email,
        recovery_code: phrase.trim(),
        new_password: password,
      });
      clearTokens();
      retry.clear();
      setPassword("");
      setPhrase("");
      setDone(true);
    } catch (err) {
      if (retry.record("recover", err)) return;
      const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
      if (issue) setPasswordError(issue.message);
      else if (err instanceof ApiError && err.status === 409 &&
        (err.detail as { code?: unknown } | undefined)?.code === "opaque_required") {
        // This one account's password is never sent, on a server that still has both kinds.
        setPassword("");
        setPhrase("");
        setOpaque(true);
      } else setError(passwordResetError(err, true));
    } finally {
      setBusy(false);
    }
  };

  if (done) {
    return <PasswordResetOutcome />;
  }

  return (
    <AuthLayout
      icon={<ShieldCheck />}
      title="Recover with your phrase"
      subtitle="Use the recovery phrase you saved when you created your account."
      footer={
        <Link
          to="/login"
          className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline"
        >
          <ArrowLeft className="size-4" /> Back to sign in
        </Link>
      }
    >
      {server.mode === true || opaque ? (
        <OpaqueResetFlow authority="phrase" retryScope="recover" onComplete={() => { clearTokens(); setDone(true); }} />
      ) : (
      <Card>
        <CardContent className="pt-5">
          {server.mode === undefined ? (
            server.failed ? (
              <div className="space-y-3 text-sm text-muted-foreground">
                <p role="alert">We couldn't check how this server handles passwords, so nothing was sent.</p>
                <Button type="button" variant="outline" onClick={server.retry}>Try again</Button>
              </div>
            ) : <Spinner className="size-5" />
          ) : (
          <form onSubmit={submit} className="space-y-4">
            <Field label="Email" htmlFor="rec-email">
              <Input
                id="rec-email"
                type="email"
                autoComplete="email"
                required
                autoFocus
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field
              label="Recovery phrase"
              htmlFor="rec-phrase"
              hint="The 24 words you saved at sign-up, separated by spaces."
            >
              <textarea
                id="rec-phrase"
                required
                rows={3}
                autoComplete="off"
                spellCheck={false}
                className="flex w-full rounded-xl border border-input bg-card px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                value={phrase}
                onChange={(e) => setPhrase(e.target.value)}
              />
            </Field>
            <NewPasswordField id="rec-pass" label="New password" value={password}
              onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }}
              error={passwordError} />
            <FormError message={retry.message("recover") ?? error} />
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("recover")}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("recover", "Recover my account")}
            </Button>
          </form>
          )}
        </CardContent>
      </Card>
      )}
    </AuthLayout>
  );
}
