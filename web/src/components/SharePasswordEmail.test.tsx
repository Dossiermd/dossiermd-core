import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ShareLinkDialog } from "./ShareLinkDialog";
import { ReportShareDialog } from "./ReportShareDialog";
import { IntakeLinkDialog } from "./IntakeLinkDialog";
import { api } from "@/lib/api";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { FINAL_ACTION, reachReportDelivery, stubReportPreview } from "@/test/reportReviewHarness";

vi.mock("@/components/RecipientEmailField", () => ({
  RecipientEmailField: ({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) =>
    <input id={id} value={value} onChange={(e) => onChange(e.target.value)} />,
}));

const copy = "The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call.";
const member = { id: "person", display_name: "Example person" } as never;
const result = { id: "link", url: "https://example.com/s/token", password: "example-pass", password_protected: true, emailed: true };

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it.each(["document", "collection", "report", "intake"])("%s explains that an emailed password must be sent separately", async (kind) => {
  vi.spyOn(api, "listShareLinks").mockResolvedValue([]);
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue([]);
  vi.spyOn(api, "listReportLinks").mockResolvedValue([]);
  vi.spyOn(api, "listMembers").mockResolvedValue([member]);
  vi.spyOn(api, "listIntakeLinks").mockResolvedValue([]);
  vi.spyOn(api, "listRecords").mockResolvedValue([]);
  vi.spyOn(api, "createShareLink").mockResolvedValue(result as never);
  vi.spyOn(api, "createCollectionShareLink").mockResolvedValue(result as never);
  vi.spyOn(api, "createReportLink").mockResolvedValue(result as never);
  vi.spyOn(api, "createIntakeLink").mockResolvedValue(result as never);
  const component = kind === "document" ? <ShareLinkDialog familyId="family" doc={{ id: "doc", filename: "Example file", scan_status: "clean" } as never} />
    : kind === "collection" ? <ShareLinkDialog familyId="family" collection={{ id: "collection", name: "Example study" } as never} scanStatus="clean" />
    : kind === "report" ? <ReportShareDialog familyId="family" member={member} presetSections={["profile"]} trigger={<button>Open share</button>} />
    : <IntakeLinkDialog familyId="family" member={member} trigger={<button>Open share</button>} />;
  // The dialogs read feature availability, so they mount inside a resolved flag provider.
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ResolvedFlagFixture familyId="family">{component}</ResolvedFlagFixture>
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button"));
  if (kind === "report") { stubReportPreview(); await reachReportDelivery(undefined, { delivery: "email" }); }
  fireEvent.change(screen.getByLabelText(/Email to recipient/), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: kind === "report" ? FINAL_ACTION.email : "Create link" }));
  expect(await screen.findByText(copy)).toBeTruthy();
  expect(screen.getByText("example-pass")).toBeTruthy();
});

// A busy security-check lane keeps the form, shows the exact wait, disables the
// action until the deadline and never resubmits by itself; one explicit tap makes one mint.
it.each(["document", "collection", "report", "intake"])("%s mint busy waits for an explicit retry", async (kind) => {
  const { ApiError } = await import("@/lib/api");
  const { foregroundRetry } = await import("@/lib/foregroundAdmission");
  vi.spyOn(api, "listShareLinks").mockResolvedValue([]);
  vi.spyOn(api, "listCollectionShareLinks").mockResolvedValue([]);
  vi.spyOn(api, "listReportLinks").mockResolvedValue([]);
  vi.spyOn(api, "listMembers").mockResolvedValue([member]);
  vi.spyOn(api, "listIntakeLinks").mockResolvedValue([]);
  vi.spyOn(api, "listRecords").mockResolvedValue([]);
  let calls = 0;
  const mint = async () => {
    calls += 1;
    if (calls === 1) {
      const busy = new ApiError(503, "Security checks are busy. Try again in 1 second.", { code: "kdf_busy", message: "Busy." }, true);
      busy.foregroundRetry = foregroundRetry(503, "kdf_busy", "1", null, Date.now() / 1000);
      throw busy;
    }
    return result as never;
  };
  for (const method of ["createShareLink", "createCollectionShareLink", "createReportLink", "createIntakeLink"] as const) {
    vi.spyOn(api, method).mockImplementation(mint as never);
  }
  const component = kind === "document" ? <ShareLinkDialog familyId="family" doc={{ id: "doc", filename: "Example file", scan_status: "clean" } as never} />
    : kind === "collection" ? <ShareLinkDialog familyId="family" collection={{ id: "collection", name: "Example study" } as never} scanStatus="clean" />
    : kind === "report" ? <ReportShareDialog familyId="family" member={member} presetSections={["profile"]} trigger={<button>Open share</button>} />
    : <IntakeLinkDialog familyId="family" member={member} trigger={<button>Open share</button>} />;
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ResolvedFlagFixture familyId="family">{component}</ResolvedFlagFixture>
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button"));
  if (kind === "report") { stubReportPreview(); await reachReportDelivery(); }
  fireEvent.click(screen.getByRole("button", { name: kind === "report" ? FINAL_ACTION.link : "Create link" }));
  expect(await screen.findByText("This is busy. Try again in 1 second.")).toBeTruthy();
  expect(calls).toBe(1);
  await waitFor(() => expect((screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 3000 });
  expect(calls).toBe(1); // the deadline alone never resubmits
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("example-pass")).toBeTruthy();
  expect(calls).toBe(2);
});
