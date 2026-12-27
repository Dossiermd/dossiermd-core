import { withAbortSignals } from "@/lib/abortSignals";
import { useFeatureQuery, useFeatureInfiniteQuery } from "@/lib/useFeatureQuery";
import { useFeatureReadGate, useFeatureFlags } from "@/lib/featureFlags";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { FocusRef } from "@dossiermd/shared/ui/focus";
import { useRouteFocus } from "@/components/RouteFocus";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { recordExplanationTitle, recordExplanationDate } from "@/lib/recordExplanationPresentation";
import { recordDateLabel } from "@/lib/records";
import { ComparisonPicker } from "./ComparisonPicker";
import { SavedAppointmentQuestions, useSaveAppointmentQuestions } from "./SavedAppointmentQuestions";
import { SourceSelection } from "./SourceSelection";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import { api, isUnreachable, LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { documentName } from "@/lib/documents";
import { readDidNotComeBack } from "@/lib/readFailure";
import { pageLeftPrivateOut } from "@/lib/privateOmitted";
import { readState, sectionReadError } from "@/lib/readState";
import {
  explanationReasonCopy,
  explanationReadFlags,
  hasPrimarySelection,
  pollInterval,
  recordExplanationKey,
} from "@/lib/recordExplanations";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { ExplanationContent } from "./ExplanationContent";
import { RelatedRecordPicker, type RelatedSourceOption } from "./RelatedRecordPicker";
import { useExplanationSubject } from "./OriginalRecordFields";
import { SourceEvidence } from "./SourceEvidence";

type SourceRef = Schemas["SourceRef"];

/** The next page's offset. A page that left private entries out can be short, or empty, without
 *  being the last. */
const nextPickerPage = (familyId: string, resource: string) => (last: unknown[], pages: unknown[][]) =>
  last.length === 200 || pageLeftPrivateOut(familyId, resource, (pages.length - 1) * 200) ? pages.length * 200 : undefined;

export function RecordExplanationPanel({
  familyId,
  source,
  excluded,
  active,
  onOpenSource,
  requestedId, onOpenSaved, onTitle, fallbackFocusRef,
}: {
  familyId: string;
  fallbackFocusRef?: FocusRef;
  source: SourceRef;
  excluded: boolean;
  active: boolean;
  requestedId?: string;
  onOpenSaved?: (id: string, source: SourceRef) => void;
  onTitle?: (title: string) => void;
  onOpenSource?: (source: Schemas["SourceSnapshot"]) => void;
}) {
  const { fallbackRef } = useRouteFocus();
  const queryClient = useQueryClient();
  const { canEdit } = useUnitRole();
  const { user } = useAuth();
  const [sessionEpoch, setSessionEpoch] = useState(() => sessionIdentity());
  const [selectedBlockIds, setSelectedBlockIds] = useState<string[]>([]);
  const [related, setRelated] = useState<SourceRef[]>([]);
  const [explanationId, setExplanationId] = useState<string | null>(null);
  const [selectedEvidence, setSelectedEvidence] = useState<Schemas["EvidenceBlock"] | null>(null);
  const [editing, setEditing] = useState(false);
  const [comparing, setComparing] = useState(false);
  const [savedQuestionsOpen, setSavedQuestionsOpen] = useState(false);
  const [savedEvidencePending, setSavedEvidencePending] = useState(false);
  const [evidenceOwner, setEvidenceOwner] = useState<{id: string; savedList: boolean} | null>(null);
  const [evidenceSource, setEvidenceSource] = useState<Schemas["SourceSnapshot"] | null>(null);
  const readerScroll = useRef<{element: HTMLElement; top: number} | null>(null);
  const citationButton = useRef<HTMLElement | null>(null);
  const citationPosition = useRef<{label: string; index: number} | null>(null);
  const openEvidence = (evidence: Schemas["EvidenceBlock"], source?: Schemas["SourceSnapshot"], savedArtifactId?: string) => {
    const ownerId = savedArtifactId ?? current?.id;
    setEvidenceOwner(ownerId ? {id: ownerId, savedList: !!savedArtifactId} : null);
    citationButton.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const element = citationButton.current?.closest<HTMLElement>("[data-record-reader]");
    readerScroll.current = element ? {element, top: element.scrollTop} : null;
    const label = citationButton.current?.getAttribute("aria-label");
    citationPosition.current = label && element ? {label, index: [...element.querySelectorAll<HTMLElement>("button")].filter(button => button.getAttribute("aria-label") === label).indexOf(citationButton.current!)} : null;
    setEvidenceSource(source ?? current?.result?.sources.find(item => item.source.kind === evidence.source.kind && item.source.id === evidence.source.id) ?? null);
    setSelectedEvidence(evidence);
  };
  const closeEvidence = () => {
    setSelectedEvidence(null);
  };
  const discovered = useRef(false);
  const editorHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (editing) editorHeading.current?.focus(); }, [editing]);
  const [startedAt, setStartedAt] = useState(0);
  const initialisedRelated = useRef(new Map<string, string[]>());
  const initialisedPrimary = useRef<string | null>(null);
  const postController = useRef<AbortController | null>(null);
  const requestEpoch = useRef(0);
  const sourceIdentity = `${source.kind}:${source.id}`;
  const contextIdentity = `${user?.id ?? "signed-out"}:${sessionEpoch}:${familyId}:${sourceIdentity}`;
  const sessionKey = [user?.id ?? "signed-out", String(sessionEpoch)] as const;

  useEffect(() => {
    const sessionChanged = () => {
      requestEpoch.current += 1;
      postController.current?.abort();
      postController.current = null;
      setSelectedBlockIds([]);
      setRelated([]);
      setExplanationId(null);
      setSelectedEvidence(null);
      setStartedAt(0);
      setEditing(false); setComparing(false); setSavedQuestionsOpen(false); setEvidenceSource(null);
      discovered.current = false;
      initialisedRelated.current.clear();
      initialisedPrimary.current = null;
      setSessionEpoch(sessionIdentity());
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, sessionChanged);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, sessionChanged);
  }, []);

  useEffect(() => {
    requestEpoch.current += 1;
    postController.current?.abort();
    postController.current = null;
    setSelectedBlockIds([]);
    setRelated([]);
    setExplanationId(null);
    setSelectedEvidence(null);
    setStartedAt(0);
    setEditing(false); setComparing(false); setSavedQuestionsOpen(false); setEvidenceSource(null);
    discovered.current = false;
    initialisedRelated.current.clear();
    initialisedPrimary.current = null;
    return () => {
      requestEpoch.current += 1;
      postController.current?.abort();
      void queryClient.cancelQueries({ queryKey: ["record-explanations", familyId] });
      void queryClient.cancelQueries({ queryKey: ["record-explanation-source", familyId] });
    };
  }, [contextIdentity, familyId, queryClient]);

  const capability = useQuery({
    queryKey: ["record-explanation-capability", familyId, ...sessionKey],
    queryFn: ({ signal }) => api.recordExplanationCapability(familyId, signal),
    enabled: active,
    staleTime: 5 * 60_000,
  });
  const preview = useFeatureQuery(explanationReadFlags(source), {
    queryKey: ["record-explanation-source", familyId, source.kind, source.id, ...sessionKey],
    queryFn: ({ signal }) => api.recordExplanationSource(familyId, source, signal),
    enabled: active && !excluded,
  });

  const manifest = preview.isError ? undefined : preview.data?.source;
  const canWrite = canEdit && !user?.is_demo;
  const memberIdentity = manifest?.member_id ?? "";
  const previousMember = useRef<string | null>(null);
  useEffect(() => {
    if (!manifest) return;
    if (previousMember.current && previousMember.current !== manifest.member_id) {
      requestEpoch.current += 1; postController.current?.abort();
      setRelated([]); setExplanationId(null); setSelectedEvidence(null); setEvidenceSource(null);
      setComparing(false); setSavedQuestionsOpen(false); setEditing(false);
      initialisedRelated.current.clear(); initialisedPrimary.current = null; discovered.current = false;
    }
    previousMember.current = manifest.member_id;
  }, [manifest]);
  useEffect(() => { onTitle?.(manifest && !preview.isFetching ? recordExplanationTitle(manifest).title : "Help me understand this record"); }, [manifest, preview.isFetching, onTitle]);
  useEffect(() => {if (requestedId) {discovered.current = true; setExplanationId(requestedId);}}, [requestedId]);
  useEffect(() => {
    if (!preview.isSuccess || discovered.current) return;
    discovered.current = true;
    if (requestedId) setExplanationId(requestedId);
    else if (preview.data.latest_result_id) setExplanationId(preview.data.latest_result_id);
  }, [preview.isSuccess, preview.data, requestedId]);
  useEffect(() => {
    if (!manifest) return;
    const revisionIdentity = `${manifest.source.kind}:${manifest.source.id}:${manifest.revision}`;
    if (initialisedPrimary.current === revisionIdentity) return;
    initialisedPrimary.current = revisionIdentity;
    setSelectedBlockIds(manifest.blocks.map((block) => block.id));
  }, [manifest]);

  const records = useFeatureInfiniteQuery(["record_explanations"], {
    queryKey: ["records", familyId, manifest?.member_id, "explanation-picker", ...sessionKey],
    initialPageParam: 0,
    queryFn: ({pageParam, signal}) => api.listRecords(familyId, { member_id: manifest!.member_id, limit: 200, offset: pageParam }, signal),
    getNextPageParam: nextPickerPage(familyId, "records"),
    enabled: active && !!manifest,
  });
  const documents = useFeatureInfiniteQuery(["record_explanations", "documents"], {
    queryKey: ["documents", familyId, manifest?.member_id, "explanation-picker", ...sessionKey],
    initialPageParam: 0,
    queryFn: ({pageParam, signal}) => api.listDocuments(familyId, { member_id: manifest!.member_id, limit: 200, offset: pageParam }, signal),
    getNextPageParam: nextPickerPage(familyId, "documents"),
    enabled: active && !!manifest,
  });
  const labs = useFeatureQuery(["record_explanations", "labs"], {
    queryKey: ["lab-panels", familyId, manifest?.member_id, "explanation-picker", ...sessionKey],
    queryFn: ({ signal }) =>
      historyWindow((page) => api.listLabPanels(familyId, manifest!.member_id, page), signal).then((history) => history.items),
    enabled: active && !!manifest,
  });
  const supplements = useQuery({
    queryKey: ["supplements", familyId, manifest?.member_id, "explanation-picker", ...sessionKey],
    queryFn: () => api.listSupplements(familyId, { member_id: manifest!.member_id, include_inactive: true }),
    enabled: active && !!manifest,
  });

  const relatedOptions = useMemo<RelatedSourceOption[]>(() => {
    if (!manifest) return [];
    const options: RelatedSourceOption[] = [
      ...(records.data?.pages.flat() ?? []).map((item) => ({
        source: { kind: "record" as const, id: item.id },
        title: item.title,
        subtitle: item.record_type.replace(/_/g, " "),
        occurredOn: item.occurred_on,
        dateLabel: recordDateLabel(item),
        reason: item.record_type === manifest.record_type ? "Same record type" : "Other record for this person",
        memberId: item.member_id,
      })),
      ...(documents.data?.pages.flat() ?? []).map((item) => ({
        source: { kind: "document" as const, id: item.id },
        title: documentName(item),
        subtitle: "Document",
        occurredOn: item.document_date,
        reason: source.kind === "document" ? "Same record type" : "Other record for this person",
        memberId: item.member_id,
      })),
      ...(labs.data ?? []).map((item) => ({
        source: { kind: "lab_panel" as const, id: item.id },
        title: item.panel_name,
        subtitle: "Test results",
        occurredOn: item.collected_on,
        reason: "Other record for this person",
        memberId: item.member_id,
      })),
      ...(supplements.data ?? []).map((item) => ({
        source: { kind: "supplement" as const, id: item.id },
        title: item.name,
        subtitle: item.kind === "medication" ? "Medication" : "Supplement",
        occurredOn: item.started_on,
        reason: "Other record for this person",
        memberId: item.member_id,
      })),
    ];
    const linkedDocuments = (documents.data?.pages.flat() ?? []).filter((doc) => doc.member_id === manifest.member_id);
    const linkedRecords = new Set(linkedDocuments.find((doc) => source.kind === "document" && doc.id === source.id)?.linked_record_ids ?? []);
    const isLinked = (option: RelatedSourceOption) => source.kind === "record"
      ? option.source.kind === "document" && linkedDocuments.some((doc) => doc.id === option.source.id && doc.linked_record_ids?.includes(source.id))
      : source.kind === "document" && option.source.kind === "record" && linkedRecords.has(option.source.id);
    return options.filter(
      (option) =>
        option.memberId === manifest.member_id &&
        `${option.source.kind}:${option.source.id}` !== sourceIdentity,
    ).sort((a, b) => Number(isLinked(b)) - Number(isLinked(a))).map(option => ({...option, reason: isLinked(option) ? "Linked to this record" : option.reason}));
  }, [documents.data, labs.data, manifest, records.data, sourceIdentity, source.kind, source.id, supplements.data]);

  const loadMore = records.hasNextPage || documents.hasNextPage ? () => {
    if (records.hasNextPage) void records.fetchNextPage();
    if (documents.hasNextPage) void documents.fetchNextPage();
  } : undefined;
  // The pickers list this person's records, so an empty picker is a claim: a list that never
  // loaded says so, with a retry, instead of "No matching records loaded."
  // A failed "Load more records" keeps the pages already read, so that list still reads as known:
  // the page that failed says so too, and its retry asks for that page again.
  const flag = useFeatureFlags();
  const pickerLists = [records, ...(flag("documents") ? [documents] : []), ...(flag("labs") ? [labs] : []), supplements];
  const pickerLoading = pickerLists.some((list) => readState<unknown>(list).state === "pending");
  const nextPageFailed = records.isFetchNextPageError || documents.isFetchNextPageError;
  const pickerReadError = nextPageFailed || pickerLists.some((list) => readState<unknown>(list).state === "unavailable") ? (
    <PollReadError
      message={sectionReadError("this person's other records")}
      onRetry={() => {
        for (const list of [records, documents]) {
          if (list.isFetchNextPageError) void list.fetchNextPage();
          else if (list.isError) void list.refetch();
        }
        for (const list of [labs, supplements]) if (list.isError) void list.refetch();
      }}
      checking={pickerLists.some((list) => list.isFetching)}
    />
  ) : undefined;

  const relatedIdentity = `${contextIdentity}|${active}|${JSON.stringify(related)}`;
  const coreGate = useFeatureReadGate(["record_explanations"], relatedIdentity);
  const documentGate = useFeatureReadGate(["record_explanations", "documents"], relatedIdentity);
  const labGate = useFeatureReadGate(["record_explanations", "labs"], relatedIdentity);
  const sourceGate = (ref: SourceRef) => ref.kind === "document" ? documentGate : ref.kind === "lab_panel" ? labGate : coreGate;
  const relatedPreviews = useQueries({
    queries: related.map((ref) => ({
      queryKey: ["record-explanation-source", familyId, ref.kind, ref.id, ...sessionKey],
      queryFn: sourceGate(ref).guardRead(async ({ signal }: { signal: AbortSignal }) => {
        if (!active || sourceGate(ref).scopeKey[3] !== familyId) throw new DOMException("Read superseded", "AbortError");
        return withAbortSignals([signal, sourceGate(ref).signal], combined => api.recordExplanationSource(familyId, ref, combined));
      }),
      enabled: active && sourceGate(ref).allowed && sourceGate(ref).scopeKey[3] === familyId,
    })),
  }).map((query, index) => ({ ...query, refetch: sourceGate(related[index]).guardRead(query.refetch) }));
  const relatedSnapshots = relatedPreviews.flatMap((query, index) => {
    if (!sourceGate(related[index]).allowed) return [];
    const snapshot = query.data?.source;
    return !query.isFetching && !query.isError && snapshot && manifest && snapshot.member_id === manifest.member_id ? [snapshot] : [];
  });
  useEffect(() => {
    const additions: string[] = [];
    for (const snapshot of relatedSnapshots) {
      const key = `${snapshot.source.kind}:${snapshot.source.id}`;
      if (initialisedRelated.current.has(key)) continue;
      initialisedRelated.current.set(key, snapshot.blocks.map(block => block.id));
      additions.push(...snapshot.blocks.map((block) => block.id));
    }
    if (additions.length) {
      setSelectedBlockIds((selected) => [...new Set([...selected, ...additions])]);
    }
  }, [relatedSnapshots]);

  const selectedKey = [...recordExplanationKey(familyId, source, related, selectedBlockIds), ...sessionKey];
  const selectionIdentity = selectedKey.join("|");
  const createGate = useFeatureReadGate(
    [...new Set([source, ...related].flatMap(explanationReadFlags))],
    `${contextIdentity}|${selectionIdentity}|${active}|${canWrite}`,
  );
  const resultQuery = useQuery({
    queryKey: explanationId
      ? ["record-explanations", familyId, sourceIdentity, ...sessionKey, "result", explanationId]
      : [...selectedKey, "result", "none"],
    queryFn: ({ signal }) => api.getRecordExplanation(familyId, explanationId!, signal),
    enabled: active && !!explanationId,
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      // A failed read stops the poll, as the Android twin's loop does: each poll in flight put
      // "Checking access…" over the error and its Try again, and asked an unreachable server
      // every 2 s. Try again re-reads, and a job that is still queued is polled again.
      // Deliberately NOT gated on useOffline(): on web that flag clears only when a request
      // succeeds and nothing re-probes it, so one raised by another request would stop this poll
      // (the request that would clear it) and leave a bare spinner. A dead link stops the poll here.
      if (!state || query.state.status === "error") return false;
      return pollInterval(
        state,
        Date.now() - startedAt,
        typeof document === "undefined" || document.visibilityState === "visible",
        typeof navigator === "undefined" || navigator.onLine,
      );
    },
  });
  useEffect(() => {
    const saved = resultQuery.data;
    if (!saved?.result || saved.result.historical || !["ready", "basic"].includes(saved.state)) return;
    // Only an authorized GET establishes a newly saved current result for subsequent opens.
    queryClient.setQueryData<Schemas["SourcePreviewOut"]>(
      ["record-explanation-source", familyId, source.kind, source.id, ...sessionKey],
      (previous) => previous && previous[saved.result?.comparison ? "latest_comparison_result_id" : "latest_result_id"] !== saved.id
        ? { ...previous, [saved.result?.comparison ? "latest_comparison_result_id" : "latest_result_id"]: saved.id } : previous,
    );
  }, [resultQuery.data, queryClient, familyId, source.kind, source.id, user?.id, sessionEpoch]);
  const subjectLabel = useExplanationSubject(familyId, manifest?.member_id ?? resultQuery.data?.result?.sources[0]?.member_id, active);
  const authorizationPending =
    resultQuery.isFetching || preview.isFetching || relatedPreviews.some((query) => query.isFetching);
  const relatedAuthorizationDenied = relatedPreviews.some(
    (query) => query.isError || (query.isSuccess && (!query.data?.source || query.data.source.member_id !== manifest?.member_id)),
  );
  // Still unusable (the denial keeps Generate disabled), but a read that never came back gets a retry.
  const relatedReadFailed = relatedPreviews.some((query) => query.isError && readDidNotComeBack(query.error));
  const questionSave = useSaveAppointmentQuestions(familyId, `${contextIdentity}:${memberIdentity}:${explanationId}`, sessionKey, canWrite && !authorizationPending && !preview.isError && !resultQuery.isError);
  const candidate = resultQuery.isError ? null : resultQuery.data ?? null;
  const current =
    candidate?.result &&
    !authorizationPending &&
    !preview.isError &&
    (!manifest || candidate.result.sources[0]?.member_id === manifest.member_id) &&
    (candidate.result.historical || (!!manifest && !relatedAuthorizationDenied))
      ? candidate
      : candidate?.result
        ? null
        : candidate;

  const evidenceResultUnreadable = !!evidenceOwner && !evidenceOwner.savedList &&
    evidenceOwner.id === explanationId && !resultQuery.isFetching &&
    resultQuery.isSuccess && !resultQuery.data?.result;
  useEffect(() => {if (evidenceResultUnreadable) setSelectedEvidence(null);}, [evidenceResultUnreadable]);
  useEffect(() => {setSelectedEvidence(null);}, [explanationId]);
  useEffect(() => {
    if (preview.isError || resultQuery.isError || relatedAuthorizationDenied || (preview.isSuccess && !manifest && !candidate?.result?.historical)) setSelectedEvidence(null);
  }, [preview.isError, preview.isSuccess, manifest, resultQuery.isError, relatedAuthorizationDenied, candidate?.result?.historical]);

  const create = useMutation({
    mutationKey: selectedKey,
    mutationFn: ({
      mode,
      refresh,
      controller,
      assertCurrent,
    }: {
      mode: "auto" | "basic";
      refresh: boolean;
      epoch: number;
      context: string;
      selection: string;
      controller: AbortController;
      assertCurrent: () => void;
    }) => createGate.guard(() => {
      assertCurrent();
      if (!active || !canWrite || createGate.scopeKey[3] !== familyId) throw new DOMException("Read superseded", "AbortError");
      return withAbortSignals([controller.signal, createGate.signal], signal => api.createRecordExplanation(familyId, {
        source,
        related_sources: related,
        block_ids: selectedBlockIds,
        refresh,
        mode,
        comparison: false,
      }, signal));
    })(),
    onSuccess: (out, request) => {
      try { request.assertCurrent(); } catch { return; }
      if (
        request.epoch !== requestEpoch.current ||
        request.context !== contextIdentity ||
        request.selection !== selectionIdentity
      ) return;
      postController.current = null;
      openSaved(out.id);
      setEditing(false);
    },
    onError: (_error, request) => {
      try { request.assertCurrent(); } catch { return; }
      if (request.epoch === requestEpoch.current) postController.current = null;
    },
  });

  // A create this reader cancelled itself (a newer request, the record moving to another person)
  // rejects with its own abort. That is not a failure, so it says nothing.
  const createFailed = create.isError && !create.variables?.controller.signal.aborted && !(create.error instanceof DOMException && create.error.name === "AbortError");

  function startCreate(mode: "auto" | "basic", refresh: boolean) {
    try { createGate.assertCurrent(); } catch { return; }
    if (!active || !canWrite || createGate.scopeKey[3] !== familyId) return;
    postController.current?.abort();
    const controller = new AbortController();
    postController.current = controller;
    create.mutate({
      mode,
      refresh,
      controller,
      epoch: requestEpoch.current,
      context: contextIdentity,
      selection: selectionIdentity,
      assertCurrent: createGate.assertCurrent,
    });
  }

  const primaryIds = manifest?.blocks.map((block) => block.id) ?? [];
  const validSelection = hasPrimarySelection(selectedBlockIds, primaryIds);
  const allSnapshots = useMemo(
    () => (manifest ? [manifest, ...relatedSnapshots] : relatedSnapshots),
    [manifest, relatedSnapshots],
  );
  const chars = useMemo(
    () =>
      allSnapshots
        .flatMap((snapshot) => snapshot.blocks)
        .filter((block) => selectedBlockIds.includes(block.id))
        .reduce((total, block) => total + Array.from(block.text).length, 0),
    [allSnapshots, selectedBlockIds],
  );
  const overCharacterLimit = chars > (capability.data?.max_characters ?? 24_000);
  const overBlockLimit = selectedBlockIds.length > (capability.data?.max_block_ids ?? 256);
  const relatedPending = related.length > 0 && relatedPreviews.some((query) => !query.isSuccess || query.isFetching);
  const invalidSelection = !validSelection || overCharacterLimit || overBlockLimit || relatedPending || relatedAuthorizationDenied;

  function openSaved(id: string) {
    setStartedAt(Date.now());
    setExplanationId(id);
    // DossierMD answers a repeat create (or comparison) with the job already running, and a saved
    // id can be the one already shown. That changes no query key, so re-read it here: after a
    // failed read stopped the poll, this resumes it — for Generate, Compare and View saved alike.
    // Only then: a finished result on screen is not re-read, because refetch() bypasses the
    // offline hold-back (lib/queryClient.ts) and would swap what is shown for a read error.
    const state = resultQuery.data?.state;
    const stopped = resultQuery.isError || state === "queued" || state === "working";
    if (id === explanationId && stopped) void resultQuery.refetch();
  }

  const readingMemberId = manifest?.member_id ?? resultQuery.data?.result?.sources[0]?.member_id;
  const evidenceDialog = <Dialog returnFocusRef={citationButton} fallbackFocusRef={fallbackFocusRef ?? fallbackRef} open={!!selectedEvidence && !evidenceResultUnreadable} onOpenChange={open => {if (!open) closeEvidence();}}>
    <DialogContent className="max-h-[85dvh] max-w-2xl overflow-y-auto" onCloseAutoFocus={() => {
      if (readerScroll.current) readerScroll.current.element.scrollTop = readerScroll.current.top;
      const position = citationPosition.current;
      const returned = citationButton.current?.isConnected ? citationButton.current : position && readerScroll.current
        ? [...readerScroll.current.element.querySelectorAll<HTMLElement>("button")].filter(button => button.getAttribute("aria-label") === position.label)[position.index] : null;
      citationButton.current = returned ?? null;
    }}>
      <DialogHeader><DialogTitle tabIndex={-1}>Source evidence</DialogTitle></DialogHeader>
      {selectedEvidence && !evidenceResultUnreadable && <SourceEvidence evidence={selectedEvidence} source={evidenceSource ?? current?.result?.sources.find(item => item.source.kind === selectedEvidence.source.kind && item.source.id === selectedEvidence.source.id)} onOpenSource={onOpenSource} onClose={closeEvidence} autoFocus={false} pending={authorizationPending || (!!evidenceOwner?.savedList && savedEvidencePending)} />}
    </DialogContent>
  </Dialog>;

  // Keep the comparison controller mounted while an original triggers access rechecks.
  // Its visible content is suppressed during authorization; its selected draft and POST survive.
  function renderBody() {
    if (excluded) {
      return <StatusMessage>{explanationReasonCopy("excluded_from_processing")}</StatusMessage>;
    }
    if (preview.isLoading || preview.isFetching || capability.isLoading) {
      return <StatusMessage><Loader2 className="animate-spin" aria-hidden="true" /> Loading source details…</StatusMessage>;
    }
    if (preview.isError) {
      // Only DossierMD answering no makes the source "no longer available".
      return readDidNotComeBack(preview.error)
        ? <PollReadError message={sectionReadError("this record")} onRetry={() => void preview.refetch()} checking={false} />
        : <StatusMessage>This source is no longer available.</StatusMessage>;
    }
    if (authorizationPending && explanationId) {
      return <StatusMessage><Loader2 className="animate-spin" aria-hidden="true" /> Checking access to this saved explanation…</StatusMessage>;
    }
    const savedContent = current?.result ? (
        <div className="space-y-4">
          {canWrite && !editing && <Button variant="outline" onClick={() => setEditing(true)}>Change selected context</Button>}
          {editing && <p className="font-semibold">Saved result — based on the previous selection</p>}
          {createFailed && !isUnreachable(create.error) && (
            // An update whose answer never came did not necessarily fail: the create message
            // below says so (offline, or it may have gone through) on its own.
            <StatusMessage>
              The explanation could not be updated. Your saved result is still available. Try again.
            </StatusMessage>
          )}
          <ExplanationContent
            result={current.result}
            isDemo={user?.is_demo ?? false}
            subjectLabel={subjectLabel}
            onEvidence={openEvidence}
            onOpenSource={onOpenSource}
            onSaveQuestion={canWrite ? (index, saved) => void questionSave.save(current, index, saved) : undefined}
            savingQuestions={!!questionSave.pendingId}
            questionSaveError={questionSave.error ?? undefined}
          />
        </div>
      ) : null;

    const controls = <div className="flex flex-wrap gap-2">
      {manifest && canWrite && <Button variant="outline" aria-expanded={comparing} onClick={() => setComparing(!comparing)}>Compare with an earlier record</Button>}
      {preview.data?.latest_comparison_result_id && <Button variant="outline" onClick={() => {setComparing(false); setEditing(false); openSaved(preview.data!.latest_comparison_result_id!);}}>View saved comparison</Button>}
      {readingMemberId && <Button variant="outline" onClick={() => setSavedQuestionsOpen(true)}>Saved appointment questions</Button>}
    </div>;

    if (savedQuestionsOpen && readingMemberId) return null;
    if (savedContent && !editing) return <div className="space-y-4">{controls}{savedContent}</div>;

    const unavailable = current?.state === "failed" && current.reason === "provider_unavailable";
    const terminalError = current && ["failed", "stale"].includes(current.state);
    const busy = create.isPending || current?.state === "queued" || current?.state === "working";
    return (
      <div className="space-y-4">
        {controls}
        {savedContent}
        {preview.data?.latest_historical_result_id && (
          <Button variant="outline" onClick={() => openSaved(preview.data!.latest_historical_result_id!)}>
            View saved historical explanation
          </Button>
        )}

        {!manifest ? (
          <StatusMessage>{explanationReasonCopy(preview.data?.reason)}</StatusMessage>
        ) : (
          <>
            <div>
              <p className="text-sm text-muted-foreground">For {subjectLabel}</p>
              <h3 ref={editorHeading} tabIndex={-1} className="font-semibold">Using this record</h3>
              <p className="text-xs text-muted-foreground">Recorded {recordExplanationDate(manifest)}</p>
              <p className="text-xs text-muted-foreground">Only selected parts are used for this explanation.</p>
            </div>
            <SourceSelection source={manifest} selected={selectedBlockIds} onChange={setSelectedBlockIds} />
            <RelatedRecordPicker
              onLoadMore={loadMore}
              loadingMore={records.isFetchingNextPage || documents.isFetchingNextPage}
              primaryMemberId={manifest.member_id}
              options={relatedOptions}
              selected={related}
              max={capability.data?.max_related_sources ?? 5}
              readError={pickerReadError}
              loading={pickerLoading}
              onChange={(next) => {
                const nextKeys = new Set(next.map((item) => `${item.kind}:${item.id}`));
                const removedBlocks = new Set(
                  [...initialisedRelated.current.entries()]
                    .filter(([key]) => !nextKeys.has(key))
                    .flatMap(([, ids]) => ids),
                );
                setSelectedBlockIds((selected) => selected.filter((id) => !removedBlocks.has(id)));
                for (const key of initialisedRelated.current.keys()) {
                  if (!nextKeys.has(key)) initialisedRelated.current.delete(key);
                }
                setRelated(next);
              }}
            />
            {relatedSnapshots.map(snapshot => <SourceSelection key={`${snapshot.source.kind}:${snapshot.source.id}`} source={snapshot} selected={selectedBlockIds} onChange={setSelectedBlockIds} />)}
            {!validSelection && (
              <p role="alert" className="text-sm text-destructive">Keep at least one passage from the primary record selected.</p>
            )}
            {overCharacterLimit && (
              <p role="alert" className="text-sm text-destructive">Choose fewer passages to stay within the 24,000 character limit.</p>
            )}
            {overBlockLimit && (
              <p role="alert" className="text-sm text-destructive">Choose at most {capability.data?.max_block_ids ?? 256} passages.</p>
            )}
            {relatedReadFailed ? (
              <PollReadError
                message={sectionReadError("a related record")}
                onRetry={() => { for (const query of relatedPreviews) if (query.isError) void query.refetch().catch(() => {}); }}
                checking={relatedPreviews.some((query) => query.isFetching)}
              />
            ) : relatedAuthorizationDenied && (
              <p role="alert" className="text-sm text-destructive">A related record could not be used. Remove it or try again.</p>
            )}
          </>
        )}

        {busy && <StatusMessage><Loader2 className="animate-spin" aria-hidden="true" /> Preparing a source-bounded explanation…</StatusMessage>}
        {resultQuery.isError && (readDidNotComeBack(resultQuery.error) ? (
          <PollReadError message={sectionReadError("this saved explanation")} onRetry={() => void resultQuery.refetch()} checking={false} />
        ) : (
          <StatusMessage>This saved explanation is no longer available. Access or the source may have changed.</StatusMessage>
        ))}
        {createFailed && (
          // An unanswered create says what happened (offline, or not confirmed), and a failure on
          // DossierMD's side (a 5xx, 408, 429) is not the selection's fault. Retrying is safe: the
          // POST returns the job already running for this selection.
          <StatusMessage>{isUnreachable(create.error) ? create.error?.message : readDidNotComeBack(create.error) ? "Couldn't create this result. Try again." : "The selected passages could not be used. Review your choices and try again."}</StatusMessage>
        )}
        {terminalError && (
          <StatusMessage>
            <AlertCircle aria-hidden="true" />
            {unavailable ? explanationReasonCopy("provider_unavailable") : explanationReasonCopy(current.reason)}
          </StatusMessage>
        )}

        {manifest && canWrite && !busy && (
          <div className="flex flex-wrap gap-2">
            {capability.data?.available && (
              <Button
                disabled={invalidSelection}
                onClick={() => startCreate("auto", !!current?.result || current?.state === "failed")}
              >
                Generate explanation
              </Button>
            )}
            {capability.data?.basic_available && (!capability.data.available || terminalError) && (
              <Button
                variant="outline"
                disabled={invalidSelection}
                onClick={() => startCreate("basic", false)}
              >
                View basic details
              </Button>
            )}
          </div>
        )}
        {unavailable && explanationId && !busy && (
          <Button variant="ghost" onClick={() => void resultQuery.refetch()}>
            <RefreshCw aria-hidden="true" /> Reread saved explanation
          </Button>
        )}
        {manifest && readState(capability).state === "unavailable" ? (
          // A capability read that failed is not "unavailable on this deployment".
          <PollReadError message={sectionReadError("the explanation options for this record")} onRetry={() => void capability.refetch()} checking={capability.isFetching} />
        ) : !capability.data?.available && manifest && (
          <p className="text-xs text-muted-foreground">Generation is unavailable on this deployment. Basic details use only the selected source fields.</p>
        )}
      </div>
    );
  }
  return <div className="space-y-4">
    {manifest && <ComparisonPicker key={`${manifest.member_id}:${manifest.revision}`} familyId={familyId} primary={manifest} options={relatedOptions} sessionKey={sessionKey} open={comparing && canWrite} suspended={authorizationPending || excluded} maxCharacters={capability.data?.max_characters ?? 24_000} maxBlocks={capability.data?.max_block_ids ?? 256} onLoadMore={loadMore} readError={pickerReadError} onCreated={id => {setComparing(false); setEditing(false); openSaved(id);}} />}
    {readingMemberId && <SavedAppointmentQuestions evidenceArtifactId={selectedEvidence && evidenceOwner?.savedList ? evidenceOwner.id : undefined} active={savedQuestionsOpen} suspended={authorizationPending || preview.isError || excluded} familyId={familyId} memberId={readingMemberId} sessionKey={sessionKey} canEdit={canWrite} saving={!!questionSave.pendingId} onSave={(artifact, index, saved) => void questionSave.save(artifact, index, saved)} error={questionSave.error} onOpen={(id, ref) => {setSavedQuestionsOpen(false); if (onOpenSaved) onOpenSaved(id, ref); else openSaved(id);}} onEvidence={openEvidence} onBack={() => setSavedQuestionsOpen(false)} onChecking={(pending, denied) => {setSavedEvidencePending(pending); if (denied && evidenceOwner?.savedList) setSelectedEvidence(null);}} />}
    {evidenceDialog}
    {renderBody()}
  </div>;
}

function StatusMessage({ children }: { children: React.ReactNode }) {
  return <div className="flex items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm">{children}</div>;
}
