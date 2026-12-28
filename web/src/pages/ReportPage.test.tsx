// Public report recipients get an explicit, deadline-gated retry for a busy lane.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { dropCapability, landReady } from "@/test/capability";
import { sealedReport } from "@/test/sealedReport";
import { ReportPage } from "./ReportPage";

vi.mock("@/components/ReportView", () => ({
  ReportView: ({ report }: { report: { member_name: string } }) => <p>REPORT BODY {report.member_name}</p>,
}));

const REPORT = { member_name: "Jane Doe", generated_at: "2026-11-01T12:00:00Z", expires_at: "2026-11-08T12:00:00Z", sections: [] };

function respond(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

const BUSY = () => respond(503, { detail: { code: "kdf_busy", message: "Security checks are busy. Try again in 1 second." } }, { "Retry-After": "1" });

async function mount(path: string, meta: () => Response, read: (proof: string | null) => Response) {
  const calls = { meta: 0, read: [] as Array<string | null> };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = fetchUrl(input).pathname;
    const headers = new Headers(init?.headers);
    // A public read never carries a session.
    expect(headers.get("Authorization")).toBeNull();
    if (url.endsWith("/capabilities/report/meta")) {
      calls.meta += 1;
      return meta();
    }
    if (url.endsWith("/capabilities/report/sealed")) {
      const proof = headers.get("X-Share-Auth");
      calls.read.push(proof);
      return read(proof);
    }
    return new Promise<Response>(() => {});
  });
  const { cleanPath } = await landReady(path);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[cleanPath]}>
        <Routes>
          <Route path="/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

afterEach(() => {
  cleanup();
  dropCapability();
  vi.restoreAllMocks();
});

describe("public report admission retries", () => {
  it("protectedReportRetriesSamePasswordAfterAdmissionDeadline", async () => {
    const sealed = await sealedReport(REPORT, "ABCD-EFGH-JKMN");
    let reads = 0;
    const calls = await mount(
      sealed.path,
      () => respond(200, sealed.meta),
      () => (++reads === 1 ? BUSY() : sealed.response()),
    );
    fireEvent.change(await screen.findByLabelText(/password/i), { target: { value: "ABCD-EFGH-JKMN" } });
    fireEvent.submit(screen.getByLabelText(/password/i).closest("form")!);
    expect(await screen.findByText("This is busy. Try again in 1 second.", undefined, { timeout: 30_000 })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 3000 });
    expect(calls.read).toEqual([sealed.auth]); // expiry alone never calls
    const retry = screen.getByRole("button", { name: "Try again" });
    fireEvent.click(retry);
    fireEvent.click(retry);
    expect(await screen.findByText("REPORT BODY Jane Doe", undefined, { timeout: 30_000 })).toBeTruthy();
    expect(calls.read).toEqual([sealed.auth, sealed.auth]);
  }, 60_000);

  it("metadataBusyHasAnExplicitDeadlineRetry", async () => {
    const sealed = await sealedReport(REPORT);
    let metas = 0;
    const calls = await mount(
      sealed.path,
      () => (++metas === 1 ? BUSY() : respond(200, sealed.meta)),
      sealed.response,
    );
    expect(await screen.findByText("This is busy. Try again in 1 second.")).toBeTruthy();
    await waitFor(() => expect((screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement).disabled).toBe(false), { timeout: 3000 });
    expect(calls.meta).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("REPORT BODY Jane Doe")).toBeTruthy();
    expect(calls.meta).toBe(2);
  });

  it("an unknown 503 keeps the generic error and offers no busy wait", async () => {
    const sealed = await sealedReport(REPORT);
    const calls = await mount(
      sealed.path,
      () => respond(200, sealed.meta),
      () => respond(503, { detail: { code: "something_else", message: "No." } }),
    );
    expect(await screen.findByText("Couldn't load this report")).toBeTruthy();
    expect(calls.read).toHaveLength(1);
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
    expect(screen.queryByText(/This is busy/)).toBeNull();
  });
});
