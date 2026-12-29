import type { Schemas } from "./schema";

export type OwnerProof = Pick<Schemas["OpaqueLoginStartIn"], "preauth_nonce" | "attempt_grant">;
/** Hands over the held grant, once. Passed to the step that waits (the start of a password proof),
 * so the grant is spent there and not when a prompt before it is cancelled. */
export type TakeOwnerProof = () => OwnerProof | undefined;
type Exchange = { nonce: string };
/** Process memory only. Twins: Android ui/SigninCodeState.kt ↔ iOS UI/SigninLinkState.swift.
 * Taking a grant spends it locally even if the reply is lost. The signed challenge carries TOTP. */
export class OwnerAdmission {
  private pending?: Exchange;
  private proof?: OwnerProof;
  private deadline = 0;
  begin(): Exchange | null {
    if (this.pending) return null;
    this.clear();
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    const nonce = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    return this.pending = { nonce };
  }
  accept(ticket: Exchange, result: Schemas["AttemptGrantOut"]): boolean {
    if (this.pending !== ticket) return false;
    this.pending = undefined;
    this.proof = { preauth_nonce: ticket.nonce, attempt_grant: result.attempt_grant };
    this.deadline = Date.now() + result.expires_in * 1000;
    return true;
  }
  release(ticket: Exchange) { if (this.pending === ticket) this.pending = undefined; }
  get ready() { return !!this.proof && Date.now() < this.deadline; }
  take(): OwnerProof | undefined {
    if (!this.ready) { this.clear(); return undefined; }
    const proof = this.proof;
    this.clear();
    return proof;
  }
  clear() { this.pending = undefined; this.proof = undefined; this.deadline = 0; }
}
