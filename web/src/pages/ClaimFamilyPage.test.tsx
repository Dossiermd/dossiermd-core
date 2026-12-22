import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { PasswordProofRefusal, RECOVERY_PHRASE_MISMATCH } from "@/lib/opaqueAccount";
import { CLAIM_LINK_INVALID, CLAIM_REPLACE_REFUSED, claimError } from "./ClaimFamilyPage";

const refused = (status: number, code: string, message = "server text") =>
  new ApiError(status, message, { code, message }, true);

describe("claimError", () => {
  it("maps each claim refusal by its code, never the server's text", () => {
    expect(claimError(refused(400, "family_claim_invalid"))).toBe(CLAIM_LINK_INVALID);
    expect(claimError(refused(409, "family_claim_replace_refused"))).toBe(CLAIM_REPLACE_REFUSED);
    expect(claimError(refused(400, "family_claim_proof_invalid"))).toBe("That recovery phrase doesn't match this family.");
  });

  it("shows a refusal made on this device as it is", () => {
    expect(claimError(new Error(RECOVERY_PHRASE_MISMATCH))).toBe(RECOVERY_PHRASE_MISMATCH);
    expect(claimError(new PasswordProofRefusal("Nothing was sent."))).toBe("Nothing was sent.");
  });

  it("reads a coded re-auth refusal by its code, even when its text mentions the password", () => {
    const coded = refused(400, "passkey_too_new", "Use your password for now; this passkey is too new.");
    expect(claimError(coded)).not.toBe("That password didn't match.");
  });

  it("says a wrong password plainly", () => {
    expect(claimError(new ApiError(400, "current password is incorrect", "current password is incorrect", true))).toBe("That password didn't match.");
  });
});
