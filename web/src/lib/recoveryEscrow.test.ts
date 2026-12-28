import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  holdBanner,
  keysReleasedNotice,
  pendingReleaseAt,
  RECOVERY_DEVICE_SEED_BYTES,
  RECOVERY_ESCROW_COPY,
  RECOVERY_ESCROW_HOLD_HOURS,
  RECOVERY_GRANT_MINUTES,
  recoveryEscrowOffered,
  recoveryEscrowPhase,
  recoveryEscrowRefusal,
  remainingSeconds,
  timeRemainingLabel,
} from "./recoveryEscrow";
import { unsealRecoveryGrant, unsealTier1FromRecoveryRelease, b64uDecode, b64uEncode } from "./tnoCrypto";

interface Fixture {
  version: number;
  constants: { hold_hours: number; grant_minutes: number; device_seed_bytes: number };
  copy: Record<string, string | string[]>;
  time_remaining: { seconds: number; label: string }[];
  phase: { release_at: number; now_ms: number; phase: string; remaining_seconds: number }[];
  refusals: { status: number; detail: unknown; copy: string | null; outcome: string | null }[];
  pending_release_at: { detail: unknown; release_at: number | null }[];
  start_offered: { server_enabled: boolean; families: { recovery_escrow?: boolean }[]; offered: boolean }[];
  released_notice: { date: string; family: string; active: boolean; can_change: boolean; change_off: boolean; text: string }[];
  banner: { kind: string | null; release: string | null; text: string | null; button: string | null }[];
  grant_unseal: { device_seed: string; user_id: string; hold_id: string; grant: string; sealed_grant: string }[];
  bundle_unseal: {
    device_seed: string; family_id: string; hold_id: string; sealed_bundle: string;
    dk_standard: string; priv_vault_seed: string;
  }[];
}

const raw = JSON.parse(
  readFileSync(resolve(process.cwd(), "../tests/fixtures/recovery_escrow_v1.json"), "utf8"),
) as Fixture & Record<string, unknown>;

// Every table must be read: a key added to the fixture and never consumed fails here.
const consumed = new Set<string>(["version", "about"]);
const fixture = new Proxy(raw, {
  get(target, key: string) {
    consumed.add(key);
    return target[key];
  },
}) as Fixture;

describe("recoveryEscrow (fixture recovery_escrow_v1)", () => {
  it("is version 1 with the server's constants", () => {
    expect(fixture.version).toBe(1);
    expect(fixture.constants).toEqual({
      hold_hours: RECOVERY_ESCROW_HOLD_HOURS,
      grant_minutes: RECOVERY_GRANT_MINUTES,
      device_seed_bytes: RECOVERY_DEVICE_SEED_BYTES,
    });
  });

  it("holds every string byte-identical", () => {
    expect(RECOVERY_ESCROW_COPY).toEqual(fixture.copy);
  });

  it("labels the time left", () => {
    for (const row of fixture.time_remaining) {
      expect(timeRemainingLabel(row.seconds), String(row.seconds)).toBe(row.label);
    }
  });

  it("classifies waiting and ready", () => {
    for (const row of fixture.phase) {
      expect(recoveryEscrowPhase(row.release_at, row.now_ms)).toBe(row.phase);
      expect(remainingSeconds(row.release_at, row.now_ms)).toBe(row.remaining_seconds);
    }
  });

  it("maps refusals by status and detail.code only", () => {
    for (const row of fixture.refusals) {
      const got = recoveryEscrowRefusal(row.status, row.detail);
      if (row.copy === null) {
        expect(got, JSON.stringify(row)).toBeNull();
      } else {
        expect(got, JSON.stringify(row)).toEqual({
          copy: row.copy,
          message: RECOVERY_ESCROW_COPY[row.copy as keyof typeof RECOVERY_ESCROW_COPY],
          outcome: row.outcome,
        });
      }
    }
  });

  it("reads a pending release time", () => {
    for (const row of fixture.pending_release_at) expect(pendingReleaseAt(row.detail)).toBe(row.release_at);
  });

  it("offers the recovery only when the server and a family allow it", () => {
    for (const row of fixture.start_offered) {
      expect(recoveryEscrowOffered(row.server_enabled, row.families)).toBe(row.offered);
    }
  });

  it("builds the signed-in banner", () => {
    for (const row of fixture.banner) {
      const got = holdBanner(row.kind, row.release);
      expect(got, JSON.stringify(row)).toEqual(row.text === null ? null : { text: row.text, button: row.button });
    }
  });

  it("tells the owner of released keys", () => {
    for (const row of fixture.released_notice) {
      expect(keysReleasedNotice(row.date, row.family, row.active, row.can_change, row.change_off)).toBe(row.text);
    }
  });

  it("opens a grant the server sealed", async () => {
    for (const row of fixture.grant_unseal) {
      const grant = await unsealRecoveryGrant({
        clientRecKeypair: b64uDecode(row.device_seed),
        userId: row.user_id,
        holdId: row.hold_id,
        sealedGrant: b64uDecode(row.sealed_grant),
      });
      expect(grant).toBe(row.grant);
    }
  });

  it("opens a released family bundle", async () => {
    for (const row of fixture.bundle_unseal) {
      const out = await unsealTier1FromRecoveryRelease({
        clientRecKeypair: b64uDecode(row.device_seed),
        familyId: row.family_id,
        holdId: row.hold_id,
        sealedBundle: b64uDecode(row.sealed_bundle),
      });
      expect(b64uEncode(out.dkStandard)).toBe(row.dk_standard);
      expect(b64uEncode(out.privVaultSeed)).toBe(row.priv_vault_seed);
    }
  });

  it("consumes every table", () => {
    expect(Object.keys(raw).filter((k) => !consumed.has(k))).toEqual([]);
  });
});
