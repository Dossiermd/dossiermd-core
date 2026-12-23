import { generatedFileSafety, safeFileName } from "./fileSafety";
import { ApiError, SharingProofDeclined } from "./api";
import type { Schemas } from "./schema";
// Twins: Android ui/RecentAuth.kt ↔ iOS UI/RecentAuth.swift. Exact copy: tests/fixtures/recent_auth_v1.json.
export const RECENT_AUTH_TITLE = "Confirm it's you";
export const RECENT_AUTH_DESCRIPTION = "Before you download your data, we check it's really you.";
export const RECENT_AUTH_FACTOR = "Enter the code from your authenticator app.";
export const RECENT_AUTH_FAILED = "Could not confirm it's you. Try again.";
export const RECENT_AUTH_CANCELLED = "Passkey check was cancelled. Try again, or use your password.";
export const RECENT_AUTH_ACTION_CANCELLED = "Download cancelled.";
export const RECENT_AUTH_UNAVAILABLE = "Update your server before downloading your data.";
export const RECENT_AUTH_REQUIRED = "Confirm it's you before downloading your data.";
export const RECENT_AUTH_PASSKEY_UNAVAILABLE = "Passkeys are unavailable on this device. Use your password.";
export const RECENT_AUTH_SHARING_DESCRIPTION = "Before someone else gets access to your records, we check it's really you.";
export const RECENT_AUTH_SHARING_REQUIRED = "Confirm it's you before sharing your records.";
export const RECENT_AUTH_SHARING_CANCELLED = "Sharing cancelled.";
export type RecentAuthPurpose = Schemas["StepUpRequest"]["purpose"];
export type RecentAuthOwner = Readonly<{
  sessionIdentity: number;
  familyId: string;
  serverOrigin: string;
}>;
export type CsvFilters = Readonly<{
  member_id?: string;
  metric_type?: string;
  custom_metric?: string;
  source?: string;
  start?: string;
  end?: string;
  /** The account zone the table resolved its window in. */
  tz?: string;
}>;
export type RecentAuthAction = Readonly<{
  familyId: string;
} & ({
  kind: "archive";
  passphrase?: string;
  memberIds?: readonly string[];
} | {
  kind: "backup";
} | {
  kind: "prepare";
  exportKind: "archive" | "backup";
} | {
  kind: "job";
  jobId: string;
} | {
  kind: "csv";
  filters: CsvFilters;
})>;
export class RecentAuthCancelled extends Error {
  constructor() { super(RECENT_AUTH_ACTION_CANCELLED); }
}
export function isRecentAuthRequired(error: unknown, purpose: RecentAuthPurpose = "bulk_egress"): boolean {
  if (!(error instanceof ApiError) || error.status !== 428)
    return false;
  const detail = error.detail as {
    code?: string;
    purpose?: string;
  } | undefined;
  return detail?.code === "recent_auth_required" && detail.purpose === purpose;
}
const sameOwner = (a: RecentAuthOwner, b: RecentAuthOwner) => a.sessionIdentity === b.sessionIdentity && a.familyId === b.familyId && a.serverOrigin === b.serverOrigin;
/** Memory only. A typed 428 alone proves a preparation was not admitted and can be retried. */
export class RecentAuthController {
  private receipt?: {
    token: string;
    expiry: number;
    owner: RecentAuthOwner;
  };
  /** Bound to its family and purpose on the server; never shared with the bulk slot above. */
  private sharingReceipt?: {
    token: string;
    expiry: number;
    owner: RecentAuthOwner;
  };
  private revision = 0;
  constructor(private readonly dependencies: {
    getOwner: () => RecentAuthOwner;
    requestProof: (owner: RecentAuthOwner, announcement?: string) => Promise<Schemas["StepUpOut"] | null>;
    now?: () => number;
  }) { }
  cancel() { this.revision++; }
  ownerChanged() { this.cancel(); this.receipt = undefined; this.sharingReceipt = undefined; }
  /** Sends first and proves only when the server asks: a held receipt rides along, a typed
   *  sharing 428 opens one prompt and the same sender runs once more with the fresh receipt.
   *  Whatever that second send answers is the caller's. Nothing but a sharing 428 is caught. */
  async runSharing<T>(familyId: string, send: (stepUp: string | undefined) => Promise<T>): Promise<T> {
    const now = this.dependencies.now ?? Date.now;
    const owner = { ...this.dependencies.getOwner(), familyId };
    const revision = this.revision;
    const valid = () => revision === this.revision && sameOwner(owner, { ...this.dependencies.getOwner(), familyId });
    const live = this.sharingReceipt;
    const held = live && sameOwner(live.owner, owner) && live.expiry > now() ? live : undefined;
    try {
      return await send(held?.token);
    }
    catch (error) {
      if (!isRecentAuthRequired(error, "sharing"))
        throw error;
      if (this.sharingReceipt === held)
        this.sharingReceipt = undefined;
    }
    if (!valid())
      throw new SharingProofDeclined(RECENT_AUTH_SHARING_CANCELLED);
    let proof: Schemas["StepUpOut"] | null;
    try {
      proof = await this.dependencies.requestProof(owner, held ? RECENT_AUTH_SHARING_REQUIRED : undefined);
    }
    catch {
      // The prompt failed, not the share: nothing was sent, so no form may say "unconfirmed".
      throw new SharingProofDeclined(RECENT_AUTH_FAILED);
    }
    if (!proof || !valid())
      throw new SharingProofDeclined(RECENT_AUTH_SHARING_CANCELLED);
    const expiry = Date.parse(proof.expires_at);
    if (!Number.isFinite(expiry) || expiry <= now())
      throw new SharingProofDeclined(RECENT_AUTH_FAILED);
    this.sharingReceipt = { token: proof.step_up_token, expiry, owner };
    return send(proof.step_up_token);
  }
  async run<T>(action: RecentAuthAction, perform: (token: string, action: RecentAuthAction, valid: () => boolean) => Promise<T>): Promise<T> {
    const owner = { ...this.dependencies.getOwner() };
    const revision = this.revision;
    // Snapshot nested selection/filter inputs too; callers cannot change an admitted intent.
    const captured: RecentAuthAction = action.kind === "csv" ? { ...action, filters: { ...action.filters } } : action.kind === "archive" ? { ...action, memberIds: action.memberIds?.slice() } : { ...action };
    const valid = () => revision === this.revision && owner.familyId === captured.familyId && sameOwner(owner, this.dependencies.getOwner());
    for (let attempt = 0;; attempt++) {
      if (!valid())
        throw new RecentAuthCancelled();
      if (!this.receipt || !sameOwner(this.receipt.owner, owner) || this.receipt.expiry <= (this.dependencies.now ?? Date.now)()) {
        let proof: Schemas["StepUpOut"] | null;
        try {
          proof = await this.dependencies.requestProof(owner, attempt ? RECENT_AUTH_REQUIRED : undefined);
        }
        catch (error) {
          if (!valid())
            throw new RecentAuthCancelled();
          if (error instanceof ApiError && [404, 405].includes(error.status))
            throw new Error(RECENT_AUTH_UNAVAILABLE);
          throw error;
        }
        if (!proof || !valid())
          throw new RecentAuthCancelled();
        const expiry = Date.parse(proof.expires_at);
        if (!Number.isFinite(expiry) || expiry <= (this.dependencies.now ?? Date.now)())
          throw new Error(RECENT_AUTH_FAILED);
        this.receipt = { token: proof.step_up_token, expiry, owner };
      }
      try {
        const result = await perform(this.receipt.token, captured, valid);
        if (!valid())
          throw new RecentAuthCancelled();
        return result;
      }
      catch (error) {
        if (attempt === 0 && valid() && isRecentAuthRequired(error)) {
          this.receipt = undefined;
          continue;
        }
        throw error;
      }
    }
  }
}
/** Publication checks surround the only synchronous handoff to the browser. */
export function publishRecentDownload(result: {
  blob: Blob;
  filename: string;
}, valid: () => boolean, fileId: string, format: Parameters<typeof generatedFileSafety>[0]) {
  if (!valid())
    throw new RecentAuthCancelled();
  const safety = generatedFileSafety(format);
  const url = URL.createObjectURL(result.blob.slice(0, result.blob.size, safety.contentType));
  try {
    if (!valid())
      throw new RecentAuthCancelled();
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = safeFileName(fileId, safety);
    anchor.click();
  }
  finally {
    URL.revokeObjectURL(url);
  }
}
