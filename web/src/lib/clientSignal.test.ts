import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import * as signal from "./clientSignal";
import pkg from "../../package.json";

// The shared contract: server `tests/test_client_signal.py` ↔ this ↔ Android `ClientSignalTest.kt`
// ↔ iOS `ClientSignalTests.swift` all read the same file.
const parsed = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/client_signal_v1.json"), "utf8")) as {
  version: number;
  about: string;
  headers: { kind: string; version: string; capabilities: string };
  kinds: string[];
  capabilities: string[];
  upgrade_status: number;
  upgrade_code: string;
  policy_path: string;
  limits: Record<string, number>;
  copy: Record<string, string>;
  parse_version: { input: string; parts: number[] | null }[];
  compare_versions: { a: string; b: string; result: number }[];
  parse_capabilities: { input: string; result: string[] }[];
  below_floor: { kind: string; version: string; minimum_versions: unknown; result: boolean }[];
  upgrade_required: { status: number; body: unknown; result: boolean }[];
  vault_key_epoch: { status: number; code: string; cases: { status: number; body: unknown; result: boolean }[] };
  tno_mode: { known: string[]; cases: { value: unknown; result: string }[] };
};

// Every table read goes through this proxy so the last test can prove none was skipped.
const consumed = new Set<string>();
const fixture = new Proxy(parsed, {
  get(target, key, receiver) {
    if (typeof key === "string") consumed.add(key);
    return Reflect.get(target, key, receiver);
  },
}) as typeof parsed;

describe("client signal twin", () => {
  it("names the headers, kinds, capabilities and the refusal as the fixture does", () => {
    expect(signal.CLIENT_KIND_HEADER).toBe(fixture.headers.kind);
    expect(signal.CLIENT_VERSION_HEADER).toBe(fixture.headers.version);
    expect(signal.CLIENT_CAPABILITIES_HEADER).toBe(fixture.headers.capabilities);
    expect(signal.CLIENT_KINDS).toEqual(fixture.kinds);
    expect(fixture.kinds).toContain(signal.CLIENT_KIND);
    expect(signal.CLIENT_CAPABILITIES).toEqual(fixture.capabilities);
    expect(signal.UPGRADE_STATUS).toBe(fixture.upgrade_status);
    expect(signal.UPGRADE_CODE).toBe(fixture.upgrade_code);
    expect(signal.CLIENT_POLICY_PATH).toBe(fixture.policy_path);
  });

  it("keeps the fixture's limits", () => {
    expect({
      version_max_chars: signal.VERSION_MAX_CHARS,
      version_max_parts: signal.VERSION_MAX_PARTS,
      version_part_max_digits: signal.VERSION_PART_MAX_DIGITS,
      capability_max_chars: signal.CAPABILITY_MAX_CHARS,
      capabilities_max_count: signal.CAPABILITIES_MAX_COUNT,
      capabilities_header_max_chars: signal.CAPABILITIES_HEADER_MAX_CHARS,
    }).toEqual(fixture.limits);
  });

  it("holds every copy string that applies to web, byte for byte", () => {
    // Phone-only: per-store copy, and the offline copy behind the screen (web keeps none).
    const other = /_(ANDROID|IOS)$|^UPDATE_REQUIRED_(VIEW_OFFLINE|OFFLINE_BANNER|OFFLINE_BACK)$/;
    const web = Object.entries(fixture.copy).filter(([key]) => !other.test(key));
    expect(web.length).toBe(9);
    for (const [key, text] of web) expect((signal as Record<string, unknown>)[key], key).toBe(text);
  });

  it.each(fixture.parse_version)("parses version $input", ({ input, parts }) => {
    expect(signal.parseClientVersion(input)).toEqual(parts);
  });

  it("reads only strings as versions", () => {
    for (const raw of [null, undefined, 1, 1.4, ["1.0"], { v: 1 }]) expect(signal.parseClientVersion(raw)).toBeNull();
  });

  it.each(fixture.compare_versions)("compares $a with $b", ({ a, b, result }) => {
    const left = signal.parseClientVersion(a)!;
    const right = signal.parseClientVersion(b)!;
    expect(signal.compareClientVersions(left, right)).toBe(result);
    expect(signal.compareClientVersions(right, left)).toBe(result === 0 ? 0 : -result);
  });

  it.each(fixture.parse_capabilities)("parses capabilities $input", ({ input, result }) => {
    expect(signal.parseClientCapabilities(input)).toEqual(result);
  });

  it("bounds the capability header and count", () => {
    const max = fixture.limits.capabilities_header_max_chars;
    expect(signal.parseClientCapabilities(`a,${"b".repeat(max)}`)).toEqual([]);
    expect(signal.parseClientCapabilities(null)).toEqual([]);
    const many = Array.from({ length: 40 }, (_, i) => `c${i}`).join(",");
    expect(signal.parseClientCapabilities(many)).toHaveLength(fixture.limits.capabilities_max_count);
  });

  it.each(fixture.below_floor)("below floor: $kind $version", ({ kind, version, minimum_versions, result }) => {
    expect(signal.clientBelowFloor(kind, version, minimum_versions)).toBe(result);
  });

  it("never reads a floor from anything but a plain per-kind string", () => {
    for (const floors of [undefined, "9", 9, ["9"], true]) expect(signal.clientBelowFloor("web", "0.1.0", floors)).toBe(false);
    expect(signal.clientBelowFloor("constructor", "0.1.0", {})).toBe(false);
  });

  it.each(fixture.upgrade_required)("upgrade required: $status $body", ({ status, body, result }) => {
    expect(signal.isClientUpgradeRequired(status, body)).toBe(result);
  });

  it("names the vault key epoch refusal as the fixture does", () => {
    expect(signal.VAULT_KEY_EPOCH_STATUS).toBe(fixture.vault_key_epoch.status);
    expect(signal.VAULT_KEY_EPOCH_CODE).toBe(fixture.vault_key_epoch.code);
  });

  it.each(fixture.vault_key_epoch.cases)("vault key epoch mismatch: $status $body", ({ status, body, result }) => {
    expect(signal.isVaultKeyEpochMismatch(status, body)).toBe(result);
  });

  it.each(fixture.tno_mode.cases)("tno mode $value", ({ value, result }) => {
    expect(signal.tnoModeOf(value)).toBe(result);
  });

  it("knows exactly the fixture's modes", () => {
    for (const mode of fixture.tno_mode.known) expect(signal.tnoModeOf(mode)).toBe(mode);
    expect(signal.tnoModeOf(undefined)).toBe("update_required");
  });

  it("sends build constants only, and a version the server can read", () => {
    expect(signal.clientSignalHeaders()).toEqual({
      "X-Client": "web",
      "X-Client-Version": signal.CLIENT_VERSION,
      "X-Client-Capabilities": fixture.capabilities.join(","),
    });
    // Unstamped (no DM_APP_VERSION), the build reports package.json's version.
    if (!process.env.DM_APP_VERSION) expect(signal.CLIENT_VERSION).toBe(pkg.version);
    expect(signal.parseClientVersion(signal.CLIENT_VERSION)).not.toBeNull();
    expect(signal.parseClientCapabilities(signal.clientSignalHeaders()["X-Client-Capabilities"])).toEqual(fixture.capabilities);
  });

  // Keep LAST: a table added to the fixture later must be read by a test above, not skipped silently.
  it("consumes every fixture table", () => {
    const tables = Object.keys(parsed).filter((k) => k !== "version" && k !== "about");
    expect(tables.filter((k) => !consumed.has(k))).toEqual([]);
  });
});
