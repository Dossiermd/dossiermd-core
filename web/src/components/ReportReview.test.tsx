// The first review consumer (person share dialog) over REAL request()/fetch:
// preview → review → delivery → one explicit mint carrying the receipt, the announced 409
// recovery, the renderer hold, and late/owner-changing responses. The story harness globally
// vi.mock()s "@/lib/api"; undo that so the real request() runs against a stubbed fetch.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/lib/useReportSections", async () => {
  const { REPORT_SECTION_KEYS } = await import("@/lib/report");
  return { useAvailableReportSections: () => REPORT_SECTION_KEYS };
});
vi.mock("@/components/RecipientEmailField", () => ({
  RecipientEmailField: ({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) => (
    <input id={id} value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { browserReply, establishSession } from "@/lib/browserSession.apiTestSupport";
import { clearTokens, LOCAL_PHI_CLEARED_EVENT, SESSION_ENDED_EVENT } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import {
  currentReviewToken,
  REPORT_REVIEW_COPY,
  type ReportReviewState,
  reviewRefusalOf,
} from "@/lib/reportReview";
import type { Report, ReportPreview } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { ReportShareDialog } from "./ReportShareDialog";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { Button } from "@/components/ui/button";

// The story runner's two jsdom-only exclusions, plus heading-order: the shared ReportView body
// (unchanged here; row 3 owns it) jumps from its h1 to the shared CardTitle h3 on every surface,
// including the public report page (tracked as an issue). Labels, names, focus and
// live-region rules all stay on.
const RULES = { "color-contrast": { enabled: false }, region: { enabled: false }, "heading-order": { enabled: false } };
const fixture = JSON.parse(
  readFileSync(resolve(process.cwd(), "../tests/fixtures/report_review_v1.json"), "utf8"),
) as { copy: Record<string, string>; refusals: { status: number; detail: unknown; kind: string | null }[] };

function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

const RELATIVE = {
  title: "Familial condition", relative_id: "relative-fixture", relative_name: null,
  relation: "Parent", degree: 1, inheritance_pattern: null, occurred_on: null,
};
const DOCUMENT = { id: "d1", filename: "scan.pdf", document_type: "lab_report", uploaded_at: "2026-10-20T00:00:00Z" };

function fullReport(sections: string[], overrides: Partial<Report>): Report {
  return {
    member_name: "Example person",
    generated_at: "2026-11-01T12:00:00Z",
    expires_at: null,
    sections,
    window_days: null,
    profile: null,
    records: [],
    measurements: [],
    labs: [],
    immunizations: [],
    hereditary: [],
    supplements: [],
    treatments: [],
    lifestyle: null,
    nutrition: [],
    exercise: [],
    sleep: null,
    assessments: [],
    documents: [],
    cycle: null,
    triggers: [],
    nutrition_note: "",
    measurement_summaries: [],
    hub: null,
    ...overrides,
  } as unknown as Report;
}

type Call = { method: string; path: string; body: Record<string, unknown> | null };
type Deferred = { resolve: (r: Response) => void };

let calls: Call[];
let sessionEnds: number;
const onSessionEnd = () => { sessionEnds += 1; };
let printSpy: ReturnType<typeof vi.spyOn>;

beforeEach(async () => {
  await establishSession({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
  calls = [];
  sessionEnds = 0;
  window.addEventListener(SESSION_ENDED_EVENT, onSessionEnd);
  printSpy = vi.spyOn(window, "print").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  window.removeEventListener(SESSION_ENDED_EVENT, onSessionEnd);
  clearTokens();
  clearUserFormatPreferences();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountOrdinaryReport(
  overrides: Partial<Report>,
  options: {
    mintFailure?: "report_review_required" | "report_changed";
    previewFailure?: number;
    holdPreview?: boolean;
  } = {},
) {
  let latest: ReportReviewState<ReportPreview> | null = null;
  const held: Deferred[] = [];
  let receipts = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null;
    calls.push({ method, path: url.pathname, body });
    if (url.pathname.endsWith("/feature-flags")) return jsonResp(200, {});
    if (method === "GET" && url.pathname.endsWith("/members")) return jsonResp(200, [demoMembers[0]]);
    if (method === "POST" && url.pathname.endsWith("/report-preview")) {
      if (options.previewFailure) {
        return jsonResp(options.previewFailure, { detail: { code: "x", message: "Not available right now." } });
      }
      receipts += 1;
      const payload = {
        report: fullReport((body?.sections as string[]) ?? [], overrides),
        review_token: `receipt-${receipts}`,
        review_expires_at: "2026-11-01T12:10:00Z",
      };
      if (options.holdPreview) {
        return new Promise<Response>((done) => held.push({ resolve: done })).then(() => jsonResp(200, payload));
      }
      return jsonResp(200, payload);
    }
    if (method === "POST" && url.pathname.endsWith("/report-links")) {
      if (options.mintFailure) {
        return jsonResp(409, { detail: { code: options.mintFailure, message: "server copy" } });
      }
      return jsonResp(201, {
        id: "l1", token: "tok", url: "https://app.test/report/tok", password: "pw-once",
        password_protected: true, sections: body?.sections ?? [], hub_ref: null, member_id: demoMembers[0].id,
        expires_at: "2026-11-15T00:00:00Z", created_at: "2026-11-01T00:00:00Z", revoked_at: null,
        last_accessed_at: null, access_count: 0, emailed: false,
      });
    }
    return jsonResp(200, []);
  }));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const auth = {
    user: demoMe, loading: false, sessionUnverified: false, login: async () => null,
    completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
  };
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={auth}>
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
          <FeatureFlagProvider>
            <ReportShareDialog
              familyId="fam_demo"
              member={demoMembers[0]}
              trigger={<Button>Share</Button>}
              onReviewStateChange={(s) => { latest = s; }}
            />
          </FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share" }));
  await screen.findByRole("dialog");
  // The doctor flow starts at Person (this caller's person preselected).
  fireEvent.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
  await screen.findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION });
  const user = userEvent.setup();
  return {
    user,
    choose: async (label: string) => user.click(screen.getByRole("checkbox", { name: label })),
    review: async () => {
      await user.click(screen.getByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }));
      if (!options.holdPreview && !options.previewFailure) {
        await screen.findByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING });
        await waitFor(() => expect(latest?.preview).toBeTruthy());
      }
    },
    editSections: async () => {
      await user.click(screen.getByRole("button", { name: REPORT_REVIEW_COPY.EDIT_SECTIONS }));
    },
    releasePreviews: async () => {
      await act(async () => { held.splice(0).forEach((d) => d.resolve(jsonResp(200, {}))); });
    },
    currentReviewToken: () => (latest ? currentReviewToken(latest) : null),
    previewPosts: () => calls.filter((c) => c.method === "POST" && c.path.endsWith("/report-preview")),
    linkPosts: () => calls.filter((c) => c.method === "POST" && c.path.endsWith("/report-links")),
    printCalls: () => printSpy.mock.calls.length,
    sessionEndCalls: () => sessionEnds,
  };
}

describe("report review copy and refusal twins (tests/fixtures/report_review_v1.json)", () => {
  it("keeps every copy string byte-identical to the shared fixture", () => {
    expect(REPORT_REVIEW_COPY).toEqual(fixture.copy);
  });
  it.each(fixture.refusals.map((v) => [JSON.stringify(v), v] as const))("maps %s", (_name, v) => {
    expect(reviewRefusalOf(v.status, v.detail)).toBe(v.kind);
  });
});

describe("ReportShareDialog review", () => {
  it("reviews actual hereditary rows and invalidates the receipt on edits", async () => {
    const flow = await mountOrdinaryReport({ hereditary: [] });
    await flow.choose("Hereditary risk");
    await flow.review();
    expect(screen.getByText("Review what your doctor will see")).toBeTruthy();
    expect(screen.queryByText(/I understand this includes health information about relatives/)).toBeNull();
    expect(screen.getByText(REPORT_REVIEW_COPY.EMPTY_REPORT)).toBeTruthy();
    expect(flow.linkPosts()).toHaveLength(0);
    expect(flow.previewPosts()[0].body).toMatchObject({
      sections: ["profile", "records", "measurements", "labs", "hereditary", "supplements", "treatments",
        "lifestyle", "exercise", "sleep", "documents"],
      condition_ids: [],
      expires_in_days: 14,
    });
    expect(flow.currentReviewToken()).toBe("receipt-1");
    await flow.editSections();
    await flow.choose("Food diary");
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.printCalls()).toBe(0);
  });

  it("focuses review and supports hereditary acknowledgment with the keyboard", async () => {
    const flow = await mountOrdinaryReport({ hereditary: [RELATIVE] as Report["hereditary"] });
    const user = flow.user;
    await flow.choose("Hereditary risk");
    await flow.review();
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Review what your doctor will see" }));
    expect((screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }) as HTMLButtonElement).disabled).toBe(true);
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Edit sections" }));
    await user.tab();
    const acknowledgment = screen.getByRole("checkbox", {
      name: "I understand this includes health information about relatives. Their names are hidden, but their relationship may identify them.",
    }) as HTMLInputElement;
    expect(document.activeElement).toBe(acknowledgment);
    expect(acknowledgment.checked).toBe(false);
    await user.keyboard(" ");
    expect(acknowledgment.checked).toBe(true);
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }));
    expect((document.activeElement as HTMLButtonElement).disabled).toBe(false);
    const result = await axe.run(document.body, { rules: RULES });
    expect(result.violations).toHaveLength(0);
    await user.keyboard("{Shift>}{Tab}{/Shift}{Shift>}{Tab}{/Shift}{Enter}");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Sections to include" }));
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.linkPosts()).toHaveLength(0);
    expect(flow.printCalls()).toBe(0);
  });

  it("asks nothing about relatives for an empty preview and Continue itself writes nothing", async () => {
    const flow = await mountOrdinaryReport({ hereditary: [] });
    await flow.choose("Hereditary risk");
    await flow.review();
    expect((await axe.run(document.body, { rules: RULES })).violations).toHaveLength(0);
    expect(screen.queryByRole("checkbox", { name: REPORT_REVIEW_COPY.HEREDITARY_ACK })).toBeNull();
    screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }).focus();
    await flow.user.keyboard("{Enter}");
    expect(await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK })).toBeTruthy();
    expect(screen.getByText(REPORT_REVIEW_COPY.LIVE_LINK_WARNING)).toBeTruthy();
    expect(screen.getByText(REPORT_REVIEW_COPY.LABEL_HINT)).toBeTruthy();
    expect(flow.linkPosts()).toHaveLength(0);
    expect(flow.printCalls()).toBe(0);
  });

  it.each([
    ["report_review_required", "Review this report before sharing. Update the app if you cannot see a review step."],
    ["report_changed", "This report changed. Review it again before sharing."],
  ] as const)("reviewRecoveryIsAnnouncedAndKeyboardOperable: %s", async (code, message) => {
    const flow = await mountOrdinaryReport({ hereditary: [] }, { mintFailure: code });
    const user = flow.user;
    await flow.review();
    await user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }));
    await user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(message);
    expect(alert.getAttribute("aria-atomic")).toBe("true");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Review again" }));
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.linkPosts()).toHaveLength(1);
    expect(flow.linkPosts()[0].body?.review_token).toBe("receipt-1");
    expect(flow.sessionEndCalls()).toBe(0);
    expect((await axe.run(document.body, { rules: RULES })).violations).toHaveLength(0);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(flow.previewPosts()).toHaveLength(2));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", {
      name: "Review what your doctor will see",
    })));
    expect(flow.linkPosts()).toHaveLength(1);
    expect(flow.sessionEndCalls()).toBe(0);
    expect((await axe.run(document.body, { rules: RULES })).violations).toHaveLength(0);
  });

  it("rendererHoldIsAnnouncedAndEditable", async () => {
    const flow = await mountOrdinaryReport({ documents: [DOCUMENT] as unknown as Report["documents"] });
    await flow.review();
    const hold = screen.getByText(REPORT_REVIEW_COPY.WEB_RENDERER_HOLD);
    expect(hold.getAttribute("role")).toBe("status");
    // The ids the Android and iOS doctor flows carry.
    expect(screen.getByTestId("doctor.renderer-hold")).toBe(hold);
    expect(screen.getByTestId("doctor.edit").textContent).toBe(REPORT_REVIEW_COPY.EDIT_SECTIONS);
    expect(hold.getAttribute("aria-live")).toBe("polite");
    expect(screen.queryByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY })).toBeNull();
    expect(screen.queryByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK })).toBeNull();
    // Documents was never silently deselected.
    expect(flow.previewPosts()[0].body?.sections).toContain("documents");
    expect((await axe.run(document.body, { rules: RULES })).violations).toHaveLength(0);
    screen.getByRole("button", { name: "Edit sections" }).focus();
    await flow.user.keyboard("{Enter}");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Sections to include" }));
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.linkPosts()).toHaveLength(0);
    expect(flow.printCalls()).toBe(0);
    expect((screen.getByRole("checkbox", { name: "Documents" }) as HTMLInputElement).checked).toBe(true);
  });

  it("mints once after a complete review, carrying exactly the reviewed receipt", async () => {
    const flow = await mountOrdinaryReport({ records: [] });
    await flow.review();
    await flow.user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }));
    await flow.user.type(screen.getByLabelText(REPORT_REVIEW_COPY.LABEL_FIELD), "  GP visit  ");
    await flow.user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK }));
    expect(await screen.findByText("Link created.")).toBeTruthy();
    expect(flow.linkPosts()).toHaveLength(1);
    expect(flow.linkPosts()[0].body).toMatchObject({
      sections: flow.previewPosts()[0].body?.sections,
      expires_in_days: 14,
      condition_ids: [],
      review_token: "receipt-1",
      label: "GP visit",
    });
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.sessionEndCalls()).toBe(0);
  });

  it("never sends an empty selection and keeps sensitive sections off until ticked", async () => {
    const flow = await mountOrdinaryReport({});
    expect((screen.getByRole("checkbox", { name: "Food diary" }) as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(REPORT_REVIEW_COPY.SENSITIVE_GROUP)).toBeTruthy();
    for (const box of screen.getAllByRole("checkbox") as HTMLInputElement[]) {
      if (box.checked) await flow.user.click(box);
    }
    expect((screen.getByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }) as HTMLButtonElement).disabled).toBe(true);
    await flow.choose("Food diary");
    await flow.review();
    expect(flow.previewPosts()).toHaveLength(1);
    expect(flow.previewPosts()[0].body?.sections).toEqual(["nutrition"]);
    expect(flow.linkPosts()).toHaveLength(0);
  });

  it.each([404, 422, 429, 503])("a %s preview keeps the session and the draft", async (status) => {
    const flow = await mountOrdinaryReport({}, { previewFailure: status });
    await flow.choose("Food diary");
    await flow.review();
    expect(await screen.findByText("Not available right now.")).toBeTruthy();
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.sessionEndCalls()).toBe(0);
    await flow.editSections();
    expect((screen.getByRole("checkbox", { name: "Food diary" }) as HTMLInputElement).checked).toBe(true);
    expect(flow.linkPosts()).toHaveLength(0);
  });

  it("a late preview cannot repopulate after a format change or a local PHI clear", async () => {
    const flow = await mountOrdinaryReport({}, { holdPreview: true });
    await flow.review();
    expect(flow.previewPosts()).toHaveLength(1);
    act(() => {
      setUserFormatPreferences({ country: "US", timezone: "America/New_York" });
    });
    await flow.releasePreviews();
    expect(flow.currentReviewToken()).toBeNull();
    expect(screen.queryByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY })).toBeNull();

    // The changed format retired the review: the person is back at the selection.
    expect(screen.getByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION })).toBeTruthy();
    await flow.review();
    act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
    await flow.releasePreviews();
    expect(flow.currentReviewToken()).toBeNull();
    expect(flow.linkPosts()).toHaveLength(0);
  });

  it("closing drops the receipt and the shown-once password", async () => {
    const flow = await mountOrdinaryReport({});
    await flow.review();
    await flow.user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY }));
    await flow.user.click(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK }));
    expect(await screen.findByText("pw-once")).toBeTruthy();
    await flow.user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Share" }));
    await screen.findByRole("dialog");
    expect(screen.queryByText("pw-once")).toBeNull();
    expect(flow.currentReviewToken()).toBeNull();
    // Reopening starts the flow again at Person.
    expect(screen.getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE })).toBeTruthy();
  });
});
