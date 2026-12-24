import { InboxResetRequest } from "@/components/InboxResetRequest";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { PasswordResetOutcome } from "@/components/PasswordResetOutcome";
import { Card, CardContent } from "@/components/ui/card";
import { RESET_INVALID } from "@/lib/authMessages";
import { OpaqueResetFlow } from "@/components/OpaqueResetFlow";
import { useCapability } from "@/lib/useCapability";

/** Set a new password from an opened reset link (`/reset#token=…`); sign in separately. */
export function ResetPasswordPage() {
  const cap = useCapability("reset");
  const [done, setDone] = useState(false);
  const [held, setHeld] = useState<string | null>(null);
  const resendProof = cap.resendProof();

  if (done) {
    return <PasswordResetOutcome heldUntil={held} />;
  }

  if (cap.status !== "ready") {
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
