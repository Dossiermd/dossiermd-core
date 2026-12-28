import { api, ApiError } from "./api";
import { clinicalTextError } from "./clinicalText";
import { JOURNAL_SHARE_PREFIX, type JournalVisibility } from "./journal";
import type { JournalEntry } from "./types";
import { encryptClientJournalText, journalWrittenHere, openClientJournalText } from "./vaultCustody";

/**
 * The words of the signed-in person's own journal, saved again after they share it with the family
 * or make it private. Every ordinary save is sealed with the author's own key; only this module
 * sends plain words, and only on a device where the person agreed to it. A server that merely says
 * "this journal is shared" must never be enough.
 * TWIN: Android `ui/JournalShare.kt`, iOS `UI/JournalShare.swift`.
 */

const BATCH = 25; // the server's cap
const PAGE = 200;

const shareKey = (userId: string, familyId: string, memberId: string) =>
  `${JOURNAL_SHARE_PREFIX}${userId}:${familyId}:${memberId}`;

export function journalShareAgreed(userId: string, familyId: string, memberId: string): boolean {
  try {
    return localStorage.getItem(shareKey(userId, familyId, memberId)) === "1";
  } catch {
    return false;
  }
}

export function setJournalShareAgreed(userId: string, familyId: string, memberId: string, agreed: boolean): void {
  try {
    if (agreed) localStorage.setItem(shareKey(userId, familyId, memberId), "1");
    else localStorage.removeItem(shareKey(userId, familyId, memberId));
  } catch {
    /* no storage: this browser asks again */
  }
}

/** The person's own entries whose words are not in the form `visibility` calls for, and that this
 *  device can change. */
export function journalWordsToChange(rows: JournalEntry[], userId: string, visibility: JournalVisibility): JournalEntry[] {
  return rows.filter((row) => {
    if (row.unreadable || !row.updated_at || !row.text.trim() || clinicalTextError(row.text)) return false;
    return visibility === "family"
      ? Boolean(row.encrypted_text) && row.author_user_id === userId && row.sealed_elsewhere === false
      : !row.encrypted_text;
  });
}

/** The person's own entries that `journalWordsToChange` never shares: their words were not sealed for
 *  this journal. Only the author can bring them in, by writing in the entry. */
export function journalWordsFromElsewhere(rows: JournalEntry[], userId: string): JournalEntry[] {
  return rows.filter((row) => row.sealed_elsewhere && row.updated_at && row.author_user_id === userId && row.text.trim());
}

/** Whether words are in the wrong form while this browser has no key to change them with. */
export function journalWordsNeedKey(rows: JournalEntry[], userId: string, visibility: JournalVisibility): boolean {
  return rows.some((row) =>
    visibility === "family" ? Boolean(row.encrypted_text) && row.author_user_id === userId : !row.encrypted_text && Boolean(row.text.trim()),
  );
}

/** Who can see the journal changed while its words were being saved: nothing was stored. */
export function isJournalVisibilityChanged(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409 && (err.detail as { code?: unknown } | null)?.code === "journal_visibility_changed";
}

/** Save every own entry's words in the form `visibility` calls for. Oldest first, so what an
 *  interruption leaves is among the newest entries, where opening the journal finds it. Returns the
 *  entries of the whole journal that are not shared because they came from elsewhere. */
export async function changeJournalWords(
  { userId, familyId, memberId }: { userId: string; familyId: string; memberId: string },
  visibility: JournalVisibility,
  onProgress: (done: number, total: number) => void,
): Promise<JournalEntry[]> {
  const rows: JournalEntry[] = [];
  for (let before: string | undefined; ; before = rows[rows.length - 1]?.entry_date) {
    const page = await api.listJournalEntries(familyId, memberId, { end: "9999-12-30", before, limit: PAGE });
    rows.push(...page);
    if (page.length < PAGE) break;
  }
  const todo = journalWordsToChange(rows, userId, visibility).reverse();
  for (let i = 0; i < todo.length; i += BATCH) {
    onProgress(i, todo.length);
    const entries = await Promise.all(
      todo.slice(i, i + BATCH).map(async (row) => {
        const item = { id: row.id, expected_updated_at: row.updated_at as string };
        if (visibility === "family") return { ...item, text: row.text };
        const place = { familyId, memberId };
        const sealed = await encryptClientJournalText(userId, row.entry_date, row.text, place);
        // The plain copy is about to go: only a sealed one that opens again may replace it.
        const opened = sealed && (await openClientJournalText(userId, row.entry_date, sealed));
        if (!opened || opened.text !== row.text || !journalWrittenHere(opened, place))
          throw new Error("journal words could not be sealed");
        return { ...item, encrypted_text: sealed };
      }),
    );
    // The answer to an earlier batch can change while this runs: the agreement is read each time.
    if (visibility === "family" && !journalShareAgreed(userId, familyId, memberId)) return [];
    await api.saveJournalWords(familyId, memberId, entries);
  }
  return visibility === "family" ? journalWordsFromElsewhere(rows, userId) : [];
}
