import { AuthContext } from "@/providers/AuthProvider";
import { useContext, useEffect, useRef, useState } from "react";
import { api, sessionIdentity, LOCAL_PHI_CLEARED_EVENT } from "./api";
import { EMAIL_LINK_REQUESTED, normalizeSigninCode } from "./authMessages";
import { OwnerAdmission } from "./ownerAdmission";
import { useAuthRetry } from "./useAuthRetry";

// A same-tab landing handoff, never router/history/storage state. Reauth is bound to this session.
let handoff: { owner: string; admission: OwnerAdmission } | undefined;
const recipients = new Map<string, Set<object>>();
function clearHandoff() { handoff?.admission.clear(); handoff = undefined; }
window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clearHandoff);
export function handoffOwnerAdmission(email: string, stage: "primary" | "reauth", admission: OwnerAdmission) {
  handoff?.admission.clear();
  handoff = { owner: ownerKey(email, stage), admission };
}
function ownerKey(email: string, stage: string) { return `${stage}:${email.trim().toLowerCase()}:${sessionIdentity()}`; }
export function useOwnerAdmission(email: string, stage: "primary" | "reauth", flowOwner: unknown = true) {
  const key = ownerKey(email, stage);
  const current = useRef({ key, flowOwner, admission: new OwnerAdmission(), generation: 0, busy: false, factorCode: "", factorOffered: false, message: null as string | null });
  if (current.current.key !== key || current.current.flowOwner !== flowOwner) {
    current.current.admission.clear();
    current.current = { key, flowOwner, admission: new OwnerAdmission(), generation: current.current.generation + 1, busy: false, factorCode: "", factorOffered: false, message: null };
  }
  const state = current.current;
  const [, render] = useState(0);
  const setMessage = (message: string | null) => { state.message = message; render(n => n + 1); };
  const setFactorCode = (code: string) => { state.factorCode = code; render(n => n + 1); };
  // Stays once a code was accepted: a mistyped password spends the code, not the need for the factor.
  if (admission().ready) state.factorOffered = true;
  const retry = useAuthRetry(key);
  function admission() {
    if (handoff?.owner === key) {
      if (handoff.admission.ready) return handoff.admission;
      clearHandoff();
    }
    return state.admission;
  }
  function take() {
    const source = admission();
    const proof = source.take();
    if (handoff?.admission === source) clearHandoff();
    state.message = null;
    render(n => n + 1);
    return proof;
  }
  function clear() {
    if (current.current !== state) return;
    state.generation++; state.busy = false; state.factorOffered = false; state.admission.clear();
    if (handoff?.owner === key) { handoff.admission.clear(); handoff = undefined; }
    setMessage(null); setFactorCode(""); render(n => n + 1);
  }
  useEffect(() => {
    const active = recipients.get(key) ?? new Set<object>();
    recipients.set(key, active);
    active.add(state);
    const dispose = () => {
      state.generation++; state.admission.clear(); state.busy = false;
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, dispose);
    return () => {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, dispose);
      dispose(); active.delete(state);
      // React may immediately replace a closed dialog scope or repeat effect setup.
      queueMicrotask(() => {
        if (!active.size) {
          recipients.delete(key);
          if (handoff?.owner === key) clearHandoff();
        }
      });
    };
  }, [key, state]);
  async function run(action: "mail" | "exchange", input?: string) {
    if (current.current !== state || state.busy || !retry.canRetry(action) || !email.trim()) return;
    const code = input === undefined ? undefined : normalizeSigninCode(input);
    if (action === "exchange" && !code) { setMessage("Enter the sign-in code from your email."); return; }
    state.busy = true; render(n => n + 1); setMessage(null);
    const generation = state.generation;
    const valid = () => current.current === state && state.generation === generation && ownerKey(email, stage) === key;
    if (action === "exchange" && handoff?.owner === key) clearHandoff();
    const ticket = action === "exchange" ? state.admission.begin() : null;
    try {
      if (ticket) {
        const result = await api.exchangeSigninLink({ email: email.trim(), code: code!, preauth_nonce: ticket.nonce, stage });
        if (valid() && state.admission.accept(ticket, result)) setMessage("Sign-in code accepted. Enter your password to continue.");
      } else {
        await api.requestSigninLink(email.trim());
        if (valid()) setMessage(EMAIL_LINK_REQUESTED);
      }
    } catch (e) {
      if (valid() && !retry.record(action, e)) setMessage(e instanceof Error ? e.message : "Could not check the sign-in code. Try again.");
    } finally {
      if (ticket) state.admission.release(ticket);
      if (valid()) { state.busy = false; render(n => n + 1); }
    }
  }
  return { scope: state, get ready() { return admission().ready; }, busy: state.busy, message: retry.message("mail") ?? retry.message("exchange") ?? state.message,
    request: () => run("mail"), exchange: (code: string) => run("exchange", code), retry,
    take,
    /** The typed second factor for the form's body, cleared as it is read. */
    takeFactor: () => { const code = state.factorCode.trim(); setFactorCode(""); return code ? { totp_code: code } : {}; },
    factorCode: state.factorCode, setFactorCode, factorOffered: state.factorOffered, clear,
  };
}

export function useReauthOwner(flowOwner: unknown = true) {
  const auth = useContext(AuthContext);
  return useOwnerAdmission(auth?.user?.email ?? "", "reauth", flowOwner);
}
