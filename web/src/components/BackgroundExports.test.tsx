import { FeatureFlagProvider } from "@/lib/featureFlags";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { clearVaultCustody, storeJournalKey } from "@/lib/vaultCustody";
import journalArchive from "../../../tests/fixtures/archive_journal_v1.json";
import type { ExportJob } from "@/lib/types";
import { BackgroundExports } from "./BackgroundExports";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
const me = vi.hoisted(() => ({ id: "" }));
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { ...demoMe, id: me.id || demoMe.id }, refreshUser: vi.fn() }),
}));
// Mutable so a test can render as a viewer (read-only: no Prepare buttons).
const role = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({
  useUnitRole: () => ({
    canEdit: role.canEdit,
    canManage: role.canEdit,
    isOwner: false,
    role: role.canEdit ? "admin" : "viewer",
  }),
}));
// Keep the real ApiError so the component's `instanceof` mapping is exercised as in production.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, listExports: vi.fn(), downloadExportJob: vi.fn() },
  };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  role.canEdit = true;
  me.id = "";
});

const HOUR = 60 * 60 * 1000;

describe("BackgroundExports deletion", () => {
  it.each(["ready", "expired"] as const)("shows cleanup retry toast and keeps Delete available after JSON 503 (%s)", async (status) => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "artifact_cleanup_deferred" }), {
        status: 503, headers: { "Content-Type": "application/json" },
      }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetcher);
    renderWith([job({ status })]);
    await userEvent.click(await screen.findByRole("button", { name: "Delete export" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(
      "We couldn't delete this export yet; please try again shortly.",
    ));
    expect(toast.success).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(screen.getByText("archive")).toBeTruthy();
    expect(screen.queryByText(/artifact_cleanup_deferred/)).toBeNull();
    const retry = screen.getByRole("button", { name: "Delete export" });
    expect(retry.hasAttribute("disabled")).toBe(false);
    vi.mocked(api.listExports).mockResolvedValue([]);
    await userEvent.click(retry);
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Delete export" })).toBeNull());
    expect(fetcher).toHaveBeenCalledTimes(2);
    for (const [url, options] of fetcher.mock.calls) {
      expect(String(url)).toMatch(/\/families\/fam_1\/exports\/job_1$/);
      expect(options.method).toBe("DELETE");
    }
    expect(toast.success).not.toHaveBeenCalled();
  });

  it.each([
    [500, "artifact_cleanup_deferred"],
    [503, "artifact_cleanup_deferred_extra"],
  ])("uses the ordinary deletion fallback for %s/%s", async (status, detail) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail }), {
      status: Number(status), headers: { "Content-Type": "application/json" },
    })));
    renderWith([job({})]);
    await userEvent.click(await screen.findByRole("button", { name: "Delete export" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("Could not delete the export."));
    expect(screen.getByRole("button", { name: "Delete export" })).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
  });
});

const job = (over: Partial<ExportJob>): ExportJob => ({
  id: "job_1",
  kind: "archive",
  status: "ready",
  filename: "dossiermd-archive.zip",
  byte_size: 2048,
  result: null,
  error: null,
  created_at: new Date(Date.now() - 2 * HOUR).toISOString(),
  expires_at: new Date(Date.now() + 22 * HOUR).toISOString(),
  ...over,
});

function renderWith(jobs: ExportJob[]) {
  vi.spyOn(api,"twofaStatus").mockResolvedValue({enabled:false,recovery_acknowledged:false,recovery_codes_remaining:0,has_passkey:false});
  vi.spyOn(api,"stepUp").mockResolvedValue({step_up_token:"sentinel",expires_at:"2099-01-01T00:00:00Z"});
  vi.mocked(api.listExports).mockResolvedValue(jobs);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "fam_1"], {});
  render(
    <QueryClientProvider client={qc}><UnitContext.Provider value={{units: [demoUnit], activeUnit: {...demoUnit, id: "fam_1"}, setActiveUnitId: () => {}}}><FeatureFlagProvider>
      <BackgroundExports familyId="fam_1" />
    </FeatureFlagProvider></UnitContext.Provider></QueryClientProvider>,
  );
}

describe("BackgroundExports download availability", () => {
  it("keeps completed import results and claim controls while source cleanup is overdue", async () => {
    renderWith([job({ kind: "import", expires_at: new Date(Date.now() - HOUR).toISOString(),
      result: { members: 3 }, suggested_self_member_id: "member_1" })]);
    expect(await screen.findByText("Imported 3 items")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Is this you?" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Delete export" })).toBeTruthy();
    expect(screen.queryByText(/expired/i)).toBeNull();
    expect(screen.getByLabelText("ready")).toBeTruthy();
  });
  it("says what a finished import left out", async () => {
    renderWith([job({ kind: "import", result: { members: 1, duplicate_reminders_off: 1 } })]);
    expect(await screen.findByText("Imported 1 item. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.")).toBeTruthy();
  });

  it("offers Download for a ready export inside its 24-hour window", async () => {
    renderWith([job({})]);
    expect(await screen.findByRole("button", { name: /download/i })).toBeTruthy();
    expect(screen.queryByText(/expired/i)).toBeNull();
  });

  // The server refuses a download past `expires_at` (409 "export is expired") while the row
  // stays "ready" until the nightly prune — an earlier migration expired every pre-fix archive this
  // way at deploy. A Download button there can only fail.
  it("hides Download for a ready export whose expiry has passed and says what to do", async () => {
    renderWith([job({ expires_at: new Date(Date.now() - HOUR).toISOString() })]);
    expect(await screen.findByText("Expired — prepare a new one")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
    // The status dot must not announce "ready" for a job that can't be downloaded.
    expect(screen.getByLabelText("expired")).toBeTruthy();
    expect(screen.queryByLabelText("ready")).toBeNull();
  });

  it("treats an expiry of exactly now as expired, matching the server's <= check", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date("2026-09-25T12:00:00Z"));
      renderWith([job({ expires_at: "2026-09-25T12:00:00Z" })]);
      expect(await screen.findByText("Expired — prepare a new one")).toBeTruthy();
      expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the same copy for a job the prune has already marked expired", async () => {
    renderWith([job({ status: "expired", expires_at: new Date(Date.now() - HOUR).toISOString() })]);
    expect(await screen.findByText("Expired — prepare a new one")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
  });

  it("leaves a ready import (no expiry) alone", async () => {
    renderWith([job({ kind: "import", expires_at: null, result: { members: 3 } })]);
    expect(await screen.findByText("Imported 3 items")).toBeTruthy();
    expect(screen.queryByText(/expired/i)).toBeNull();
    expect(screen.getByLabelText("ready")).toBeTruthy();
  });
});

describe("BackgroundExports failed job copy", () => {
  // A failed row never shows its stored error verbatim (an older row may hold raw
  // exception text); unknown values, and none at all, read as one fixed sentence.
  it.each([
    ["RuntimeError: Alex's archive member 3 is corrupt", "This couldn't be completed. Try again."],
    [null, "This couldn't be completed. Try again."],
    ["kms_busy", "This is busy. Try again shortly."],
    ["policy_denied", "This action is no longer available for this family."],
    ["recovery_cancelled", "Cancelled during a service restore. Try again."],
  ])("renders stored error %j as fixed copy", async (error, copy) => {
    renderWith([job({ kind: "import", status: "failed", error, byte_size: null })]);
    expect(await screen.findByText(copy)).toBeTruthy();
    expect(screen.queryByText(/RuntimeError|Alex/)).toBeNull();
  });
});

describe("BackgroundExports download failure copy", () => {
  it.each([
    ["private_source", "Private files cannot be shared or exported."],
    ["file_scan_pending", "This file is still being checked. It'll be ready in a minute or two."],
    ["file_blocked", "This file was removed because it didn't pass the security check."],
  ])("keeps %s distinct from expiry", async (code, message) => {
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(code === "file_blocked" ? 410 : 409, message, {code}));
    renderWith([job({})]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"), "secret");
    await userEvent.click(screen.getByRole("button", {name: "Confirm"}));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
    expect(screen.queryByText(/expired/i)).toBeNull();
  });

  it("asks for a new archive when access changed without claiming it expired", async () => {
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(409, "export_authority_changed"));
    renderWith([job({})]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Prepare a new archive."));
    expect(await screen.findByText("Prepare a new archive.")).toBeTruthy();
    expect(screen.queryByText(/expired/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Delete export" })).toBeTruthy();
  });
  // A job can cross its expiry while the page is open: the click then gets the server's 409.
  it("explains a 409 in plain language instead of the raw server text", async () => {
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(409, "export is expired"));
    renderWith([job({})]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"),"secret");
    await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    const shown = vi.mocked(toast.error).mock.calls[0][0];
    expect(shown).toBe("This export has expired — prepare a new one.");
    expect(String(shown)).not.toContain("export is");
  });

  // Between its TTL and the nightly prune the server still lists the job as "ready" with the
  // same expires_at, so the refetch after a 409 is deep-equal to what's cached. The row must
  // still redraw as expired, or the button stays and every click repeats the same toast.
  it("redraws the row as expired after a 409 for a job that expired on an open page", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date("2026-09-25T12:00:00Z"));
      vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(409, "export is expired"));
      renderWith([job({ expires_at: "2026-09-25T13:00:00Z" })]);
      const button = await screen.findByRole("button", { name: /download/i });
      vi.setSystemTime(new Date("2026-09-25T14:00:00Z"));
      fireEvent.click(button);
      await userEvent.type(await screen.findByLabelText("Current password"),"secret");
      await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
      await waitFor(() => expect(api.listExports).toHaveBeenCalledTimes(2));
      expect(await screen.findByText("Expired — prepare a new one")).toBeTruthy();
      expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  // This device's clock can lag the server's (or a naive SQLite timestamp reads as local
  // time): the 409 is the server's word that the job is gone, whatever the clock here says.
  it("keeps a 409-refused row expired even when this device's clock says it's fresh", async () => {
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(409, "export is expired"));
    renderWith([job({})]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"),"secret");
    await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
    await waitFor(() => expect(api.listExports).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("Expired — prepare a new one")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
    expect(screen.getByLabelText("expired")).toBeTruthy();
  });

  it("never shows raw server text for any other failed download", async () => {
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(404, "export job not found"));
    renderWith([job({})]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"),"secret");
    await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(vi.mocked(toast.error).mock.calls[0][0]).toBe("Could not download.");
  });
});

describe("BackgroundExports expired copy for a viewer", () => {
  // A viewer can list and download a family backup but can't prepare one (the Prepare
  // buttons are write-gated; the server wants member+), so "prepare a new one" isn't theirs.
  it("tells a viewer the export expired without asking them to prepare one", async () => {
    role.canEdit = false;
    renderWith([job({ kind: "backup", expires_at: new Date(Date.now() - HOUR).toISOString() })]);
    expect(await screen.findByText("Expired")).toBeTruthy();
    expect(screen.queryByText(/prepare a new one/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
  });

  it("gives a viewer the 409 toast without the prepare instruction", async () => {
    role.canEdit = false;
    vi.mocked(api.downloadExportJob).mockRejectedValue(new ApiError(409, "export is expired"));
    renderWith([job({ kind: "backup" })]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"),"secret");
    await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(vi.mocked(toast.error).mock.calls[0][0]).toBe("This export has expired.");
  });
});

describe("BackgroundExports journal words", () => {
  it.each(["archive", "backup"] as const)("adds the person's own words to a finished archive only: %s", async (kind) => {
    me.id = journalArchive.user_id;
    const decode = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
    await storeJournalKey(me.id, decode(journalArchive.vk_journal), { persistReload: false });
    const zip = new Blob([decode(journalArchive.zip)]);
    vi.mocked(api.downloadExportJob).mockResolvedValue({ blob: zip, filename: "a.zip", unreadableDays: kind === "archive" ? 2 : 0 });
    const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderWith([job({ id: "00000000-0000-4000-8000-0000000000a1", kind })]);
    fireEvent.click(await screen.findByRole("button", { name: /download/i }));
    await userEvent.type(await screen.findByLabelText("Current password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(publish).toHaveBeenCalled());
    const saved = await (publish.mock.calls[0][0] as Blob).text();
    expect(saved.includes("Walked by the lake.")).toBe(kind === "archive");
    // The entry bound to another family's id stays closed here, beside the one under another key.
    if (kind === "archive") await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(
      "2 damaged journal or cycle days could not be opened, so they are not in this file. The README in the file lists them. The words of 2 journal entries could not be opened on this device, so they are not in this file."));
    else expect(toast.warning).not.toHaveBeenCalled();
    clearVaultCustody();
  });
});
