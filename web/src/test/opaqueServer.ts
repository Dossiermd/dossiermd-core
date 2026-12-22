/**
 * A test-only stand-in for the server half of the password-never-sent account flows
 * (`app/api/opaque_auth.py`, `app/security/opaque.py`). It runs the REAL exchange with the same
 * primitives the client uses (P-256 OPRF + 3DH, X-Wing, Ed25519), so a flow driven against it
 * exercises every request the browser would send. It verifies what the real server verifies
 * (KE3, the wrap signatures, the reset possession proof, the mailed code, the ceremony secret)
 * and RECORDS every request, so a test can assert that no password ever appears in one.
 *
 * It is not a security implementation: fixed keys, no rate limits, no timing discipline.
 */
import { p256 } from "@noble/curves/nist.js";
import { expand as hkdfExpand, extract as hkdfExtract } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import {
  b64uDecode,
  b64uEncode,
  concatBytes,
  constantTimeEqual,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  ed25519Verify,
  familyKeyWrapAad,
  familyKeyWrapSignedMessage,
  unwrapVaultFromRecoveryKey,
  utf8Bytes,
  xwingEncaps,
  xwingKeygenDerand,
  type SignedGrantEpochWire,
} from "@/lib/tnoCrypto";
import { access, json } from "@/lib/browserSession.fixtures";

const CONTEXT = utf8Bytes("dossiermd-opaque-v2");
const SERVER_ID = utf8Bytes("dossiermd-server");
const u16 = (n: number) => new Uint8Array([(n >> 8) & 0xff, n & 0xff]);
const u64 = (n: number) => {
  const b = new Uint8Array(8);
  new DataView(b.buffer).setBigUint64(0, BigInt(n), false);
  return b;
};
const scalar = (seed: string) => p256.Point.Fn.fromBytes(sha256(utf8Bytes(seed))) || 1n;
const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const ecdhX = (priv: Uint8Array, pub: Uint8Array) => p256.getSharedSecret(priv, pub, true).subarray(1, 33);

function expandLabel(secret: Uint8Array, label: string, context: Uint8Array, length: number): Uint8Array {
  const full = utf8Bytes(`OPAQUE-${label}`);
  return hkdfExpand(sha256, secret, concatBytes(u16(length), new Uint8Array([full.length]), full, new Uint8Array([context.length]), context), length);
}

export interface RecordedRequest {
  method: string;
  url: string;
  path: string;
  headers: Record<string, string>;
  body: string;
}

interface FamilyRow {
  family_id: string;
  key_epoch: number;
  pub_vault: Uint8Array | null;
  recovery_wrapped: string | null;
  /** user id → the wrap that login holds. */
  wraps: Map<string, { wrapped_vk: string; signature: string; signer: string }>;
  roles: Map<string, "owner" | "admin" | "member" | "viewer">;
}

interface Account {
  user_id: string;
  email: string;
  display_name: string;
  record: Uint8Array;
  cred_version: number;
  has_secret_key: boolean;
  pub_user_kem: string;
  pub_user_sign: string;
  wrapped_user_keys: string;
  wrapped_vk_journal: string | null;
  /** A reset waiting out its hold: applied by `releaseReset`. */
  staged?: Record<string, unknown> & { family_keys: { family_id: string; key_epoch: number; wrapped_vk: string; signature: string }[] };
}

export const MAILED_CODE = "246810";
export const RESET_TOKEN = "reset-link-token-0123456789abcdef";
export const INVITE_HANDLE = "cap-handle-invite-1";

export class FakeOpaqueServer {
  readonly requests: RecordedRequest[] = [];
  readonly accounts = new Map<string, Account>();
  readonly families = new Map<string, FamilyRow>();
  /** A legacy password-hash account: signed in, no password-wrapped keys. */
  legacyUserId: string | null = null;
  mode: "enforce" | "compat" = "enforce";
  verification = true;
  /** The signed-in login the bearer-less test session maps to. */
  current: string | null = null;
  invitation: { email: string; family_id: string; kind: "join" | "graduation"; available: boolean } | null = null;
  /** The opened invitation's capability handle (what `X-Capability-Handle` must carry). */
  inviteHandle: string = INVITE_HANDLE;
  /** Failed-attempt ledger, per login: every proof START is charged as one failed attempt
   *  (the answer lets a guess be tested offline) and only a valid final message clears it. */
  readonly charged = new Map<string, number>();
  private charge(account: Account): void { this.charged.set(account.email, (this.charged.get(account.email) ?? 0) + 1); }
  private clear(account: Account): void { this.charged.set(account.email, 0); }
  /** Extra routes a test adds (a sensitive endpoint, a status read): path → answer. */
  readonly extra = new Map<string, (body: Record<string, unknown>, request: RecordedRequest) => Response | Promise<Response>>();
  /** Restored families' live claim links: family id → token (`dossiermd claim-link`). */
  readonly claims = new Map<string, string>();
  private readonly claimChallenges = new Map<string, { user_id: string; ss: Uint8Array }>();
  private seq = 100;
  private readonly staticPriv = p256.Point.Fn.toBytes(scalar("server-static"));
  private readonly staticPub = p256.getPublicKey(this.staticPriv, true);
  private readonly ceremonies = new Map<string, Record<string, unknown>>();
  private epoch: SignedGrantEpochWire | null = null;
  /** The 72-hour recovery (server `start_recovery_escrow` / `release_recovery_escrow`), when a
   *  test switches it on. `bundles` is what the recovery service would release per family
   *  (dk_standard || priv_vault_seed, 64 bytes); `now` is the service's clock, epoch seconds. */
  escrow: { enabled: boolean; now: number; bundles: Map<string, Uint8Array> } | null = null;
  /** The hold an escrow start opened (one per server, like the account's single hold). */
  escrowHold: { email: string; user_id: string; hold_id: string; pub: Uint8Array; release_at: number; grant: string | null; closed: boolean } | null = null;

  private oprfKey(userRef: string, version: number): bigint {
    return scalar(`oprf|${userRef}|${version}`);
  }
  private evaluate(userRef: string, version: number, blinded: Uint8Array): Uint8Array {
    return p256.Point.fromBytes(blinded).multiply(this.oprfKey(userRef, version)).toBytes(true);
  }
  private id(): string { return uuid(this.seq++); }

  private async signedEpoch(): Promise<SignedGrantEpochWire> {
    if (this.epoch) return this.epoch;
    const issuerSeed = new Uint8Array(32).fill(0x41);
    const epochKp = xwingKeygenDerand(new Uint8Array(32).fill(0x42));
    const now = Math.floor(Date.now() / 1000);
    const kid = "ep_fake_0001";
    const msg = concatBytes(utf8Bytes("dm-grant-epoch-v1|"), utf8Bytes(kid), u64(now - 60), u64(now + 3600), epochKp.publicKey);
    this.epoch = {
      kid, issued_at: now - 60, expires_at: now + 3600,
      public_key: b64uEncode(epochKp.publicKey),
      issuer_public_key: b64uEncode(await ed25519PublicKeyFromSeed(issuerSeed)),
      signature: b64uEncode(await ed25519Sign(issuerSeed, msg)),
    };
    return this.epoch;
  }

  /** KE1 → KE2 against an account's CURRENT record; remembers the KE3 that would prove it. */
  private respondLogin(ke1: Uint8Array, account: Account, prefix: string): { ceremony_id: string; ke2: string } {
    this.charge(account);
    const blinded = ke1.subarray(0, 33);
    const clientEphPub = ke1.subarray(65, 98);
    const clientPub = account.record.subarray(1, 34);
    const maskingKey = account.record.subarray(34, 66);
    const envelope = account.record.subarray(66, 130);
    const evaluated = this.evaluate(account.user_id, account.cred_version, blinded);
    const maskingNonce = crypto.getRandomValues(new Uint8Array(32));
    const pad = hkdfExpand(sha256, maskingKey, concatBytes(maskingNonce, utf8Bytes("CredentialResponsePad")), 97);
    const clear = concatBytes(this.staticPub, envelope);
    const masked = clear.map((b, i) => b ^ pad[i]);
    const serverNonce = crypto.getRandomValues(new Uint8Array(32));
    const ephPriv = p256.utils.randomSecretKey();
    const ephPub = p256.getPublicKey(ephPriv, true);
    const dh = concatBytes(ecdhX(ephPriv, clientEphPub), ecdhX(this.staticPriv, clientEphPub), ecdhX(ephPriv, clientPub));
    const clientId = utf8Bytes(account.email);
    const body = concatBytes(evaluated, maskingNonce, masked, serverNonce, ephPub);
    const preamble = concatBytes(utf8Bytes("OPAQUEv1-"), u16(CONTEXT.length), CONTEXT, u16(clientId.length), clientId, ke1, u16(SERVER_ID.length), SERVER_ID, body);
    const prk = hkdfExtract(sha256, dh, new Uint8Array(0));
    const preambleHash = sha256(preamble);
    const handshake = expandLabel(prk, "HandshakeSecret", preambleHash, 32);
    const km2 = expandLabel(handshake, "ServerMAC", new Uint8Array(0), 32);
    const km3 = expandLabel(handshake, "ClientMAC", new Uint8Array(0), 32);
    const serverMac = hmac(sha256, km2, preambleHash);
    const expected = hmac(sha256, km3, sha256(concatBytes(preamble, serverMac)));
    const ceremony_id = `cer${this.seq++}${prefix}`.padEnd(20, "0");
    this.ceremonies.set(`${prefix}:${ceremony_id}`, { user_id: account.user_id, cred_version: account.cred_version, expected: b64uEncode(expected) });
    return { ceremony_id, ke2: b64uEncode(concatBytes(body, serverMac)) };
  }

  /** Spend a ceremony; true only for a KE3 that proves this account's current credential. */
  private checkProof(prefix: string, ceremonyId: unknown, ke3: unknown, account: Account): boolean {
    const key = `${prefix}:${String(ceremonyId)}`;
    const c = this.ceremonies.get(key);
    this.ceremonies.delete(key);
    const valid = !!c && c.user_id === account.user_id && c.cred_version === account.cred_version &&
      typeof ke3 === "string" && constantTimeEqual(b64uDecode(ke3), b64uDecode(String(c.expected)));
    if (valid) this.clear(account);
    return valid;
  }

  private me(): Account | null {
    return this.current ? [...this.accounts.values()].find((a) => a.user_id === this.current) ?? null : null;
  }

  /** What a sensitive route does with its re-auth fields: the proof for these accounts. */
  reauthAccepted(body: Record<string, unknown>, field: "password" | "current_password"): Response | null {
    const account = this.me();
    if (!account) return null; // a legacy account: the route's own password check applies
    if (body.opaque_ceremony_id === undefined) return json({ detail: { code: "opaque_proof_required", message: "Confirm your password to continue." } }, 400);
    if (body[field]) return json({ detail: "password must be empty beside a proof" }, 422);
    return this.checkProof("reauth", body.opaque_ceremony_id, body.opaque_ke3, account) ? null : json({ detail: "current password is incorrect" }, 400);
  }

  private async verifyFamilyWrap(signerPub: string, familyId: string, userId: string, epoch: number, wrapped: string, signature: string): Promise<boolean> {
    return ed25519Verify(
      b64uDecode(signerPub),
      familyKeyWrapSignedMessage(familyKeyWrapAad(familyId, userId, epoch), b64uDecode(wrapped)),
      b64uDecode(signature),
    );
  }

  private vaultKeys(): Record<string, unknown> {
    const epoch = this.epoch;
    const account = this.me();
    if (!account) {
      return { user_id: this.legacyUserId ?? uuid(1), has_secret_key: false, wrapped_user_keys: null, family_keys: [], pending_family_keys: [], demo_bundles: [], vault_epoch: epoch };
    }
    const held: unknown[] = [];
    const pending: unknown[] = [];
    for (const family of this.families.values()) {
      if (!family.roles.has(account.user_id)) continue;
      const wrap = family.wraps.get(account.user_id);
      if (!wrap) { pending.push({ family_id: family.family_id, key_epoch: family.key_epoch, code: "awaiting_family_key" }); continue; }
      const signer = [...this.accounts.values()].find((a) => a.user_id === wrap.signer);
      held.push({
        family_id: family.family_id, key_epoch: family.key_epoch, strict_tno: false, recovery_escrow_active: false,
        pub_vault: family.pub_vault ? b64uEncode(family.pub_vault) : null,
        wrapped_vk: wrap.wrapped_vk, signature: wrap.signature, signer_user_id: wrap.signer,
        signer_pub_user_sign: signer?.pub_user_sign ?? null,
      });
    }
    return {
      user_id: account.user_id, has_secret_key: account.has_secret_key, pub_user_kem: account.pub_user_kem,
      pub_user_sign: account.pub_user_sign, wrapped_user_keys: account.wrapped_user_keys,
      wrapped_vk_journal: account.wrapped_vk_journal, family_keys: held, pending_family_keys: pending,
      demo_bundles: [], vault_epoch: epoch,
    };
  }

  /** The reset's authority: the mailed link's token, or a released recovery's unspent grant. */
  private async resetAuthorityValid(account: Account, body: Record<string, unknown>): Promise<boolean> {
    if (body.recovery_phrase !== undefined) {
      // Like the server: the phrase must open the wrap of a family this login owns.
      for (const f of this.families.values()) {
        if (f.roles.get(account.user_id) !== "owner" || !f.recovery_wrapped) continue;
        try {
          await unwrapVaultFromRecoveryKey({ recoveryKey: String(body.recovery_phrase), familyId: f.family_id, wrapped: b64uDecode(f.recovery_wrapped) });
          return true;
        } catch { /* not this family's phrase */ }
      }
      return false;
    }
    if (body.recovery_grant !== undefined) {
      const hold = this.escrowHold;
      return !!hold && !hold.closed && hold.user_id === account.user_id && hold.grant !== null && body.recovery_grant === hold.grant;
    }
    return body.reset_token === RESET_TOKEN;
  }

  /** A family another login owns, for a test that only needs somewhere to join. */
  addFamily(family_id: string): void {
    this.families.set(family_id, { family_id, key_epoch: 1, pub_vault: null, recovery_wrapped: null, wraps: new Map([["someone-else", { wrapped_vk: "", signature: "", signer: "someone-else" }]]), roles: new Map() });
  }

  /** The hold on a staged reset ran out: the staged credential becomes the account's. */
  releaseReset(email: string): void {
    const account = this.accounts.get(email)!;
    const staged = account.staged!;
    Object.assign(account, {
      record: b64uDecode(String(staged.opaque_record)), cred_version: staged.cred_version,
      pub_user_kem: staged.pub_user_kem, pub_user_sign: staged.pub_user_sign,
      wrapped_user_keys: staged.wrapped_user_keys, wrapped_vk_journal: staged.wrapped_vk_journal ?? null, staged: undefined,
    });
    for (const family of this.families.values()) {
      if (!family.roles.has(account.user_id)) continue;
      family.wraps.delete(account.user_id); // sealed to the replaced public key
      const fresh = staged.family_keys.find((k) => k.family_id === family.family_id);
      if (fresh) family.wraps.set(account.user_id, { wrapped_vk: fresh.wrapped_vk, signature: fresh.signature, signer: account.user_id });
    }
  }

  readonly fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = new URL(url, "http://localhost").pathname.replace(/^\/api/, "");
    const headers: Record<string, string> = {};
    new Headers(init?.headers).forEach((v, k) => { headers[k] = v; });
    const text = typeof init?.body === "string" ? init.body : init?.body ? String(init.body) : "";
    this.requests.push({ method: init?.method ?? "GET", url, path, headers, body: text });
    const body = text ? JSON.parse(text) as Record<string, unknown> : {};
    const extra = this.extra.get(path);
    if (extra) return extra(body, this.requests[this.requests.length - 1]);
    return this.route(path, body, headers);
  };

  private async route(path: string, body: Record<string, unknown>, headers: Record<string, string>): Promise<Response> {
    const refused = (code: string, status = 400, message = code) => json({ detail: { code, message } }, status);
    if (path === "/auth/vault-epoch") {
      return json({ epoch: await this.signedEpoch(), tno_mode: this.mode, recovery_escrow_enabled: this.escrow?.enabled ?? false, pub_recovery: null });
    }
    if (path === "/auth/vault-keys") { await this.signedEpoch(); return json(this.vaultKeys()); }

    // --- sign-up -----------------------------------------------------------------------------
    if (path === "/auth/opaque/register/start") {
      const user_id = this.id(), family_id = this.id(), ceremony_id = `reg${this.seq++}`.padEnd(20, "0");
      this.ceremonies.set(`reg:${ceremony_id}`, { user_id, family_id, email: String(body.email).trim().toLowerCase(), display_name: body.display_name });
      return json({
        ceremony_id, user_id, family_id,
        evaluated_element: b64uEncode(this.evaluate(user_id, 1, b64uDecode(String(body.blinded_element)))),
        server_public_key: b64uEncode(this.staticPub), recovery_escrow_enabled: false, pub_recovery: null,
        verification_required: this.verification,
      });
    }
    if (path === "/auth/opaque/register/finish") {
      const c = this.ceremonies.get(`reg:${String(body.ceremony_id)}`);
      if (this.verification && !body.email_code) return refused("email_code_required");
      if (!c) return refused("code_invalid");
      if (this.verification && body.email_code !== MAILED_CODE) return refused("code_invalid", 400, "That code is incorrect or has expired.");
      const user_id = String(c.user_id), family_id = String(c.family_id);
      if (!await this.verifyFamilyWrap(String(body.pub_user_sign), family_id, user_id, 1, String(body.wrapped_vk), String(body.wrapped_vk_sig))) {
        return json({ detail: "invalid wrapped_vk_sig" }, 422);
      }
      this.ceremonies.delete(`reg:${String(body.ceremony_id)}`);
      this.accounts.set(String(c.email), {
        user_id, email: String(c.email), display_name: String(c.display_name), record: b64uDecode(String(body.opaque_record)), cred_version: 1,
        has_secret_key: !!body.has_secret_key, pub_user_kem: String(body.pub_user_kem), pub_user_sign: String(body.pub_user_sign),
        wrapped_user_keys: String(body.wrapped_user_keys), wrapped_vk_journal: (body.wrapped_vk_journal as string | null) ?? null,
      });
      this.families.set(family_id, {
        family_id, key_epoch: 1, pub_vault: b64uDecode(String(body.pub_vault)), recovery_wrapped: String(body.recovery_wrapped),
        wraps: new Map([[user_id, { wrapped_vk: String(body.wrapped_vk), signature: String(body.wrapped_vk_sig), signer: user_id }]]),
        roles: new Map([[user_id, "owner"]]),
      });
      this.current = user_id;
      return json({ ...access(1, `access-${user_id}`), recovery_code: "" }, 201);
    }
    if (path === "/auth/register/resend") return json({ status: "verification_sent" }, 202);

    // --- sign-in / proofs of the current credential -------------------------------------------
    if (path === "/auth/opaque/login/start") {
      const account = this.accounts.get(String(body.email).trim().toLowerCase());
      if (!account) return json({ ceremony_id: "dummy0000000000000000", ke2: b64uEncode(new Uint8Array(259).fill(2)) });
      return json(this.respondLogin(b64uDecode(String(body.ke1)), account, "login"));
    }
    if (path === "/auth/opaque/login/finish") {
      const account = [...this.accounts.values()].find((a) => this.ceremonies.get(`login:${String(body.ceremony_id)}`)?.user_id === a.user_id);
      if (!account || !this.checkProof("login", body.ceremony_id, body.ke3, account)) return json({ detail: "Invalid email, password, or Secret Key" }, 401);
      this.current = account.user_id;
      return json(access(1, `access-${account.user_id}`));
    }
    if (path === "/auth/opaque/reauth/start") {
      const account = this.me();
      if (!account) return refused("opaque_not_enrolled", 409);
      const proof = this.respondLogin(b64uDecode(String(body.ke1)), account, "reauth");
      if (body.blinded_element === undefined) return json(proof);
      // An email change: the next version's evaluation, for the record under the new address.
      const next = account.cred_version + 1;
      return json({
        ...proof, cred_version: next,
        evaluated_element: b64uEncode(this.evaluate(account.user_id, next, b64uDecode(String(body.blinded_element)))),
        server_public_key: b64uEncode(this.staticPub),
      });
    }
    if (path === "/auth/change-email" && this.me()) {
      const account = this.me()!;
      const rebind = body.opaque_rebind as Record<string, unknown> | undefined;
      if (!rebind) return refused("opaque_rebind_required", 409, "Update the app to change the email of this account.");
      const refusal = this.reauthAccepted(body, "current_password");
      if (refusal) return refusal;
      if (rebind.cred_version !== account.cred_version + 1) return refused("stale_credential_version", 409, "Your sign-in settings changed. Start again.");
      this.accounts.delete(account.email);
      Object.assign(account, {
        email: String(body.new_email), record: b64uDecode(String(rebind.opaque_record)), cred_version: rebind.cred_version,
        wrapped_user_keys: rebind.wrapped_user_keys, wrapped_vk_journal: rebind.wrapped_vk_journal ?? account.wrapped_vk_journal,
      });
      this.accounts.set(account.email, account);
      return new Response(null, { status: 204 });
    }
    if (path === "/auth/opaque/reauth/finish") {
      // Settles a proof that rides no sensitive request: clears the attempt, grants nothing.
      const account = this.me();
      if (!account || !this.checkProof("reauth", body.ceremony_id, body.ke3, account)) return json({ detail: "current password is incorrect" }, 400);
      return new Response(null, { status: 204 });
    }
    if (path === "/auth/opaque/change-password/start") {
      const account = this.me();
      if (!account) return refused("opaque_not_enrolled", 409);
      const next = account.cred_version + 1;
      return json({
        ...this.respondLogin(b64uDecode(String(body.ke1)), account, "pwchange"), cred_version: next,
        evaluated_element: b64uEncode(this.evaluate(account.user_id, next, b64uDecode(String(body.blinded_element)))),
        server_public_key: b64uEncode(this.staticPub),
      });
    }
    if (path === "/auth/opaque/change-password/finish") {
      const account = this.me()!;
      if (!this.checkProof("pwchange", body.ceremony_id, body.ke3, account)) return json({ detail: "current password is incorrect" }, 400);
      if (body.cred_version !== account.cred_version + 1) return refused("stale_credential_version", 409, "Your sign-in settings changed. Start again.");
      Object.assign(account, {
        record: b64uDecode(String(body.opaque_record)), cred_version: body.cred_version,
        wrapped_user_keys: body.wrapped_user_keys, wrapped_vk_journal: body.wrapped_vk_journal ?? account.wrapped_vk_journal,
      });
      return json(access(2, `access-${account.user_id}-changed`));
    }

    // --- invitations ---------------------------------------------------------------------------
    if (path === "/auth/opaque/invitations/start") {
      const inv = headers["x-capability-handle"] === this.inviteHandle ? this.invitation : null;
      const user_id = this.id(), challenge_id = this.id();
      if (inv?.available && inv.kind === body.kind) {
        this.ceremonies.set(`invite:${challenge_id}`, { user_id, secret: body.ceremony_secret, display_name: body.display_name });
      }
      return json({
        status: "verification_sent", challenge_id, user_id,
        evaluated_element: b64uEncode(this.evaluate(user_id, 1, b64uDecode(String(body.blinded_element)))),
        server_public_key: b64uEncode(this.staticPub),
      }, 202);
    }
    if (path === "/auth/opaque/invitations/finish") {
      const inv = headers["x-capability-handle"] === this.inviteHandle ? this.invitation : null;
      const c = this.ceremonies.get(`invite:${String(body.challenge_id)}`);
      if (!inv?.available || !c) return refused("invitation_unavailable");
      if (body.code !== MAILED_CODE) return refused("code_invalid", 400, "That code is incorrect or has expired.");
      if (body.ceremony_secret !== c.secret) return refused("ceremony_mismatch", 400, "This code belongs to a sign-up started somewhere else. Start again.");
      if (this.accounts.has(inv.email)) return refused("sign_in_required", 409);
      this.ceremonies.delete(`invite:${String(body.challenge_id)}`);
      const user_id = String(c.user_id);
      this.accounts.set(inv.email, {
        user_id, email: inv.email, display_name: String(c.display_name ?? "Invited"), record: b64uDecode(String(body.opaque_record)), cred_version: 1,
        has_secret_key: false, pub_user_kem: String(body.pub_user_kem), pub_user_sign: String(body.pub_user_sign),
        wrapped_user_keys: String(body.wrapped_user_keys), wrapped_vk_journal: (body.wrapped_vk_journal as string | null) ?? null,
      });
      inv.available = false;
      this.current = user_id;
      if (inv.kind === "graduation") {
        const family_id = this.id();
        this.families.set(family_id, { family_id, key_epoch: 1, pub_vault: null, recovery_wrapped: null, wraps: new Map(), roles: new Map([[user_id, "owner"]]) });
        return json({ ...access(1, `access-${user_id}`), kind: "graduated", recovery_code: "graduate recovery phrase words" }, 201);
      }
      this.families.get(inv.family_id)!.roles.set(user_id, "member");
      return json({ ...access(1, `access-${user_id}`), kind: "accepted" }, 201);
    }

    // --- member keys ---------------------------------------------------------------------------
    const keys = /^\/units\/([0-9a-f-]{36})\/member-keys(\/public)?$/.exec(path);
    if (keys) {
      const family = this.families.get(keys[1]);
      const caller = this.me();
      if (!family || !caller || !family.roles.has(caller.user_id)) return json({ detail: "not found" }, 404);
      if (keys[2]) {
        return json([...family.roles.keys()].map((uid) => {
          const a = [...this.accounts.values()].find((x) => x.user_id === uid)!;
          return { user_id: uid, pub_user_kem: a.pub_user_kem, pub_user_sign: a.pub_user_sign, has_family_key: family.wraps.has(uid) };
        }));
      }
      const target = String(body.user_id);
      if (!family.roles.has(target)) return json({ detail: "target user is not a member of this unit" }, 404);
      if (body.key_epoch !== family.key_epoch) return json({ detail: "key_epoch mismatch" }, 409);
      if (!await this.verifyFamilyWrap(caller.pub_user_sign, family.family_id, target, family.key_epoch, String(body.wrapped_vk), String(body.signature))) {
        return json({ detail: "invalid signature" }, 422);
      }
      if (family.wraps.has(target)) return refused("member_key_exists", 409, "This member already holds the family key for this epoch.");
      family.wraps.set(target, { wrapped_vk: String(body.wrapped_vk), signature: String(body.signature), signer: caller.user_id });
      return json({ family_id: family.family_id, user_id: target, key_epoch: family.key_epoch, signer_user_id: caller.user_id }, 201);
    }

    // --- 72-hour recovery ------------------------------------------------------------------------
    if (path === "/auth/recovery-escrow/start") {
      if (!this.escrow?.enabled) return refused("recovery_escrow_disabled", 404);
      const account = this.accounts.get(String(body.email).trim().toLowerCase());
      if (!account || body.reset_token !== RESET_TOKEN || this.escrowHold?.grant) return refused("recovery_escrow_refused", 400);
      const hold_id = uuid(this.seq++);
      this.escrowHold = {
        email: account.email, user_id: account.user_id, hold_id, pub: b64uDecode(String(body.pub_client_rec)),
        release_at: this.escrow.now + 72 * 3600, grant: null, closed: false,
      };
      return json({ hold_id, release_at: this.escrowHold.release_at, user_id: account.user_id }, 201);
    }
    if (path === "/auth/recovery-escrow/release") {
      if (!this.escrow?.enabled) return refused("recovery_escrow_disabled", 404);
      const hold = this.escrowHold;
      if (!hold || hold.hold_id !== body.hold_id || hold.email !== String(body.email).trim().toLowerCase()) return refused("recovery_hold_not_found", 404);
      if (hold.closed) return refused("recovery_hold_closed", 409);
      if (this.escrow.now < hold.release_at) return json({ detail: { code: "recovery_hold_pending", message: "not yet", release_at: hold.release_at } }, 425);
      hold.grant ??= b64uEncode(crypto.getRandomValues(new Uint8Array(32)));
      const families = [];
      for (const [family_id, bundle] of this.escrow.bundles) {
        families.push({ family_id, sealed_bundle: b64uEncode(await sealToDevice(hold.pub, `dm-recovery-release-v4|${family_id}|${hold.hold_id}`, `recovery-release:v4:${family_id}:${hold.hold_id}`, bundle)) });
      }
      const ctx = `recovery-grant:v1:${hold.user_id}:${hold.hold_id}`;
      return json({
        hold_id: hold.hold_id, families,
        sealed_recovery_grant: b64uEncode(await sealToDevice(hold.pub, `dm-recovery-grant-v1|${ctx}`, ctx, utf8Bytes(hold.grant))),
      });
    }

    // --- reset ---------------------------------------------------------------------------------
    if (path === "/auth/opaque/reset/start") {
      const account = this.accounts.get(String(body.email).trim().toLowerCase());
      if (!account || !await this.resetAuthorityValid(account, body)) return refused("reset_unavailable", 400, "This reset link is invalid or has expired.");
      const next = account.cred_version + 1;
      const challenges: Record<string, { epoch: number; ss: string }> = {};
      const families = [...this.families.values()].filter((f) => f.roles.has(account.user_id)).map((f) => {
        let challenge: string | null = null;
        if (f.pub_vault) {
          const { ciphertext, sharedSecret } = xwingEncaps(f.pub_vault);
          challenge = b64uEncode(ciphertext);
          challenges[f.family_id] = { epoch: f.key_epoch, ss: b64uEncode(sharedSecret) };
        }
        const owner = f.roles.get(account.user_id) === "owner";
        return {
          family_id: f.family_id, key_epoch: f.key_epoch, role: f.roles.get(account.user_id),
          sole_key_holder: f.wraps.size === 1 && f.wraps.has(account.user_id),
          pub_vault: f.pub_vault ? b64uEncode(f.pub_vault) : null, possession_challenge: challenge,
          recovery_wrapped: owner ? f.recovery_wrapped : null, recovery_salt: null,
          recovery_escrow: owner && !!this.escrow?.enabled && !!f.recovery_wrapped,
        };
      });
      const ceremony_id = `rst${this.seq++}`.padEnd(20, "0");
      this.ceremonies.set(`reset:${ceremony_id}`, { user_id: account.user_id, cred_version: next, challenges, phrase: body.recovery_phrase !== undefined });
      return json({
        ceremony_id, user_id: account.user_id, cred_version: next,
        evaluated_element: b64uEncode(this.evaluate(account.user_id, next, b64uDecode(String(body.blinded_element)))),
        server_public_key: b64uEncode(this.staticPub), families,
      });
    }
    if (path === "/auth/opaque/reset/finish") {
      const account = this.accounts.get(String(body.email).trim().toLowerCase());
      const c = this.ceremonies.get(`reset:${String(body.ceremony_id)}`);
      this.ceremonies.delete(`reset:${String(body.ceremony_id)}`);
      // Like the server: the phrase never comes back at the finish; a phrase ceremony takes no
      // other authority, and any other ceremony needs its own again.
      if (body.recovery_phrase !== undefined) return json({ detail: "extra field recovery_phrase" }, 422);
      const authorised = c?.phrase
        ? body.reset_token === undefined && body.recovery_grant === undefined
        : !!account && await this.resetAuthorityValid(account, body);
      if (!account || !c || c.user_id !== account.user_id || !authorised) return refused("reset_unavailable", 400, "This reset link is invalid or has expired.");
      if (body.cred_version !== c.cred_version) return refused("stale_credential_version", 409, "Your sign-in settings changed. Start again.");
      const family_keys = body.family_keys as { family_id: string; key_epoch: number; wrapped_vk: string; signature: string; possession_proof: string }[];
      const challenges = c.challenges as Record<string, { epoch: number; ss: string }>;
      for (const item of family_keys) {
        const issued = challenges[item.family_id];
        if (!issued) return refused("possession_proof_invalid", 400, "That recovery phrase or key doesn't match this family.");
        const binding = sha256(concatBytes(b64uDecode(String(body.pub_user_kem)), b64uDecode(item.wrapped_vk)));
        const expected = hmac(sha256, b64uDecode(issued.ss), concatBytes(utf8Bytes(`dm-reset-pop-v1|${item.family_id}|${account.user_id}|${item.key_epoch}|`), binding));
        if (!constantTimeEqual(expected, b64uDecode(item.possession_proof))) return refused("possession_proof_invalid", 400, "That recovery phrase or key doesn't match this family.");
        if (!await this.verifyFamilyWrap(String(body.pub_user_sign), item.family_id, account.user_id, item.key_epoch, item.wrapped_vk, item.signature)) {
          return json({ detail: "invalid family key signature" }, 422);
        }
      }
      const sole = [...this.families.values()].filter((f) => f.wraps.size === 1 && f.wraps.has(account.user_id));
      if (sole.some((f) => !family_keys.some((k) => k.family_id === f.family_id))) {
        return refused("recovery_key_required", 409, "You are the only one holding this family's key. Use your recovery phrase or the 72-hour recovery to reset your password.");
      }
      account.staged = { ...body, family_keys };
      if (c.phrase) {
        this.releaseReset(account.email); // the phrase applies at once
        return json({ held: false, release_at: null });
      }
      if (body.recovery_grant !== undefined) {
        // A released recovery applies at once (the 72 hours were the wait): grant spent.
        this.escrowHold = null;
        this.releaseReset(account.email);
        return json({ held: false, release_at: null });
      }
      return json({ held: true, release_at: "2026-12-04T10:00:00Z" });
    }

    // --- claiming a restored family (server `app/services/family_claim.py`) --------------------
    if (path === "/family-claims/start") {
      const account = this.me();
      const f = this.families.get(String(body.family_id));
      if (!account || !f || this.claims.get(f.family_id) !== body.token || f.roles.size || !f.pub_vault) return refused("family_claim_invalid");
      const { ciphertext, sharedSecret } = xwingEncaps(f.pub_vault);
      this.claimChallenges.set(f.family_id, { user_id: account.user_id, ss: sharedSecret });
      return json({
        family_id: f.family_id, key_epoch: f.key_epoch, pub_vault: b64uEncode(f.pub_vault),
        recovery_wrapped: f.recovery_wrapped, possession_challenge: b64uEncode(ciphertext),
      });
    }
    if (path === "/family-claims/finish") {
      const account = this.me();
      const f = this.families.get(String(body.family_id));
      if (!account) return refused("family_claim_invalid");
      if (body.confirm !== "DELETE") return json({ detail: "type DELETE to confirm" }, 400);
      const refusal = this.reauthAccepted(body, "password");
      if (refusal) return refusal;
      const issued = f ? this.claimChallenges.get(f.family_id) : undefined;
      if (!f || this.claims.get(f.family_id) !== body.token || f.roles.size || !issued || issued.user_id !== account.user_id) return refused("family_claim_invalid");
      const own = this.families.get(String(body.replace_family_id));
      if (!own || own.roles.get(account.user_id) !== "owner" || own.roles.size !== 1) return refused("family_claim_replace_refused", 409);
      const wrapped = String(body.wrapped_vk);
      const binding = sha256(concatBytes(b64uDecode(account.pub_user_kem), b64uDecode(wrapped)));
      const expected = hmac(sha256, issued.ss, concatBytes(utf8Bytes(`dm-claim-pop-v1|${f.family_id}|${account.user_id}|${f.key_epoch}|`), binding));
      if (!constantTimeEqual(expected, b64uDecode(String(body.possession_proof)))) return refused("family_claim_proof_invalid");
      if (!await this.verifyFamilyWrap(account.pub_user_sign, f.family_id, account.user_id, f.key_epoch, wrapped, String(body.signature))) {
        return json({ detail: "invalid signature" }, 422);
      }
      f.roles.set(account.user_id, "owner");
      f.wraps.set(account.user_id, { wrapped_vk: wrapped, signature: String(body.signature), signer: account.user_id });
      this.claims.delete(f.family_id);
      this.families.delete(own.family_id);
      return json({ family_id: f.family_id }, 201);
    }
    return json({ detail: `unexpected ${path}` }, 500);
  }
}

/** Seal to a device's X-Wing key the way the server does for a released recovery:
 *  `ct || nonce || AES-GCM(HKDF-SHA256(ss, info))` with `aad`. */
async function sealToDevice(pub: Uint8Array, info: string, aad: string, plain: Uint8Array): Promise<Uint8Array> {
  const { ciphertext, sharedSecret } = xwingEncaps(pub);
  const keyBytes = hkdfExpand(sha256, hkdfExtract(sha256, sharedSecret, new Uint8Array(32)), utf8Bytes(info), 32);
  const key = await crypto.subtle.importKey("raw", keyBytes as BufferSource, "AES-GCM", false, ["encrypt"]);
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const sealed = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData: utf8Bytes(aad) as BufferSource }, key, plain as BufferSource));
  return concatBytes(ciphertext, nonce, sealed);
}

/** Every request the flow sent, flattened: a secret that appears anywhere in it is on the wire. */
export function wireText(server: FakeOpaqueServer): string {
  return server.requests.map((r) => `${r.method} ${r.url}\n${JSON.stringify(r.headers)}\n${r.body}`).join("\n\n");
}

/** Fails if any of the given secrets appears in a URL, header or body of any request sent. */
export function expectNeverOnWire(server: FakeOpaqueServer, ...secrets: string[]): void {
  const wire = wireText(server);
  if (!server.requests.length) throw new Error("no requests were recorded: the flow did not run");
  for (const secret of secrets) {
    if (!secret) throw new Error("empty secret");
    for (const form of [secret, encodeURIComponent(secret), btoa(secret), b64uEncode(utf8Bytes(secret))]) {
      if (wire.includes(form)) throw new Error(`a password appears in a request: ${form.slice(0, 4)}…`);
    }
  }
}
