import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { JOURNAL_ELSEWHERE_COPY, JOURNAL_SHARE_COPY, type JournalVisibility } from "@/lib/journal";
import {
  changeJournalWords,
  isJournalVisibilityChanged,
  journalShareAgreed,
  journalWordsFromElsewhere,
  journalWordsNeedKey,
  journalWordsToChange,
  setJournalShareAgreed,
} from "@/lib/journalWords";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { JournalEntry } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { hasJournalKey, mustSealOwnJournal } from "@/lib/vaultCustody";

/**
 * Who can see this journal — shown to the AUTHOR (or an unclaimed person's caregiver) only.
 *
 * A diary is private by default; only its author may open it to the family, and sharing
 * grants READ only. A unit owner/admin deliberately cannot flip this for another adult —
 * that is the whole point of the control.
 *
 * The author's words are sealed with their own key, so sharing also saves them again in a form
 * the family can read, and making the journal private seals them again (lib/journalWords.ts).
 * The card finishes either one when the journal is next opened. That includes words a caregiver
 * wrote before the person claimed the journal. Until then those stay unsealed, so the copy doesn't
 * claim nobody else can read them.
 */
export function JournalVisibilityCard({
  familyId,
  memberId,
  memberName,
  value,
  unitName,
  authorUserId,
  entries,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  value: JournalVisibility;
  unitName: string;
  /** The signed-in user when this journal is their own; null for a caregiver. */
  authorUserId: string | null;
  /** The entries on screen: what is still in the wrong form shows here. */
  entries: JournalEntry[];
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const shared = value === "family";
  const [asking, setAsking] = useState(false);
  const [progress, setProgress] = useState<[number, number] | null>(null);
  const [key, setKey] = useState<"here" | "missing" | null>(null);
  /** What the last sharing left out, also from before the entries on screen. */
  const [leftOut, setLeftOut] = useState<JournalEntry[]>([]);
  /** What this card last switched to, until the people list says the same. */
  const switchedTo = useRef<JournalVisibility | null>(null);
  const agreed = authorUserId !== null && journalShareAgreed(authorUserId, familyId, memberId);

  // `switched`: the person changed who can see the journal. Without it, only the words are finished.
  const save = useMutation({
    mutationFn: async ({ next, switched }: { next: JournalVisibility; switched: boolean }) => {
      if (switched) {
        await api.setJournalVisibility(familyId, memberId, next);
        switchedTo.current = next;
      }
      if (!authorUserId) return;
      if (switched) setJournalShareAgreed(authorUserId, familyId, memberId, next === "family");
      if (!(await hasJournalKey(authorUserId))) {
        if (switched && mustSealOwnJournal(authorUserId)) throw new Error(JOURNAL_SHARE_COPY.noKey);
        return;
      }
      try {
        setLeftOut(
          await changeJournalWords({ userId: authorUserId, familyId, memberId }, next, (done, total) =>
            setProgress([done, total]),
          ),
        );
      } catch (err) {
        if (isJournalVisibilityChanged(err)) setJournalShareAgreed(authorUserId, familyId, memberId, false);
        throw new Error(JOURNAL_SHARE_COPY.failed);
      }
    },
    onSuccess: (_res, { next, switched }) => {
      if (switched)
        toast.success(next === "family" ? "Shared with " + unitName : authorUserId ? "Your journal is private again" : "The journal is private again");
    },
    onError: (e, { switched }) => {
      // A finish that nobody asked for stays quiet: the card still says what is left.
      const own: string[] = [JOURNAL_SHARE_COPY.failed, JOURNAL_SHARE_COPY.noKey];
      if (switched) toast.error(e instanceof ApiError || own.includes(e.message) ? e.message : "Could not change who can see this.");
    },
    onSettled: async () => {
      setProgress(null);
      setAsking(false);
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["members", familyId] }),
        qc.invalidateQueries({ queryKey: ["journal", familyId, memberId] }),
      ]);
    },
  });

  useEffect(() => {
    let live = true;
    if (authorUserId)
      void hasJournalKey(authorUserId).then((has) => live && setKey(has ? "here" : mustSealOwnJournal(authorUserId) ? "missing" : null));
    return () => { live = false; };
  }, [authorUserId, entries]);

  const left = authorUserId && key === "here" ? journalWordsToChange(entries, authorUserId, value) : [];
  const older = leftOut.filter((e) => e.member_id === memberId && !entries.some((shown) => shown.id === e.id));
  const elsewhere = authorUserId && shared ? journalWordsFromElsewhere([...entries, ...older], authorUserId) : [];
  const latest = elsewhere.map((e) => e.entry_date).sort().pop();
  const leftKey = left.map((e) => `${e.id}@${e.updated_at}`).join();
  const tried = useRef("");
  useEffect(() => {
    if (!authorUserId || save.isPending) return;
    if (switchedTo.current && switchedTo.current !== value) return;
    switchedTo.current = null;
    // This device agreed to one sharing, not to the next.
    if (!shared) setJournalShareAgreed(authorUserId, familyId, memberId, false);
    const attempt = `${value}:${leftKey}`;
    if (!leftKey || tried.current === attempt || (shared && !journalShareAgreed(authorUserId, familyId, memberId))) return;
    tried.current = attempt;
    save.mutate({ next: value, switched: false });
  }, [authorUserId, familyId, memberId, shared, value, leftKey, save.isPending, save.mutate]);

  const copy = JOURNAL_SHARE_COPY;
  return (
    <SectionCard label="Who can see this">
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          {shared ? (
            <>
              Anyone in <span className="font-medium text-foreground">{unitName}</span> can read{" "}
              {authorUserId ? "your entries. Only you can write them." : "these entries."}
            </>
          ) : (
            authorUserId && <>Only you can open this journal in the app.</>
          )}
          {!authorUserId && (
            <> Caregivers with editing access can read and write until {memberName} has their own account.</>
          )}
        </p>
        {save.isPending && progress && !asking ? (
          <p role="status" className="text-sm text-muted-foreground">
            {(save.variables.next === "family" ? copy.sharing : copy.locking)(...progress)}
          </p>
        ) : left.length > 0 && !save.isPending ? (
          <div className="space-y-2">
            <p className="text-sm">{shared ? copy.notShared : copy.notLocked}</p>
            <Button
              size="sm"
              onClick={() => (shared && !agreed ? setAsking(true) : save.mutate({ next: value, switched: true }))}
            >
              {shared ? copy.shareHere : copy.lockHere}
            </Button>
          </div>
        ) : authorUserId && key === "missing" && journalWordsNeedKey(entries, authorUserId, value) ? (
          <p className="text-sm">{copy.noKey}</p>
        ) : null}
        {latest && <p className="text-sm">{JOURNAL_ELSEWHERE_COPY.notShared(elsewhere.length, formatDate(latest))}</p>}
        <Button
          variant="outline"
          size="sm"
          disabled={save.isPending}
          onClick={() => (shared || !authorUserId ? save.mutate({ next: shared ? "private" : "family", switched: true }) : setAsking(true))}
        >
          {save.isPending && <Spinner className="size-4" />}
          {shared ? "Make it private again" : "Share with " + unitName}
        </Button>
        <p className="text-xs text-muted-foreground">
          Sharing lets them read, never write. Whoever holds this family&rsquo;s recovery phrase
          can still restore a backup containing it.
        </p>
      </div>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={copy.title(unitName)}
        description={copy.body(unitName)}
        confirmLabel={copy.confirm}
        loading={save.isPending}
        onConfirm={() => save.mutate({ next: "family", switched: true })}
      >
        {progress && <p role="status" className="text-sm text-muted-foreground">{copy.sharing(...progress)}</p>}
      </ConfirmDialog>
    </SectionCard>
  );
}
