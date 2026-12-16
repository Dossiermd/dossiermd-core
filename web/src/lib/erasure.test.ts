import { describe, expect, it } from "vitest";
import { erasureDone } from "./erasure";

describe("erasureDone", () => {
  it("finishes only a completed request", () => {
    expect(erasureDone("completed")).toBe(true);
  });

  it.each(["accepted", "running", "retrying", "stuck", "unknown"])(
    "keeps a %s request pending",
    (status) => {
      expect(erasureDone(status)).toBe(false);
    },
  );
});
