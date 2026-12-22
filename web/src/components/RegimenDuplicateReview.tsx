import { useMutation, useQuery } from "@tanstack/react-query";
import { type RefObject, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { regimenItemPath } from "@/lib/linkedItem";
import {
  candidateAmount,
  candidateCourse,
  candidateTitle,
  confirmingDuplicate,
  DUPLICATE_REVIEW_COPY as COPY,
  type DuplicateReview,
  duplicateReview,
  REGIMEN_INTENT_CHANGED,
  savedRegimenEntry,
  sendRegimen,
} from "@/lib/regimenCreation";
import type { Supplement } from "@/lib/types";
import type { FormWriteHandle } from "@/lib/useFormWrite";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatDate } from "@/lib/utils";

/** The entries a person already has under this name, before another is added or a stopped one starts
 *  again. Open while `review` is set. It writes nothing itself: the caller sends the confirmation,
 *  and "Go back" leaves its form as typed. TWIN: Android ui/RegimenDuplicateReview.kt ↔ iOS
 *  UI/RegimenDuplicateReview.swift. */
export function RegimenDuplicateReview({
  familyId,
  review,
  restart = false,
  onConfirm,
  onBack,
  onLeave,
  returnFocus,
}: {
  familyId: string;
  review: DuplicateReview | null;
  restart?: boolean;
  onConfirm: (review: DuplicateReview) => void;
  onBack: () => void;
  /** "View existing" follows its link; this closes what the review stands on. Left out where there
   *  is nowhere to go (onboarding), which hides the links. */
  onLeave?: () => void;
  returnFocus?: RefObject<HTMLElement | null>;
}) {
  useFormatPreferences();
  const members = useQuery({
    queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId), enabled: !!review,
  });
  const person = members.data?.find((m) => m.id === review?.member_id)?.display_name;
  return (
    <Dialog open={!!review} onOpenChange={(open) => { if (!open) onBack(); }}>
      {review && (
        <DialogContent className="max-w-md" onCloseAutoFocus={(e) => {
          if (!returnFocus) return;
          e.preventDefault();
          returnFocus.current?.focus();
        }}>
          <DialogHeader>
            <DialogTitle>
              {restart || !review.candidates[0] ? COPY.restartTitle : COPY.createTitle(candidateTitle(review.candidates[0]))}
            </DialogTitle>
            <DialogDescription>{COPY.support}</DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            {person ? <p className="text-sm font-medium">{COPY.person(person)}</p>
              : members.isPending ? null : <p role="alert" className="text-sm text-destructive">{COPY.personUnavailable}</p>}
            <ul className="space-y-2">
              {review.candidates.map((c) => {
                const course = candidateCourse(c, formatDate);
                return (
                  <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2">
                    <div className="min-w-0 text-sm [overflow-wrap:anywhere]">
                      <p className="font-medium">{c.name}</p>
                      <p className="text-muted-foreground">{candidateAmount(c)}{course && ` · ${course}`}</p>
                    </div>
                    {onLeave && (
                      <Link to={regimenItemPath(c)} onClick={onLeave} aria-label={`${COPY.view}: ${candidateTitle(c)}`}
                        className={buttonVariants({ variant: "outline", size: "sm" })}>{COPY.view}</Link>
                    )}
                  </li>
                );
              })}
            </ul>
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" onClick={onBack}>{COPY.back}</Button>
              <Button type="button" disabled={!person} onClick={() => onConfirm(review)}>{restart ? COPY.restart : COPY.add}</Button>
            </div>
          </div>
        </DialogContent>
      )}
    </Dialog>
  );
}

type Sent = { member_id?: string | null; kind?: string | null };

/** The review a keyed create stopped at, and what its answers do to that attempt: the confirmation
 *  goes under the same key with the same body, and "Go back" reopens the form for editing. `payload`
 *  and `withPayload` reach the create's body inside the form's own snapshot. */
export function createDuplicateReview<B, P extends Sent, R>(
  write: FormWriteHandle<B, R>,
  payload: (body: Readonly<B>) => P,
  withPayload: (body: Readonly<B>, payload: P) => B,
) {
  const attempt = write.snapshot?.body;
  const send = (review: DuplicateReview | null) => withPayload(attempt!, confirmingDuplicate<P>(payload(attempt!), review));
  return {
    review: attempt ? duplicateReview(write.failure, payload(attempt)) : null,
    confirm: (review: DuplicateReview) => {
      const body = send(review);
      write.correct(body);
      void write.submit(body);
    },
    back: () => write.correct(send(null)),
  };
}

/** What a 409 `regimen_intent_changed` says: this attempt was already saved with other
 *  details. */
export function regimenConflictMessage(failure: unknown): string | null {
  return savedRegimenEntry(failure) ? REGIMEN_INTENT_CHANGED : null;
}

/** The way to the entry an already-saved attempt made. */
export function SavedRegimenLink({ failure, kind, onLeave }: { failure: unknown; kind: string; onLeave?: () => void }) {
  const saved = savedRegimenEntry(failure);
  if (!saved) return null;
  return (
    <Link to={regimenItemPath({ ...saved, kind })} onClick={onLeave} className={buttonVariants({ variant: "outline", size: "sm" })}>{COPY.view}</Link>
  );
}

/** A restart's review, held in memory only and dropped with the session. */
export function useAskedReview<T>() {
  const [asked, setAsked] = useState<T | null>(null);
  useEffect(() => {
    const clear = () => setAsked(null);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  return [asked, setAsked] as const;
}

/** Starts a stopped entry again, with the review when the person already has an active one of the
 *  same name. The review never confirms itself. */
export function useRegimenRestart(familyId: string, { onStarted, onError }: { onStarted: () => void; onError: (error: unknown) => void }) {
  const [asked, setAsked] = useAskedReview<{ item: Supplement; review: DuplicateReview }>();
  const mutation = useMutation({
    mutationFn: ({ item, review }: { item: Supplement; review: DuplicateReview | null }) =>
      sendRegimen(confirmingDuplicate({ active: true }, review), (body) => api.updateSupplement(familyId, item.id, body)),
    onSuccess: onStarted,
    onError: (error, { item }) => {
      const review = duplicateReview(error, item);
      if (review) setAsked({ item, review });
      else onError(error);
    },
  });
  const start = (item: Supplement, review: DuplicateReview | null) => {
    setAsked(null);
    mutation.mutate({ item, review });
  };
  return {
    isPending: mutation.isPending,
    start: (item: Supplement) => start(item, null),
    dialog: (
      <RegimenDuplicateReview familyId={familyId} review={asked?.review ?? null} restart
        onConfirm={(review) => start(asked!.item, review)}
        onBack={() => setAsked(null)} onLeave={() => setAsked(null)} />
    ),
  };
}
