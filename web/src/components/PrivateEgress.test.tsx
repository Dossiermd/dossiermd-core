import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ShareLinkDialog } from "./ShareLinkDialog";
import { ReportShareDialog } from "./ReportShareDialog";
import { fetchUrl } from "@/test/fetchUrl";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { reachReportDelivery } from "@/test/reportReviewHarness";
vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
vi.mock("@/components/RecipientEmailField", () => ({ RecipientEmailField: ({ id, value, onChange }: { id: string; value: string; onChange: (s: string) => void }) => <input id={id} value={value} onChange={e => onChange(e.target.value)} /> }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const PRIVATE = "This item contains private information and cannot be shared.";
// Twins: Android ui/PrivateEgressTest.kt ↔ iOS PrivateEgressTests.swift.
describe("private source refusals", () => {
  it.each(["document", "collection", "report"].flatMap(kind => [409, 404].map(status => ({ kind, status }))))("retains the $kind draft through a parsed $status refusal", async ({ kind, status }) => {
    const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = fetchUrl(input).pathname;
      // The report dialog reviews first (a complete, empty preview).
      if (path.endsWith("/report-preview")) return new Response(JSON.stringify({ review_token: "receipt-1", review_expires_at: "2026-11-01T12:10:00Z", report: { member_name: "Person", generated_at: "2026-11-01T12:00:00Z", sections: ["records"], window_days: null, records: [], documents: [], hereditary: [] } }), { status: 200, headers: { "Content-Type": "application/json" } });
      if (init?.method === "POST") return new Response(JSON.stringify({ detail: status === 404 ? "feature not available" : { code: "private_source", message: "Server copy" } }), { status, headers: { "Content-Type": "application/json" } });
      if (path.endsWith("/members")) return new Response(JSON.stringify([{ id: "person", display_name: "Person", linked_unit_name: null }]), { status: 200, headers: { "Content-Type": "application/json" } });
      return new Response(JSON.stringify(path.endsWith("/me") ? {} : []), { status: 200 });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    // The dialogs read feature availability, so they mount inside a resolved flag provider.
    render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="family">{kind === "report"
      ? <ReportShareDialog familyId="family" presetSections={["records"]} member={{ id: "person", display_name: "Person" } as never} />
      : <ShareLinkDialog familyId="family" {...(kind === "document" ? { doc: { id: "doc", filename: "File", scan_status: "clean" } as never } : { collection: { id: "collection", name: "File" } as never, scanStatus: "clean" })} />}</ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: kind === "report" ? /Share with a doctor/ : "Share File" }));
    if (kind === "report") await reachReportDelivery(undefined, { delivery: "email" });
    const email = await screen.findByLabelText(/Email to recipient/);
    fireEvent.change(email, { target: { value: "doctor@example.com" } });
    const create = await screen.findByRole("button", { name: kind === "report" ? /Send protected link/ : /Create link/ });
    await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(create);
    // A report 404 reads as the fixed "This report is unavailable." (pinned too by
    // ReportShareDialog.test.tsx "profile errors"); document/collection keep the policy copy.
    const unavailable = kind === "report" ? "This report is unavailable." : "This action is no longer available for this family.";
    expect(await screen.findByText(status === 404 ? unavailable : PRIVATE)).toBeTruthy();
    expect((email as HTMLInputElement).value).toBe("doctor@example.com");
    expect(screen.queryByText("Link created.")).toBeNull();
    expect(screen.queryByRole("button", { name: /Copy link/ })).toBeNull();
    expect(fetch.mock.calls.filter(([input, init]) => init?.method === "POST" && !fetchUrl(input as never).pathname.endsWith("/report-preview"))).toHaveLength(1);
    qc.clear();
  });
  it.each([[404, "private_source"], [422, "private_source"], [409, "other_conflict"]] as const)("keeps %s/%s separate through the real API parser", async (status, code) => {
    const { api, ApiError } = await import("@/lib/api");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ detail: { code, message: "Check your selection: private_source" } }), { status, headers: { "Content-Type": "application/json" } }));
    const error = await api.createShareLink("family", "doc", { expires_in_days: 14 }).catch(e => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(status);
    expect(error.message).toBe("Check your selection: private_source");
  });
});
