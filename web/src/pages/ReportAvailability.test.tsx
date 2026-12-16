// Withdrawn/recovering reports never leave a stale report body on screen.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { dropCapability, landReady } from "@/test/capability";
import { api, ApiError } from "@/lib/api";
import {
  LINK_UNAVAILABLE_MESSAGE,
  REPORT_UNAVAILABLE_MESSAGE,
  RESTORE_GATE_BUSY_MESSAGE,
} from "@/lib/reportAvailability";
import { ReportPage } from "./ReportPage";
import { ReportPrintPage } from "./ReportPrintPage";
import { ReportsPage } from "./ReportsPage";

vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "family" } }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user" } }) }));
vi.mock("@/components/MemberChip", () => ({ MemberChip: () => null }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("@/components/ReportView", () => ({
  ReportView: ({ report }: { report: { member_name: string } }) => <p>REPORT BODY {report.member_name}</p>,
}));

const REPORT = { member_name: "Jane Doe", generated_at: "2026-11-01T12:00:00Z", expires_at: "2026-11-08T12:00:00Z", sections: [] };

function respond(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

/** Public page over the REAL fetch + ApiError parser. */
async function mountPublic(meta: () => Response, read: () => Response) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const path = fetchUrl(input).pathname;
    if (path.endsWith("/capabilities/report/meta")) return meta();
    if (path.endsWith("/capabilities/report/content")) return read();
    return new Promise<Response>(() => {});
  });
  const { cleanPath } = await landReady("/report#token=tok_1");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[cleanPath]}>
        <Routes>
          <Route path="/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

afterEach(() => {
  cleanup();
  dropCapability();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("public report viewer", () => {
  it.each([404, 410])("meta success then a %s read shows the fixed copy and no report", async (status) => {
    await mountPublic(
      () => respond(200, { requires_password: false, expires_at: REPORT.expires_at }),
      () => respond(status, { detail: LINK_UNAVAILABLE_MESSAGE }),
    );
    expect(await screen.findByText(LINK_UNAVAILABLE_MESSAGE)).toBeTruthy();
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("a 410 meta (older server) is a withdrawal, not a load error", async () => {
    await mountPublic(
      () => respond(410, { detail: "gone" }),
      () => respond(200, REPORT),
    );
    expect(await screen.findByText(LINK_UNAVAILABLE_MESSAGE)).toBeTruthy();
    expect(screen.queryByText("Couldn't load this report")).toBeNull();
  });

  it("a scan 410 file_blocked is not read as a withdrawal", async () => {
    await mountPublic(
      () => respond(200, { requires_password: false, expires_at: REPORT.expires_at }),
      () => respond(410, { detail: "file_blocked" }),
    );
    expect(await screen.findByText("Couldn't load this report")).toBeTruthy();
  });

  it("a wrong password still shows the password form", async () => {
    await mountPublic(
      () => respond(200, { requires_password: true, expires_at: REPORT.expires_at }),
      () => respond(401, { detail: "password_incorrect" }),
    );
    fireEvent.change(await screen.findByLabelText("Report password"), { target: { value: "guess" } });
    fireEvent.click(screen.getByRole("button", { name: "View report" }));
    expect(await screen.findByText("That password didn't work. Please try again.")).toBeTruthy();
    expect(screen.queryByText(LINK_UNAVAILABLE_MESSAGE)).toBeNull();
  });

  it("a busy 503 offers an explicit retry only after its wait", async () => {
    let reads = 0;
    await mountPublic(
      () => respond(200, { requires_password: false, expires_at: REPORT.expires_at }),
      () => (reads++ === 0 ? respond(503, { detail: { code: "restore_gate_busy", message: "x" } }, { "retry-after": "2" }) : respond(200, REPORT)),
    );
    const retry = (await screen.findByRole("button", { name: "Try again" })) as HTMLButtonElement;
    expect(screen.getByText(RESTORE_GATE_BUSY_MESSAGE)).toBeTruthy();
    expect(retry.disabled).toBe(true);
    await waitFor(() => expect(retry.disabled).toBe(false), { timeout: 4000 });
    expect(reads).toBe(1);
    fireEvent.click(retry);
    expect(await screen.findByText("REPORT BODY Jane Doe")).toBeTruthy();
    expect(reads).toBe(2);
  });
});

describe("in-app preview and print", () => {
  function mountReports() {
    vi.spyOn(api, "listMembers").mockResolvedValue([{ id: "person", user_id: "user", display_name: "Example" }] as never);
    vi.spyOn(api, "listReportTemplates").mockResolvedValue([] as never);
    vi.spyOn(api, "listReportSchedules").mockResolvedValue([] as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ReportsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return qc;
  }

  it.each([
    [404, null, REPORT_UNAVAILABLE_MESSAGE],
    [410, null, REPORT_UNAVAILABLE_MESSAGE],
    [503, "restore_gate_busy", RESTORE_GATE_BUSY_MESSAGE],
  ] as const)("a previously successful preview refused %s drops the report body", async (status, code, message) => {
    const preview = vi
      .spyOn(api, "getMemberReport")
      .mockResolvedValueOnce(REPORT as never)
      .mockRejectedValue(new ApiError(status, message, code ? { code, message } : message, true, undefined, code ? 1 : undefined));
    const qc = mountReports();
    expect(await screen.findByText("REPORT BODY Jane Doe")).toBeTruthy();
    await act(() => qc.refetchQueries({ queryKey: ["report-preview"] }));
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
    expect((screen.getByRole("button", { name: /Print \/ Save PDF/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(preview).toHaveBeenCalledTimes(2);
  });

  it("print never opens over a refused report", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    vi.spyOn(api, "getMemberReport").mockRejectedValue(new ApiError(404, REPORT_UNAVAILABLE_MESSAGE));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/reports/print?member=person&sections=records"]}>
          <Routes>
            <Route path="/reports/print" element={<ReportPrintPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(REPORT_UNAVAILABLE_MESSAGE)).toBeTruthy();
    await new Promise((r) => setTimeout(r, 500));
    expect(print).not.toHaveBeenCalled();
    expect(screen.queryByText(/REPORT BODY/)).toBeNull();
  });
});
