import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { reauthPasskeyProof, ReauthPasskeyRefusal } from "@/lib/useReauthPasskey";
import { outcomeUnknown } from "@/lib/writeOutcome";
import { reauthErrorMessage } from "./ReauthFields";

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, stepUpPasskeyBegin: vi.fn() } };
});

type Case = { status: number; detail: unknown; copy: string | null };
const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/auth_messages_v1.json"), "utf8")) as { reauthFactorCases: Case[] };
const coded = (code: string) => fixture.reauthFactorCases.find((c) => (c.detail as { code?: string } | null)?.code === code)!;

// Coded refusals are mapped by `detail.code` BEFORE the password word match, as
// Android/iOS reauthRefusalMessage do. `passkey_too_new`'s server text mentions the password.
describe("reauthErrorMessage", () => {
  it.each(["passkey_too_new", "reauth_required"])("maps %s by its code, not as a wrong password", (code) => {
    const vector = coded(code);
    const err = new ApiError(vector.status, "Use your password or an older passkey.", vector.detail, true);
    expect(reauthErrorMessage(err)).toBe(vector.copy);
  });

  it("reads a plain-string detail by its words", () => {
    expect(reauthErrorMessage(new ApiError(400, "Current password is incorrect", "Current password is incorrect", true))).toBe("That password didn't match.");
  });

  it("leaves an unknown structured detail to the caller", () => {
    expect(reauthErrorMessage(new ApiError(400, "password thing", { code: "something_else", message: "password thing" }, true))).toBeNull();
  });
});

// A ceremony that could not begin sent nothing — a definite refusal, not "unconfirmed".
describe("reauthPasskeyProof", () => {
  it("turns a begin failure into a nothing-sent refusal", async () => {
    vi.mocked(api.stepUpPasskeyBegin).mockRejectedValue(new ApiError(503, "busy", undefined, true));
    const err = await reauthPasskeyProof("f1").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ReauthPasskeyRefusal);
    expect(outcomeUnknown(err)).toBe(false);
    expect(reauthErrorMessage(err)).toBe("Could not confirm it's you. Try again.");
  });
});
