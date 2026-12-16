import { InboxResetRequest } from "@/components/InboxResetRequest";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { PasswordResetOutcome, passwordResetError } from "@/components/PasswordResetOutcome";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { NewPasswordField } from "@/components/NewPasswordField";
import { passwordPolicyError, RESET_INVALID } from "@/lib/authMessages";
import { OpaqueResetFlow } from "@/components/OpaqueResetFlow";
import { api, ApiError, clearTokens } from "@/lib/api";
import { useServerPasswordMode } from "@/lib/useServerPasswordMode";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { useCapability } from "@/lib/useCapability";

/** Set a new password from an opened reset link (`/reset#token=…`); sign in separately. */
export function ResetPasswordPage() {
  const cap = useCapability("reset");
  const [done, setDone] = useState(false);
  const [held, setHeld] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const retry = useAuthRetry(cap.generation);
  const resendProof = cap.resendProof();
  // Prepare mode answers the open with its existing transport: no handle, and the
  // captured link token goes to the reset route on Save. Enforce acts through the handle.
  const direct = cap.status === "direct";
  // Read before the form exists: on a server whose logins never send their password, the new
  // password must not be posted, so the form below is never offered there.
  const server = useServerPasswordMode(cap.status === "ready" || direct);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("reset")) return;
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    try {
      const outcome = direct
        ? await cap.withResetToken((token) => api.resetPasswordWithLink(token, password))
        : await cap.withHandle((handle) => api.resetPassword(handle, password));
      retry.clear();
      // A held reset changed nothing yet, the sessions included.
      if (outcome?.held) setHeld(outcome.release_at);
      else clearTokens();
      setPassword("");
      setDone(true);
    } catch (err) {
      if (retry.record("reset", err)) return;
      const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
      if (issue) setPasswordError(issue.message);
      else setError(passwordResetError(err));
    } finally {
      setBusy(false);
    }
  };

  if (done) {
    return <PasswordResetOutcome heldUntil={held} />;
  }

  if (cap.status !== "ready" && !direct) {
    return (
      <AuthLayout title="Choose a new password" subtitle="Open the reset link from your email.">
        <Card>
          <CardContent className="space-y-4 pt-5 text-sm text-muted-foreground">
            <CapabilityStatus cap={cap} unavailable={<p>{RESET_INVALID}</p>} />
            {cap.status !== "captured" && cap.status !== "opening" && cap.status !== "retryable" && (
              <p>
                Request a fresh one from{" "}
                <Link to="/forgot" className="font-medium text-primary hover:underline">
                  Reset your password
                </Link>
                .
              </p>
            )}
            {cap.status === "unavailable" && resendProof && <InboxResetRequest token={resendProof} />}
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  if (server.mode === undefined) {
    return (
      <AuthLayout title="Choose a new password" subtitle="Pick a strong password you don’t use elsewhere.">
        <Card>
          <CardContent className="space-y-4 pt-5 text-sm text-muted-foreground">
            {server.failed ? (
              <>
                <p role="alert">We couldn't check how this server handles passwords, so nothing was sent.</p>
                <Button type="button" variant="outline" onClick={server.retry}>Try again</Button>
              </>
            ) : <Spinner className="size-5" />}
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  if (server.mode) {
    // The route takes the link's token in the request body. The captured link keeps one copy
    // in memory (the copy the resend uses); it is read when the reset starts, never from the
    // URL, and never stored.
    const authority = async () => {
      const token = cap.resendProof();
      if (!token) throw new Error(RESET_INVALID);
      return { reset_token: token };
    };
    return (
      <AuthLayout
        title="Choose a new password"
        subtitle="Enter your email and a new password. You'll need your recovery phrase to keep access to your records."
        footer={<Link to="/login" className="font-medium text-primary hover:underline">Back to sign in</Link>}
      >
        <OpaqueResetFlow
          retryScope={cap.generation}
          authority={authority}
          // The outcome replaces this page's layout rather than nesting a second one inside it.
          onComplete={(heldUntil) => { setHeld(heldUntil); setDone(true); }}
        />
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      title="Choose a new password"
      subtitle="Pick a strong password you don’t use elsewhere."
      footer={
        <Link to="/login" className="font-medium text-primary hover:underline">
          Back to sign in
        </Link>
      }
    >
      <Card>
        <CardContent className="pt-5">
          <form onSubmit={submit} className="space-y-4">
            <NewPasswordField id="rp-pass" label="New password" value={password}
              onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }}
              error={passwordError} autoFocus />
            <FormError message={retry.message("reset") ?? error} />
            <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("reset")}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {retry.label("reset", "Set new password")}
            </Button>
          </form>
          {error && resendProof && <InboxResetRequest token={resendProof} />}
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
