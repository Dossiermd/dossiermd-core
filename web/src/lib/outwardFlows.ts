/**
 * Device-sealed outward sharing: the owner-side flows (ADR-0061).
 *
 * Each flow is prepare → seal on this device → upload the envelope → activate. The link key
 * and the password are made here and leave this module only in what the caller shows the
 * person (the URL with its `#…&k=` fragment, the shown-once password): never in a request
 * body, header, query, log or storage. Activate carries the password layer's salt and
 * verifier only.
 *
 * Not viewer-reachable (it imports `api.ts`); the pure crypto lives in `outwardSeal.ts`.
 */
import { api } from "./api";
import type { Schemas } from "./schema";
import { derivePasswordKeys } from "./outwardKdf";
import {
  buildEmergencyKeys,
  checkEmergencyApproval,
  checkPreparedTargets,
  contactKeySha256,
  emergencyApprovalAad,
  emergencyApprovalBytes,
  parseEmergencyApproval,
  safetyCode,
  wrappedValueSlot,
  APPROVAL_SEQ_MAX,
  type EmergencyApproval,
  type EmergencyApprovalCheck,
  type EmergencyApprovalMismatch,
  contactEmergencyKey,
  frame,
  generateSharePassword,
  emergencyKeyAad,
  KDF_PARAMS,
  metaJson,
  newLinkKey,
  newSalt,
  PreparedMismatchError,
  keyedLinkUrl,
  scheduleKeyAad,
  sealEnvelope,
  type OutwardPurpose,
} from "./outwardSeal";
import {
  EMERGENCY_OPEN_FAILED,
  EMERGENCY_SETTINGS_MISMATCH,
  FAMILY_KEYS_LOCKED,
  OUTWARD_SCOPE_MISMATCH,
} from "./outwardSharing";
import { b64uDecode, b64uEncode, utf8Bytes, zeroizeBytes } from "./tnoCrypto";
import {
  hasVaultBundle,
  holdsPrivateFamilyKey,
  ownVaultPublicKey,
  unwrapToFamilyVault,
  unwrapUnderUnlockedFamilyKey,
  verifyPinnedRecoveryKey,
  wrapUnderUnlockedFamilyKey,
} from "./vaultCustody";

type Prepared = Schemas["OutwardPrepared"];

type ReportOut = Schemas["ReportOut"];

/** A sealed copy could not be built on this device (nothing usable was sent). */
export class OutwardSealUnavailable extends Error {
  constructor(message = FAMILY_KEYS_LOCKED) {
    super(message);
    this.name = "OutwardSealUnavailable";
  }
}

/** The person-facing sentence for a sealing failure this module raised, or null for anything
 *  else (an API answer keeps its own copy). */
export function outwardFailureMessage(err: unknown): string | null {
  if (err instanceof PreparedMismatchError) return OUTWARD_SCOPE_MISMATCH;
  if (err instanceof OutwardSealUnavailable) return err.message;
  if (err instanceof EmergencySettingsMismatch) return err.message;
  return null;
}

/** True when this family's keys are held on devices (`tno_v3`) and unlocked here, so outward
 *  copies are sealed on this device. A server-custody family keeps its live links. */
export function familySealsOutward(familyId: string): Promise<boolean> {
  return hasVaultBundle(familyId).catch(() => false);
}

/** A sealed report copy's plaintext: the frame meta, then the report JSON. The server cannot
 *  read names in a device-custody family, so the device fills the person's name it knows. */
export function reportPlaintext(report: ReportOut, asOf: string, subjectName: string | null): Uint8Array {
  const name = subjectName?.trim() || null;
  const body = name && !report.member_name ? { ...report, member_name: name } : report;
  const meta = metaJson({ asOf, contentType: "application/json", filename: null, subjectLabel: name });
  return frame(meta, utf8Bytes(JSON.stringify(body)));
}

export function documentPlaintext(bytes: Uint8Array, asOf: string, contentType: string, filename: string | null): Uint8Array {
  return frame(metaJson({ asOf, contentType, filename, subjectLabel: null }), bytes);
}

interface LinkKeys {
  kLink: Uint8Array;
  password: string | null;
  pwRoot: Uint8Array | null;
  activate: Schemas["SealedLinkActivate"];
}

/** A fresh link key and, when asked, a generated password with its salt and verifier. */
async function linkKeys(withPassword: boolean): Promise<LinkKeys> {
  const kLink = newLinkKey();
  if (!withPassword) return { kLink, password: null, pwRoot: null, activate: {} };
  const password = generateSharePassword();
  const salt = newSalt();
  const keys = await derivePasswordKeys(password, salt);
  zeroizeBytes(keys.pwMaster);
  zeroizeBytes(keys.auth);
  return {
    kLink,
    password,
    pwRoot: keys.pwRoot,
    activate: { auth_salt: b64uEncode(salt), auth_verifier: b64uEncode(keys.verifier) },
  };
}

async function sealAndUpload(params: {
  familyId: string;
  purpose: OutwardPurpose;
  blobId: string;
  plaintext: Uint8Array;
  kLink?: Uint8Array | null;
  pwRoot?: Uint8Array | null;
}): Promise<void> {
  const envelope = await sealEnvelope(params);
  zeroizeBytes(params.plaintext);
  await api.uploadOutwardBlob(params.familyId, params.blobId, envelope);
}

export interface SealedLinkResult {
  linkId: string;
  url: string;
  password: string | null;
  expiresAt: string;
  asOf: string;
}

/** The doctor-link flow for a device-custody family. An error after activate was sent may
 *  mean the link is live: the caller latches its final action off (`outcomeUnknown`). */
export async function sealReportLink(params: {
  familyId: string;
  memberId: string;
  subjectName: string | null;
  body: Omit<Schemas["ReportLinkPrepare"], "password">;
  password: boolean;
  stepUp?: string;
}): Promise<SealedLinkResult> {
  const keys = await linkKeys(params.password);
  try {
    const prepared = await api.prepareReportLink(
      params.familyId,
      params.memberId,
      { ...params.body, password: params.password },
      { stepUp: params.stepUp },
    );
    checkPreparedTargets(prepared, { kind: "report", memberId: params.memberId, sections: params.body.sections ?? null });
    if (!prepared.link_id || !prepared.report) throw new OutwardSealUnavailable();
    await sealAndUpload({
      familyId: params.familyId,
      purpose: "report",
      blobId: prepared.blob_id,
      plaintext: reportPlaintext(prepared.report, prepared.as_of, params.subjectName),
      kLink: keys.kLink,
      pwRoot: keys.pwRoot,
    });
    const created = await api.activateReportLink(params.familyId, prepared.link_id, keys.activate);
    return {
      linkId: created.link_id,
      url: keyedLinkUrl(created.url, "report", created.token, keys.kLink),
      password: keys.password,
      expiresAt: created.expires_at,
      asOf: created.as_of,
    };
  } finally {
    zeroizeBytes(keys.pwRoot);
    zeroizeBytes(keys.kLink);
  }
}

/** One file as the sealed copy will carry it: its bytes, type and name. */
export interface SealableFile {
  bytes: Uint8Array;
  contentType: string;
  filename: string | null;
}

/** A document or collection link for a device-custody family: one envelope per file, in the
 *  server's `document_ids` order. `readFile` reads one document through the person's own
 *  (scan-gated) download. A collection names the files the person was shown
 *  (`documentIds`): the prepare answer must list exactly those, or nothing is read or sealed. */
export async function sealDocumentLink(params: {
  familyId: string;
  target: { documentId: string } | { collectionId: string; documentIds: readonly string[] };
  expiresInDays: number;
  password: boolean;
  readFile: (documentId: string) => Promise<SealableFile>;
  /** The person the file(s) belong to, when known: the prepare's echo must name them. */
  memberId?: string;
  stepUp?: string;
}): Promise<SealedLinkResult> {
  const keys = await linkKeys(params.password);
  try {
    const body = { expires_in_days: params.expiresInDays, password: params.password };
    const prepared =
      "documentId" in params.target
        ? await api.prepareDocumentLink(params.familyId, params.target.documentId, body, { stepUp: params.stepUp })
        : await api.prepareCollectionLink(params.familyId, params.target.collectionId, body, { stepUp: params.stepUp });
    // Before any file is read: the server never chooses what is shared.
    const { blobIds, documentIds } = checkPreparedTargets(
      prepared,
      "documentId" in params.target
        ? { kind: "document", documentId: params.target.documentId, memberId: params.memberId }
        : { kind: "collection", documentIds: params.target.documentIds, memberId: params.memberId },
    );
    if (!prepared.link_id) throw new OutwardSealUnavailable();
    // One file at a time: the plaintext of a large collection is never all in memory at once.
    for (let i = 0; i < blobIds.length; i += 1) {
      const file = await params.readFile(documentIds[i]);
      await sealAndUpload({
        familyId: params.familyId,
        purpose: "document",
        blobId: blobIds[i],
        plaintext: documentPlaintext(file.bytes, prepared.as_of, file.contentType, file.filename),
        kLink: keys.kLink,
        pwRoot: keys.pwRoot,
      });
    }
    const created = await api.activateShareLink(params.familyId, prepared.link_id, keys.activate);
    return {
      linkId: created.link_id,
      url: keyedLinkUrl(created.url, "document", created.token, keys.kLink),
      password: keys.password,
      expiresAt: created.expires_at,
      asOf: created.as_of,
    };
  } finally {
    zeroizeBytes(keys.pwRoot);
    zeroizeBytes(keys.kLink);
  }
}

/** A new or resealed schedule's keys: a device-generated password shown once, its
 *  per-schedule salt and verifier, and `pw_root` wrapped under the family's standard key so
 *  any member device can prepare runs. The password is returned for display only. */
export async function newScheduleKeys(
  familyId: string,
  scheduleId: string,
): Promise<{ password: string; sealedKeys: Schemas["SealedScheduleKeys"] }> {
  const password = generateSharePassword();
  const salt = newSalt();
  const keys = await derivePasswordKeys(password, salt);
  try {
    const wrapped = await wrapUnderUnlockedFamilyKey(familyId, 1, keys.pwRoot, scheduleKeyAad(familyId, scheduleId));
    if (!wrapped) throw new OutwardSealUnavailable();
    return {
      password,
      sealedKeys: {
        kdf_salt: b64uEncode(salt),
        kdf_params: KDF_PARAMS,
        auth_verifier: b64uEncode(keys.verifier),
        wrapped_schedule_key: b64uEncode(wrapped),
      },
    };
  } finally {
    zeroizeBytes(keys.pwMaster);
    zeroizeBytes(keys.pwRoot);
    zeroizeBytes(keys.auth);
  }
}

/**
 * Set a sealed schedule's password on this device: fresh keys wrapped under THIS
 * schedule's own AAD (`dm-outward-skey-v1|{family}|{schedule}`, never a placeholder id) and
 * sent with the schedule update. The password is returned only when the server accepted the
 * keys; any failure (a refusal or an unknown outcome) throws, so the caller never shows a
 * password or claims the schedule is ready, and the schedule stays as the server holds it.
 */
export async function resealSchedule(familyId: string, scheduleId: string): Promise<string> {
  const { password, sealedKeys } = await newScheduleKeys(familyId, scheduleId);
  await api.updateReportSchedule(familyId, scheduleId, { sealed_keys: sealedKeys });
  return password;
}

/** Prepare one scheduled run: the run key is the schedule's `pw_root`, unwrapped
 *  under the family key on this device. */
export async function prepareScheduleRun(familyId: string, scheduleId: string, subjectName: string | null): Promise<void> {
  const prepared: Prepared = await api.prepareScheduleRun(familyId, scheduleId);
  checkPreparedTargets(prepared, { kind: "schedule", scheduleId });
  if (!prepared.run_id || !prepared.report || !prepared.wrapped_key) throw new OutwardSealUnavailable();
  const pwRoot = await unwrapUnderUnlockedFamilyKey(
    familyId,
    b64uDecode(prepared.wrapped_key),
    scheduleKeyAad(familyId, scheduleId),
  );
  if (!pwRoot) throw new OutwardSealUnavailable();
  try {
    await sealAndUpload({
      familyId,
      purpose: "schedule",
      blobId: prepared.blob_id,
      plaintext: reportPlaintext(prepared.report, prepared.as_of, subjectName),
      pwRoot,
    });
  } finally {
    zeroizeBytes(pwRoot);
  }
  await api.activateScheduleRun(familyId, scheduleId, prepared.run_id);
}

/** The grant fields an emergency approval binds. */
type GrantForKeys = Pick<
  Schemas["BreakGlassGrantOut"],
  "id" | "connection_id" | "member_id" | "delay_hours" | "include_private" | "key_epoch" | "sealed_approval"
>;

/** What the person submitted in the grant form. */
export interface SubmittedGrant {
  member_id: string;
  connection_id: string;
  delay_hours: number;
  include_private: boolean;
}

/**
 * How `rekeyEmergencyGrant` was started:
 * - `save`: a person just saved the grant form; `submitted` is what they entered and
 *   `shownContactKeySha256` the SHA-256 (hex) of the contact key whose safety code the form
 *   showed. A contact key that differs from it, or a grant that does not match the submission,
 *   refuses (`EmergencySettingsMismatch`). A create passes the grant the server made (keys are
 *   sent on their own); an edit passes the grant as it stood and `update`, the settings body, so
 *   settings, keys and approval go in ONE request (`update.send`), and the returned grant is
 *   checked after.
 * - `automatic`: a `rekey_required` pass with nobody at the form; the grant's stored approval
 *   must open on this device, match, and not be older than the one this device remembers, else
 *   no keys are made (`EmergencyReviewRequired`).
 * `connectionFamilyId` is the connection's other family as THIS device knows it (from the
 * connections list), never the family the contact key answer names.
 */
export type EmergencyRekeyMode =
  | {
      kind: "save";
      submitted: SubmittedGrant;
      connectionFamilyId: string | null | undefined;
      shownContactKeySha256: string | null | undefined;
      /** An edit: the settings body, and the caller's send of the whole PATCH (made inside
       *  `withSharingAuth`, so it carries the sharing receipt). */
      update?: {
        body: Record<string, unknown>;
        send: (body: Record<string, unknown>) => Promise<Schemas["BreakGlassGrantOut"]>;
      };
    }
  | { kind: "automatic"; connectionFamilyId: string | null | undefined };

/** A person's save returned settings other than what they entered, or the contact key changed
 *  after its safety code was shown: nothing was sealed or prepared. */
export class EmergencySettingsMismatch extends Error {
  constructor(readonly mismatch: EmergencyApprovalMismatch) {
    super(EMERGENCY_SETTINGS_MISMATCH);
    this.name = "EmergencySettingsMismatch";
  }
}

/** A grant's stored approval is missing, does not open, is older than one this device saw, or
 *  does not match: no keys were made and the grant needs a person to review it
 *  (`EMERGENCY_REVIEW_REQUIRED`). */
export class EmergencyReviewRequired extends Error {
  constructor(readonly mismatch: EmergencyApprovalMismatch) {
    super(`emergency approval refused: ${mismatch}`);
    this.name = "EmergencyReviewRequired";
  }
}

const grantSlot = (includePrivate: boolean): 1 | 2 => (includePrivate ? 2 : 1);

// --- the approval sequence this device has seen ------------------------------
// Ordinary local preferences, not secret, per signed-in user and grant. `api.ts` drops every key
// under this prefix at a session boundary (`LOCAL_PHI_PREFIXES`).
export const APPROVAL_SEQ_PREFIX = "dm:outward:approval-seq:";

const seqKey = (userId: string, grantId: string): string =>
  `${APPROVAL_SEQ_PREFIX}${userId.toLowerCase()}:${grantId.toLowerCase()}`;

/** The highest approval `seq` this device sealed or accepted for the grant; 0 when none (or no
 *  storage). */
export function rememberedApprovalSeq(userId: string, grantId: string): number {
  try {
    const n = Number(localStorage.getItem(seqKey(userId, grantId)));
    return Number.isInteger(n) && n > 0 && n <= APPROVAL_SEQ_MAX ? n : 0;
  } catch {
    return 0;
  }
}

/** Remember `seq` when it is higher than the one remembered. */
export function rememberApprovalSeq(userId: string, grantId: string, seq: number): void {
  if (seq <= rememberedApprovalSeq(userId, grantId)) return;
  try {
    localStorage.setItem(seqKey(userId, grantId), String(seq));
  } catch {
    /* no storage: the check falls back to what the server sends */
  }
}

// --- the emergency key epoch this device has seen ----------------------
// Same storage and sign-out sweep as the approval seq (`LOCAL_PHI_PREFIXES` in `api.ts`). A
// device with no memory (a new browser, cleared storage) accepts what the server says: a known
// gap, the same one the approval seq has.
export const KEY_EPOCH_PREFIX = "dm:outward:key-epoch:";

const epochKey = (userId: string, grantId: string): string =>
  `${KEY_EPOCH_PREFIX}${userId.toLowerCase()}:${grantId.toLowerCase()}`;

/** The highest key epoch this device made keys for or sealed a snapshot under; 0 when none. */
export function rememberedKeyEpoch(userId: string, grantId: string): number {
  try {
    const n = Number(localStorage.getItem(epochKey(userId, grantId)));
    return Number.isSafeInteger(n) && n > 0 ? n : 0;
  } catch {
    return 0;
  }
}

/** Remember `epoch` when it is higher than the one remembered. */
export function rememberKeyEpoch(userId: string, grantId: string, epoch: number): void {
  if (!Number.isSafeInteger(epoch) || epoch <= rememberedKeyEpoch(userId, grantId)) return;
  try {
    localStorage.setItem(epochKey(userId, grantId), String(epoch));
  } catch {
    /* no storage: the check falls back to what the server sends */
  }
}

/**
 * Open a grant's stored approval on this device; null when it is missing or does not open.
 * Throws `OutwardSealUnavailable` when the key it was sealed under is not unlocked here (a
 * private grant on a device without the private key), so a locked device never reads as a
 * refused approval.
 */
async function openStoredApproval(familyId: string, grant: GrantForKeys): Promise<EmergencyApproval | null> {
  if (!grant.sealed_approval) return null;
  let value: Uint8Array;
  try {
    value = b64uDecode(grant.sealed_approval);
  } catch {
    return null;
  }
  const slot = wrappedValueSlot(value);
  if (slot === null) return null;
  if (slot === 2 && !(await holdsPrivateFamilyKey(familyId))) throw new OutwardSealUnavailable();
  if (!(await familySealsOutward(familyId))) throw new OutwardSealUnavailable();
  const plain = await unwrapUnderUnlockedFamilyKey(familyId, value, emergencyApprovalAad(familyId, grant.id));
  if (!plain) return null;
  try {
    return parseEmergencyApproval(plain);
  } finally {
    zeroizeBytes(plain);
  }
}

/**
 * The automatic pass's check alone (no keys made): fetch the contact key, open the stored
 * approval and run `checkEmergencyApproval`. The emergency settings use it to show
 * `EMERGENCY_REVIEW_REQUIRED` before anyone presses Prepare.
 */
export async function checkStoredEmergencyApproval(params: {
  familyId: string;
  grant: GrantForKeys;
  connectionFamilyId: string | null | undefined;
  userId: string;
}): Promise<EmergencyApprovalCheck> {
  const contact = await api.getEmergencyContactKey(params.familyId, params.grant.connection_id);
  return checkEmergencyApproval({
    familyId: params.familyId,
    grant: params.grant,
    connectionFamilyId: params.connectionFamilyId,
    contact,
    approval: await openStoredApproval(params.familyId, params.grant),
    rememberedSeq: rememberedApprovalSeq(params.userId, params.grant.id),
  });
}

/**
 * New emergency keys for a grant: the next epoch after the
 * grant's current one, bound to THIS grant's id. Keys are made only against settings a person
 * approved: on a `save` the device seals a fresh approval of what was submitted, for the contact
 * key the form showed; on an `automatic` pass the stored approval must open and match. Any
 * refusal before sending throws before a share is generated or anything is sealed. Share A is
 * sealed to the contact family's vault key, Share B to the server's recovery key after it is
 * checked against this device's pin, and `K_emergency` under the family key (the private one for
 * a private grant). `K_emergency` is wiped here: the snapshot is sealed later by
 * `prepareEmergencySnapshot`. Throws on any failure, and the grant then stays `rekey_required`.
 */
export async function rekeyEmergencyGrant(params: {
  familyId: string;
  grant: GrantForKeys;
  owner: { id: string; email: string };
  mode: EmergencyRekeyMode;
}): Promise<Schemas["BreakGlassGrantOut"]> {
  const { familyId, grant, owner, mode } = params;
  const contact = await api.getEmergencyContactKey(familyId, grant.connection_id);
  const remembered = rememberedApprovalSeq(owner.id, grant.id);
  // The settings the keys will carry: what was submitted on a save, the grant's own otherwise.
  const terms = mode.kind === "save" ? { ...grant, ...mode.submitted, id: grant.id } : grant;
  const slot = grantSlot(terms.include_private);
  let sealedApproval: string;
  let approval: EmergencyApproval;
  if (mode.kind === "save") {
    let pub: Uint8Array;
    try {
      pub = b64uDecode(contact.pub_vault);
    } catch {
      throw new EmergencySettingsMismatch("contact_key");
    }
    const keySha = await contactKeySha256(pub);
    // The key shown is the key used: never a different key fetched after the code was read.
    if (!mode.shownContactKeySha256 || mode.shownContactKeySha256.toLowerCase() !== keySha) {
      throw new EmergencySettingsMismatch("contact_key");
    }
    let stored: EmergencyApproval | null = null;
    try {
      stored = await openStoredApproval(familyId, grant);
    } catch {
      stored = null;
    }
    const seq = Math.max(stored?.seq ?? 0, remembered, 0) + 1;
    if (seq > APPROVAL_SEQ_MAX) throw new EmergencySettingsMismatch("stale_seq");
    approval = {
      v: 1,
      seq,
      grant_id: grant.id,
      connection_id: mode.submitted.connection_id,
      contact_family_id: mode.connectionFamilyId ?? "",
      contact_key_sha256: keySha,
      member_id: mode.submitted.member_id,
      delay_hours: mode.submitted.delay_hours,
      include_private: mode.submitted.include_private,
    };
    // A create checks the grant the server made; an edit checks the settings it will send (the
    // returned grant is checked once it comes back).
    const check = await checkEmergencyApproval({
      familyId,
      grant: mode.update ? terms : grant,
      connectionFamilyId: mode.connectionFamilyId,
      contact,
      approval,
      rememberedSeq: remembered,
    });
    if (!check.ok) throw new EmergencySettingsMismatch(check.mismatch);
    const sealed = await wrapUnderUnlockedFamilyKey(
      familyId,
      slot,
      emergencyApprovalBytes(approval),
      emergencyApprovalAad(familyId, grant.id),
    );
    if (!sealed) throw new OutwardSealUnavailable();
    sealedApproval = b64uEncode(sealed);
  } else {
    const opened = await openStoredApproval(familyId, grant);
    const check = await checkEmergencyApproval({
      familyId,
      grant,
      connectionFamilyId: mode.connectionFamilyId,
      contact,
      approval: opened,
      rememberedSeq: remembered,
    });
    if (!check.ok || !opened || !grant.sealed_approval) throw new EmergencyReviewRequired(check.ok ? "missing" : check.mismatch);
    approval = opened;
    sealedApproval = grant.sealed_approval;
  }
  const epochOut = await api.vaultEpoch();
  if (!epochOut.pub_recovery) throw new OutwardSealUnavailable();
  const pubRecovery = b64uDecode(epochOut.pub_recovery);
  await verifyPinnedRecoveryKey(pubRecovery);
  const keys = await buildEmergencyKeys({
    familyId,
    grantId: grant.id,
    ownerId: owner.id,
    ownerEmail: owner.email,
    delaySeconds: terms.delay_hours * 3600,
    // Above the epoch this device remembers too, so a server that reports an older epoch never gets
    // fresh data sealed under a key a contact may already hold. TWIN: Android/iOS OutwardShares.
    epoch: Math.max(grant.key_epoch ?? 0, rememberedKeyEpoch(owner.id, grant.id)) + 1,
    contactPubVault: b64uDecode(contact.pub_vault),
    pubRecovery,
    wrapEmergencyKey: async (k, aad) => {
      const wrapped = await wrapUnderUnlockedFamilyKey(familyId, slot, k, aad);
      if (!wrapped) throw new OutwardSealUnavailable();
      return wrapped;
    },
  });
  zeroizeBytes(keys.kEmergency);
  const body: Schemas["EmergencyKeys"] = {
    epoch: keys.epoch,
    wrapped_share_a: b64uEncode(keys.wrappedShareA),
    wrapped_share_b: b64uEncode(keys.wrappedShareB),
    wrapped_emergency_key: b64uEncode(keys.wrappedEmergencyKey),
    approval: sealedApproval,
  };
  const saved =
    mode.kind === "save" && mode.update
      ? await mode.update.send({ ...mode.update.body, emergency_keys: body })
      : await api.setBreakGlassGrantKeys(familyId, grant.id, body);
  // Sealed (or accepted) and sent: this device now refuses any older approval for the grant,
  // and any snapshot prepare under an older key epoch.
  rememberApprovalSeq(owner.id, grant.id, approval.seq);
  rememberKeyEpoch(owner.id, grant.id, keys.epoch);
  if (mode.kind === "save" && mode.update) {
    // The keys already bind the submitted settings; a server that stored others leaves the grant
    // in review and no copy is prepared.
    const after = await checkEmergencyApproval({
      familyId,
      grant: saved,
      connectionFamilyId: mode.connectionFamilyId,
      contact,
      approval,
      rememberedSeq: approval.seq,
    });
    if (!after.ok) throw new EmergencySettingsMismatch(after.mismatch);
  }
  return saved;
}

/** This family's own safety code, from the vault public key this device holds; null when the
 *  vault is not unlocked here. */
export async function ownSafetyCode(familyId: string): Promise<string | null> {
  const pub = await ownVaultPublicKey(familyId);
  return pub ? safetyCode(familyId, pub) : null;
}

/** The contact key a form shows: its safety code and the SHA-256 (hex) the save is bound to. */
export interface ShownContactKey {
  code: string;
  keySha256: string;
}

/** The contact family's safety code for a connection: the key the server names, bound to the
 *  connection's other family as this device knows it. Null when the answer names any other
 *  family (this one included). */
export async function contactSafetyCode(
  familyId: string,
  connectionId: string,
  connectionFamilyId: string | null | undefined,
): Promise<ShownContactKey | null> {
  if (!connectionFamilyId || connectionFamilyId.toLowerCase() === familyId.toLowerCase()) return null;
  const contact = await api.getEmergencyContactKey(familyId, connectionId);
  if (!contact.family_id || contact.family_id.toLowerCase() !== connectionFamilyId.toLowerCase()) return null;
  const pub = b64uDecode(contact.pub_vault);
  return { code: await safetyCode(connectionFamilyId, pub), keySha256: await contactKeySha256(pub) };
}

/** Refresh one grant's emergency snapshot under `K_emergency`, unwrapped from the
 *  grant's `wrapped_key` with the family key (standard, or private for a private grant).
 *  With `userId`, an answer at a key epoch older than the one this device remembers for the
 *  grant seals nothing (`EmergencyReviewRequired("stale_epoch")`): a server holding on to an old
 *  epoch's key (one a contact may already hold) never gets fresh data sealed under it. */
export async function prepareEmergencySnapshot(
  familyId: string,
  grantId: string,
  subjectName: string | null,
  userId: string | null = null,
): Promise<void> {
  const prepared: Prepared = await api.prepareEmergencySnapshot(familyId, grantId);
  checkPreparedTargets(prepared, { kind: "emergency", grantId });
  if (prepared.epoch == null || !prepared.report || !prepared.wrapped_key) throw new OutwardSealUnavailable();
  if (userId) {
    if (prepared.epoch < rememberedKeyEpoch(userId, grantId)) throw new EmergencyReviewRequired("stale_epoch");
    rememberKeyEpoch(userId, grantId, prepared.epoch);
  }
  const kEmergency = await unwrapUnderUnlockedFamilyKey(
    familyId,
    b64uDecode(prepared.wrapped_key),
    emergencyKeyAad(grantId, prepared.epoch),
  );
  if (!kEmergency) throw new OutwardSealUnavailable();
  try {
    await sealAndUpload({
      familyId,
      purpose: "emergency",
      blobId: prepared.blob_id,
      plaintext: reportPlaintext(prepared.report, prepared.as_of, subjectName),
      kLink: kEmergency,
    });
  } finally {
    zeroizeBytes(kEmergency);
  }
  await api.activateEmergencySnapshot(familyId, grantId, { blob_id: prepared.blob_id, epoch: prepared.epoch });
}

/** The contact side of a release: unwrap both shares with this family's vault seed,
 *  derive `K_emergency` and build the page URL with it in the fragment. Null when the owner
 *  never prepared a copy (`EMERGENCY_NONE_CONTACT`). The key is never stored or sent. */
export async function emergencyReleaseUrl(params: {
  contactFamilyId: string;
  ownerFamilyId: string;
  grantId: string;
  release: Schemas["EmergencyReleaseOut"];
}): Promise<string | null> {
  const { release } = params;
  // The server names the owner family; it must be the family on the other end of this
  // connection (the key's derivation binds it), or nothing is opened.
  const named = release.owner_family_id;
  if (!named || named.toLowerCase() !== params.ownerFamilyId.toLowerCase()) throw new OutwardSealUnavailable(EMERGENCY_OPEN_FAILED);
  // A grant the owner's device never keyed releases with no epoch, shares or snapshot.
  if (!release.snapshot || release.epoch == null || !release.wrapped_share_a || !release.wrapped_share_b_release) {
    return null;
  }
  const kEmergency = await contactEmergencyKey({
    ownerFamilyId: params.ownerFamilyId,
    grantId: params.grantId,
    requestId: release.request_id,
    epoch: release.epoch,
    wrappedShareA: b64uDecode(release.wrapped_share_a),
    wrappedShareBRelease: b64uDecode(release.wrapped_share_b_release),
    unwrapToVault: async (wrapped, aad) => {
      const out = await unwrapToFamilyVault(params.contactFamilyId, wrapped, aad);
      if (!out) throw new OutwardSealUnavailable();
      return out;
    },
  });
  try {
    return keyedLinkUrl(release.snapshot.url, "report", release.snapshot.token, kEmergency);
  } finally {
    zeroizeBytes(kEmergency);
  }
}
