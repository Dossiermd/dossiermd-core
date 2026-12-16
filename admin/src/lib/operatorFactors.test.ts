// The operator passkey codec. Pure conversion only — no network, storage or
// navigator call. Fixtures are py_webauthn options_to_json output for the operator realm.
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  FIELD_LIMIT,
  OperatorFactorError,
  serializeOperatorCredential,
  toCreationOptions,
  toRequestOptions,
} from "./operatorFactors";

const RP = "fixture-admin.example.test";
const creation = () => ({
  rp: { name: "DossierMD operator console", id: RP },
  user: { id: "AAH-_w", name: "ops@example.test", displayName: "ops@example.test" },
  challenge: "AAH-_w",
  pubKeyCredParams: [
    { type: "public-key", alg: -8 },
    { type: "public-key", alg: -7 },
    { type: "public-key", alg: -257 },
  ],
  timeout: 300000,
  excludeCredentials: [{ id: "AQID", type: "public-key" }],
  authenticatorSelection: { residentKey: "preferred", requireResidentKey: false, userVerification: "required" },
  attestation: "none",
});
const request = () => ({
  challenge: "AAH-_w",
  timeout: 300000,
  rpId: RP,
  allowCredentials: [{ id: "AQID", type: "public-key", transports: ["internal", "hybrid"] }],
  userVerification: "required",
});
const bytes = (value: BufferSource) =>
  [...new Uint8Array(value instanceof ArrayBuffer ? value : value.buffer)];
const buffer = (values: number[]) => new Uint8Array(values).buffer;

function assertion(overrides: Record<string, unknown> = {}) {
  return {
    id: "AAH-_w",
    rawId: buffer([0, 1, 254, 255]),
    type: "public-key",
    authenticatorAttachment: "platform",
    response: {
      clientDataJSON: buffer([123, 125]),
      authenticatorData: buffer([1, 2, 3]),
      signature: buffer([4, 5]),
      userHandle: buffer([0, 1, 254, 255]),
    },
    getClientExtensionResults: () => ({}),
    ...overrides,
  } as unknown as PublicKeyCredential;
}

function attestation(overrides: Record<string, unknown> = {}) {
  return {
    id: "AAH-_w",
    rawId: buffer([0, 1, 254, 255]),
    type: "public-key",
    authenticatorAttachment: null,
    response: {
      clientDataJSON: buffer([123, 125]),
      attestationObject: buffer([9, 8, 7]),
      getTransports: () => ["usb", "nfc"],
    },
    getClientExtensionResults: () => ({ credProps: { rk: true } }),
    ...overrides,
  } as unknown as PublicKeyCredential;
}

afterEach(() => vi.unstubAllGlobals());

describe("operator passkey options", () => {
  it("round-trips base64url bytes exactly: [0,1,254,255] <-> AAH-_w", () => {
    const options = toRequestOptions(request());
    expect(bytes(options.challenge)).toEqual([0, 1, 254, 255]);
    const credential = serializeOperatorCredential(assertion());
    expect(credential.rawId).toBe("AAH-_w");
    expect(credential.id).toBe("AAH-_w");
  });

  it("preserves the creation challenge, RP, user and exclusion bytes", () => {
    const options = toCreationOptions(creation());
    expect(bytes(options.challenge)).toEqual([0, 1, 254, 255]);
    expect(bytes(options.user.id)).toEqual([0, 1, 254, 255]);
    expect(options.user).toMatchObject({ name: "ops@example.test", displayName: "ops@example.test" });
    expect(options.rp).toEqual({ id: RP, name: "DossierMD operator console" });
    expect(options.pubKeyCredParams).toEqual(creation().pubKeyCredParams);
    expect(options.excludeCredentials?.map((c) => [c.type, bytes(c.id)])).toEqual([["public-key", [1, 2, 3]]]);
    expect(options.authenticatorSelection?.userVerification).toBe("required");
    expect(options.timeout).toBe(300000);
    expect(options.attestation).toBe("none");
  });

  it("preserves the request challenge, RP and allowed credential bytes and transports", () => {
    const options = toRequestOptions(request());
    expect(options.rpId).toBe(RP);
    expect(options.userVerification).toBe("required");
    expect(options.allowCredentials?.map((c) => [bytes(c.id), c.transports])).toEqual([
      [[1, 2, 3], ["internal", "hybrid"]],
    ]);
  });

  it("never touches the network, storage or the authenticator", () => {
    const fetch = vi.fn(); const get = vi.fn(); const create = vi.fn();
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("navigator", { credentials: { get, create } });
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    toCreationOptions(creation());
    toRequestOptions(request());
    serializeOperatorCredential(assertion());
    serializeOperatorCredential(attestation());
    expect(fetch).not.toHaveBeenCalled();
    expect(get).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(setItem).not.toHaveBeenCalled();
  });

  const oversize = "A".repeat(Math.ceil(((FIELD_LIMIT + 1) * 4) / 3));
  it.each([
    ["empty challenge", { challenge: "" }],
    ["padded challenge", { challenge: "AAH-_w==" }],
    ["standard base64", { challenge: "AAH+/w" }],
    ["non-canonical tail", { challenge: "AAH-_x" }],
    ["impossible length", { challenge: "AAAAA" }],
    ["oversize challenge", { challenge: oversize }],
    ["number challenge", { challenge: 7 }],
    ["UV not required", { userVerification: "preferred" }],
    ["missing RP", { rpId: "" }],
    ["unknown member", { extensions: { appid: "https://example.test" } }],
    ["malformed allow list", { allowCredentials: [{ id: "AQID", type: "password" }] }],
    ["too many credentials", { allowCredentials: Array.from({ length: 65 }, () => ({ id: "AQID", type: "public-key" })) }],
    ["bad timeout", { timeout: -1 }],
  ])("refuses request options with %s", (_case, change) => {
    expect(() => toRequestOptions({ ...request(), ...change })).toThrow(OperatorFactorError);
  });

  it.each([
    ["not an object", null],
    ["an array", []],
    ["a string", "options"],
  ])("refuses non-object options: %s", (_case, value) => {
    expect(() => toRequestOptions(value)).toThrow(OperatorFactorError);
    expect(() => toCreationOptions(value)).toThrow(OperatorFactorError);
  });

  it.each([
    ["empty user id", (o: ReturnType<typeof creation>) => { o.user.id = ""; }],
    ["UV not required", (o: ReturnType<typeof creation>) => { o.authenticatorSelection.userVerification = "discouraged"; }],
    ["no algorithms", (o: ReturnType<typeof creation>) => { o.pubKeyCredParams = []; }],
    ["non-integer algorithm", (o: ReturnType<typeof creation>) => { o.pubKeyCredParams = [{ type: "public-key", alg: 1.5 }]; }],
    ["missing RP id", (o: ReturnType<typeof creation>) => { o.rp.id = ""; }],
    ["oversize exclusion", (o: ReturnType<typeof creation>) => { o.excludeCredentials = [{ id: oversize, type: "public-key" }]; }],
    ["unknown member", (o: ReturnType<typeof creation>) => { Object.assign(o, { extensions: {} }); }],
    ["oversize JSON", (o: ReturnType<typeof creation>) => { o.user.displayName = "x".repeat(33 * 1024); }],
  ])("refuses creation options with %s", (_case, mutate) => {
    const options = creation();
    mutate(options);
    expect(() => toCreationOptions(options)).toThrow(OperatorFactorError);
  });
});

describe("operator passkey responses", () => {
  it("serializes an assertion with bounded canonical base64url fields only", () => {
    expect(serializeOperatorCredential(assertion())).toEqual({
      id: "AAH-_w",
      rawId: "AAH-_w",
      type: "public-key",
      authenticatorAttachment: "platform",
      response: {
        clientDataJSON: "e30",
        authenticatorData: "AQID",
        signature: "BAU",
        userHandle: "AAH-_w",
      },
      clientExtensionResults: {},
    });
  });

  it("serializes an assertion without a user handle", () => {
    const credential = assertion({
      response: { clientDataJSON: buffer([123, 125]), authenticatorData: buffer([1]), signature: buffer([2]), userHandle: null },
    });
    expect((serializeOperatorCredential(credential).response as Record<string, unknown>).userHandle).toBeNull();
  });

  it("serializes an attestation with its transports", () => {
    expect(serializeOperatorCredential(attestation())).toEqual({
      id: "AAH-_w",
      rawId: "AAH-_w",
      type: "public-key",
      authenticatorAttachment: null,
      response: { clientDataJSON: "e30", attestationObject: "CQgH", transports: ["usb", "nfc"] },
      clientExtensionResults: { credProps: { rk: true } },
    });
  });

  it.each([
    ["an id that is not its rawId", assertion({ id: "AQID" })],
    ["an empty rawId", assertion({ id: "", rawId: buffer([]) })],
    ["a non-public-key type", assertion({ type: "otp" })],
    ["an oversize signature", assertion({
      response: { clientDataJSON: buffer([1]), authenticatorData: buffer([1]), signature: new ArrayBuffer(FIELD_LIMIT + 1), userHandle: null },
    })],
    ["an oversize attestation object", attestation({
      response: { clientDataJSON: buffer([1]), attestationObject: new ArrayBuffer(FIELD_LIMIT + 1), getTransports: () => [] },
    })],
    ["neither an assertion nor an attestation", assertion({ response: { clientDataJSON: buffer([1]) } })],
    ["a non-string transport", attestation({
      response: { clientDataJSON: buffer([1]), attestationObject: buffer([1]), getTransports: () => [7] },
    })],
    ["unbounded extension results", assertion({ getClientExtensionResults: () => ({ blob: "x".repeat(17 * 1024) }) })],
    ["a missing credential", null],
  ])("refuses %s", (_case, credential) => {
    expect(() => serializeOperatorCredential(credential as PublicKeyCredential)).toThrow(OperatorFactorError);
  });
});
