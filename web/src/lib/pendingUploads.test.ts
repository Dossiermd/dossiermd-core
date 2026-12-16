import { afterEach, describe, expect, it, vi } from "vitest";
import { PENDING_UPLOAD_MAX_BYTES, blobFor, clear, evict, put, urlFor } from "./pendingUploads";

const MB = 1024 * 1024;
const blobOf = (mb: number) => new Blob([new Uint8Array(mb * MB)]);

afterEach(() => {
  clear();
  vi.restoreAllMocks();
});

describe("pendingUploads", () => {
  it("round-trips and evicts", () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:a");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    expect(put("a", blobOf(1))).toBe(true);
    expect(urlFor("a")).toBe("blob:a");
    evict("a");
    expect(urlFor("a")).toBeNull();
    expect(revoke).toHaveBeenCalledWith("blob:a");
  });
  it("hands back the stored Blob itself, so a preview never fetches a blob: URL", () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:b");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const file = blobOf(1);
    put("b", file);
    expect(blobFor("b")).toBe(file);
    evict("b");
    expect(blobFor("b")).toBeNull();
  });
  it("refuses an entry over the per-file cap", () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:big");
    expect(PENDING_UPLOAD_MAX_BYTES).toBe(25 * MB);
    expect(put("big", blobOf(26))).toBe(false);
    expect(urlFor("big")).toBeNull();
  });
  it("evicts the oldest past the total cap", () => {
    let n = 0;
    vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:${n++}`);
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    for (let i = 0; i < 5; i++) put(`f${i}`, blobOf(24));
    expect(urlFor("f0")).toBeNull();
    expect(urlFor("f1")).not.toBeNull();
    expect(urlFor("f4")).not.toBeNull();
  });
  it("clear empties the cache and revokes URLs", () => {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    put("x", blobOf(1));
    clear();
    expect(urlFor("x")).toBeNull();
    expect(revoke).toHaveBeenCalledWith("blob:x");
  });
});
