import { OwnerCodeFields } from "@/components/OwnerCodeFields";
import { useReauthOwner } from "./useOwnerAdmission";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { isPasskeyRequired, usePasswordProofOmitting } from "./useReauthPasskey";
import { PasswordProofRefusal } from "./opaqueAccount";
import { startAuthentication } from "@simplewebauthn/browser";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "./api";
import { RecentAuthController, RECENT_AUTH_ACTION_CANCELLED, RECENT_AUTH_CANCELLED, RECENT_AUTH_FAILED, RECENT_AUTH_PASSKEY_UNAVAILABLE, RECENT_AUTH_SHARING_DESCRIPTION, type RecentAuthOwner, type RecentAuthPurpose } from "./recentAuth";
import { useAuthRetry } from "./useAuthRetry";
import { reauthFactorMessage } from "./authMessages";
import type { Schemas } from "./schema";
import { RecentAuthDialog } from "@/components/RecentAuthDialog";
const Context = createContext<RecentAuthController | null>(null);
export function useRecentAuth() { const value = useContext(Context); if (!value)
  throw new Error("Missing recent-auth boundary"); return value; }
/** Nested callers (background jobs on Your data) share the same prompt and receipt. */
export function RecentAuthBoundary({ familyId, children }: {
  familyId: string;
  children: ReactNode;
}) {
  const existing = useContext(Context);
  return existing ? children : <RecentAuthHost familyId={familyId}>{children}</RecentAuthHost>;
}
/** The ONE sharing helper: every create site that hands records to someone else goes through it.
 *  `familyId` is the family the server proves against. Pass the receipt to the api call's
 *  `stepUp`; on a typed sharing 428 the canonical prompt opens and `send` runs once more, so
 *  anything it closes over (an idempotency key included) stays the same across the retry. A
 *  declined prompt rejects with `SharingProofDeclined`, which forms show like any refusal. With
 *  no host mounted (isolated tests, stories) it simply sends, and the server's 428 stands.
 *  Twins: Android ui/RecentAuth.kt ↔ iOS UI/RecentAuth.swift. */
export function withSharingAuth<T>(familyId: string, send: (stepUp: string | undefined) => Promise<T>): Promise<T> {
  return sharingController ? sharingController.runSharing(familyId, send) : send(undefined);
}
let sharingController: RecentAuthController | null = null;
/** Mounted once at the app root: a share can start from any screen, and for any family. */
export function SharingAuthHost() {
  return <RecentAuthHost familyId="" purpose="sharing">{null}</RecentAuthHost>;
}
function RecentAuthHost({ familyId, purpose = "bulk_egress", children }: {
  familyId: string;
  purpose?: RecentAuthPurpose;
  children: ReactNode;
}) {
  const ownerRef = useRef<RecentAuthOwner>({ sessionIdentity: sessionIdentity(), familyId, serverOrigin: new URL(import.meta.env.VITE_API_URL ?? "http://localhost:7400", window.location.href).origin });
  ownerRef.current = { ...ownerRef.current, familyId, sessionIdentity: sessionIdentity() };
  const getOwner = () => ({ ...ownerRef.current, sessionIdentity: sessionIdentity() });
  const pending = useRef<{
    owner: RecentAuthOwner;
    resolve: (proof: Schemas["StepUpOut"] | null) => void;
    reject: (e: unknown) => void;
  } | null>(null);
  const [open, setOpen] = useState(false);
  const admission = useReauthOwner(open);
  const [busy, setBusy] = useState(false);
  const [factor, setFactor] = useState(false);
  // A passkey-only account's password alone is refused, so the prompt leads with the passkey.
  const [preferPasskey, setPreferPasskey] = useState(false);
  const [passkeyOffered, setPasskeyOffered] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const retry = useAuthRetry(`${familyId}:${sessionIdentity()}`);
  const provePassword = usePasswordProofOmitting();
  const [controller] = useState(() => new RecentAuthController({ getOwner, requestProof: (owner, message) => new Promise((resolve, reject) => {
      if (pending.current) {
        reject(new Error(RECENT_AUTH_FAILED));
        return;
      }
      pending.current = { owner, resolve, reject };
      setAnnouncement("");
      setError(message ?? null);
      setBusy(true);
      setOpen(true);
      void api.twofaStatus().then(status => { if (pending.current?.resolve === resolve) {
        setFactor(status.enabled);
        setPreferPasskey(status.has_passkey && !status.enabled);
        setPasskeyOffered(status.has_passkey !== false);
        setBusy(false);
      } }, e => { if (pending.current?.resolve === resolve) {
        pending.current = null;
        setOpen(false);
        setBusy(false);
        reject(e instanceof ApiError && [404, 405].includes(e.status) ? new Error(RECENT_AUTH_FAILED) : e);
      } });
    }) }));
  const close = () => { const request = pending.current; pending.current = null; admission.clear(); setOpen(false); setBusy(false); retry.clear(); request?.resolve(null); };
  // A declined share says so in the form that asked; only a download has nowhere else to say it.
  const cancel = () => { close(); if (purpose === "bulk_egress") setAnnouncement(RECENT_AUTH_ACTION_CANCELLED); };
  useEffect(() => {
    if (purpose !== "sharing") return;
    sharingController = controller;
    return () => { if (sharingController === controller) sharingController = null; };
  }, [controller, purpose]);
  useEffect(() => {
    const reset = () => { controller.ownerChanged(); close(); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => { window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset); controller.ownerChanged(); pending.current?.resolve(null); pending.current = null; };
    // Each family owns its proof and pending publication, including disposal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controller, familyId]);
  async function prove(method: "password" | "passkey", password?: string, totp_code?: string) {
    const request = pending.current;
    if (!request || busy || admission.busy || (!admission.ready && !retry.canRetry(method)))
      return;
    setBusy(true);
    setError(null);
    try {
      const base: Pick<Schemas["StepUpRequest"], "purpose" | "family_id"> = { purpose, family_id: request.owner.familyId };
      let body: Schemas["StepUpRequest"];
      if (method === "passkey") {
        const begin = await api.stepUpPasskeyBegin(base);
        if (pending.current !== request)
          return;
        const credential = await startAuthentication({ optionsJSON: begin.options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"] });
        body = { ...base, totp_code, passkey_handle: begin.handle, credential: credential as unknown as Record<string, unknown> };
      }
      else
        // The password, or (an account whose password is never sent) its one-request proof.
        body = { ...base, totp_code, ...await provePassword(password ?? "", admission.take) };
      if (pending.current !== request)
        return;
      // Twins: Android ui/RecentAuthDialog.kt / iOS UI/RecentAuth.swift: a password spends the mailed
      // code on its proof above; a passkey spends it here, never on a cancelled prompt.
      const result = await api.stepUp({ ...body, ...(method === "passkey" ? admission.take() : undefined) });
      if (pending.current !== request)
        return;
      pending.current = null;
      setOpen(false);
      retry.clear();
      request.resolve(result);
    }
    catch (e) {
      if (pending.current !== request)
        return;
      if (e instanceof ApiError && [404, 405].includes(e.status)) {
        pending.current = null;
        setOpen(false);
        request.reject(e);
      }
      else if (!retry.record(method, e)) {
        if (isPasskeyRequired(e)) setPreferPasskey(true);
        setError(e instanceof Error && e.name === "NotAllowedError" ? RECENT_AUTH_CANCELLED : e instanceof Error && e.name === "NotSupportedError" ? RECENT_AUTH_PASSKEY_UNAVAILABLE : e instanceof ApiError ? reauthFactorMessage(e) ?? e.message : e instanceof PasswordProofRefusal ? e.message : RECENT_AUTH_FAILED);
      }
    }
    finally {
      if (!pending.current || pending.current === request)
        setBusy(false);
    }
  }
  return <Context.Provider value={controller}>{children}
  <div className="sr-only" aria-live="polite" aria-atomic="true">{announcement}</div>
  <RecentAuthDialog open={open} preferPasskey={preferPasskey} passkeyOffered={passkeyOffered} ownerNeeded={!admission.ready && !(retry.canRetry("password") && retry.canRetry("passkey"))} description={purpose === "sharing" ? RECENT_AUTH_SHARING_DESCRIPTION : undefined} factorRequired={factor} busy={busy} error={retry.message("password") ?? retry.message("passkey") ?? error} passwordDisabled={admission.busy || (!admission.ready && !retry.canRetry("password"))} passkeyDisabled={admission.busy || (!admission.ready && !retry.canRetry("passkey"))} ownerFields={<OwnerCodeFields owner={admission} disabled={busy} />} onPassword={(password, code) => void prove("password", password, code)} onPasskey={code => void prove("passkey", undefined, code)} onCancel={cancel}/>
 </Context.Provider>;
}
