import { describe, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { ApiError, NetworkError } from "./api";
import { VAULT_KEYS_CHANGED, isVaultKeyEpochMismatch } from "./clientSignal";
import { readFailureMessage } from "./readState";
import { readDidNotComeBack, isRetryableStatus, readFailure, sanitizeRequestId } from "./readFailure";

const id = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
describe("sanitized read failure (native ReadFailure twins)", () => {
  it("accepts only a canonical server UUID4", () => {
    expect(sanitizeRequestId(id)).toBe(id);
    for (const bad of [undefined, null, 7, "", "patient-name", id.toUpperCase(), `${id},${id}`,
      `${id}\nAuthorization: secret`, `${id}\n`, "a".repeat(4096),
      "c2959ed8-d071-15dd-970b-ad3570aeeae6", "c2959ed8-d071-45dd-770b-ad3570aeeae6"]) {
      expect(sanitizeRequestId(bad)).toBeUndefined();
    }
  });
  it.each([
    [500, true, "server"], [503, true, "server"], [401, true, "denied"],
    [403, true, "denied"], [404, true, "removed"], [410, true, "removed"],
    [422, true, "unavailable"], [403, false, "connection"], [502, false, "connection"],
  ] as const)("classifies status %s with API provenance %s", (status, api, kind) => {
    const result = readFailure(new ApiError(status, "PRIVATE NOTE", undefined, api, id));
    expect(result).toEqual(api ? { kind, requestId: id } : { kind });
    expect(JSON.stringify(result)).not.toContain("PRIVATE");
  });
  it("tells changed family keys apart from any other 428", () => {
    for (const code of ["vault_key_epoch_mismatch", "vault_locked", "recent_auth_required"]) {
      const detail = { code };
      const kind = readFailure(new ApiError(428, "PRIVATE", detail, true)).kind;
      expect(kind === "keysChanged").toBe(isVaultKeyEpochMismatch(428, { detail }));
    }
    expect(readFailureMessage({ kind: "keysChanged" })).toBe(VAULT_KEYS_CHANGED);
  });
  it("keeps old-server and unrecognized failures safe", () => {
    expect(readFailure(new ApiError(503, "PRIVATE", undefined, true))).toEqual({ kind: "server" });
    expect(readFailure(new ApiError(500, "PRIVATE", undefined, true, "bad"))).toEqual({ kind: "server" });
    expect(readFailure(new NetworkError())).toEqual({ kind: "connection" });
    for (const unknown of [null, undefined, "PRIVATE", new Error("PRIVATE"), {}, { status: "500" }]) {
      expect(readFailure(unknown)).toEqual({ kind: "unavailable" });
    }
  });
});

// The module already served record explanations before; removing its API import
// must preserve those callers' existing retry/refusal decisions.
describe("existing read retry helpers", () => {
  it("keeps retryable API answers and network failures separate from unknown errors", () => {
    for (const status of [408, 429, 500, 503]) {
      expect(isRetryableStatus(status)).toBe(true);
      expect(readDidNotComeBack(new ApiError(status, "PRIVATE"))).toBe(true);
    }
    for (const status of [401, 403, 404, 410, 422]) {
      expect(readDidNotComeBack(new ApiError(status, "PRIVATE"))).toBe(false);
    }
    expect(readDidNotComeBack(new NetworkError())).toBe(true);
    expect(readDidNotComeBack(new Error("PRIVATE"))).toBe(false);
    expect(readDidNotComeBack({ status: 503 })).toBe(false);
  });
});
