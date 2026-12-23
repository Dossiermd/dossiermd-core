import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { RecoveryReveal, useRegistrationRecovery } from "@/components/RecoveryReveal";
import { eeWeb } from "#extension/web";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, serverRequiresOpaque } from "@/lib/api";
import { passwordPolicyError } from "@/lib/authMessages";
import { codeErrorMessage } from "@/lib/emailVerification";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { useCapability } from "@/lib/useCapability";

const SIGNUP_FINISH_WHERE_STARTED = "Finish signing up in the browser tab where you started: enter the code from this email there. If that tab is closed, start again from the sign-up page.";
const LINK_UNAVAILABLE = "This link has expired or was already used. Request a new code from the app or sign-up page.";

/** An opened verification link. Landing changes nothing: mail scanners prefetch
 *  links, so only the explicit Confirm click consumes it. */
export function VerifyEmailPage() {
  const cap = useCapability("verify_email");
  const { logout } = useAuth();
  const [destination, setDestination] = useState("/");
  const { recoveryCode, completeRegistration, onContinue } = useRegistrationRecovery(destination);
  const [result, setResult] = useState<Schemas["EmailNonIssuingOut"] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsNewCode, setNeedsNewCode] = useState(false);
  const [needsPassword, setNeedsPassword] = useState(false);
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string>();
  const [restartSignup, setRestartSignup] = useState(false);
  const passwordField = useRef<HTMLDivElement>(null);
  const passwordInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    if (!passwordError) return;
    const alert = passwordField.current?.querySelector('[role="alert"]');
    if (alert) alert.id = "signup-password-error";
    passwordInput.current?.focus();
  }, [passwordError]);
  const retry = useAuthRetry(cap.generation);

  // Mail scanners prefetch links. Only this explicit click may consume the token.
  const confirm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("confirm")) return;
    setBusy(true);
    setError(null);
    setPasswordError(undefined);
    setNeedsNewCode(false);
    try {
      const res = await cap.withHandle((handle) => api.verifyEmailLink(handle, needsPassword ? password : undefined));
      retry.clear();
      if (res.purpose === "signup") {
        setDestination(eeWeb.signupPlan?.recall(res.email) ?? "/");
        completeRegistration(res);
      } else {
        if (res.purpose === "change") logout();
        setResult(res);
      }
    } catch (err) {
      if (retry.record("confirm", err)) return;
      const detail = err instanceof ApiError && typeof err.detail === "object" && err.detail !== null
        ? err.detail as { code?: string }
        : null;
      const issue = err instanceof ApiError ? passwordPolicyError(err.status, err.detail) : null;
      if (isCapabilityUnavailable(err)) {
        setNeedsPassword(false);
        setPassword("");
        setError(LINK_UNAVAILABLE);
      } else if (issue) {
        setNeedsPassword(true);
        setPasswordError(issue.message);
        setRestartSignup(true);
      } else if (err instanceof ApiError && err.status === 400) {
        setError(codeErrorMessage(err) ?? err.message);
        if (detail?.code === "password_required" || detail?.code === "password_mismatch") {
          // On a server whose logins never send their password the sign-up is finished with its
          // code in the tab that started it; this page never asks for (or posts) the password.
          // The mode is read first, and an unreadable answer offers no password field either.
          if (await serverRequiresOpaque().catch(() => true)) {
            setNeedsPassword(false);
            setPassword("");
            setError(SIGNUP_FINISH_WHERE_STARTED);
          } else setNeedsPassword(true);
        } else {
          setNeedsPassword(false);
          setPassword("");
          setNeedsNewCode(true);
        }
      } else if (err instanceof ApiError && err.status === 404 && detail?.code === "verification_disabled") {
        setError("Email verification is turned off on this server.");
      } else {
        setError(err instanceof ApiError ? err.message : "Could not confirm your email address.");
      }
    } finally {
      setBusy(false);
    }
  };

  if (recoveryCode) {
    return (
      <AuthLayout title="One last thing" subtitle="Keep this somewhere safe before you continue.">
        <Card>
          <CardContent className="pt-5">
            <RecoveryReveal code={recoveryCode} onContinue={onContinue} />
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout title="Confirm your email address" subtitle="Confirm to finish verifying your email.">
      <Card>
        <CardContent className="space-y-4 pt-5">
          {cap.status !== "ready" && !result ? (
            <div className="text-sm text-muted-foreground">
              <CapabilityStatus cap={cap} unavailable={<p>{LINK_UNAVAILABLE}</p>} />
            </div>
          ) : result?.purpose === "change" ? (
            <>
              <p className="text-sm">Your sign-in email is now {result.email}. Sign in again with it.</p>
              <Link to="/login" className={buttonVariants({ className: "w-full" })}>Sign in</Link>
            </>
          ) : result?.purpose === "verify" ? (
            <>
              <p className="text-sm">Email verified.</p>
              <Link to="/settings" className="font-medium text-primary hover:underline">Settings</Link>
            </>
          ) : (
            <form onSubmit={confirm} className="space-y-4">
              {needsPassword && (
                <div ref={passwordField}>
                  <Field label="The password you chose when you signed up" htmlFor="signup-password" error={passwordError}>
                    <Input
                      ref={passwordInput}
                      id="signup-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => { setPassword(e.target.value); setPasswordError(undefined); }}
                      aria-invalid={!!passwordError}
                      aria-describedby={passwordError ? "signup-password-error" : undefined}
                    />
                  </Field>
                </div>
              )}
              {restartSignup && (
                <p className="text-sm text-muted-foreground">Choose a different password by starting again. <Link to="/register" className="font-medium text-primary hover:underline">Restart signup</Link></p>
              )}
              <FormError message={retry.message("confirm") ?? error} />
              {needsNewCode && (
                <p className="text-sm text-muted-foreground">Request a new code from the app or sign-up page.</p>
              )}
              <Button type="submit" className="w-full" disabled={busy || !retry.canRetry("confirm")}>
                {busy && <Spinner className="size-4 text-primary-foreground" />}
                {retry.label("confirm", "Confirm")}
              </Button>
            </form>
          )}
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
