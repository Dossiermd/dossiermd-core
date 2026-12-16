import { describe, expect, it } from "vitest";
import { UNCONFIRMED_WRITE_MESSAGE, outcomeUnknown } from "@/lib/writeOutcome";

// A write that commits BEFORE it answers (password change, phrase reissue, voice apply) must not
// report a lost answer as a failure: "could not" sends people to retry something that happened.
describe("outcomeUnknown", () => {
  it("is unknown without an answer or on a 5xx, known on a 4xx refusal", () => {
    expect(outcomeUnknown(new Error("network"))).toBe(true);
    expect(outcomeUnknown({ status: 503 })).toBe(true);
    expect(outcomeUnknown({ status: 422 })).toBe(false);
    expect(outcomeUnknown({ status: 404 })).toBe(false);
  });
});

describe("UNCONFIRMED_WRITE_MESSAGE", () => {
  it("is byte-identical to Android ui/FormWriteState.kt and iOS MainViewModel.unconfirmedWriteMessage", () => {
    expect(UNCONFIRMED_WRITE_MESSAGE).toBe(
      "DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again.",
    );
  });
});
