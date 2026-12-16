import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { InboxResetRequest } from "@/components/InboxResetRequest";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { FormError } from "@/components/ui/form-error";
import { api, sessionIdentity } from "@/lib/api";
import { OwnerAdmission } from "@/lib/ownerAdmission";
import { handoffOwnerAdmission } from "@/lib/useOwnerAdmission";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { isCapabilityUnavailable } from "@/lib/capabilityTransport";
import { useCapability } from "@/lib/useCapability";
import { useAuth } from "@/providers/AuthProvider";

const UNAVAILABLE = "This sign-in link is unavailable.";

/** Explicit exchange only. A mail scanner or page load cannot consume the link: the landing
 *  only opened it, and the one-use exchange runs on Continue. */
export function SigninLinkPage() {
  const { user, loading } = useAuth();
  const cap = useCapability("signin");
  const [done, setDone] = useState(false);
  const resendProof = cap.resendProof();
  const [email, setEmail] = useState(user?.email ?? "");
  const [admission] = useState(() => new OwnerAdmission());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const flight = useRef(false);
  const generation = useRef(0);
  const handedOff = useRef(false);
  const retry = useAuthRetry();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/";
  const stage = user ? "reauth" : "primary";
  const address = user?.email ?? email.trim();
  useEffect(() => () => { generation.current++; if (!handedOff.current) admission.clear(); }, [admission]);
  async function exchange() {
    if (done || cap.status !== "ready" || flight.current || !address || loading || !retry.canRetry("exchange")) return;
    flight.current = true; setBusy(true); setError(null);
    const own = generation.current;
    const session = sessionIdentity();
    const ticket = admission.begin()!;
    try {
      const result = await cap.withHandle((handle) =>
        api.exchangeSigninCapability(handle, { preauth_nonce: ticket.nonce, stage }));
      if (own !== generation.current || session !== sessionIdentity() || !admission.accept(ticket, result)) return;
      handoffOwnerAdmission(address, stage, admission);
      handedOff.current = true; setDone(true); cap.clear();
      // Only nonsecret navigation context; the proof remains in this process.
      navigate(stage === "reauth" ? "/security" : "/login", { replace: true, state: { from, email: address } });
    } catch (e) {
      if (own === generation.current && session === sessionIdentity() && !retry.record("exchange", e))
        setError(isCapabilityUnavailable(e) || !(e instanceof Error) ? UNAVAILABLE : e.message);
    } finally {
      admission.release(ticket);
      if (own === generation.current) { flight.current = false; setBusy(false); }
    }
  }
  return <AuthLayout title="Use your sign-in link" subtitle="Continue to enter your password and any required authentication code.">
    <div className="space-y-4">
      {done ? null : cap.status !== "ready" ? <>
        <CapabilityStatus cap={cap} unavailable={<p>This link is unavailable. Request a fresh link or enter its sign-in code.</p>} />
        {cap.status === "unavailable" && resendProof && <InboxResetRequest token={resendProof} initialEmail={address} />}
      </> : <>
        {!user && <Field label="Email" htmlFor="signin-link-email"><Input id="signin-link-email" type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} disabled={busy} /></Field>}
        {user && <p>Continue for {user.email}, then confirm the change on Security.</p>}
        <FormError message={retry.message("exchange") ?? error} />
        <Button disabled={busy || loading || !address || !retry.canRetry("exchange")} onClick={() => void exchange()}>{retry.label("exchange", "Continue")}</Button>
        {error && resendProof && <InboxResetRequest token={resendProof} initialEmail={address} />}
      </>}
      <Button variant="ghost" onClick={() => { generation.current++; admission.clear(); cap.clear(); navigate(user ? "/security" : "/login", { replace: true, state: { from } }); }}>Cancel</Button>
    </div>
  </AuthLayout>;
}
