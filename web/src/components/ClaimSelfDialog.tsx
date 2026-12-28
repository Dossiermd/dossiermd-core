import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { claimPermissionError } from "@/lib/invites";
import { useAuth } from "@/providers/AuthProvider";

type Props = { familyId: string; memberId: string; open: boolean; onOpenChange: (open: boolean) => void };

/** The same direct-claim flow serves archive suggestions and the person page. Secrets live only while open. */
export function ClaimSelfDialog(props: Props) {
  const { user } = useAuth();
  return props.open ? <ClaimSelfForm key={`${props.familyId}:${props.memberId}:${user?.id}`} {...props} /> : null;
}
function ClaimSelfForm({ familyId, memberId, open, onOpenChange }: Props) {
  const qc = useQueryClient();
  const { refreshUser } = useAuth();
  const [code, setCode] = useState("");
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
  const member = useQuery({ queryKey: ["member", familyId, memberId], queryFn: () => api.getMember(familyId, memberId), retry: false, staleTime: 0 });
  // Only the first check hides the form: a later live refresh must not take away a typed code.
  const checking = member.isFetching && !member.isFetchedAfterMount;
  // Neither may a later check that failed, unless it says the person is gone.
  const [openedAt] = useState(() => Date.now());
  const unchecked = !member.data || (member.isError
    && (member.dataUpdatedAt < openedAt || (member.error instanceof ApiError && member.error.status === 404)));
  // While our own claim is running, a refresh may already show our login on this person.
  const stale = !busy && member.data?.user_id != null;
  async function claim() {
    if (working.current || retryAt > 0 || unchecked || checking || stale || !code.trim()) return;
    working.current = true;
    setBusy(true);
    try {
      const target = await api.claimSelf(familyId, memberId, code.trim());
      if (!alive.current) return;
      for (const key of ["members", "member", "tree", "connected-tree", "hereditary-risk", "connections"]) void qc.invalidateQueries({ queryKey: [key, familyId] });
      void refreshUser();
      setCode("");
      onOpenChange(false);
      toast.success(`Your login is now linked to ${target.display_name}.`);
    } catch (err) {
      if (!alive.current) return;
      if (!(err instanceof ApiError)) void refreshUser(); // the claim may have worked
      if (err instanceof ApiError && err.retryAfterSeconds) setRetryAt(Date.now() + err.retryAfterSeconds * 1000);
      toast.error(err instanceof ApiError
        ? claimPermissionError(err.status, (err.detail as { code?: string } | undefined)?.code, err.message)
        : "We couldn't confirm whether your login was linked. Check this person before trying again.");
    } finally {
      if (alive.current) { setCode(""); setBusy(false); working.current = false; }
    }
  }
  return <Dialog open={open} onOpenChange={(next) => { if (!working.current) onOpenChange(next); }}>
    <DialogContent onEscapeKeyDown={e => { if (working.current) e.preventDefault(); }} onInteractOutside={e => { if (working.current) e.preventDefault(); }}>
      <DialogHeader>
        <DialogTitle>Link your login</DialogTitle>
        <DialogDescription>An archive suggestion is not permission to claim a person. Ask another family owner or admin for a claim code for your login. Linking removes your empty starter profile.</DialogDescription>
      </DialogHeader>
      {checking ? <Spinner /> : unchecked ? <p>{member.error instanceof ApiError && member.error.status === 404 ? "This person is no longer available." : "Couldn't check this person. Try again before linking your login."}</p>
        : stale ? <p>{member.data?.is_self ? "Your login is already linked to this person." : "That person is already linked to another login."}</p> : <Field label="Claim code" htmlFor="claim-code"><Input id="claim-code" autoComplete="off" maxLength={128} value={code} onChange={e => setCode(e.target.value)} disabled={busy} /><p>Enter the claim code a family owner or admin gave you.</p></Field>}
      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>Close</Button>
        {!stale && !unchecked && !checking && <Button onClick={() => void claim()} disabled={busy || retryAt > 0 || !code.trim()}>{busy ? "Linking…" : "Link my login"}</Button>}
      </div>
    </DialogContent>
  </Dialog>;
}
