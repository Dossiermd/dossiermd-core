import { useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import {
  MARK_REVIEW_COMPLETE, REFRESH_SUGGESTIONS, REOPEN_REVIEW, REVIEW_CHANGED_MESSAGE, REVIEW_HELPER, REVIEW_MARK_FAILED,
  REVIEW_REOPEN_FAILED, completeReviewBody, panelSavedMessage, reopenReviewBody, documentReviewRefusalMessage, documentReviewRefusalOf,
  reviewStatusLabel, type ReviewPin,
} from "@/lib/documentReview";
import type { DocumentMeta } from "@/lib/types";

/**
 * The ONE document-review control: "Mark review complete" with the version the review
 * was opened at, "Reopen review", and the two 409 refusals in the server's words. The host owns
 * the pin (scoped to session, login, family and document) and the refresh; this section never
 * reads a preview, queues nothing and never retries on its own. Twins: Android
 * ui/DocumentReviewSection.kt ↔ iOS UI/DocumentReviewSection.swift; logic in lib/documentReview.ts.
 */
export function DocumentReviewSection({
  familyId, document, pin, scopeKey, isCurrent, settling, panelSaved, onRetire, onRefresh, onReviewed,
}: {
  familyId: string;
  /** The latest server-confirmed metadata (its stamp is the status shown). */
  document: DocumentMeta;
  /** null until the host has pinned this scope from a fresh read. */
  pin: ReviewPin | null;
  /** Changes whenever the session, login, family or document changes. */
  scopeKey: string;
  /** Whether an answer sent under `key` still belongs on screen (the host's live scope); a late
   *  answer for an older scope, a signed-out session or a left page is dropped. */
  isCurrent: (key: string) => boolean;
  /** Suggestions or the pin read are still loading: completion and refresh wait for them. */
  settling: boolean;
  /** A lab panel was saved during this visit (a save never changes review). */
  panelSaved: boolean;
  onRetire: () => void;
  onRefresh: () => void;
  onReviewed: (document: DocumentMeta) => void;
}) {
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => setMessage(null), [scopeKey]);

  const review = useMutation({
    mutationFn: (v: { key: string; body: Parameters<typeof api.updateDocument>[2] }) =>
      api.updateDocument(familyId, document.id, v.body),
    retry: false,
    onSuccess: (out, v) => {
      if (!isCurrent(v.key)) return;
      setMessage(null);
      onReviewed(out);
    },
    onError: (err, v) => {
      if (!isCurrent(v.key)) return;
      const refusal = documentReviewRefusalOf(err);
      if (refusal === "document_review_changed") { setMessage(null); onRetire(); return; }
      setMessage(refusal ? documentReviewRefusalMessage(refusal) : v.body.extraction_reviewed ? REVIEW_MARK_FAILED : REVIEW_REOPEN_FAILED);
    },
  });

  const status = reviewStatusLabel(document);
  const stale = pin?.stale === true;
  // A pin read that did not land leaves the version unknown: offer the same re-read.
  const needsRefresh = stale || (pin === null && !settling);
  const body = pin ? completeReviewBody(pin) : null;
  const busy = review.isPending;

  return (
    <SectionCard label="Review" className="mt-5">
      {status && <p role="status" className="text-sm font-medium">{status}</p>}
      {panelSaved && <p role="status" className="text-sm text-muted-foreground">{panelSavedMessage(document)}</p>}
      {stale && <p role="alert" className="text-sm text-destructive">{REVIEW_CHANGED_MESSAGE}</p>}
      {needsRefresh && (
        <Button variant="outline" className="mt-2" onClick={onRefresh} disabled={settling}>
          {settling && <Spinner className="size-4" />}
          {REFRESH_SUGGESTIONS}
        </Button>
      )}
      <WriteGate>
        {status ? (
          <Button variant="outline" className="mt-2" disabled={busy}
            onClick={() => { if (isCurrent(scopeKey)) review.mutate({ key: scopeKey, body: reopenReviewBody() }); }}>
            {busy && <Spinner className="size-4" />}
            {REOPEN_REVIEW}
          </Button>
        ) : (
          <div className="mt-1 space-y-2">
            <p className="text-sm text-muted-foreground">{REVIEW_HELPER}</p>
            <Button disabled={!body || settling || busy}
              onClick={() => { if (body && isCurrent(scopeKey)) review.mutate({ key: scopeKey, body }); }}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              {MARK_REVIEW_COMPLETE}
            </Button>
          </div>
        )}
      </WriteGate>
      {message && <p role="alert" className="mt-2 text-sm text-destructive">{message}</p>}
    </SectionCard>
  );
}
