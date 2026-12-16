import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import type { JournalVisibility } from "@/lib/journal";

/**
 * Who can see this journal — shown to the AUTHOR only.
 *
 * A diary is private by default; only its author may open it to the family, and sharing
 * grants READ only. A unit owner/admin deliberately cannot flip this for another adult —
 * that is the whole point of the control.
 *
 * The copy deliberately does NOT claim nobody else can read it: every entry is encrypted
 * under the FAMILY key, so whoever holds the recovery phrase can restore a backup and read
 * it. This is an authorization boundary, not a cryptographic one — and the bug this
 * feature fixed was copy that overclaimed, so overclaiming differently would be no better.
 */
export function JournalVisibilityCard({
  familyId,
  memberId,
  value,
  unitName,
}: {
  familyId: string;
  memberId: string;
  value: JournalVisibility;
  unitName: string;
}) {
  const qc = useQueryClient();
  const shared = value === "family";

  const save = useMutation({
    mutationFn: (next: JournalVisibility) => api.setJournalVisibility(familyId, memberId, next),
    onSuccess: (_res, next) => {
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      toast.success(
        next === "family" ? "Shared with " + unitName : "Your journal is private again",
      );
    },
    onError: (e) =>
      toast.error(e instanceof ApiError ? e.message : "Could not change who can see this."),
  });

  return (
    <SectionCard label="Who can see this">
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          {shared ? (
            <>
              Anyone in <span className="font-medium text-foreground">{unitName}</span> can read
              your entries. Only you can write them.
            </>
          ) : (
            <>Only you can open this journal in the app.</>
          )}
        </p>
        <Button
          variant="outline"
          size="sm"
          disabled={save.isPending}
          onClick={() => save.mutate(shared ? "private" : "family")}
        >
          {save.isPending && <Spinner className="size-4" />}
          {shared ? "Make it private again" : "Share with " + unitName}
        </Button>
        <p className="text-xs text-muted-foreground">
          Sharing lets them read, never write. Whoever holds this family&rsquo;s recovery phrase
          can still restore a backup containing it.
        </p>
      </div>
    </SectionCard>
  );
}
