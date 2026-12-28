import { ArrowLeft, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { OpaqueResetFlow } from "@/components/OpaqueResetFlow";
import { PasswordResetOutcome } from "@/components/PasswordResetOutcome";
import { clearTokens } from "@/lib/api";

/** Last-resort password reset with the one-time recovery phrase shown at registration — for when
 *  the password is lost AND the email link is unreachable. The phrase authenticates you and
 *  sets a new password; neither password is sent. */
export function RecoverAccountPage() {
  const [done, setDone] = useState(false);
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
      <OpaqueResetFlow authority="phrase" retryScope="recover" onComplete={() => { clearTokens(); setDone(true); }} />
    </AuthLayout>
  );
}
