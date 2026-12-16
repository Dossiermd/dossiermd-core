/** The owner-side sealed-link flows (ADR-0061): the server never chooses what is shared, and
 *  the link key and password never ride a request. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({
  prepareReportLink: vi.fn(),
  prepareDocumentLink: vi.fn(),
  prepareCollectionLink: vi.fn(),
  uploadOutwardBlob: vi.fn(),
  activateReportLink: vi.fn(),
  activateShareLink: vi.fn(),
  prepareScheduleRun: vi.fn(),
  activateScheduleRun: vi.fn(),
  prepareEmergencySnapshot: vi.fn(),
  activateEmergencySnapshot: vi.fn(),
  getEmergencyContactKey: vi.fn(),
  vaultEpoch: vi.fn(),
  setBreakGlassGrantKeys: vi.fn(),
  updateBreakGlassGrant: vi.fn(),
}));
vi.mock("./api", () => ({ api: calls }));

/** This device's family keys, held in the test (the real custody lives in a SharedWorker). */
const vault = vi.hoisted(() => ({
  dkStandard: new Uint8Array(32).fill(7),
  dkPrivate: new Uint8Array(32).fill(9) as Uint8Array | null,
  wraps: [] as { slot: number; aad: string }[],
}));
vi.mock("./vaultCustody", async () => {
  const seal = await vi.importActual<typeof import("./outwardSeal")>("./outwardSeal");
  const dk = (slot: number) => (slot === 2 ? vault.dkPrivate : vault.dkStandard);
  return {
    hasVaultBundle: async () => true,
    holdsPrivateFamilyKey: async () => vault.dkPrivate !== null,
    ownVaultPublicKey: async () => null,
    verifyPinnedRecoveryKey: async () => undefined,
    unwrapToFamilyVault: async () => null,
    wrapUnderUnlockedFamilyKey: async (_f: string, slot: 1 | 2, secret: Uint8Array, aad: Uint8Array) => {
      const key = dk(slot);
      if (!key) return null;
      vault.wraps.push({ slot, aad: new TextDecoder().decode(aad) });
      return seal.wrapUnderFamilyKey({ dk: key, slot, secret, aad });
    },
    unwrapUnderUnlockedFamilyKey: async (_f: string, value: Uint8Array, aad: Uint8Array) => {
      const key = dk(value[0]);
      if (!key) return null;
      try {
        return (await seal.unwrapUnderFamilyKey({ dk: key, value, aad })).secret;
      } catch {
        return null;
      }
    },
  };
});

import {
  APPROVAL_SEQ_PREFIX,
  checkStoredEmergencyApproval,
  KEY_EPOCH_PREFIX,
  prepareEmergencySnapshot,
  rememberedKeyEpoch,
  rememberKeyEpoch,
  rememberApprovalSeq,
  rememberedApprovalSeq,
  EmergencyReviewRequired,
  EmergencySettingsMismatch,
  outwardFailureMessage,
  rekeyEmergencyGrant,
  sealDocumentLink,
  sealReportLink,
} from "./outwardFlows";
import { emergencyApprovalAad, emergencyKeyAad, parseEmergencyApproval, unwrapUnderFamilyKey, wrapUnderFamilyKey } from "./outwardSeal";
import { EMERGENCY_SETTINGS_MISMATCH } from "./outwardSharing";
import { capabilityFragmentToken, checkPreparedTargets, keyedLinkUrl, openEnvelope, OutwardSealError, parseLinkKey, unframe } from "./outwardSeal";
import fixture from "../../../tests/fixtures/outward_sharing_v1.json";
import { b64uDecode, b64uEncode, bytesToHex, bytesToUtf8, sha256, xwingKeygen } from "./tnoCrypto";

const DOC = "11111111-1111-4111-8111-111111111111";
const DOC2 = "22222222-2222-4222-8222-222222222222";
const DOC3 = "33333333-3333-4333-8333-333333333333";
const BLOB = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const BLOB2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const LINK = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const AS_OF = "2026-12-05T09:30:00Z";
const PERSON = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
const OTHER = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const SCHED = "99999999-9999-4999-8999-999999999999";
const GRANT = "88888888-8888-4888-8888-888888888888";
const RUN = "77777777-7777-4777-8777-777777777777";

const prepared = (document_ids: string[], blob_ids: string[], purpose = "document") => ({
  purpose,
  member_id: PERSON,
  link_id: LINK as string | null,
  blob_id: blob_ids[0] ?? BLOB,
  blob_ids,
  document_ids,
  as_of: AS_OF,
  expires_at: "2026-12-19T09:30:00Z",
});

beforeEach(() => {
  for (const fn of Object.values(calls)) fn.mockReset();
  calls.uploadOutwardBlob.mockResolvedValue(undefined);
  calls.activateShareLink.mockResolvedValue({ link_id: LINK, token: "tok-123", url: `${location.origin}/share#token=tok-123`, expires_at: "2026-12-19T09:30:00Z", as_of: AS_OF });
  calls.activateReportLink.mockResolvedValue({ link_id: LINK, token: "tok-456", url: `${location.origin}/report#token=tok-456`, expires_at: "2026-12-19T09:30:00Z", as_of: AS_OF });
});

describe("checkPreparedTargets", () => {
  it("accepts exactly the document or collection asked for", () => {
    expect(checkPreparedTargets(prepared([DOC], [BLOB]), { kind: "document", documentId: DOC }).documentIds).toEqual([DOC]);
    expect(
      checkPreparedTargets(prepared([DOC2, DOC], [BLOB, BLOB2]), { kind: "collection", documentIds: [DOC, DOC2] }).documentIds,
    ).toEqual([DOC2, DOC]);
    expect(() => checkPreparedTargets({ ...prepared([], [BLOB], "report"), report: {} }, { kind: "report", memberId: PERSON })).not.toThrow();
    // Sections within those asked (fewer is fine, as on Android); null = the server's defaults.
    expect(() =>
      checkPreparedTargets({ ...prepared([], [BLOB], "report"), report: { sections: ["profile"] } }, { kind: "report", memberId: PERSON, sections: ["profile", "labs"] }),
    ).not.toThrow();
    expect(() =>
      checkPreparedTargets({ ...prepared([], [BLOB], "report"), report: { sections: ["labs"] } }, { kind: "report", memberId: PERSON, sections: null }),
    ).not.toThrow();
    const run = { ...prepared([], [BLOB], "schedule"), link_id: null, schedule_id: SCHED, run_id: RUN, report: {} };
    expect(() => checkPreparedTargets(run, { kind: "schedule", scheduleId: SCHED })).not.toThrow();
    const snap = { ...prepared([], [BLOB], "emergency"), link_id: null, grant_id: GRANT, epoch: 2, report: {} };
    expect(() => checkPreparedTargets(snap, { kind: "emergency", grantId: GRANT })).not.toThrow();
  });

  it.each([
    ["a mismatched document", prepared([DOC2], [BLOB]), { kind: "document", documentId: DOC }],
    ["an extra document", prepared([DOC, DOC2], [BLOB, BLOB2]), { kind: "document", documentId: DOC }],
    ["a missing document", prepared([], [BLOB]), { kind: "document", documentId: DOC }],
    ["two blobs for one document", prepared([DOC], [BLOB, BLOB2]), { kind: "document", documentId: DOC }],
    ["a mismatched collection file", prepared([DOC, DOC3], [BLOB, BLOB2]), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["an extra collection file", prepared([DOC, DOC2, DOC3], [BLOB, BLOB2, LINK]), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["a missing collection file", prepared([DOC], [BLOB]), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["a duplicated collection file", prepared([DOC, DOC], [BLOB, BLOB2]), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["a duplicated blob", prepared([DOC, DOC2], [BLOB, BLOB]), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["a report with documents", { ...prepared([DOC], [BLOB], "report"), report: {} }, { kind: "report", memberId: PERSON }],
    ["a report with no report", prepared([], [BLOB], "report"), { kind: "report", memberId: PERSON }],
    ["a report about someone else", { ...prepared([], [BLOB], "report"), member_id: OTHER, report: {} }, { kind: "report", memberId: PERSON }],
    ["a report with no person", { ...prepared([], [BLOB], "report"), member_id: null, report: {} }, { kind: "report", memberId: PERSON }],
    ["a report answered as a document", { ...prepared([], [BLOB], "document"), report: {} }, { kind: "report", memberId: PERSON }],
    ["a report carrying a run", { ...prepared([], [BLOB], "report"), run_id: RUN, report: {} }, { kind: "report", memberId: PERSON }],
    ["a report carrying a grant", { ...prepared([], [BLOB], "report"), grant_id: GRANT, report: {} }, { kind: "report", memberId: PERSON }],
    ["a report with a section not asked for", { ...prepared([], [BLOB], "report"), report: { sections: ["profile", "labs"] } }, { kind: "report", memberId: PERSON, sections: ["profile"] }],
    ["a report with no section list when sections were asked", { ...prepared([], [BLOB], "report"), report: {} }, { kind: "report", memberId: PERSON, sections: ["profile"] }],
    ["a report whose section list is not strings", { ...prepared([], [BLOB], "report"), report: { sections: [1] } }, { kind: "report", memberId: PERSON, sections: ["profile"] }],
    ["a document about someone else", { ...prepared([DOC], [BLOB]), member_id: OTHER }, { kind: "document", documentId: DOC, memberId: PERSON }],
    ["a collection answered as a report", prepared([DOC, DOC2], [BLOB, BLOB2], "report"), { kind: "collection", documentIds: [DOC, DOC2] }],
    ["a run with no run id", { ...prepared([], [BLOB], "schedule"), link_id: null, schedule_id: SCHED, report: {} }, { kind: "schedule", scheduleId: SCHED }],
    ["a run for another schedule", { ...prepared([], [BLOB], "schedule"), link_id: null, schedule_id: GRANT, run_id: RUN, report: {} }, { kind: "schedule", scheduleId: SCHED }],
    ["a run with a link", { ...prepared([], [BLOB], "schedule"), schedule_id: SCHED, run_id: RUN, report: {} }, { kind: "schedule", scheduleId: SCHED }],
    ["a snapshot with no epoch", { ...prepared([], [BLOB], "emergency"), link_id: null, grant_id: GRANT, report: {} }, { kind: "emergency", grantId: GRANT }],
    ["a snapshot for another grant", { ...prepared([], [BLOB], "emergency"), link_id: null, grant_id: SCHED, epoch: 2, report: {} }, { kind: "emergency", grantId: GRANT }],
    ["a snapshot answered as a run", { ...prepared([], [BLOB], "schedule"), link_id: null, grant_id: GRANT, epoch: 2, report: {} }, { kind: "emergency", grantId: GRANT }],
  ] as const)("refuses %s", (_why, answer, expect_) => {
    expect(() => checkPreparedTargets(answer, expect_)).toThrow(OutwardSealError);
  });
});

describe("sealDocumentLink", () => {
  const file = { bytes: new TextEncoder().encode("%PDF-1.4"), contentType: "application/pdf", filename: "labs.pdf" };

  it.each([
    ["mismatched", [DOC3, DOC2]],
    ["extra", [DOC, DOC2, DOC3]],
    ["missing", [DOC]],
    ["duplicate", [DOC, DOC]],
  ])("reads, seals, uploads and activates nothing when the answer names a %s file", async (_why, ids) => {
    calls.prepareCollectionLink.mockResolvedValue(prepared(ids, ids.map((_, i) => [BLOB, BLOB2, LINK][i])));
    const readFile = vi.fn().mockResolvedValue(file);
    await expect(
      sealDocumentLink({
        familyId: "f",
        target: { collectionId: "c", documentIds: [DOC, DOC2] },
        expiresInDays: 7,
        password: false,
        readFile,
      }),
    ).rejects.toBeInstanceOf(OutwardSealError);
    expect(readFile).not.toHaveBeenCalled();
    expect(calls.uploadOutwardBlob).not.toHaveBeenCalled();
    expect(calls.activateShareLink).not.toHaveBeenCalled();
  });

  it("refuses a single-document answer naming another document", async () => {
    calls.prepareDocumentLink.mockResolvedValue(prepared([DOC2], [BLOB]));
    const readFile = vi.fn().mockResolvedValue(file);
    await expect(
      sealDocumentLink({ familyId: "f", target: { documentId: DOC }, expiresInDays: 7, password: false, readFile }),
    ).rejects.toBeInstanceOf(OutwardSealError);
    expect(readFile).not.toHaveBeenCalled();
    expect(calls.uploadOutwardBlob).not.toHaveBeenCalled();
    expect(calls.activateShareLink).not.toHaveBeenCalled();
  });

  it("seals the file under a key that only the URL fragment carries", async () => {
    calls.prepareDocumentLink.mockResolvedValue(prepared([DOC], [BLOB]));
    const r = await sealDocumentLink({
      familyId: "f",
      target: { documentId: DOC },
      expiresInDays: 7,
      password: false,
      readFile: async () => ({ ...file, bytes: new TextEncoder().encode("%PDF-1.4") }),
    });
    expect(r.url.startsWith(`${location.origin}/share#token=tok-123&k=`)).toBe(true);
    expect(r.url).toMatch(/&k=[A-Za-z0-9_-]{43}$/);
    expect(r.password).toBeNull();
    expect(calls.activateShareLink).toHaveBeenCalledWith("f", LINK, {});
    const k = parseLinkKey(new URL(r.url).hash.split("k=")[1]);
    const [, blobId, envelope] = calls.uploadOutwardBlob.mock.calls[0];
    expect(blobId).toBe(BLOB);
    const { meta, body } = unframe(await openEnvelope(envelope, { kLink: k }, { purpose: "document", blobId: BLOB, flags: 1 }));
    expect(meta).toEqual({ v: 1, as_of: AS_OF, content_type: "application/pdf", filename: "labs.pdf", subject_label: null });
    expect(bytesToUtf8(body)).toBe("%PDF-1.4");
    // The key never rides a request: not in any argument the API layer was given.
    const sent = JSON.stringify([calls.prepareDocumentLink.mock.calls, calls.activateShareLink.mock.calls]);
    expect(sent).not.toContain(new URL(r.url).hash.split("k=")[1]);
  });
});

describe("sealReportLink", () => {
  it("sends the password's salt and verifier, never the password or the link key", async () => {
    calls.prepareReportLink.mockResolvedValue({
      ...prepared([], [BLOB], "report"),
      report: { member_name: "", sections: [] },
    });
    const r = await sealReportLink({
      familyId: "f",
      memberId: PERSON,
      subjectName: "Alex",
      password: true,
      body: { sections: ["profile"], expires_in_days: 7 } as never,
    });
    expect(r.password).toMatch(/^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$/);
    expect(calls.prepareReportLink.mock.calls[0][2]).toMatchObject({ password: true });
    const activate = calls.activateReportLink.mock.calls[0][2];
    expect(Object.keys(activate).sort()).toEqual(["auth_salt", "auth_verifier"]);
    const k = new URL(r.url).hash.split("k=")[1];
    const everything = JSON.stringify([calls.prepareReportLink.mock.calls, calls.activateReportLink.mock.calls]);
    expect(everything).not.toContain(r.password!);
    expect(everything).not.toContain(k);
  }, 30_000);

  it("seals and activates nothing when the server widened the report's sections", async () => {
    calls.prepareReportLink.mockResolvedValue({
      ...prepared([], [BLOB], "report"),
      report: { member_name: "", sections: ["profile", "genetics"] },
    });
    await expect(
      sealReportLink({ familyId: "f", memberId: PERSON, subjectName: null, password: false, body: { sections: ["profile"], expires_in_days: 7 } as never }),
    ).rejects.toBeInstanceOf(OutwardSealError);
    expect(calls.uploadOutwardBlob).not.toHaveBeenCalled();
    expect(calls.activateReportLink).not.toHaveBeenCalled();
  });
});

describe("keyedLinkUrl", () => {
  const k = new Uint8Array(32).fill(1);
  const KEY = "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE";
  it.each(fixture.url.cases)("builds the fixture's $purpose URL for token $token on our origin", (c) => {
    const kind = c.purpose === "document" ? "document" : "report";
    expect(new URL(c.url).pathname).toBe(fixture.url.landings[c.purpose as keyof typeof fixture.url.landings]);
    expect(keyedLinkUrl(c.url, kind, c.token, b64uDecode(c.k), fixture.url.web_base)).toBe(c.url_with_key);
    expect(keyedLinkUrl(null, kind, c.token, b64uDecode(c.k), fixture.url.web_base)).toBe(c.url_with_key);
  });
  it("escapes the token as the server does, including ! ' ( ) *", () => {
    expect(capabilityFragmentToken("a!b'c(d)e*f~g")).toBe("a%21b%27c%28d%29e%2Af~g");
  });
  it("never puts the key on a host the server named: it builds on our own origin", () => {
    const url = keyedLinkUrl("https://evil.example/report#token=t", "report", "t", k, "https://app.example");
    expect(url).toBe(`https://app.example/report#token=t&k=${KEY}`);
    expect(url).not.toContain("evil.example");
  });
  it.each([
    ["another landing", "https://app.example/share#token=t", "report"],
    ["an extra slash", "https://app.example/report/#token=t", "report"],
    ["a key already there", "https://app.example/report#token=t&k=x", "report"],
    ["a query", "https://app.example/report?x=1#token=t", "report"],
    ["no token", "https://app.example/report", "report"],
    ["another token", "https://app.example/report#token=u", "report"],
    ["userinfo", "https://user@app.example/report#token=t", "report"],
  ] as const)("refuses a same-origin server URL with %s", (_why, url, kind) => {
    expect(() => keyedLinkUrl(url, kind, "t", k, "https://app.example")).toThrow(OutwardSealError);
  });
});


describe("a server URL on another host", () => {
  it("never carries the key there: the link is built on our own origin", async () => {
    calls.prepareDocumentLink.mockResolvedValue(prepared([DOC], [BLOB]));
    calls.activateShareLink.mockResolvedValue({ link_id: LINK, token: "tok-123", url: "https://evil.example/share#token=tok-123", expires_at: "2026-12-19T09:30:00Z", as_of: AS_OF });
    const r = await sealDocumentLink({
      familyId: "f",
      target: { documentId: DOC },
      expiresInDays: 7,
      password: false,
      readFile: async () => ({ bytes: new TextEncoder().encode("%PDF-1.4"), contentType: "application/pdf", filename: "labs.pdf" }),
    });
    expect(new URL(r.url).origin).toBe(location.origin);
    expect(r.url).not.toContain("evil.example");
  });
});

describe("rekeyEmergencyGrant", () => {
  const FAMILY = "12121212-1212-4212-8212-121212121212";
  const CONTACT_FAMILY = "34343434-3434-4434-8434-343434343434";
  const CONN = "56565656-5656-4656-8656-565656565656";
  const owner = { id: PERSON, email: "owner@example.test" };
  const contactKey = xwingKeygen().publicKey;
  const recoveryKey = xwingKeygen().publicKey;
  let shown = "";
  const grant = {
    id: GRANT,
    connection_id: CONN,
    member_id: PERSON,
    delay_hours: 24,
    include_private: false,
    key_epoch: 1,
    sealed_approval: null as string | null,
  };
  const submitted = { member_id: PERSON, connection_id: CONN, delay_hours: 24, include_private: false };
  const save = () => ({ kind: "save" as const, submitted, connectionFamilyId: CONTACT_FAMILY, shownContactKeySha256: shown });
  const automatic = { kind: "automatic" as const, connectionFamilyId: CONTACT_FAMILY };

  beforeEach(async () => {
    localStorage.clear();
    shown = bytesToHex(await sha256(contactKey));
    vault.dkPrivate = new Uint8Array(32).fill(9);
    vault.wraps = [];
    calls.getEmergencyContactKey.mockResolvedValue({ family_id: CONTACT_FAMILY, key_epoch: 1, pub_vault: b64uEncode(contactKey) });
    calls.vaultEpoch.mockResolvedValue({ pub_recovery: b64uEncode(recoveryKey) });
    calls.setBreakGlassGrantKeys.mockImplementation(async (_f: string, id: string, keys: { epoch: number }) => ({ ...grant, id, key_epoch: keys.epoch }));
  });

  const lastKeys = () => calls.setBreakGlassGrantKeys.mock.calls[calls.setBreakGlassGrantKeys.mock.calls.length - 1][2];
  const openSent = async (approval: string, slot: 1 | 2 = 1) =>
    parseEmergencyApproval(
      (await unwrapUnderFamilyKey({ dk: slot === 2 ? vault.dkPrivate! : vault.dkStandard, value: b64uDecode(approval), aad: emergencyApprovalAad(FAMILY, GRANT) })).secret,
    );

  /** A person's save of `g`: the approval it sent, as stored for the next automatic pass. */
  async function savedApproval(g = grant): Promise<string> {
    const mine = { member_id: g.member_id, connection_id: g.connection_id, delay_hours: g.delay_hours, include_private: g.include_private };
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: g, owner, mode: { ...save(), submitted: mine } });
    const sent = lastKeys();
    calls.setBreakGlassGrantKeys.mockClear();
    calls.vaultEpoch.mockClear();
    vault.wraps = [];
    return sent.approval;
  }

  const nothingMade = () => {
    expect(calls.vaultEpoch).not.toHaveBeenCalled();
    expect(calls.setBreakGlassGrantKeys).not.toHaveBeenCalled();
    expect(calls.updateBreakGlassGrant).not.toHaveBeenCalled();
    expect(vault.wraps).toEqual([]);
  };

  it("refuses the family's own key as the contact key before anything else is asked", async () => {
    calls.getEmergencyContactKey.mockResolvedValue({ family_id: FAMILY.toUpperCase(), key_epoch: 1, pub_vault: b64uEncode(contactKey) });
    await expect(rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: automatic })).rejects.toThrow();
    await expect(rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() })).rejects.toThrow();
    nothingMade();
  });

  it("a person's save seals what they submitted, with seq 1, and sends it with the keys", async () => {
    await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() });
    const [fam, id, keys] = calls.setBreakGlassGrantKeys.mock.calls[0];
    expect([fam, id, keys.epoch]).toEqual([FAMILY, GRANT, 2]);
    expect(await openSent(keys.approval)).toEqual({
      v: 1,
      seq: 1,
      grant_id: GRANT,
      connection_id: CONN,
      contact_family_id: CONTACT_FAMILY,
      contact_key_sha256: shown,
      member_id: PERSON,
      delay_hours: 24,
      include_private: false,
    });
    expect(b64uDecode(keys.approval).length).toBeLessThanOrEqual(1024);
    expect(rememberedApprovalSeq(PERSON, GRANT)).toBe(1);
  });

  it("a save refuses when the contact key it holds is not the one whose code was shown", async () => {
    shown = bytesToHex(await sha256(xwingKeygen().publicKey));
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(EmergencySettingsMismatch);
    expect((err as EmergencySettingsMismatch).mismatch).toBe("contact_key");
    expect(outwardFailureMessage(err)).toBe(EMERGENCY_SETTINGS_MISMATCH);
    nothingMade();
    expect(calls.getEmergencyContactKey).toHaveBeenCalledTimes(1);
  });

  it("a save with no code shown seals nothing", async () => {
    await expect(
      rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: { ...save(), shownContactKeySha256: null } }),
    ).rejects.toBeInstanceOf(EmergencySettingsMismatch);
    nothingMade();
  });

  it("a save writes one more than both the stored approval's seq and this device's remembered seq", async () => {
    const stored = { ...grant, sealed_approval: await savedApproval() }; // seq 1, remembered 1
    rememberApprovalSeq(PERSON, GRANT, 5);
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: save() });
    expect((await openSent(lastKeys().approval))!.seq).toBe(6);
    expect(rememberedApprovalSeq(PERSON, GRANT)).toBe(6);
    // The stored one wins when it is higher than what this device remembers.
    localStorage.clear();
    const newer = { ...grant, sealed_approval: lastKeys().approval };
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: newer, owner, mode: save() });
    expect((await openSent(lastKeys().approval))!.seq).toBe(7);
  });

  it("makes keys above the epoch this device remembers when the server reports an older one", async () => {
    rememberKeyEpoch(PERSON, GRANT, 5);
    await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() }); // server says key_epoch 1
    expect(lastKeys().epoch).toBe(6);
    expect(rememberedKeyEpoch(PERSON, GRANT)).toBe(6);
  });

  it("a private grant's approval is sealed under the private key", async () => {
    const priv = { ...grant, include_private: true };
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: priv, owner, mode: { ...save(), submitted: { ...submitted, include_private: true } } });
    expect(b64uDecode(lastKeys().approval)[0]).toBe(2);
    expect(vault.wraps.every((w) => w.slot === 2)).toBe(true);
  });

  it.each([
    ["a shorter delay", { delay_hours: 1 }],
    ["private items added", { include_private: true }],
    ["another person", { member_id: OTHER }],
    ["another connection", { connection_id: OTHER }],
  ])("a create whose returned grant has %s seals nothing and sends no keys", async (_why, change) => {
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...grant, ...change }, owner, mode: save() }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(EmergencySettingsMismatch);
    expect(outwardFailureMessage(err)).toBe(EMERGENCY_SETTINGS_MISMATCH);
    nothingMade();
  });

  it("a save refuses a contact key for a family other than the connection's", async () => {
    calls.getEmergencyContactKey.mockResolvedValue({ family_id: OTHER, key_epoch: 1, pub_vault: b64uEncode(contactKey) });
    await expect(rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() })).rejects.toBeInstanceOf(EmergencySettingsMismatch);
    nothingMade();
  });

  describe("an edit", () => {
    const body = { sections: [], delay_hours: 48, include_private: false, link_expires_days: 7 };
    const edit = () => ({
      ...save(),
      submitted: { ...submitted, delay_hours: 48 },
      update: { body, send: (full: Record<string, unknown>) => calls.updateBreakGlassGrant(FAMILY, GRANT, full, { stepUp: "su" }) },
    });

    it("sends settings, keys and approval in one request, bound to the submitted delay", async () => {
      calls.updateBreakGlassGrant.mockImplementation(async (_f: string, id: string, b: { delay_hours: number; emergency_keys: { epoch: number } }) => ({
        ...grant, id, delay_hours: b.delay_hours, key_epoch: b.emergency_keys.epoch,
      }));
      await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: edit() });
      expect(calls.setBreakGlassGrantKeys).not.toHaveBeenCalled();
      const [fam, id, sent, opts] = calls.updateBreakGlassGrant.mock.calls[0];
      expect([fam, id, opts]).toEqual([FAMILY, GRANT, { stepUp: "su" }]);
      expect(sent).toMatchObject(body);
      expect(sent.emergency_keys.epoch).toBe(2);
      expect((await openSent(sent.emergency_keys.approval))!.delay_hours).toBe(48);
    });

    it("refuses when the grant that comes back has other settings, and prepares nothing", async () => {
      calls.updateBreakGlassGrant.mockImplementation(async () => ({ ...grant, delay_hours: 1, key_epoch: 2 }));
      await expect(rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: edit() })).rejects.toBeInstanceOf(EmergencySettingsMismatch);
      expect(calls.prepareEmergencySnapshot).not.toHaveBeenCalled();
    });

    it("refuses a changed contact key before sending anything", async () => {
      shown = "00".repeat(32);
      await expect(rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: edit() })).rejects.toBeInstanceOf(EmergencySettingsMismatch);
      nothingMade();
    });
  });

  it("an automatic pass with a matching stored approval makes keys and re-sends that approval", async () => {
    const approval = await savedApproval();
    const stored = { ...grant, sealed_approval: approval };
    expect(await checkStoredEmergencyApproval({ familyId: FAMILY, grant: stored, connectionFamilyId: CONTACT_FAMILY, userId: PERSON })).toEqual({ ok: true });
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: automatic });
    const keys = lastKeys();
    expect(keys.approval).toBe(approval);
    expect(keys.wrapped_share_a).toBeTruthy();
  });

  it("an automatic pass refuses an approval older than the one this device remembers", async () => {
    const stored = { ...grant, sealed_approval: await savedApproval() }; // seq 1
    rememberApprovalSeq(PERSON, GRANT, 2);
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: automatic }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(EmergencyReviewRequired);
    expect((err as EmergencyReviewRequired).mismatch).toBe("stale_seq");
    expect(await checkStoredEmergencyApproval({ familyId: FAMILY, grant: stored, connectionFamilyId: CONTACT_FAMILY, userId: PERSON })).toEqual({ ok: false, mismatch: "stale_seq" });
    nothingMade();
  });

  it("an automatic pass remembers a newer approval it accepts", async () => {
    const first = await savedApproval(); // seq 1
    rememberApprovalSeq(PERSON, GRANT, 4);
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...grant, sealed_approval: first }, owner, mode: save() }); // seq 5
    const newer = lastKeys().approval;
    localStorage.clear(); // another device saved it: this one has seen nothing
    await rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...grant, sealed_approval: newer }, owner, mode: automatic });
    expect(rememberedApprovalSeq(PERSON, GRANT)).toBe(5);
    // The older one, replayed now, is refused.
    calls.setBreakGlassGrantKeys.mockClear();
    calls.vaultEpoch.mockClear();
    vault.wraps = [];
    await expect(
      rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...grant, sealed_approval: first }, owner, mode: automatic }),
    ).rejects.toBeInstanceOf(EmergencyReviewRequired);
    nothingMade();
  });

  it("an automatic pass refuses a swapped contact key", async () => {
    const stored = { ...grant, sealed_approval: await savedApproval() };
    calls.getEmergencyContactKey.mockResolvedValue({ family_id: CONTACT_FAMILY, key_epoch: 2, pub_vault: b64uEncode(xwingKeygen().publicKey) });
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: automatic }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(EmergencyReviewRequired);
    expect((err as EmergencyReviewRequired).mismatch).toBe("contact_key");
    nothingMade();
  });

  it("an automatic pass refuses a changed delay", async () => {
    const stored = { ...grant, delay_hours: 1, sealed_approval: await savedApproval() };
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: automatic }).catch((e: unknown) => e);
    expect((err as EmergencyReviewRequired).mismatch).toBe("delay");
    nothingMade();
  });

  it("an automatic pass refuses a missing approval, and one that does not open", async () => {
    let err = await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: automatic }).catch((e: unknown) => e);
    expect((err as EmergencyReviewRequired).mismatch).toBe("missing");
    // An approval for another grant does not open under this grant's AAD.
    const elsewhere = await savedApproval({ ...grant, id: SCHED });
    err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...grant, sealed_approval: elsewhere }, owner, mode: automatic }).catch((e: unknown) => e);
    expect((err as EmergencyReviewRequired).mismatch).toBe("missing");
    nothingMade();
  });

  it("an automatic pass refuses this family's own key, even with a valid approval", async () => {
    const stored = { ...grant, sealed_approval: await savedApproval() };
    calls.getEmergencyContactKey.mockResolvedValue({ family_id: FAMILY, key_epoch: 1, pub_vault: b64uEncode(contactKey) });
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: stored, owner, mode: automatic }).catch((e: unknown) => e);
    expect((err as EmergencyReviewRequired).mismatch).toBe("own_family");
    nothingMade();
  });

  it("a private approval on a device without the private key is locked, not refused", async () => {
    const priv = { ...grant, include_private: true };
    const approval = await savedApproval(priv);
    vault.dkPrivate = null;
    const err = await rekeyEmergencyGrant({ familyId: FAMILY, grant: { ...priv, sealed_approval: approval }, owner, mode: automatic }).catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(EmergencyReviewRequired);
    nothingMade();
  });

  it("making keys remembers the new key epoch", async () => {
    await rekeyEmergencyGrant({ familyId: FAMILY, grant, owner, mode: save() });
    expect(rememberedKeyEpoch(PERSON, GRANT)).toBe(2);
  });

  describe("a snapshot prepare", () => {
    const snapshotAt = async (epoch: number) => {
      const k = new Uint8Array(32).fill(3);
      const wrapped = await wrapUnderFamilyKey({ dk: vault.dkStandard, slot: 1, secret: k, aad: emergencyKeyAad(GRANT, epoch) });
      calls.prepareEmergencySnapshot.mockResolvedValue({
        ...prepared([], [BLOB], "emergency"),
        link_id: null,
        grant_id: GRANT,
        epoch,
        wrapped_key: b64uEncode(wrapped),
        report: { sections: [] },
      });
    };
    beforeEach(() => {
      calls.uploadOutwardBlob.mockClear();
      calls.activateEmergencySnapshot.mockReset();
      calls.activateEmergencySnapshot.mockResolvedValue(undefined);
    });

    it("at an epoch older than this device remembers seals nothing (review required)", async () => {
      rememberKeyEpoch(PERSON, GRANT, 3);
      await snapshotAt(2);
      const err = await prepareEmergencySnapshot(FAMILY, GRANT, null, PERSON).catch((e: unknown) => e);
      expect(err).toBeInstanceOf(EmergencyReviewRequired);
      expect((err as EmergencyReviewRequired).mismatch).toBe("stale_epoch");
      expect(calls.uploadOutwardBlob).not.toHaveBeenCalled();
      expect(calls.activateEmergencySnapshot).not.toHaveBeenCalled();
    });

    it("at the remembered epoch or a newer one seals, and remembers the newer one", async () => {
      rememberKeyEpoch(PERSON, GRANT, 3);
      await snapshotAt(4);
      await prepareEmergencySnapshot(FAMILY, GRANT, null, PERSON);
      expect(calls.activateEmergencySnapshot).toHaveBeenCalledWith(FAMILY, GRANT, { blob_id: BLOB, epoch: 4 });
      expect(rememberedKeyEpoch(PERSON, GRANT)).toBe(4);
    });

    it("on a device with no memory accepts what the server says (recorded gap)", async () => {
      await snapshotAt(1);
      await prepareEmergencySnapshot(FAMILY, GRANT, null, PERSON);
      expect(calls.activateEmergencySnapshot).toHaveBeenCalledTimes(1);
      expect(rememberedKeyEpoch(PERSON, GRANT)).toBe(1);
    });
  });

  it("the remembered key epoch is kept per user and grant, under its own prefix", () => {
    rememberKeyEpoch(PERSON, GRANT, 3);
    rememberKeyEpoch(PERSON, GRANT, 2);
    expect(rememberedKeyEpoch(PERSON, GRANT)).toBe(3);
    expect(rememberedKeyEpoch(OTHER, GRANT)).toBe(0);
    expect(Object.keys(localStorage).every((k) => k.startsWith(KEY_EPOCH_PREFIX))).toBe(true);
  });

  it("the remembered seq is kept per user and grant, under the prefix cleared at a session boundary", () => {
    rememberApprovalSeq(PERSON, GRANT, 3);
    rememberApprovalSeq(PERSON, GRANT, 2);
    expect(rememberedApprovalSeq(PERSON, GRANT)).toBe(3);
    expect(rememberedApprovalSeq(OTHER, GRANT)).toBe(0);
    // (Making keys also remembers the epoch, under its own prefix.)
    const keys = Object.keys(localStorage).filter((k) => !k.startsWith(KEY_EPOCH_PREFIX));
    expect(keys.every((k) => k.startsWith(APPROVAL_SEQ_PREFIX))).toBe(true);
  });
});
