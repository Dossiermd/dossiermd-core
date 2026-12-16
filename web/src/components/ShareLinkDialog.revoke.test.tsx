import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ShareLinkDialog } from "./ShareLinkDialog";
import { api } from "@/lib/api";
import type { ShareLink } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const link = (id: string, created: string, can_revoke?: boolean) => ({
  id, url: null, token: null, password: null, password_protected: false, emailed: false,
  expires_at: "2099-01-01T00:00:00Z", created_at: created, last_accessed_at: null, access_count: 0,
  ...(can_revoke === undefined ? {} : { can_revoke }),
}) as unknown as ShareLink;

// A member revokes only their own links; the server's per-caller can_revoke decides,
// and an older server's row (no field — it still let any member revoke) keeps Revoke.
it.each(["document", "collection"])("the %s share dialog offers Revoke only where the server allows it", async (kind) => {
  const links = [
    link("theirs", "2026-11-01T00:00:00Z", false),
    link("mine", "2026-11-02T00:00:00Z", true),
    link("older", "2026-11-03T00:00:00Z"),
  ];
  vi.spyOn(api, "listShareLinks").mockResolvedValue(links);
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue(links);
  const revoke = vi.spyOn(api, "revokeShareLink").mockResolvedValue(undefined as never);
  const component = kind === "document"
    ? <ShareLinkDialog familyId="family" doc={{ id: "doc", filename: "Example file", scan_status: "clean" } as never} />
    : <ShareLinkDialog familyId="family" collection={{ id: "collection", name: "Example study" } as never} scanStatus="clean" />;
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ResolvedFlagFixture familyId="family" role="member">{component}</ResolvedFlagFixture>
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByText(/For security, a link's URL/)).toBeTruthy();
  const buttons = screen.getAllByRole("button", { name: "Revoke link" });
  expect(buttons).toHaveLength(2);
  expect(revoke).not.toHaveBeenCalled();
});
