import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { acknowledgeBody, afterAcknowledge, canFinish, recoveryStepFrom, type RecoveryPhase } from "./twoFactorRecovery";

// TWIN vectors: Android ui/TwoFactorRecoveryTest.kt ↔ iOS TwoFactorRecoveryTests.swift.
const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/auth_messages_v1.json"), "utf8")) as {
  twoFactorRecoveryCases: {
    canFinish: { generation: string | null; saved: boolean; phase: RecoveryPhase; canFinish: boolean }[];
    afterAcknowledge: { status: number; phase: RecoveryPhase; keepsCodes: boolean }[];
  };
};

describe("two-factor recovery step", () => {
  it.each(fixture.twoFactorRecoveryCases.canFinish)("finish for %o", (row) => {
    const step = { ...recoveryStepFrom(["a"], row.generation), saved: row.saved, phase: row.phase };
    expect(canFinish(step)).toBe(row.canFinish);
    expect(acknowledgeBody(step)).toEqual(row.canFinish ? { recovery_generation: row.generation, saved: true } : null);
  });

  it.each(fixture.twoFactorRecoveryCases.afterAcknowledge)("acknowledgement answer %o", (row) => {
    const step = { ...recoveryStepFrom(["a", "b"], "g2"), saved: true };
    const next = afterAcknowledge(step, row.status);
    expect(next.phase).toBe(row.phase);
    expect(next.codes.length > 0).toBe(row.keepsCodes);
    expect(next.generation).toBe("g2");
  });

  it("starts unchecked, never invents a generation, and copies the codes", () => {
    const codes = ["one"];
    const step = recoveryStepFrom(codes, undefined);
    codes.push("two");
    expect(step).toEqual({ codes: ["one"], generation: null, saved: false, phase: "show" });
  });
});
