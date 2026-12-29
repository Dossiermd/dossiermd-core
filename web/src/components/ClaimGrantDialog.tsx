import { OwnerCodeFields } from "./OwnerCodeFields";
import { useReauthOwner } from "@/lib/useOwnerAdmission";
import { isPasskeyRequired, ReauthPasskeyRefusal, usePasswordProof, useReauthPasskey } from "@/lib/useReauthPasskey";
import { reauthErrorMessage } from "@/components/ReauthFields";
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { claimPermissionError } from "@/lib/invites";
import { useAuth } from "@/providers/AuthProvider";

type Props = { familyId: string; memberId: string; open: boolean; onOpenChange: (open: boolean) => void };
// TWIN: Android ui/ClaimGrantDialog.kt ↔ iOS Screens/ClaimGrantDialog.swift (copy and eligibility).
export function ClaimGrantDialog(props: Props) {
  const { user } = useAuth();
  return props.open ? <ClaimGrantForm key={`${props.familyId}:${props.memberId}:${user?.id}`} {...props} issuerId={user?.id} /> : null;
}
function ClaimGrantForm({ familyId, memberId, open, onOpenChange, issuerId }: Props & { issuerId?: string }) {
  const roster = useQuery({ queryKey: ["memberships", familyId], queryFn: () => api.listMemberships(familyId), retry: false, staleTime: 0 });
  const factor = useQuery({ queryKey: ["twofa-status"], queryFn: () => api.twofaStatus(), retry: false, staleTime: 0 });
  const candidates = (roster.data ?? []).filter(m => m.user_id !== issuerId && m.email_status === "verified" && !m.pending_role && ["owner", "admin", "member"].includes(m.role) && m.member_id !== memberId);
  const [login, setLogin] = useState("");
  const owner = useReauthOwner(`${familyId}:${memberId}`);
  const passkey = useReauthPasskey(factor.data?.enabled, familyId);
  const prove = usePasswordProof();
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [result, setResult] = useState<{ token: string; login: string } | null>(null);
  const [message, setMessage] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [busy, setBusy] = useState(false);
  const [retryAt, setRetryAt] = useState(0);
  useEffect(() => {
    if (!retryAt) return;
    const timer = setTimeout(() => setRetryAt(0), Math.max(0, retryAt - Date.now()));
    return () => clearTimeout(timer);
  }, [retryAt]);
  const working = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const ready = !roster.isFetching && !roster.isError && !factor.isFetching && !factor.isError && !!factor.data && !!issuerId;
  async function create() {
    const claimant = candidates.find(m => m.user_id === login);
    if (working.current || (owner.busy || !owner.ready && retryAt > 0) || !ready || !claimant || !password || (factor.data?.enabled && !totp.trim())) return;
    working.current = true; setBusy(true); setMessage("");
    let keepCredentials = false;
    try {
      // A proof prompt retries this same body: a 428 comes before anything in it is spent.
      // A passkey-only issuer adds the passkey.
      const proof = await passkey.proof();
      const body = { claimant_user_id: login, totp_code: totp.trim() || undefined, ...proof };
      // A password proof is good for one request, so each send (a sharing prompt re-sends) builds its own.
      // With no sharing receipt the server asks for one before it looks at the password, so a mailed
      // code waits for the send that counts. TWIN: Android/iOS ClaimGrantDialog.
      const grant = await withSharingAuth(familyId, async (stepUp) =>
        api.createClaimGrant(familyId, memberId,
          stepUp === undefined && owner.ready ? body : { ...body, ...await prove("current_password", password, owner.take) }, { stepUp }));
      if (alive.current) setResult({ token: grant.token, login: claimant.email });
    } catch (err) {
      // A passkey still owed keeps what was typed: the next Create adds the passkey (as Android/iOS).
      keepCredentials = err instanceof ApiError && (err.status === 428 || err.status === 429 || err.status === 503)
        || isPasskeyRequired(err) || err instanceof ReauthPasskeyRefusal;
      if (alive.current && err instanceof ApiError && (err.status === 400 || /reauth/.test(err.message) || (err.detail as { code?: string } | undefined)?.code === "reauth_changed")) void factor.refetch();
      if (alive.current && err instanceof ApiError && err.retryAfterSeconds) setRetryAt(Date.now() + err.retryAfterSeconds * 1000);
      passkey.learn(err);
      const passkeyMessage = err instanceof ApiError ? null : reauthErrorMessage(err);
      if (alive.current) setMessage(passkeyMessage ? passkeyMessage : err instanceof ApiError ? claimPermissionError(err.status, (err.detail as { code?: string } | undefined)?.code, err.message, true) : "Could not create a claim code. Try again.");
    } finally {
      if (alive.current) { if (!keepCredentials) { setPassword(""); setTotp(""); } setBusy(false); working.current = false; }
    }
  }
  async function revoke() {
    if (working.current || (owner.busy || !owner.ready && retryAt > 0)) return;
    working.current = true; setBusy(true); setMessage("");
    try {
      await api.revokeClaimGrants(familyId, memberId);
      if (alive.current) { setResult(null); setCancelling(false); setMessage("Unused claim codes have been cancelled."); }
    } catch (err) {
      if (alive.current && err instanceof ApiError && err.retryAfterSeconds) setRetryAt(Date.now() + err.retryAfterSeconds * 1000);
      if (alive.current) setMessage("Could not cancel claim permissions. Try again.");
    }
    finally { if (alive.current) { setPassword(""); setTotp(""); setBusy(false); working.current = false; } }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(result!.token); if (alive.current) setMessage("Claim code copied."); }
    catch { if (alive.current) setMessage("Could not copy the code. Select and copy it."); }
  }
  return <Dialog open={open} onOpenChange={next => { if (!working.current) { if (!next) owner.clear(); onOpenChange(next); } }}>
    <DialogContent onEscapeKeyDown={e => { if (working.current) e.preventDefault(); }} onInteractOutside={e => { if (working.current) e.preventDefault(); }}>
      <DialogHeader><DialogTitle>Allow a login to claim this person</DialogTitle>
        <DialogDescription>Choose the login that belongs to this person. They will use a one-time code to link their login to this record. You cannot authorize your own claim.</DialogDescription></DialogHeader>
      {result ? <>
        <p>Share this code only with {result.login}. It expires in 24 hours and works once. This permission does not verify anyone&apos;s medical identity.</p>
        <Field label="Claim code" htmlFor="issued-claim-code"><Input id="issued-claim-code" value={result.token} readOnly autoComplete="off" /></Field>
        <Button onClick={() => void copy()}>Copy claim code</Button>
        <p>This code is shown only once. If you lose it, cancel unused permissions and create a new code.</p>
      </> : <>
        {roster.isError ? <p>Couldn&apos;t load logins. Try again.</p> : !roster.isFetching && !candidates.length && <p>There is no other verified login that can claim this person. Invite them to this family and confirm their access first.</p>}
        {roster.isError && <Button variant="outline" onClick={() => void roster.refetch()}>Try again</Button>}
        <Field label="Login" htmlFor="claim-login"><select id="claim-login" value={login} disabled={busy || roster.isFetching || roster.isError} onChange={e => setLogin(e.target.value)}><option value="">Choose a login</option>{candidates.map(m => <option key={m.user_id} value={m.user_id}>{m.display_name} ({m.email})</option>)}</select></Field>
        <OwnerCodeFields owner={owner} disabled={busy} />
        <Field label="Your password" htmlFor="grant-password"><Input id="grant-password" type="password" autoComplete="current-password" value={password} disabled={busy} onChange={e => setPassword(e.target.value)} /></Field>
        {factor.isFetching ? <p>Checking two-factor authentication…</p> : factor.isError ? <><p>Couldn&apos;t check two-factor authentication. Try again.</p><Button variant="outline" onClick={() => void factor.refetch()}>Try again</Button></> : factor.data?.enabled && <Field label="Authentication code" htmlFor="grant-factor"><Input id="grant-factor" autoComplete="one-time-code" value={totp} disabled={busy} onChange={e => setTotp(e.target.value)} /><p>Use an authenticator code or an unused recovery code.</p></Field>}
        <Button disabled={busy || (owner.busy || !owner.ready && retryAt > 0) || !ready || !candidates.some(m => m.user_id === login) || !password || (factor.data?.enabled && !totp.trim())} onClick={() => void create()}>{busy && !cancelling ? "Creating claim code…" : "Create claim code"}</Button>
      </>}
      {cancelling ? <><p>Cancel all unused claim codes for this person?</p><Button disabled={busy || (owner.busy || !owner.ready && retryAt > 0)} onClick={() => void revoke()}>{busy ? "Cancelling permissions…" : "Cancel permissions"}</Button></> : <Button variant="outline" disabled={busy} onClick={() => setCancelling(true)}>Cancel claim permissions</Button>}
      {message && <p role="status">{message}</p>}
      <Button variant="outline" disabled={busy} onClick={() => { owner.clear(); onOpenChange(false); }}>Close</Button>
    </DialogContent>
  </Dialog>;
}
