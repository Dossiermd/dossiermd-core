import { explanationReadFlags } from "@/lib/recordExplanations";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "@/lib/api";
import { readState, sectionReadError } from "@/lib/readState";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { DocumentPreview } from "@/components/DocumentPreview";
import { PollReadError } from "@/components/PollReadError";
import { useFeatureFlags } from "@/lib/featureFlags";
import { OriginalSourceFields } from "./ExplanationContent";
import { readDidNotComeBack } from "@/lib/readFailure";

export function useExplanationSubject(familyId: string, memberId: string | undefined, active: boolean) {
  const { user } = useAuth();
  const members = useQuery({
    queryKey: ["record-explanation-source", familyId, "members", user?.id, String(sessionIdentity())],
    queryFn: () => api.listMembers(familyId),
    enabled: active && !!memberId,
  });
  // "Unavailable" only from a list that answered; until then the neutral label Android and iOS use.
  const read = readState(members);
  if (read.state !== "known") return "Person in this family";
  return read.value.find((member) => member.id === memberId)?.display_name ?? "Record subject unavailable";
}

/** Reads the authorized current source, never the selected snapshot of a saved result. */
export function OriginalRecordFields({ familyId, source, excluded }: {
  familyId: string; source: Schemas["SourceRef"]; excluded: boolean;
}) {
  const { user } = useAuth();
  const [epoch, setEpoch] = useState(sessionIdentity);
  useEffect(() => {
    const cleared = () => setEpoch(sessionIdentity());
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
  }, []);
  const preview = useFeatureQuery(explanationReadFlags(source), {
    queryKey: ["record-explanation-source", familyId, source.kind, source.id, user?.id ?? "signed-out", String(epoch)],
    queryFn: ({ signal }) => api.recordExplanationSource(familyId, source, signal),
    enabled: !excluded,
  });
  const subjectLabel = useExplanationSubject(familyId, preview.data?.source?.member_id, !excluded);
  if (excluded) return <p>This source is marked private and cannot be processed.</p>;
  if (preview.isFetching) return <p>Loading original fields…</p>;
  if (preview.isError && readDidNotComeBack(preview.error)) {
    return <PollReadError message={sectionReadError("this record's original fields")} onRetry={() => void preview.refetch()} checking={false} />;
  }
  if (preview.isError || !preview.data?.source) return <p>The original fields are unavailable.</p>;
  return <OriginalSourceFields source={preview.data.source} subjectLabel={subjectLabel} />;
}

/** Source-aware canonical original reader; a related file never reuses a primary preview. */
export function ExplanationOriginal({familyId, source, excluded}: {familyId: string; source: Schemas["SourceRef"]; excluded: boolean}) {
  const flag = useFeatureFlags();
  const { user } = useAuth();
  const document = useFeatureQuery(explanationReadFlags(source), {
    queryKey: ["record-explanation-source", familyId, "original-document", source.id, user?.id, String(sessionIdentity())],
    queryFn: ({ signal }) => api.getDocument(familyId, source.id, signal),
    enabled: !excluded && source.kind === "document",
  });
  if (source.kind !== "document") return <OriginalRecordFields familyId={familyId} source={source} excluded={excluded} />;
  if (!excluded && document.isError && readDidNotComeBack(document.error)) {
    return <PollReadError message={sectionReadError("the original file")} onRetry={() => void document.refetch()} checking={document.isFetching} />;
  }
  if (excluded || document.isError) return <p>The original file is unavailable.</p>;
  if (document.isFetching || !document.data) return <p>Loading original file…</p>;
  return <DocumentPreview key={source.id} familyId={familyId} doc={document.data} fill allowDicom={flag("imaging_viewer")} fallback={<OriginalRecordFields familyId={familyId} source={source} excluded={excluded} />} />;
}
