import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { DocumentMeta } from "@/lib/types";
import { cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";
import { ReadingDocument } from "./ReadingDocument";

afterEach(cleanupFlagHarness);

describe("ReadingDocument", () => {
  it("names the document a reading came from and opens it", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "getDocument").mockResolvedValue(
      { id: "doc-1", filename: "scan-0031.pdf", display_name: "Clinic letter" } as DocumentMeta);
    renderFlagHarness(<ReadingDocument documentId="doc-1" />);
    const link = await screen.findByRole("link", { name: "From Clinic letter" });
    expect(link.getAttribute("href")).toBe("/documents/doc-1");
    expect(vi.mocked(api.getDocument).mock.calls[0].slice(0, 2)).toEqual(["family-a", "doc-1"]);
  });

  it("still opens the document when its name can't be read", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "getDocument").mockRejectedValue(new ApiError(503, "unavailable"));
    renderFlagHarness(<ReadingDocument documentId="doc-1" />);
    await waitFor(() => expect(api.getDocument).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "From a document" }).getAttribute("href")).toBe("/documents/doc-1");
  });

  it("goes when the document was deleted after the readings were loaded", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "getDocument").mockRejectedValue(new ApiError(404, "document not found"));
    renderFlagHarness(<ReadingDocument documentId="doc-1" />);
    await waitFor(() => expect(api.getDocument).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("link")).toBeNull());
  });

  it("shows and asks nothing when the documents domain is off", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: false });
    vi.spyOn(api, "getDocument");
    renderFlagHarness(<ReadingDocument documentId="doc-1" />);
    await act(async () => {});
    expect(api.getDocument).not.toHaveBeenCalled();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
