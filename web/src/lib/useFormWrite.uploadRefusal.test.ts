import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { foregroundRetry } from "@/lib/foregroundAdmission";
import { isDefiniteUploadRefusal } from "@/lib/useFormWrite";

/** DossierMD's own JSON 503 the way api.ts builds it: the foreground retry is set from the code. */
function serverRefusal(status: number, code: string, isApiResponse = true): ApiError {
  const error = new ApiError(status, "refused", { code, message: "refused" }, isApiResponse);
  if (isApiResponse) error.foregroundRetry = foregroundRetry(status, code, "5", null, 0);
  return error;
}

describe("isDefiniteUploadRefusal", () => {
  it("names the parser lane's own 503s: the server answers them before it stores anything", () => {
    expect(isDefiniteUploadRefusal(serverRefusal(503, "parser_unavailable"))).toBe(true);
    expect(isDefiniteUploadRefusal(serverRefusal(503, "parser_busy"))).toBe(true);
  });

  it("keeps every other definite refusal", () => {
    expect(isDefiniteUploadRefusal(new ApiError(413, "too big", undefined, true))).toBe(true);
  });

  it("never names another 503, a proxy's page or a lost answer", () => {
    expect(isDefiniteUploadRefusal(serverRefusal(503, "kms_busy"))).toBe(false);
    expect(isDefiniteUploadRefusal(serverRefusal(503, "parser_unavailable", false))).toBe(false);
    expect(isDefiniteUploadRefusal(new ApiError(503, "Service Unavailable", undefined, false))).toBe(false);
    expect(isDefiniteUploadRefusal(new Error("lost"))).toBe(false);
  });
});
