import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import { codeErrorMessage } from "@/lib/emailVerification";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { useCapability } from "@/lib/useCapability";

const LINK_UNAVAILABLE = "This link has expired or was already used. Request a new code from the app.";

/** An opened verification link. Landing changes nothing: mail scanners prefetch
 *  links, so only the explicit Confirm click consumes it. */
export function VerifyEmailPage() {
  const cap = useCapability("verify_email");
  const { logout } = useAuth();
  const [result, setResult] = useState<Schemas["EmailNonIssuingOut"] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsNewCode, setNeedsNewCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const retry = useAuthRetry(cap.generation);

  // Mail scanners prefetch links. Only this explicit click may consume the token.
  const confirm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !retry.canRetry("confirm")) return;
    setBusy(true);
    setError(null);
    setNeedsNewCode(false);
    try {
      const res = await cap.withHandle((handle) => api.verifyEmailLink(handle));
      retry.clear();
      if (res.purpose === "change") logout();
      setResult(res);
    } catch (err) {
      if (retry.record("confirm", err)) return;
      const detail = err instanceof ApiError && typeof err.detail === "object" && err.detail !== null
        ? err.detail as { code?: string }
        : null;
      if (isCapabilityUnavailable(err)) {
        setError(LINK_UNAVAILABLE);
      } else if (err instanceof ApiError && err.status === 400) {
        setError(codeErrorMessage(err) ?? err.message);
        setNeedsNewCode(true);
      } else if (err instanceof ApiError && err.status === 404 && detail?.code === "verification_disabled") {
        setError("Email verification is turned off on this server.");
      } else {
        setError(err instanceof ApiError ? err.message : "Could not confirm your email address.");
      }
    } finally {
      setBusy(false);
    }
  };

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
              <FormError message={retry.message("confirm") ?? error} />
              {needsNewCode && (
                <p className="text-sm text-muted-foreground">Request a new code from the app.</p>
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
