/** A sealed schedule's key is bound to that schedule's own id (ADR-0061): never a
 *  placeholder id, and a failed bind hands back no password. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const DK = new Uint8Array(32).fill(7);
const calls = vi.hoisted(() => ({ updateReportSchedule: vi.fn() as ReturnType<typeof vi.fn> }));
vi.mock("./api", () => ({ api: calls }));
vi.mock("./vaultCustody", async () => {
  const seal = await import("./outwardSeal");
  return {
    hasVaultBundle: () => true,
    unwrapToFamilyVault: vi.fn(),
    wrapUnderUnlockedFamilyKey: (_f: string, slot: number, secret: Uint8Array, aad: Uint8Array) =>
      seal.wrapUnderFamilyKey({ dk: DK, slot, secret, aad }),
    unwrapUnderUnlockedFamilyKey: async (_f: string, value: Uint8Array, aad: Uint8Array) => {
      try {
        return (await seal.unwrapUnderFamilyKey({ dk: DK, value, aad })).secret;
      } catch {
        return null;
      }
    },
  };
});

import { newScheduleKeys, resealSchedule } from "./outwardFlows";
import { OutwardSealError, scheduleKeyAad, unwrapUnderFamilyKey } from "./outwardSeal";
import { b64uDecode } from "./tnoCrypto";

const FAMILY = "f0f0f0f0-f0f0-4f0f-8f0f-f0f0f0f0f0f0";
const A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

beforeEach(() => {
  calls.updateReportSchedule = vi.fn();
});

describe("sealed schedule keys", () => {
  it("opens only under the schedule it was wrapped for", async () => {
    const { sealedKeys } = await newScheduleKeys(FAMILY, A);
    const wrapped = b64uDecode(sealedKeys.wrapped_schedule_key);
    expect(wrapped.length).toBe(61);
    await expect(unwrapUnderFamilyKey({ dk: DK, value: wrapped, aad: scheduleKeyAad(FAMILY, A) })).resolves.toBeTruthy();
    await expect(unwrapUnderFamilyKey({ dk: DK, value: wrapped, aad: scheduleKeyAad(FAMILY, B) })).rejects.toBeInstanceOf(
      OutwardSealError,
    );
  }, 30_000);

  it("binds the new password to the schedule's own id and sends no password", async () => {
    calls.updateReportSchedule.mockResolvedValue({});
    const password = await resealSchedule(FAMILY, A);
    const [family, schedule, body] = calls.updateReportSchedule.mock.calls[0];
    expect([family, schedule]).toEqual([FAMILY, A]);
    expect(Object.keys(body)).toEqual(["sealed_keys"]);
    const wrapped = b64uDecode(body.sealed_keys.wrapped_schedule_key);
    await expect(unwrapUnderFamilyKey({ dk: DK, value: wrapped, aad: scheduleKeyAad(FAMILY, A) })).resolves.toBeTruthy();
    expect(JSON.stringify(calls.updateReportSchedule.mock.calls)).not.toContain(password);
  }, 30_000);

  it("hands back no password when the bind fails or its outcome is unknown", async () => {
    // A fresh mock: vitest reports a throw from a hoisted mock's implementation as a failure.
    const lost = vi.fn(async () => {
      throw new Error("lost answer");
    });
    calls.updateReportSchedule = lost;
    let shown: string | null = null;
    let failed: unknown = null;
    try {
      shown = await resealSchedule(FAMILY, A);
    } catch (err) {
      failed = err;
    }
    expect(failed).toBeInstanceOf(Error);
    expect(shown).toBeNull();
    expect(lost).toHaveBeenCalledTimes(1);
  }, 30_000);
});
