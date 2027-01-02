import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { JOURNAL_ELSEWHERE_COPY, JOURNAL_SHARE_COPY } from "@/lib/journal";
import { journalShareAgreed, setJournalShareAgreed } from "@/lib/journalWords";
import type { JournalEntry } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { clearVaultCustody, encryptClientJournalText, openClientJournalText, storeJournalKey } from "@/lib/vaultCustody";
import { toast } from "sonner";
import { JournalVisibilityCard } from "./JournalVisibilityCard";

const calls = vi.hoisted(() => ({ setJournalVisibility: vi.fn(), listJournalEntries: vi.fn(), saveJournalWords: vi.fn() }));
vi.mock("@/lib/api", async original => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: calls };
});
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const day = (n: number) => new Date(Date.UTC(2026, 0, 1 + n)).toISOString().slice(0, 10);
const sealed = async (n: number, text = `words ${n}`): Promise<JournalEntry> => ({
  id: `e${n}`, member_id: "p1", entry_date: day(n), text, mood: null, tags: [], record_ids: [],
  updated_at: `2026-02-01T00:00:00.${n}Z`, author_user_id: "u1",
  encrypted_text: await encryptClientJournalText("u1", day(n), text, { familyId: "f1", memberId: "p1" }),
  sealed_elsewhere: false,
});
const plain = (n: number): JournalEntry => ({
  id: `e${n}`, member_id: "p1", entry_date: day(n), text: `words ${n}`, mood: null, tags: [], record_ids: [],
  updated_at: `2026-02-01T00:00:00.${n}Z`,
});

function show(value: "private" | "family", entries: JournalEntry[], authorUserId: string | null = "u1") {
  const client = new QueryClient();
  const card = (v: "private" | "family", rows: JournalEntry[]) => (
    <QueryClientProvider client={client}>
      <JournalVisibilityCard familyId="f1" memberId="p1" memberName="Nicole" value={v} unitName="Doe family" authorUserId={authorUserId} entries={rows} />
    </QueryClientProvider>
  );
  const view = render(card(value, entries));
  return (v: "private" | "family", rows: JournalEntry[]) => view.rerender(card(v, rows));
}
const newestFirst = (rows: JournalEntry[]) => [...rows].reverse();
const sent = () => calls.saveJournalWords.mock.calls.flatMap(([, , entries]) => entries as Record<string, string>[]);
const settle = () => new Promise((r) => setTimeout(r, 40));

beforeEach(async () => {
  localStorage.clear();
  await storeJournalKey("u1", new Uint8Array(32).fill(7), { persistReload: false });
  calls.setJournalVisibility.mockResolvedValue({});
  calls.saveJournalWords.mockResolvedValue({ skipped_ids: [] });
});
afterEach(async () => {
  cleanup();
  await clearVaultCustody();
  vi.resetAllMocks();
});

describe("JournalVisibilityCard", () => {
  it("sends no words until the person confirmed, then shares every day, oldest first in small batches", async () => {
    const rows = await Promise.all(Array.from({ length: 230 }, (_, i) => sealed(i)));
    const all = newestFirst(rows);
    calls.listJournalEntries.mockImplementation(async (_f, _m, o: { before?: string; limit: number }) =>
      all.filter((r) => !o.before || r.entry_date < o.before).slice(0, o.limit));
    show("private", all.slice(0, 3));
    fireEvent.click(screen.getByRole("button", { name: "Share with Doe family" }));
    expect(await screen.findByText(JOURNAL_SHARE_COPY.body("Doe family"))).toBeTruthy();
    await settle();
    expect(calls.setJournalVisibility).not.toHaveBeenCalled();
    expect(calls.saveJournalWords).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: JOURNAL_SHARE_COPY.confirm }));
    await waitFor(() => expect(sent()).toHaveLength(230));
    expect(calls.setJournalVisibility).toHaveBeenCalledWith("f1", "p1", "family");
    expect(calls.saveJournalWords.mock.calls.every(([, , e]) => (e as unknown[]).length <= 25)).toBe(true);
    expect(sent()[0]).toEqual({ id: "e0", expected_updated_at: rows[0].updated_at, text: "words 0" });
    expect(sent()[229].id).toBe("e229");
  });

  it("never sends words because the server says the journal is shared: this device asks first", async () => {
    const rows = [await sealed(1)];
    calls.listJournalEntries.mockResolvedValue(rows);
    show("family", rows);
    expect(await screen.findByText(JOURNAL_SHARE_COPY.notShared)).toBeTruthy();
    await settle();
    expect(calls.saveJournalWords).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: JOURNAL_SHARE_COPY.shareHere }));
    expect(calls.saveJournalWords).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: JOURNAL_SHARE_COPY.confirm }));
    await waitFor(() => expect(sent()).toHaveLength(1));
  });

  it("shares a new entry by itself on a device that agreed, and forgets the agreement once the journal is private", async () => {
    setJournalShareAgreed("u1", "f1", "p1", true);
    const rows = [await sealed(1)];
    calls.listJournalEntries.mockResolvedValue(rows);
    const update = show("family", rows);
    await waitFor(() => expect(sent()).toHaveLength(1));
    await settle();
    update("private", []);
    await waitFor(() => expect(journalShareAgreed("u1", "f1", "p1")).toBe(false));
    update("family", [await sealed(2)]);
    expect(await screen.findByText(JOURNAL_SHARE_COPY.notShared)).toBeTruthy();
    expect(sent()).toHaveLength(1);
  });

  it("making it private closes it first, then seals the words so that they open again", async () => {
    setJournalShareAgreed("u1", "f1", "p1", true);
    calls.listJournalEntries.mockResolvedValue([plain(1)]);
    show("family", [plain(1)]);
    fireEvent.click(screen.getByRole("button", { name: "Make it private again" }));
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(calls.setJournalVisibility).toHaveBeenCalledWith("f1", "p1", "private");
    expect(calls.setJournalVisibility.mock.invocationCallOrder[0]).toBeLessThan(calls.saveJournalWords.mock.invocationCallOrder[0]);
    expect(sent()[0].text).toBeUndefined();
    expect(await openClientJournalText("u1", day(1), sent()[0].encrypted_text)).toEqual({ text: "words 1", familyId: "f1", memberId: "p1" });
    expect(journalShareAgreed("u1", "f1", "p1")).toBe(false);
  });

  it("seals readable words of a private journal when it is opened, and tries once", async () => {
    calls.listJournalEntries.mockResolvedValue([plain(1)]);
    calls.saveJournalWords.mockRejectedValue(new Error("offline"));
    show("private", [plain(1)]);
    expect(await screen.findByRole("button", { name: JOURNAL_SHARE_COPY.lockHere })).toBeTruthy();
    await settle();
    expect(calls.saveJournalWords).toHaveBeenCalledTimes(1);
    expect(sent()[0].encrypted_text).toBeTruthy();
  });

  it("stops and forgets the agreement when the journal was made private meanwhile", async () => {
    const { ApiError } = await import("@/lib/api");
    setJournalShareAgreed("u1", "f1", "p1", true);
    const rows = await Promise.all(Array.from({ length: 30 }, (_, i) => sealed(i)));
    calls.listJournalEntries.mockResolvedValue(newestFirst(rows));
    calls.saveJournalWords.mockRejectedValue(new ApiError(409, "changed", { code: "journal_visibility_changed" }, true));
    show("family", newestFirst(rows));
    await waitFor(() => expect(journalShareAgreed("u1", "f1", "p1")).toBe(false));
    await settle();
    expect(calls.saveJournalWords).toHaveBeenCalledTimes(1);
  });

  it("keeps the agreement while the people list still says private after sharing", async () => {
    const rows = [await sealed(1)];
    calls.listJournalEntries.mockResolvedValue(rows);
    show("private", rows);
    fireEvent.click(screen.getByRole("button", { name: "Share with Doe family" }));
    fireEvent.click(await screen.findByRole("button", { name: JOURNAL_SHARE_COPY.confirm }));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    await settle();
    expect(journalShareAgreed("u1", "f1", "p1")).toBe(true);
  });

  it("says so when this browser has no key to change the words with", async () => {
    await clearVaultCustody();
    const update = show("family", [plain(1)]);
    fireEvent.click(screen.getByRole("button", { name: "Make it private again" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(JOURNAL_SHARE_COPY.noKey));
    expect(toast.success).not.toHaveBeenCalled();
    update("private", [plain(1)]);
    expect(await screen.findByText(JOURNAL_SHARE_COPY.noKey)).toBeTruthy();
    expect(calls.saveJournalWords).not.toHaveBeenCalled();
  });

  it("never shares words that were sealed for another journal, and says which are missing", async () => {
    setJournalShareAgreed("u1", "f1", "p1", true);
    const elsewhere = async (n: number) => ({ ...(await sealed(n)), sealed_elsewhere: true });
    const rows = newestFirst([await sealed(1), await elsewhere(2), await elsewhere(3)]);
    calls.listJournalEntries.mockResolvedValue(rows);
    const update = show("family", rows);
    await waitFor(() => expect(sent().map((e) => e.id)).toEqual(["e1"]));
    expect(screen.getByText(JOURNAL_ELSEWHERE_COPY.notShared(2, formatDate(day(3))))).toBeTruthy();
    // Nothing on this device ever marked these: they count as from elsewhere, not as from here.
    const { sealed_elsewhere: _, ...unmarked } = await sealed(4);
    calls.listJournalEntries.mockResolvedValue([unmarked]);
    update("family", [unmarked]);
    await settle();
    expect(sent()).toHaveLength(1);
  });

  it("counts what sharing left out in the whole journal, not only on screen", async () => {
    const elsewhere = async (n: number) => ({ ...(await sealed(n)), sealed_elsewhere: true });
    const rows = newestFirst([await elsewhere(1), await elsewhere(2), await sealed(3), await elsewhere(4)]);
    calls.listJournalEntries.mockResolvedValue(rows);
    const update = show("private", rows.slice(0, 2));
    fireEvent.click(screen.getByRole("button", { name: "Share with Doe family" }));
    fireEvent.click(await screen.findByRole("button", { name: JOURNAL_SHARE_COPY.confirm }));
    await waitFor(() => expect(sent().map((e) => e.id)).toEqual(["e3"]));
    update("family", rows.slice(0, 2));
    expect(await screen.findByText(JOURNAL_ELSEWHERE_COPY.notShared(3, formatDate(day(4))))).toBeTruthy();
    // Written again here, it no longer counts.
    update("family", [await sealed(4), rows[1]]);
    expect(await screen.findByText(JOURNAL_ELSEWHERE_COPY.notShared(2, formatDate(day(2))))).toBeTruthy();
  });

  it("leaves another author's words, and a caregiver's journal, alone", async () => {
    setJournalShareAgreed("u1", "f1", "p1", true);
    const other = { ...(await sealed(1)), author_user_id: "u2" };
    show("family", [other]);
    await settle();
    cleanup();
    show("private", [plain(1)], null);
    await settle();
    expect(calls.saveJournalWords).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Share with Doe family" }));
    await waitFor(() => expect(calls.setJournalVisibility).toHaveBeenCalled());
    expect(calls.saveJournalWords).not.toHaveBeenCalled();
  });
});

it("says for someone without a login that caregivers read and write, not that the journal is only yours", () => {
  show("private", [], null);
  expect(screen.getByText(/Caregivers with editing access can read and write until Nicole has their own account/)).toBeTruthy();
  expect(screen.queryByText(/Only you can open this journal/)).toBeNull();
});
