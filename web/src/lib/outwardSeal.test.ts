/**
 * Reads EVERY block of `tests/fixtures/outward_sharing_v1.json` (twin of `tests/test_outward_seal.py`,
 * Android `OutwardSealTest.kt` and iOS `OutwardSealTests.swift`). The `copy` block is pinned in
 * `outwardSharing.test.ts`; the guard at the end fails if any block goes unread here or there.
 */
import { afterAll, describe, expect, it } from "vitest";
import fixtureJson from "../../../tests/fixtures/outward_sharing_v1.json";
import {
  ALLOWED_FLAGS,
  AAD_PREFIX,
  ARGON2,
  ENVELOPE_VERSION,
  FLAG_LINK_KEY,
  FLAG_PASSWORD,
  HEADER_LEN,
  KDF_PARAMS,
  MAGIC,
  OutwardSealError,
  PASSWORD_ALPHABET,
  PASSWORD_LENGTH,
  PURPOSE_CODES,
  buildEmergencyKeys,
  buildHeader,
  checkEmergencyApproval,
  contactKeySha256,
  emergencyApprovalAad,
  emergencyApprovalBytes,
  openEmergencyApproval,
  parseEmergencyApproval,
  safetyCode,
  sealEmergencyApproval,
  type EmergencyApproval,
  contactEmergencyKey,
  contactHash,
  deriveCek,
  emergencyKey,
  emergencyKeyAad,
  flagsFor,
  frame,
  generateSharePassword,
  keyedLinkUrl,
  linkFragment,
  metaJson,
  normPassword,
  openEnvelope,
  parseHeader,
  parseLinkKey,
  passwordKeys,
  scheduleKeyAad,
  sealEnvelope,
  shareAAad,
  shareBAad,
  shareBFrameV5,
  shareBReleaseAad,
  unframe,
  unwrapUnderFamilyKey,
  wrapUnderFamilyKey,
  wrappedValueSlot,
  type OutwardPurpose,
} from "./outwardSeal";
import {
  b64uDecode,
  b64uEncode,
  bytesToHex,
  bytesToUtf8,
  hexToBytes,
  unwrapKeyFromXwing,
  utf8Bytes,
  wrapKeyToXwing,
  xwingKeygen,
} from "./tnoCrypto";

type Fixture = typeof fixtureJson;
const read = new Set<string>();
const fixture = new Proxy(fixtureJson as Fixture, {
  get(target, key: string) {
    read.add(key);
    return target[key as keyof Fixture];
  },
});

const hex = (h: string | null): Uint8Array | null => (h === null ? null : hexToBytes(h));

describe("constants", () => {
  it("match the fixture", () => {
    const c = fixture.constants;
    expect(fixture.version).toBe(1);
    expect(bytesToUtf8(MAGIC)).toBe(c.magic);
    expect(ENVELOPE_VERSION).toBe(c.envelope_version);
    expect(HEADER_LEN).toBe(c.header_len);
    expect(PURPOSE_CODES).toEqual(c.purposes);
    expect({ link_key: FLAG_LINK_KEY, password: FLAG_PASSWORD }).toEqual(c.flags);
    expect(ALLOWED_FLAGS).toEqual(c.allowed_flags);
    expect(bytesToUtf8(AAD_PREFIX)).toBe(c.aad_prefix);
    expect(PASSWORD_ALPHABET).toBe(c.password_alphabet);
    expect(PASSWORD_LENGTH).toBe(c.password_length);
    expect(KDF_PARAMS).toBe(c.kdf_params);
    expect({
      memory_kib: ARGON2.memoryKib,
      time_cost: ARGON2.timeCost,
      parallelism: ARGON2.parallelism,
      hash_len: ARGON2.hashLen,
      salt_len: 16,
    }).toEqual(c.argon2);
    const k = new Uint8Array(32).fill(7);
    expect(linkFragment("TOKEN", k)).toBe(
      c.url_fragment.replace("{token}", "TOKEN").replace("{k_link_b64u}", b64uEncode(k)),
    );
  });
});

describe("password", () => {
  it("normalises exactly as the fixture says", () => {
    for (const v of fixture.password_norm) expect(normPassword(v.input), v.input).toBe(v.normalised);
  });

  it("generates 12 alphabet symbols in three groups of four", () => {
    for (let i = 0; i < 20; i++) {
      const pw = generateSharePassword();
      expect(pw).toMatch(/^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$/);
      expect(normPassword(pw)).toHaveLength(12);
    }
  });

  it("derives pw_master, pw_root, auth and verifier", async () => {
    for (const v of fixture.password_kdf) {
      expect(normPassword(v.password)).toBe(v.normalised);
      expect(v.kdf_params).toBe(KDF_PARAMS);
      const keys = await passwordKeys(v.password, hexToBytes(v.salt));
      expect(bytesToHex(keys.pwMaster)).toBe(v.pw_master);
      expect(bytesToHex(keys.pwRoot)).toBe(v.pw_root);
      expect(bytesToHex(keys.auth)).toBe(v.auth);
      expect(b64uEncode(keys.auth)).toBe(v.auth_b64u);
      expect(bytesToHex(keys.verifier)).toBe(v.verifier);
    }
  }, 60_000);

  it("refuses a password outside the alphabet and a short salt", async () => {
    await expect(passwordKeys("ABCD-0000", new Uint8Array(16))).rejects.toBeInstanceOf(OutwardSealError);
    await expect(passwordKeys("ABCD", new Uint8Array(8))).rejects.toBeInstanceOf(OutwardSealError);
  });
});

describe("content key", () => {
  it("derives every purpose × key mix", async () => {
    for (const v of fixture.cek) {
      const params = {
        purpose: v.purpose as OutwardPurpose,
        blobId: v.blob_id,
        blobSalt: hexToBytes(v.blob_salt),
        kLink: hex(v.k_link),
        pwRoot: hex(v.pw_root),
      };
      expect(flagsFor(params)).toBe(v.flags);
      expect(bytesToHex(await deriveCek(params))).toBe(v.cek);
      expect(v.info).toContain(`|${v.flags.toString(16).padStart(2, "0")}|`);
    }
  });

  it("refuses a key mix a purpose does not allow", async () => {
    await expect(
      deriveCek({ purpose: "schedule", blobId: fixture.cek[0].blob_id, blobSalt: new Uint8Array(16), kLink: new Uint8Array(32) }),
    ).rejects.toBeInstanceOf(OutwardSealError);
  });
});

describe("envelope", () => {
  it("seals to the exact bytes and opens back to the frame", async () => {
    for (const v of fixture.envelope) {
      const purpose = v.purpose as OutwardPurpose;
      const meta = JSON.parse(v.meta_json);
      const metaBytes = metaJson({
        asOf: meta.as_of,
        contentType: meta.content_type,
        filename: meta.filename,
        subjectLabel: meta.subject_label,
      });
      expect(bytesToUtf8(metaBytes)).toBe(v.meta_json);
      const framed = frame(metaBytes, hexToBytes(v.body));
      expect(bytesToHex(framed)).toBe(v.frame);
      const kLink = hex(v.k_link);
      const pwRoot = hex(v.pw_root);
      if (kLink) expect(b64uEncode(kLink)).toBe(v.k_link_b64u);
      if (v.k_link_b64u) expect(parseLinkKey(v.k_link_b64u)).toEqual(kLink);
      const header = buildHeader({ purpose, flags: flagsFor({ kLink, pwRoot }), blobId: v.blob_id, blobSalt: hexToBytes(v.blob_salt) });
      expect(bytesToHex(header)).toBe(v.header);
      const env = await sealEnvelope({
        purpose,
        blobId: v.blob_id,
        plaintext: framed,
        kLink,
        pwRoot,
        blobSalt: hexToBytes(v.blob_salt),
        nonce: hexToBytes(v.nonce),
      });
      expect(bytesToHex(env), v.name).toBe(v.envelope);
      const head = parseHeader(hexToBytes(v.envelope));
      expect(head.purpose).toBe(purpose);
      expect(head.blobId).toBe(v.blob_id);
      const opened = await openEnvelope(hexToBytes(v.envelope), { kLink, pwRoot }, { purpose, blobId: v.blob_id });
      expect(bytesToHex(opened)).toBe(v.frame);
      const { meta: m, body } = unframe(opened);
      expect(m).toEqual(meta);
      expect(bytesToHex(body)).toBe(v.body);
    }
  });

  it("refuses every negative vector", async () => {
    for (const v of fixture.negative) {
      const env = hexToBytes(v.envelope);
      const keys = { kLink: hex(v.k_link), pwRoot: hex(v.pw_root) };
      if (v.fails_at === "header") {
        expect(() => parseHeader(env), v.name).toThrow(OutwardSealError);
      } else {
        expect(v.fails_at).toBe("open");
      }
      await expect(openEnvelope(env, keys), v.name).rejects.toBeInstanceOf(OutwardSealError);
    }
  });

  it("refuses a header that disagrees with what the caller expected", async () => {
    const v = fixture.envelope[0];
    const env = hexToBytes(v.envelope);
    const kLink = hex(v.k_link);
    await expect(openEnvelope(env, { kLink }, { purpose: "document" })).rejects.toThrow("purpose");
    await expect(openEnvelope(env, { kLink }, { purpose: "report", flags: 3 })).rejects.toThrow("flags");
    await expect(
      openEnvelope(env, { kLink }, { purpose: "report", blobId: "00000000-0000-4000-8000-000000000000" }),
    ).rejects.toThrow("blob id");
  });
});

describe("values under a family key", () => {
  it("wraps and unwraps both AADs", async () => {
    for (const v of fixture.wrap) {
      const value = await wrapUnderFamilyKey({
        dk: hexToBytes(v.dk),
        slot: v.slot,
        secret: hexToBytes(v.secret),
        aad: utf8Bytes(v.aad),
        nonce: hexToBytes(v.nonce),
      });
      expect(bytesToHex(value), v.name).toBe(v.value);
      expect(wrappedValueSlot(value)).toBe(v.slot);
      const out = await unwrapUnderFamilyKey({ dk: hexToBytes(v.dk), value, aad: utf8Bytes(v.aad) });
      expect(out.slot).toBe(v.slot);
      expect(bytesToHex(out.secret)).toBe(v.secret);
      await expect(
        unwrapUnderFamilyKey({ dk: hexToBytes(v.dk), value, aad: utf8Bytes(`${v.aad}x`) }),
      ).rejects.toBeInstanceOf(OutwardSealError);
    }
    expect(bytesToUtf8(scheduleKeyAad("11111111-2222-4333-8444-555555555555", "66666666-7777-4888-9999-aaaaaaaaaaaa"))).toBe(
      fixture.wrap[0].aad,
    );
    expect(bytesToUtf8(emergencyKeyAad("bbbbbbbb-cccc-4ddd-8eee-ffffffffffff", 3))).toBe(fixture.wrap[1].aad);
  });
});

describe("emergency", () => {
  const e = fixture.emergency;

  it("derives K_emergency, the AADs, the contact hash and the v5 Share B frame", async () => {
    const k = await emergencyKey({
      shareA: hexToBytes(e.share_a),
      shareB: hexToBytes(e.share_b),
      familyId: e.family_id,
      grantId: e.grant_id,
      epoch: e.epoch,
    });
    expect(bytesToHex(k)).toBe(e.k_emergency);
    expect(e.k_emergency_info).toBe(`dm-bg-2of2|dm-bg-2of2-v4|${e.family_id}|${e.grant_id}|${e.epoch}`);
    expect(bytesToUtf8(shareAAad(e.grant_id, e.epoch))).toBe(e.share_a_aad);
    expect(bytesToUtf8(shareBAad(e.grant_id, e.epoch))).toBe(e.share_b_aad);
    expect(bytesToUtf8(shareBReleaseAad(e.grant_id, e.request_id, e.epoch))).toBe(e.share_b_release_aad);
    const contact = await contactHash(e.owner_email);
    expect(bytesToHex(contact)).toBe(e.contact_hash);
    const framed = shareBFrameV5({
      grantId: e.grant_id,
      ownerId: e.owner_id,
      contact,
      delaySeconds: e.delay_seconds,
      epoch: e.epoch,
      shareB: hexToBytes(e.share_b),
    });
    expect(bytesToHex(framed)).toBe(e.share_b_frame_v5);
  });

  it("round-trips an owner's epoch through a contact's release", async () => {
    const contactVault = xwingKeygen();
    const recovery = xwingKeygen();
    const dk = new Uint8Array(32).fill(9);
    const keys = await buildEmergencyKeys({
      familyId: e.family_id,
      grantId: e.grant_id,
      ownerId: e.owner_id,
      ownerEmail: e.owner_email,
      delaySeconds: e.delay_seconds,
      epoch: e.epoch,
      contactPubVault: contactVault.publicKey,
      pubRecovery: recovery.publicKey,
      wrapEmergencyKey: (secret, aad) => wrapUnderFamilyKey({ dk, slot: 1, secret, aad }),
    });
    expect(keys.wrappedEmergencyKey.length).toBe(1 + 12 + 32 + 16);
    // The recovery service opens Share B's frame and rewraps the share to the contact.
    const framed = await unwrapKeyFromXwing(recovery, keys.wrappedShareB, shareBAad(e.grant_id, e.epoch));
    expect(framed.length).toBe(110);
    const shareB = framed.subarray(78, 110);
    const release = await wrapKeyToXwing(contactVault.publicKey, shareB, shareBReleaseAad(e.grant_id, e.request_id, e.epoch));
    const derived = await contactEmergencyKey({
      ownerFamilyId: e.family_id,
      grantId: e.grant_id,
      requestId: e.request_id,
      epoch: e.epoch,
      wrappedShareA: keys.wrappedShareA,
      wrappedShareBRelease: release,
      unwrapToVault: (wrapped, aad) => unwrapKeyFromXwing(contactVault, wrapped, aad),
    });
    expect(bytesToHex(derived)).toBe(bytesToHex(keys.kEmergency));
    const { secret } = await unwrapUnderFamilyKey({ dk, value: keys.wrappedEmergencyKey, aad: emergencyKeyAad(e.grant_id, e.epoch) });
    expect(bytesToHex(secret)).toBe(bytesToHex(keys.kEmergency));
  });
});

describe("link key", () => {
  it("parses only a 32-byte base64url key", () => {
    expect(parseLinkKey(null)).toBeNull();
    expect(parseLinkKey("abc")).toBeNull();
    expect(parseLinkKey(b64uEncode(new Uint8Array(31)))).toBeNull();
    expect(parseLinkKey(b64uEncode(new Uint8Array(32)))).toEqual(new Uint8Array(32));
    expect(b64uDecode(b64uEncode(new Uint8Array([1, 2, 3])))).toEqual(new Uint8Array([1, 2, 3]));
  });
});

describe("recipient url", () => {
  it("builds every fixture url on the given origin, the server's url only a check", () => {
    const u = fixture.url;
    for (const c of u.cases) {
      const kind = c.purpose === "document" ? "document" : "report";
      expect(u.landings[c.purpose as keyof typeof u.landings]).toBe(kind === "document" ? "/share" : "/report");
      expect(keyedLinkUrl(c.url, kind, c.token, b64uDecode(c.k), u.web_base), c.token).toBe(c.url_with_key);
      expect(keyedLinkUrl(null, kind, c.token, b64uDecode(c.k), u.web_base), c.token).toBe(c.url_with_key);
    }
  });
});

describe("safety code", () => {
  it.each(fixtureJson.safety_code)("matches the fixture for family $family_id", async (v) => {
    const code = await safetyCode(fixture.safety_code.find((x) => x.family_id === v.family_id)!.family_id, hexToBytes(v.pub_vault));
    expect(code).toBe(v.code);
    expect(code).toMatch(/^\d{5}( \d{5}){5}$/);
    expect(code.length).toBe(35);
    expect(v.hash_input_prefix).toBe(`dm-vault-safety-v1|${v.family_id.toLowerCase()}|`);
  });
  it("differs for another family with the same key", async () => {
    const v = fixtureJson.safety_code[1];
    const other = await safetyCode(fixtureJson.safety_code[0].family_id, hexToBytes(v.pub_vault));
    expect(other).not.toBe(v.code);
  });
});

describe("emergency approval", () => {
  const a = fixture.approval;
  const approval = async (): Promise<EmergencyApproval> => ({
    v: 1,
    seq: a.seq,
    grant_id: a.grant_id,
    connection_id: a.connection_id,
    contact_family_id: a.contact_family_id,
    contact_key_sha256: await contactKeySha256(hexToBytes(a.contact_pub_vault)),
    member_id: a.member_id,
    delay_hours: a.delay_hours,
    include_private: a.include_private,
  });

  it("serialises, binds its AAD and seals to the fixture's bytes", async () => {
    const record = await approval();
    expect(bytesToUtf8(emergencyApprovalBytes(record))).toBe(a.plaintext);
    expect(bytesToUtf8(emergencyApprovalAad(a.family_id, a.grant_id))).toBe(a.aad);
    const value = await sealEmergencyApproval({ dk: hexToBytes(a.dk), slot: a.slot, familyId: a.family_id, approval: record, nonce: hexToBytes(a.nonce) });
    expect(bytesToHex(value)).toBe(a.value);
    expect(b64uEncode(value)).toBe(a.value_b64u);
    expect(value.length).toBeLessThanOrEqual(a.max_len);
  });

  it("opens the fixture's value for its own grant only", async () => {
    const opened = await openEmergencyApproval({ dk: hexToBytes(a.dk), familyId: a.family_id, grantId: a.grant_id, value: b64uDecode(a.value_b64u) });
    expect(opened).toEqual(await approval());
    await expect(
      openEmergencyApproval({ dk: hexToBytes(a.dk), familyId: a.family_id, grantId: a.connection_id, value: hexToBytes(a.value) }),
    ).rejects.toBeInstanceOf(OutwardSealError);
    await expect(
      openEmergencyApproval({ dk: hexToBytes(a.dk), familyId: a.contact_family_id, grantId: a.grant_id, value: hexToBytes(a.value) }),
    ).rejects.toBeInstanceOf(OutwardSealError);
  });

  it("parses only a version-1 record", () => {
    expect(parseEmergencyApproval(utf8Bytes(a.plaintext))).not.toBeNull();
    expect(parseEmergencyApproval(utf8Bytes(a.plaintext.replace('"v":1', '"v":2')))).toBeNull();
    expect(parseEmergencyApproval(utf8Bytes(a.plaintext.replace('"delay_hours":24', '"delay_hours":"24"')))).toBeNull();
    expect(parseEmergencyApproval(utf8Bytes("not json"))).toBeNull();
    // seq is an integer from 1 to 2^31-1, directly after v.
    expect(a.plaintext.startsWith(`{"v":1,"seq":${a.seq},"grant_id":`)).toBe(true);
    for (const bad of ["0", "-1", "1.5", "2147483648", '"3"']) {
      expect(parseEmergencyApproval(utf8Bytes(a.plaintext.replace(`"seq":${a.seq}`, `"seq":${bad}`))), bad).toBeNull();
    }
    expect(parseEmergencyApproval(utf8Bytes(a.plaintext.replace(`"seq":${a.seq}`, '"seq":2147483647')))).not.toBeNull();
  });

  describe("checkEmergencyApproval", () => {
    const grant = { id: a.grant_id, connection_id: a.connection_id, member_id: a.member_id, delay_hours: a.delay_hours, include_private: a.include_private };
    const contact = { family_id: a.contact_family_id, pub_vault: b64uEncode(hexToBytes(a.contact_pub_vault)) };
    const base = async () => ({
      familyId: a.family_id,
      grant,
      connectionFamilyId: a.contact_family_id,
      contact,
      approval: await approval(),
      rememberedSeq: 0,
    });

    it("accepts a grant that matches its approval and the contact's key", async () => {
      expect(await checkEmergencyApproval(await base())).toEqual({ ok: true });
      // Case never matters for an id.
      expect(await checkEmergencyApproval({ ...(await base()), connectionFamilyId: a.contact_family_id.toUpperCase() })).toEqual({ ok: true });
      // The same approval this device last accepted, or a newer one, passes.
      expect(await checkEmergencyApproval({ ...(await base()), rememberedSeq: a.seq })).toEqual({ ok: true });
    });

    const other = xwingKeygen().publicKey;
    it.each([
      ["the contact key is this family's own", { contact: { ...contact, family_id: a.family_id } }, "own_family"],
      ["the device names this family as the other end", { connectionFamilyId: a.family_id }, "own_family"],
      ["the contact key names another family", { contact: { ...contact, family_id: a.member_id } }, "contact_family"],
      ["the device does not know the other family", { connectionFamilyId: null }, "contact_family"],
      ["there is no approval", { approval: null }, "missing"],
      ["the approval is for another grant", { grant: { ...grant, id: a.member_id } }, "grant"],
      ["the connection changed", { grant: { ...grant, connection_id: a.member_id } }, "connection"],
      ["the contact's key was swapped", { contact: { ...contact, pub_vault: b64uEncode(other) } }, "contact_key"],
      ["the person changed", { grant: { ...grant, member_id: a.connection_id } }, "member"],
      ["the delay was shortened", { grant: { ...grant, delay_hours: 1 } }, "delay"],
      ["private items were added", { grant: { ...grant, include_private: true } }, "include_private"],
      ["this device has seen a newer approval", { rememberedSeq: a.seq + 1 }, "stale_seq"],
    ] as const)("refuses when %s", async (_why, change, mismatch) => {
      expect(await checkEmergencyApproval({ ...(await base()), ...change })).toEqual({ ok: false, mismatch });
    });
  });
});

afterAll(() => {
  // Every block except `copy` (pinned in outwardSharing.test.ts) must have been read here.
  const blocks = Object.keys(fixtureJson).filter((k) => k !== "copy");
  expect(blocks.filter((k) => !read.has(k))).toEqual([]);
});
