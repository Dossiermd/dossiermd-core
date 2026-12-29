import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { readState, sectionReadError } from "@/lib/readState";

/** The Insurance editors' "Covers" picker, with a "Whole family" option. A recorded duplicate of
 *  the canonical components/MemberSelect (which has no whole-family choice), moved here unchanged
 *  from pages/InsurancePage.tsx (tracked as an issue). */
export function MemberSelect({ familyId, value, onChange }: { familyId: string; value: string; onChange: (v: string) => void }) {
  const members = useQuery({ queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId), enabled: !!familyId });
  return (
    <Field label="Covers" htmlFor="ins-member">
      <Select id="ins-member" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Whole family</option>
        {(members.data ?? []).map((m) => (
          <option key={m.id} value={m.id}>
            {m.display_name}
          </option>
        ))}
      </Select>
    </Field>
  );
}

/** What every Insurance editor says under its title. */
export const ENCRYPTED_NOTE = "Your medical data is encrypted with a key unique to your family.";

/** `id` when `list` offers it, else "" (none): a link shows, and is sent, only while its record is known.
 *  The editors keep the record's own id and ask this at each use, so a link its list didn't hold yet
 *  comes back when the list grows. TWIN: Android ui/InsuranceScreen.kt ↔ iOS Screens/InsuranceDialogs.swift. */
export function offered(id: string, list: readonly { id: string }[]): string {
  return list.some((x) => x.id === id) ? id : "";
}

/** The slice of a list query `ListsWaitDialog` waits for. */
export interface ListQuery {
  data: unknown;
  isError: boolean;
  isFetching: boolean;
  refetch: () => unknown;
}

/**
 * What a host shows instead of the claim or expense editor while the lists its Policy and Claim
 * choices come from aren't known. The editor shows a link its list doesn't hold as none, so on a
 * list still loading, or one that failed, a save would clear the record's link unseen — and an
 * empty list reads as "you have none". Under the given title it waits (the canonical spinner) or
 * says the lists didn't load, with Try again for the ones that failed, and Cancel.
 *
 * The host decides "known" with `readState`, so a failed re-read keeps the last list and an open
 * editor is never swapped back out. One concept, one component: the Inbox's drafts
 * (components/inbox/RecordDrafts.tsx) and the Insurance page's edits both open it.
 */
export function ListsWaitDialog({
  title,
  subject,
  lists,
  onClose,
}: {
  title: string;
  /** Names the lists in the failure line (`sectionReadError`): "your insurance policies". */
  subject: string;
  lists: readonly ListQuery[];
  onClose: () => void;
}) {
  const failed = lists.filter((q) => readState(q).state === "unavailable");
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        {failed.length > 0 ? (
          <LoadError
            title={sectionReadError(subject)}
            onRetry={() => failed.forEach((q) => void q.refetch())}
            retrying={failed.some((q) => q.isFetching)}
          />
        ) : (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        )}
        <div className="flex justify-end">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
