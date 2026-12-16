import { useFeatureInfiniteQuery } from "@/lib/useFeatureQuery";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { api, isUnreachable } from "@/lib/api";
import { EvidenceButtons } from "./ExplanationContent";
import { recordExplanationEvidenceNumbers, recordExplanationTitle, recordExplanationDate } from "@/lib/recordExplanationPresentation";
import type { Schemas } from "@/lib/schema";

type Artifact = Schemas["ExplanationOut"];

/** One confirmed-write path for reader controls and the person's saved-question list. */
export function useSaveAppointmentQuestions(familyId: string, scope: string, sessionKey: readonly string[], allowed: boolean) {
  const client = useQueryClient();
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const identity = useRef(scope); identity.current = scope;
  useEffect(() => {
    controller.current?.abort(); setPendingId(null);
    return () => {controller.current?.abort();};
  }, [scope, allowed]);
  useEffect(() => {setError(null);}, [scope]);
  async function save(artifact: Artifact, index: number, saved: boolean) {
    if (!allowed || pendingId || !artifact.result || artifact.result.mode !== "explanation") return;
    const previous = artifact.result.saved_question_indices ?? [];
    const indices = saved ? [...new Set([...previous, index])] : previous.filter(value => value !== index);
    if (artifact.result.statements[index]?.section !== "questions") return;
    if (indices.length > 3) {setError("Save up to three questions with each explanation. Remove one before adding another."); return;}
    const abort = new AbortController(), startedScope = scope;
    controller.current?.abort(); controller.current = abort; setPendingId(artifact.id); setError(null);
    let confirmed = false;
    try {
      await api.saveRecordExplanationQuestions(familyId, artifact.id, indices, abort.signal);
      confirmed = true;
      // A write response is never used as a source of newly displayed plaintext.
      const fresh = await api.getRecordExplanation(familyId, artifact.id, abort.signal);
      if (abort.signal.aborted || identity.current !== startedScope) return;
      const primary = artifact.result.sources[0];
      if (primary) client.setQueryData(["record-explanations", familyId, `${primary.source.kind}:${primary.source.id}`, ...sessionKey, "result", fresh.id], fresh);
      await client.invalidateQueries({queryKey: ["record-explanations", familyId, "saved-questions"]});
    } catch (err) {
      if (!abort.signal.aborted && identity.current === startedScope) {
        // A change DossierMD confirmed did not fail: only the re-read after it did, and the
        // invalidation below shows that read's own error with a retry. An answer that never came
        // says so (offline, or it may have gone through); "could not" is for a refusal.
        setError(confirmed ? null : isUnreachable(err) ? (err as Error).message : "The saved questions could not be updated. Try again.");
        // Invalidation rechecks access, hiding retained plaintext while fetching.
        void client.invalidateQueries({queryKey: ["record-explanations", familyId]});
      }
    } finally {if (!abort.signal.aborted && identity.current === startedScope) setPendingId(null);}
  }
  return {save, pendingId, error};
}

export function SavedAppointmentQuestions({familyId, memberId, sessionKey, canEdit, saving, onSave, error, onOpen, onEvidence, onBack, onChecking, active, suspended, evidenceArtifactId}: {
  active: boolean; suspended: boolean; evidenceArtifactId?: string;
  familyId: string; memberId: string; sessionKey: readonly string[]; canEdit: boolean; saving: boolean; error: string | null;
  onSave: (artifact: Artifact, index: number, saved: boolean) => void;
  onOpen: (id: string, source: Schemas["SourceRef"]) => void;
  onEvidence: (evidence: Schemas["EvidenceBlock"], source: Schemas["SourceSnapshot"], artifactId: string) => void; onBack: () => void; onChecking: (pending: boolean, denied: boolean) => void;
}) {
  const pages = useFeatureInfiniteQuery([], {
    queryKey: ["record-explanations", familyId, "saved-questions", memberId, ...sessionKey], initialPageParam: undefined as string | undefined,
    queryFn: ({pageParam, signal}) => api.listSavedRecordExplanationQuestions(familyId, memberId, pageParam, signal),
    getNextPageParam: last => last.next_cursor ?? undefined, enabled: active,
  });
  const checking = useRef(onChecking); checking.current = onChecking;
  const items = !pages.isError && (!pages.isFetching || pages.isFetchingNextPage)
    ? [...new Map((pages.data?.pages.flatMap(page => page.items) ?? []).filter(item => item.result?.sources[0]?.member_id === memberId).map(item => [item.id, item])).values()] : [];
  const evidenceMissing = active && !pages.isFetching && pages.isSuccess &&
    !!evidenceArtifactId && !items.some(item => item.id === evidenceArtifactId);
  useEffect(() => {checking.current(pages.isFetching, pages.isError || evidenceMissing);}, [pages.isFetching, pages.isError, evidenceMissing]);
  if (!active || suspended) return null;
  return <section className="space-y-4" aria-label="Saved appointment questions">
    <Button variant="outline" onClick={onBack}>Back to explanation</Button>
    <h3 className="font-semibold">Saved appointment questions</h3>
    <p className="text-sm">Saved with this explanation. These selections are shared with people who already have access to it.</p>
    {error && <p role="alert">{error}</p>}
    {pages.isError && <p role="alert">Saved questions are unavailable. <Button variant="ghost" onClick={() => void pages.refetch()}>Try again</Button></p>}
    {pages.isFetching && <p role="status">Checking saved questions…</p>}
    {!pages.isFetching && !pages.isError && !items.length && <p>No saved questions on this page.</p>}
    {items.map(item => <article key={item.id} className="space-y-2 rounded-lg border p-3">
      <p className="font-semibold">{recordExplanationTitle(item.result!.sources[0]).title}</p>
      <p className="text-xs text-muted-foreground">{recordExplanationDate(item.result!.sources[0])}</p>
      {(item.result!.saved_question_indices ?? []).map(index => {
        const question = item.result!.statements[index];
        return <div key={index} className="space-y-2"><p>{question.text}</p>
          <EvidenceButtons blocks={item.result!.sources.flatMap(source => source.blocks).filter(block => question.evidence_ids.includes(block.id))} numbers={recordExplanationEvidenceNumbers(item.result!.sources)} label="saved question" onEvidence={evidence => {
            const source = item.result!.sources.find(source => source.source.kind === evidence.source.kind && source.source.id === evidence.source.id);
            if (source) onEvidence(evidence, source, item.id);
          }} />
          {canEdit && <Button variant="outline" size="sm" disabled={saving} onClick={() => onSave(item, index, false)}>Remove saved question</Button>}
        </div>;
      })}
      <Button variant="ghost" onClick={() => onOpen(item.id, item.result!.sources[0].source)}>Open saved explanation</Button>
    </article>)}
    {pages.hasNextPage && <Button variant="outline" disabled={pages.isFetching} onClick={() => void pages.fetchNextPage()}>Show more saved questions</Button>}
  </section>;
}
