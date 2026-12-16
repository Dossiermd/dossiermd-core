import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers } from "../../../.storybook/withApp";
import { ApiError, NetworkError } from "@/lib/api";
import type { InboxItemDetail } from "@/lib/inbox";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { AuthContext } from "@/providers/AuthProvider";
import { InboxItemView } from "./InboxItemView";

const api = vi.hoisted(() => ({
  getInboxItem: vi.fn(), listMembers: vi.fn(), unitUsage: vi.fn(), fileInboxItem: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  toast.success.mockReset(); toast.error.mockReset();
  const item: InboxItemDetail = {
    id: "item-1", status: "ready", sender_trust: "trusted", is_private: false,
    from_address: null, subject: null, body_text: "",
    received_at: "2026-10-01T09:00:00Z", expires_at: "2026-10-31T09:00:00Z",
    attachment_count: 0, proposal_count: 0, lab_hint_count: 0,
    suggested_member_id: demoMembers[0].id, parts: [], proposals: [], can_add: [],
  };
  api.getInboxItem.mockResolvedValue(item);
  api.listMembers.mockResolvedValue(demoMembers);
  api.unitUsage.mockResolvedValue({ default_private: false });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function fileWithFailure(failure: Error) {
  api.fileInboxItem.mockRejectedValue(failure);
  await submitFile();
}

async function renderForm() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={{ user: demoMe } as never}>
        <ResolvedFlagFixture familyId="fam" userId={demoMe.id}><InboxItemView familyId="fam" itemId="item-1" onClose={() => {}} /></ResolvedFlagFixture>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  const file = await screen.findByRole("button", { name: "File" });
  await waitFor(() => expect(file.matches(":disabled")).toBe(false));
  return file;
}

async function submitFile() {
  fireEvent.click(await renderForm());
}

async function fileWithResponse(status: number, detail: unknown) {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  api.fileInboxItem.mockImplementation(actual.api.fileInboxItem);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail }), {
    status, headers: { "content-type": "application/json" },
  })));
  await submitFile();
}

describe("InboxItemView filing scan refusals (web ↔ Android ↔ iOS)", () => {
  it.each([
    [503, "malware_scanner_unavailable", "Couldn't scan the file for malware — please try again shortly."],
    [422, "malware_detected: FixtureSignature", "This file failed a malware scan and was not saved."],
  ] as const)("shows the known refusal for HTTP %s and keeps the filing form", async (status, detail, message) => {
    await fileWithResponse(status, detail);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
    expect(toast.error).not.toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE);
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "File" })).toBeDefined();
  });

  it.each([
    [503, "Couldn't scan the file for malware — please try again shortly."],
    [503, { message: "malware_scanner_unavailable" }],
    [503, "malware_scanner_unavailable_extra"],
    [502, "malware_scanner_unavailable"],
    [503, "malware_detected: FixtureSignature"],
    [503, "Fixture outage"],
  ])("keeps a JSON response with non-refusal raw detail unconfirmed (%#)", async (status, detail) => {
    await fileWithResponse(status as number, detail);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "File" })).toBeDefined();
  });

  it.each([
    new ApiError(503, "Fixture outage"),
    new ApiError(502, "Couldn't scan the file for malware — please try again shortly."),
    new ApiError(503, "This file failed a malware scan and was not saved."),
    new ApiError(503, "Couldn't scan the file for malware — please try again shortly. Extra"),
    new NetworkError(),
  ])("keeps other lost filing answers unconfirmed (%#)", async (failure) => {
    await fileWithFailure(failure);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
    expect(toast.success).not.toHaveBeenCalled();
  });
});


describe("private proposal choices", () => {
  const note = "A private item doesn't add appointments to the calendar. Add one yourself if you need it.";
  async function withProposals(defaultPrivate = false) {
    const item = await api.getInboxItem();
    api.getInboxItem.mockResolvedValue({ ...item, proposals: [
      { proposal_id: "p1", kind: "reschedule", date: "2026-10-14", time: "10:40", title: null,
        clinician: "Fixture clinician", match_event_id: "e1", source: "text", confidence: 1 },
      { proposal_id: "p2", kind: "cancel", date: "2026-10-14", match_event_id: "e2", source: "text", confidence: 1 },
    ] });
    api.unitUsage.mockResolvedValue({ default_private: defaultPrivate });
    return renderForm();
  }
  it("skips and disables every action while private, then restores prior choices", async () => {
    await withProposals();
    const change = screen.getByRole("combobox", { name: "Changed appointment" }) as HTMLSelectElement;
    const cancel = screen.getByRole("combobox", { name: "Cancelled appointment" }) as HTMLSelectElement;
    fireEvent.change(change, { target: { value: "add" } });
    fireEvent.click(screen.getByRole("switch", { name: "Keep private" }));
    expect(change.value).toBe("skip");
    expect(cancel.value).toBe("skip");
    expect(change.disabled).toBe(true);
    expect(cancel.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Edit event" })).toBeNull();
    expect(screen.getByText(note)).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "Keep private" }));
    expect(change.value).toBe("add");
    expect(cancel.value).toBe("cancel");
    expect(change.disabled).toBe(false);
    expect(screen.queryByText(note)).toBeNull();
  });
  it("files private defaults with only skip actions and no appointment-only filing", async () => {
    const file = await withProposals(true);
    expect(screen.getByText(note)).toBeTruthy();
    fireEvent.click(screen.getByRole("switch", { name: "Keep the email itself" }));
    expect(file.matches(":disabled")).toBe(true);
    fireEvent.click(screen.getByRole("switch", { name: "Keep the email itself" }));
    api.fileInboxItem.mockResolvedValue({ document_ids: [], event_ids: [] });
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalled());
    const body = api.fileInboxItem.mock.calls[0][2];
    expect(body.private).toBe(true);
    expect(body.appointments.map((p: { action: string }) => p.action)).toEqual(["skip", "skip"]);
  });
});
