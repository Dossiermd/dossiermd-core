import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { clearRescueToken, rescueToken } from "@/bootstrap/capability";
import { AuthLayout } from "@/components/AuthLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, bootstrapSession, NetworkError } from "@/lib/api";
import { browserSession } from "@/lib/browserSession";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { RECOVERY_TOO_LATE } from "@/lib/recoveryEscrow";
import type { Schemas } from "@/lib/schema";

type Outcome = Schemas["AccountRescueOut"]["outcome"];
// `members_joined` / `connections_made` (left in place for review) are absent on an older server: 0.
type SharesEnded = Schemas["RescueSharesEndedOut"] & { members_joined?: number; connections_made?: number };

// Web-only copy: the mail link opens in a browser on every platform.
const OUTCOME_COPY: Record<Outcome, string> = {
  email_restored: "Your email is back and everyone has been signed out. Check it for a link to set a new password.",
  account_secured: "Everyone has been signed out. Check your email for a link to set a new password.",
  reset_cancelled: "The password reset was cancelled. Your password hasn't changed.",
  keys_released: RECOVERY_TOO_LATE.body,
};

const OUTCOME_TITLE: Partial<Record<Outcome, string>> = {
  reset_cancelled: "Reset cancelled",
  keys_released: RECOVERY_TOO_LATE.title,
};

// What the rescue ended that this login had shared since the alert. Web only, like the
// outcome copy. One row per non-zero count, in this order.
const SHARES_ENDED_ROWS: [Exclude<keyof Schemas["RescueSharesEndedOut"], "incomplete" | "members_joined" | "connections_made">, string, string][] = [
  ["document_links", "document link", "document links"],
  ["report_links", "report link", "report links"],
  ["intake_links", "form link", "form links"],
  ["connection_codes", "connection code", "connection codes"],
  ["connection_requests", "request to connect with a family", "requests to connect with a family"],
  ["claim_grants", "claim permission", "claim permissions"],
  ["invitations", "invitation", "invitations"],
  ["schedules_paused", "scheduled report email (paused)", "scheduled report emails (paused)"],
  ["emergency_grants", "emergency access grant", "emergency access grants"],
  ["emergency_requests", "request for an emergency report", "requests for an emergency report"],
];

function sharesEndedLines(ended: SharesEnded): string[] {
  return SHARES_ENDED_ROWS.filter(([key]) => ended[key] > 0)
    .map(([key, one, many]) => ended[key] === 1 ? `1 ${one}` : `${ended[key]} ${many}`);
}

/** What the takeover did that the rescue LEFT IN PLACE (a real relative may have joined). */
function leftInPlaceLines(ended: SharesEnded): string[] {
  const joined = ended.members_joined ?? 0;
  const connected = ended.connections_made ?? 0;
  return [
    joined === 1 ? "1 person joined your family through an invitation sent from your account. Check Users & access."
      : joined > 1 ? `${joined} people joined your family through invitations sent from your account. Check Users & access.` : null,
    connected === 1 ? "1 family connection was made from your account. Check Connections."
      : connected > 1 ? `${connected} family connections were made from your account. Check Connections.` : null,
  ].filter((line): line is string => line !== null);
}

function SharesEnded({ ended }: { ended: SharesEnded }) {
  const lines = sharesEndedLines(ended);
  return <>
    {lines.length > 0 && <div>
      <p>We also ended what was shared from your account since the alert:</p>
      <ul className="mt-1 list-disc pl-5">{lines.map((line) => <li key={line}>{line}</li>)}</ul>
    </div>}
    {leftInPlaceLines(ended).map((line) => <p key={line}>{line}</p>)}
    {ended.incomplete && <p role="alert">We couldn't end everything. Sign in and check your shared links, invitations and emergency access in Settings.</p>}
    <p>Anyone who already joined your family through an invitation keeps their own sign-in. Check Users &amp; access.</p>
  </>;
}

const SESSION_CHECK_MS = 5_000;

/** The rescue ended every session of the rescued account, and this browser may be signed in to
 *  another one. Only the server knows: a refused read ends the session here, an answered one
 *  leaves it alone. Waited for, so "Back to sign in" doesn't open the app on a dead session, but not for
 *  long: the outcome matters more. */
async function settleOwnSession() {
  const check = async () => {
    await bootstrapSession();
    if (browserSession.snapshot()) await api.me();
  };
  // Refused: already signed out. Unreachable or slow: the next request decides.
  await Promise.race([check().catch(() => {}), new Promise((resolve) => setTimeout(resolve, SESSION_CHECK_MS))]);
}

/** Public landing of a mailed rescue link (`/secure-account#token=…`). The module entry took the
 *  token out of the address bar before the app loaded. Opening the page does nothing, so a mail
 *  scanner following the link spends nothing: only the button posts, once per press, and a sent
 *  press is never replayed by itself. */
export function SecureAccountPage() {
  const [token] = useState(rescueToken);
  const [spent, setSpent] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [sharesEnded, setSharesEnded] = useState<SharesEnded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  const retry = useAuthRetry();

  const confirm = async () => {
    if (!token || flight.current || !retry.canRetry("rescue")) return;
    flight.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await api.rescueAccount(token);
      clearRescueToken();
      // Only cancelling a reset leaves sessions alive.
      if (!OUTCOME_TITLE[result.outcome]) await settleOwnSession();
      setSharesEnded(result.shares_ended ?? null);
      setOutcome(result.outcome);
    } catch (err) {
      if (retry.record("rescue", err)) return;
      const code = err instanceof ApiError ? (err.detail as { code?: unknown } | undefined)?.code : undefined;
      if (code === "rescue_invalid") {
        clearRescueToken();
        setSpent(true);
      }
      setError(err instanceof ApiError || err instanceof NetworkError ? err.message : "Could not secure your account. Try again.");
    } finally {
      flight.current = false;
      setBusy(false);
    }
  };

  if (outcome) {
    return (
      <AuthLayout title={OUTCOME_TITLE[outcome] ?? "Your account is secure"} subtitle={outcome === "keys_released" ? RECOVERY_TOO_LATE.subtitle : ""}>
        <Card>
          <CardContent className="space-y-4 pt-5 text-sm">
            <p role="status">{OUTCOME_COPY[outcome]}</p>
            {sharesEnded && <SharesEnded ended={sharesEnded} />}
            <Link to="/login" className="font-medium text-primary hover:underline">Back to sign in</Link>
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout title="Secure your account" subtitle="Use this if you didn't make the change we emailed you about.">
      <Card>
        <CardContent className="space-y-4 pt-5 text-sm">
          {!token && !spent && <p>Open the link from your email to continue.</p>}
          <FormError message={retry.message("rescue") ?? error} />
          {token && !spent && (
            <Button type="button" className="w-full" disabled={busy || !retry.canRetry("rescue")} aria-busy={busy} onClick={() => void confirm()}>
              {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
              {retry.label("rescue", "Secure my account")}
            </Button>
          )}
          <Link to="/login" className="font-medium text-primary hover:underline">Back to sign in</Link>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
