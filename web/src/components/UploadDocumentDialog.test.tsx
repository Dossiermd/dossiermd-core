import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Member } from "@/lib/types";
import { keepsLocalCopy, UploadDocumentDialog } from "./UploadDocumentDialog";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/lib/useKeepPrivateDefault", () => ({ useKeepPrivateDefault: () => ({ defaultPrivate: false, privacyReady: true }) }));
vi.mock("@/lib/useUploadLimits", () => ({ useUploadLimits: () => undefined }));

afterEach(cleanup);

const file = (name: string, type = "application/pdf") => new File(["x"], name, { type });

describe("keepsLocalCopy", () => {
  it("caches a single plain file the server stored under the same name", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "results.pdf" }, false)).toBe(true);
  });

  it("does not cache a zip", () => {
    expect(keepsLocalCopy(file("scans.zip", "application/zip"), { filename: "scans.zip" }, false)).toBe(false);
    expect(keepsLocalCopy(file("SCANS.ZIP", ""), { filename: "SCANS.ZIP" }, false)).toBe(false);
    // A zip content type under another name: the same vector as Android FileScanGateTest and
    // iOS FileScanGateTests (the three keepsLocalCopy halves stay behaviourally identical).
    expect(keepsLocalCopy(file("bundle", "application/zip"), { filename: "bundle" }, false)).toBe(false);
  });

  it("does not cache a password-protected upload", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "results.pdf" }, true)).toBe(false);
  });

  it("does not cache when the stored document is a different file", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "other.pdf" }, false)).toBe(false);
  });
});

it("chooses the signed-in person even when the people load after the dialog is mounted", () => {
  const people = [{ id: "m1", display_name: "Sam", is_self: true }, { id: "m2", display_name: "Jamie", is_self: false }] as Member[];
  const client = new QueryClient();
  const dialog = (members: Member[], open: boolean) => (
    <QueryClientProvider client={client}>
      <UploadDocumentDialog familyId="f1" members={members} open={open} onOpenChange={() => {}} />
    </QueryClientProvider>
  );
  const view = render(dialog([], false));
  view.rerender(dialog(people, true));
  expect(screen.getByLabelText("Person")).toHaveProperty("value", "m1");
});
