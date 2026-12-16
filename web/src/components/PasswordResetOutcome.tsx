import { Link } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { ApiError } from "@/lib/api";
import { LEGACY_LINK_RETIRED, RESET_INVALID } from "@/lib/authMessages";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatDateTime } from "@/lib/utils";
import { outcomeUnknown } from "@/lib/writeOutcome";

export function passwordResetError(err: unknown, recovering = false): string {
  if (err instanceof ApiError && !outcomeUnknown(err)) {
    const code = (err.detail as { code?: unknown } | undefined)?.code;
    if (!recovering && err.status === 400 && code === "reset_invalid") return RESET_INVALID;
    // An enforce deployment refuses the former `/reset?token=` transport.
    if (!recovering && err.status === 410 && code === "legacy_link_retired") return LEGACY_LINK_RETIRED;
    // An opened reset link answers a gone or changed authority with the uniform 404.
    if (!recovering && err.status === 404 && code === "capability_unavailable") return RESET_INVALID;
    return !recovering && /already been used/i.test(err.message)
      ? "This link has already been used. If you just reset your password, sign in with the new one."
      : err.message;
  }
  return recovering
    ? "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, try recovering again."
    : "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, request a new link.";
}

export function PasswordResetOutcome({ heldUntil }: { heldUntil?: string | null }) {
  useFormatPreferences();
  if (heldUntil) {
    return (
      <AuthLayout title="Your password hasn't changed yet" subtitle={`Your new password takes effect on ${formatDateTime(heldUntil)}. Your current password keeps working until then.`}>
        <p className="text-sm text-muted-foreground">We've emailed you about this. If you didn't ask for it, use the link in that email to cancel it.</p>
        <Link to="/login" className="font-medium text-primary hover:underline">Back to sign in</Link>
      </AuthLayout>
    );
  }
  return (
    <AuthLayout title="Password changed" subtitle="Your password has been changed. Sign in with your new password.">
      <Link to="/login" className="font-medium text-primary hover:underline">Sign in</Link>
    </AuthLayout>
  );
}
