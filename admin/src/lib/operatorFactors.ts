/**
 * The operator passkey codec: the ONE place the console converts the server's
 * WebAuthn options JSON (py_webauthn `options_to_json`) into browser options, and a browser
 * credential back into the bounded JSON the server verifies. Pure conversion: no network,
 * storage or navigator call. Every byte field is canonical unpadded base64url of at most
 * 16 KiB, mirroring the server's own bounds (`app/services/admin_factors.py`
 * `FIELD_LIMIT` / `CREDENTIAL_LIMIT`), and operator ceremonies always require user
 * verification. Used by sign-in/enrollment and step-up.
 */

export const FIELD_LIMIT = 16 * 1024;
/** Serialized options in, serialized credential out (the server's request-body bound). */
export const JSON_LIMIT = 32 * 1024;
const EXTENSIONS_LIMIT = 4 * 1024;
const MAX_CREDENTIALS = 64;
const MAX_STRING = 1024;

export class OperatorFactorError extends Error {
  constructor(message = "This passkey request could not be used. Try again.") {
    super(message);
    this.name = "OperatorFactorError";
  }
}

type Json = Record<string, unknown>;
const refuse = (): never => {
  throw new OperatorFactorError();
};
const isRecord = (value: unknown): value is Json =>
  !!value && typeof value === "object" && !Array.isArray(value);

function object(value: unknown, allowed: readonly string[]): Json {
  if (!isRecord(value) || Object.keys(value).some((key) => !allowed.includes(key))) refuse();
  return value as Json;
}

function text(value: unknown, { optional = false } = {}): string | undefined {
  if (value === undefined && optional) return undefined;
  if (typeof value !== "string" || value.length === 0 || value.length > MAX_STRING) refuse();
  return value as string;
}

function bounded(value: unknown, limit: number): void {
  let size: number;
  try {
    size = new TextEncoder().encode(JSON.stringify(value)).length;
  } catch {
    return refuse();
  }
  if (size > limit) refuse();
}

const BASE64URL = /^[A-Za-z0-9_-]+$/;

export function bytesToBase64url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Canonical, non-empty, bounded base64url → bytes; anything else is refused. */
export function base64urlToBytes(value: unknown): Uint8Array<ArrayBuffer> {
  if (
    typeof value !== "string" ||
    !BASE64URL.test(value) ||
    value.length % 4 === 1 ||
    value.length > Math.ceil((FIELD_LIMIT * 4) / 3)
  ) {
    return refuse();
  }
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (value.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  if (bytes.length === 0 || bytes.length > FIELD_LIMIT || bytesToBase64url(bytes) !== value) refuse();
  return bytes;
}

function timeout(value: unknown): number | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value <= 0 || value > 600_000) refuse();
  return value as number;
}

function hints(value: unknown): string[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value) || value.length > 8) refuse();
  return (value as unknown[]).map((hint) => text(hint)!);
}

function descriptors(value: unknown): PublicKeyCredentialDescriptor[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value) || value.length > MAX_CREDENTIALS) refuse();
  return (value as unknown[]).map((item) => {
    const descriptor = object(item, ["id", "type", "transports"]);
    if (descriptor.type !== "public-key") refuse();
    const transports = descriptor.transports;
    if (transports !== undefined && (!Array.isArray(transports) || transports.length > 8)) refuse();
    return {
      id: base64urlToBytes(descriptor.id),
      type: "public-key" as const,
      ...(transports === undefined
        ? {}
        : { transports: (transports as unknown[]).map((t) => text(t)!) as AuthenticatorTransport[] }),
    };
  });
}

/** Server registration options (JSON) → `navigator.credentials.create({ publicKey })`. */
export function toCreationOptions(value: unknown): PublicKeyCredentialCreationOptions {
  bounded(value, JSON_LIMIT);
  const options = object(value, [
    "rp", "user", "challenge", "pubKeyCredParams", "timeout", "excludeCredentials",
    "authenticatorSelection", "attestation", "hints",
  ]);
  const rp = object(options.rp, ["id", "name"]);
  const user = object(options.user, ["id", "name", "displayName"]);
  const selection = object(options.authenticatorSelection, [
    "authenticatorAttachment", "residentKey", "requireResidentKey", "userVerification",
  ]);
  // Operator factors always require user verification (server: UserVerificationRequirement.REQUIRED).
  if (selection.userVerification !== "required") refuse();
  if (selection.requireResidentKey !== undefined && typeof selection.requireResidentKey !== "boolean") refuse();
  const params = options.pubKeyCredParams;
  if (!Array.isArray(params) || params.length === 0 || params.length > 16) refuse();
  const pubKeyCredParams = (params as unknown[]).map((item) => {
    const param = object(item, ["type", "alg"]);
    if (param.type !== "public-key" || !Number.isSafeInteger(param.alg)) refuse();
    return { type: "public-key" as const, alg: param.alg as number };
  });
  const exclude = descriptors(options.excludeCredentials);
  const attestation = text(options.attestation, { optional: true });
  const hint = hints(options.hints);
  return {
    rp: { id: text(rp.id)!, name: text(rp.name)! },
    user: { id: base64urlToBytes(user.id), name: text(user.name)!, displayName: text(user.displayName)! },
    challenge: base64urlToBytes(options.challenge),
    pubKeyCredParams,
    ...(timeout(options.timeout) === undefined ? {} : { timeout: options.timeout as number }),
    ...(exclude === undefined ? {} : { excludeCredentials: exclude }),
    authenticatorSelection: {
      userVerification: "required",
      ...(selection.residentKey === undefined ? {} : { residentKey: text(selection.residentKey) as ResidentKeyRequirement }),
      ...(selection.requireResidentKey === undefined ? {} : { requireResidentKey: selection.requireResidentKey as boolean }),
      ...(selection.authenticatorAttachment === undefined
        ? {}
        : { authenticatorAttachment: text(selection.authenticatorAttachment) as AuthenticatorAttachment }),
    },
    ...(attestation === undefined ? {} : { attestation: attestation as AttestationConveyancePreference }),
    ...(hint === undefined ? {} : { hints: hint }),
  } as PublicKeyCredentialCreationOptions;
}

/** Server authentication options (JSON) → `navigator.credentials.get({ publicKey })`. */
export function toRequestOptions(value: unknown): PublicKeyCredentialRequestOptions {
  bounded(value, JSON_LIMIT);
  const options = object(value, ["challenge", "timeout", "rpId", "allowCredentials", "userVerification", "hints"]);
  if (options.userVerification !== "required") refuse();
  const allow = descriptors(options.allowCredentials);
  const hint = hints(options.hints);
  return {
    challenge: base64urlToBytes(options.challenge),
    rpId: text(options.rpId)!,
    userVerification: "required",
    ...(timeout(options.timeout) === undefined ? {} : { timeout: options.timeout as number }),
    ...(allow === undefined ? {} : { allowCredentials: allow }),
    ...(hint === undefined ? {} : { hints: hint }),
  } as PublicKeyCredentialRequestOptions;
}

function field(value: unknown): string {
  if (!(value instanceof ArrayBuffer) && !ArrayBuffer.isView(value)) return refuse();
  const view = value instanceof ArrayBuffer
    ? new Uint8Array(value)
    : new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
  if (view.length === 0 || view.length > FIELD_LIMIT) refuse();
  return bytesToBase64url(view);
}

/** A browser credential → the bounded JSON the server verifies (assertion or attestation). */
export function serializeOperatorCredential(value: PublicKeyCredential): Record<string, unknown> {
  if (!isRecord(value) || value.type !== "public-key" || !isRecord(value.response)) refuse();
  const rawId = field(value.rawId);
  if (value.id !== rawId) refuse();
  const source = value.response as unknown as Json;
  let response: Json;
  if ("attestationObject" in source) {
    const transports = typeof source.getTransports === "function" ? (source.getTransports as () => unknown)() : [];
    if (!Array.isArray(transports) || transports.length > 8) refuse();
    response = {
      clientDataJSON: field(source.clientDataJSON),
      attestationObject: field(source.attestationObject),
      transports: (transports as unknown[]).map((t) => text(t)!),
    };
  } else if ("signature" in source && "authenticatorData" in source) {
    response = {
      clientDataJSON: field(source.clientDataJSON),
      authenticatorData: field(source.authenticatorData),
      signature: field(source.signature),
      userHandle: source.userHandle === null || source.userHandle === undefined ? null : field(source.userHandle),
    };
  } else {
    return refuse();
  }
  const extensions =
    typeof value.getClientExtensionResults === "function" ? value.getClientExtensionResults() : {};
  if (!isRecord(extensions)) refuse();
  bounded(extensions, EXTENSIONS_LIMIT);
  const attachment = value.authenticatorAttachment;
  if (attachment !== null && attachment !== undefined) text(attachment);
  const credential = {
    id: rawId,
    rawId,
    type: "public-key",
    authenticatorAttachment: attachment ?? null,
    response,
    clientExtensionResults: extensions,
  };
  bounded(credential, JSON_LIMIT);
  return credential;
}
