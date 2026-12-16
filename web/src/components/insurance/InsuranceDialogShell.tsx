import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { readState, sectionReadError } from "@/lib/readState";
import { parseNumber } from "@/lib/utils";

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

/** The policy / claim / expense dialog frame. A create renders its `trigger`; an edit, or a host
 *  that opens the dialog itself, passes none. */
export function DialogShell({
  trigger,
  existing,
  open,
  onOpenChange,
  title,
  children,
  onSubmit,
  valid,
  pending,
  submitLabel,
  locked = false,
  errorId,
  recovery,
}: {
  trigger?: ReactNode;
  existing: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  children: ReactNode;
  onSubmit: () => void;
  valid: boolean;
  pending: boolean;
  submitLabel: string;
  /** A create's unresolved save: every field is read-only until the person resolves it. */
  locked?: boolean;
  /** The id the recovery panel carries, named by the form's `aria-describedby`. */
  errorId?: string;
  /** The create's form-write recovery panel (retry / review), under the fields. */
  recovery?: ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {!existing && trigger ? <DialogTrigger asChild>{trigger}</DialogTrigger> : null}
      <DialogContent>
        <form
          aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) onSubmit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>Your medical data is encrypted with a key unique to your family.</DialogDescription>
          </DialogHeader>
          <fieldset disabled={locked} className="mt-4 min-w-0 space-y-4">
            {children}
            <Button type="submit" className="w-full" disabled={!valid || pending}>
              {pending && <Spinner className="size-4 text-primary-foreground" />}
              {submitLabel}
            </Button>
          </fieldset>
          {recovery}
        </form>
      </DialogContent>
    </Dialog>
  );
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
 * choices come from aren't known. The editor seeds a link its list doesn't hold as none, so on a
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

export function num(s: string): number | null {
  return parseNumber(s);
}
