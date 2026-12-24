import { useFeatureReadGate } from "@/lib/featureFlags";
import { useUnitRole } from "@/lib/roles";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useRouteHeading } from "@/components/RouteFocus";
import { CancelledError, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/providers/AuthProvider";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { ownWrite } from "@/lib/realtime";
import { ArrowLeft, Check, Eye, FileSearch, FlaskConical, Sparkles, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState, useId } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DocumentViewer } from "@/components/DocumentViewer";
import { DocumentLabPanelButton } from "@/components/DocumentLabPanelButton";
import { DocumentReviewSection } from "@/components/DocumentReviewSection";
import { WriteGate } from "@/components/WriteGate";
import { PrepareDocumentNotice } from "@/components/PrepareDocument";
import { isExtractionNotReady } from "@/lib/documentPreparation";
import { REFRESH_SUGGESTIONS, isReviewable, observePreviewVersion, pinReview, retireReview, type ReviewPin } from "@/lib/documentReview";
import { EmptyState, LoadError, LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, IconTile, SectionCard } from "@/components/ui/section";
import { api, ApiError, privateEgressMessage, sessionEpoch } from "@/lib/api";
import { DocumentLabPanels, useDocumentLabPanels } from "@/components/DocumentLabPanels";
import { scanRefetchInterval, SCAN_PENDING_HINT, SCAN_BLOCKED_HINT, isFileServable, SCAN_BLOCKED_ERROR, SCAN_PENDING_ERROR } from "@/lib/fileScan";
import { newIdempotencyKey } from "@/lib/idempotency";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatLabValue } from "@/lib/labs";
import { AddLabPanelDialog, type LabPanelSeed } from "@/components/AddLabPanelDialog";
import type { ExtractedMeasurement, MetricType } from "@/lib/types";
import { METRICS, metricIsPaired } from "@/lib/schedule";
import { CaptureRangeContext } from "@/components/CaptureRangeContext";
import type { CaptureDraft } from "@/lib/measurementSummary";
import { cn, DECIMAL_HINT, formatDecimalInput, parseNumber, getDateStyle, today as todayIso, zonedIso } from "@/lib/utils";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useUnit } from "@/providers/UnitProvider";

// One reviewable candidate: the extracted reading made editable + an include flag.
interface ReviewRow {
  metric_type: MetricType;
  value: string;
  value2: string;
  unit: string;
  label: string;
  context: string;
  measuredOn: string; // civil ISO day detected in the document or selected by the reviewer
  measuredTime: string; // wall clock, resolved to an instant only on import
  detected: boolean; // true when the date/time was read from the document
  // Aggregate qualifier ("mean"/"min"/"max"/…): the line was a summary statistic, not a
  // point-in-time reading — badged, and the row starts excluded.
  qualifier: string | null;
  // Which reader found this reading (app/services/extract_llm.py): "regex" is the
  // deterministic parser, "llm" the optional second reader, "both" when they agreed.
  source: string;
  // Set when the two readers disagreed — names the other reading, so the reviewer can
  // adjudicate rather than guess. These sort to the top.
  conflict: string | null;
  include: boolean;
  /** Which suggestion of which document this is, whatever has been edited in the row since. */
  origin: string;
  /** Stored by an import that failed on a later row: shown, never sent or edited again. */
  saved: boolean;
}

const toRow = (c: ExtractedMeasurement): Omit<ReviewRow, "origin" | "saved"> => ({
  metric_type: c.metric_type,
  value: formatDecimalInput(c.value),
  value2: c.value2 != null ? formatDecimalInput(c.value2) : "",
  unit: c.unit ?? "",
  label: c.label,
  context: c.context,
  // Each reading keeps its own detected time (a document can log many at different times);
  // fall back to today noon when the line had no date.
  measuredOn: c.measured_at ? c.measured_at.slice(0, 10) : todayIso(),
  measuredTime: c.measured_at ? c.measured_at.slice(11, 16) : "12:00",
  detected: !!c.measured_at,
  qualifier: c.qualifier ?? null,
  source: c.source ?? "regex",
  conflict: c.conflict ?? null,
  // Summary statistics (a sleep study's "Mean SpO2") start EXCLUDED — importing a
  // nightly mean as a moment reading misrepresents it; approving is one click away.
  // A reading ONLY the LLM second reader saw starts excluded for the same reason: it is
  // unconfirmed by the deterministic parser, so it must be opted IN, never opted out of.
  include: !c.qualifier && c.source !== "llm",
});

const originPrefix = (familyId: string, docId: string) => `${familyId}|${docId}|`;

/** Rows the two readers disagreed about first, then unconfirmed second-reader guesses, then
 *  everything else — the reviewer's attention is the scarce resource, so spend it where the
 *  parse is least certain rather than making them scan a uniform list. Stable within groups. */
const byNeedsAttention = (rows: ReviewRow[]): ReviewRow[] =>
  rows
    .map((r, i) => ({ r, i, rank: r.conflict ? 0 : r.source === "llm" ? 1 : 2 }))
    .sort((a, b) => a.rank - b.rank || a.i - b.i)
    .map((x) => x.r);

/** Highlight the matched snippet inside its surrounding line, so the reviewer can see
 *  exactly where in the document the value came from. */
function Context({ context, label }: { context: string; label: string }) {
  if (!context) return null;
  const idx = label ? context.toLowerCase().indexOf(label.toLowerCase()) : -1;
  if (idx < 0) {
    return <p className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">…{context}…</p>;
  }
  return (
    <p className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">
      …{context.slice(0, idx)}
      <mark className="rounded bg-primary/20 px-0.5 text-foreground">
        {context.slice(idx, idx + label.length)}
      </mark>
      {context.slice(idx + label.length)}…
    </p>
  );
}

/** Full extracted text with the focused context highlighted + scrolled into view. */
function FullText({ text, focus }: { text: string; focus: string }) {
  const markRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (focus) markRef.current?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [focus]);
  const idx = focus ? text.indexOf(focus) : -1;
  return (
    <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-md border bg-muted p-3 text-xs">
      {idx < 0 ? (
        text
      ) : (
        <>
          {text.slice(0, idx)}
          <mark ref={markRef} className="rounded bg-amber-300 px-0.5 text-foreground dark:bg-amber-500/60">
            {text.slice(idx, idx + focus.length)}
          </mark>
          {text.slice(idx + focus.length)}
        </>
      )}
    </pre>
  );
}

/**
 * The outside-target arrow + label for one candidate, before it is saved. The shared
 * `CaptureRangeContext` compares the candidate's own values with the SERVER-RESOLVED policy of
 * the person it will be imported to, its series and its proposed date — never a local default
 * band. Unavailable policy says so and never blocks Import.
 */
function RangeFlag({ row, familyId, memberId }: { row: ReviewRow; familyId: string | undefined; memberId: string }) {
  const value = parseNumber(row.value);
  const value2 = metricIsPaired(row.metric_type) && row.value2.trim() ? parseNumber(row.value2) : null;
  const draft: CaptureDraft | null = value === null || !memberId ? null : {
    memberId, metric: row.metric_type, customMetric: null, unit: row.unit.trim() || null,
    // The instant Import would send: the reviewed date/time, else now (the server's default).
    // A reviewed date alone still names the account day: its midday, never today.
    measuredAt: row.measuredOn
      ? zonedIso(row.measuredOn, row.measuredTime || "12:00")
      : new Date().toISOString(),
    value, value2,
  };
  return <CaptureRangeContext familyId={familyId} draft={draft} compact />;
}

/**
 * Supervised extraction review: pick a document, see each candidate measurement **in the
 * context it was read from**, then edit / approve / dismiss before anything is saved.
 * Reuses the text the parser already extracted (incl. OCR), so opening this doesn't re-OCR.
 */
function processingRefusal(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  const code = detail && typeof detail === "object" && "code" in detail && typeof detail.code === "string" ? detail.code : null;
  return privateEgressMessage(error.status, code, "processing");
}

export function ParseDocumentPage() {
  const headingRef = useRouteHeading();
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { adoptMember } = useActiveMember();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const familyId = activeUnit?.id;
  const { canEdit } = useUnitRole();
  const qc = useQueryClient();
  // The URL is the source of truth: clicking a second notification while this page remains
  // mounted must replace the reviewed document, not merely update the person in the header.
  const docId = params.get("doc") ?? "";
  // A refusal retires every in-flight request for this mounted family/document.
  const requestScope = useRef({ familyId, docId, denied: false });
  if (requestScope.current.familyId !== familyId || requestScope.current.docId !== docId) {
    requestScope.current = { familyId, docId, denied: false };
  }
  const scope = requestScope.current;
  const [deniedScope, setDeniedScope] = useState<typeof scope | null>(null);
  const processingDenied = deniedScope === scope;
  const [memberId, setMemberId] = useState("");
  const [rows, setRows] = useState<ReviewRow[] | null>(null);
  // On re-import, replace a previously-imported reading at the same time (default on) so a
  // document re-parse updates rather than duplicates.
  const [overwrite, setOverwrite] = useState(true);
  // Full-document text panel: open + the context snippet to highlight/scroll to.
  const [showFullText, setShowFullText] = useState(false);
  const [focusContext, setFocusContext] = useState("");

  // A person-aware deep link updates the global header immediately. The extraction response
  // below remains authoritative and corrects a stale or hand-edited query parameter.
  const linkedMemberId = params.get("member") ?? "";
  useEffect(() => {
    if (linkedMemberId) adoptMember(linkedMemberId);
  }, [linkedMemberId, adoptMember]);

  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId],
    queryFn: ({ signal }) => api.listDocuments(familyId!, undefined, signal),
    enabled: !!familyId,
  });
  // Twins: Android ParseDocumentScreen.selected / iOS SelectedDocumentExtraction.
  // A deep link may refer to a document beyond the bounded picker list.
  const scanSeen = useRef<{ at: number | null }>({ at: null });
  useEffect(() => { scanSeen.current.at = null; }, [familyId, docId]);
  const document = useFeatureQuery(["documents"], {
    queryKey: ["document", familyId, docId],
    queryFn: ({ signal }) => api.getDocument(familyId!, docId, signal),
    enabled: !!familyId && !!docId,
    refetchInterval: query => scanRefetchInterval(query.state.data ? [query.state.data] : undefined, scanSeen.current),
  });
  const selectedDoc = document.data;
  // A background metadata refresh keeps the last confirmed eligibility and the draft.
  // A failed read or a changed privacy/scan decision still retires extraction.
  const metadataReady = document.isSuccess && !!selectedDoc &&
    selectedDoc.id === docId && !selectedDoc.exclude_from_processing && isFileServable(selectedDoc.scan_status, selectedDoc.file_available);
  const previewIdentity = `${familyId}|${docId}|${selectedDoc?.member_id ?? ""}|${metadataReady}|${canEdit}`;
  const previewGate = useFeatureReadGate(["documents", "lab_extraction"], previewIdentity);
  const labGate = useFeatureReadGate(["documents", "labs", "lab_extraction"], previewIdentity);
  const canPreview = metadataReady && previewGate.allowed && !processingDenied;
  const canPreviewLabs = metadataReady && labGate.allowed && !processingDenied;
  const assertPreview = () => {
    previewGate.assertCurrent();
    if (!canPreview || scope.denied || scope !== requestScope.current) throw new DOMException("Read superseded", "AbortError");
  };
  const assertLabs = () => {
    labGate.assertCurrent();
    if (!canPreviewLabs || scope.denied || scope !== requestScope.current) throw new DOMException("Read superseded", "AbortError");
  };
  const currentPreview = (labs = false) => {
    try { if (labs) assertLabs(); else assertPreview(); return true; } catch { return false; }
  };
  const linkedPanels = useDocumentLabPanels(familyId, docId, !!selectedDoc);
  const savedPanels = linkedPanels.query;
  const hasSavedPanel = linkedPanels.panels.length > 0;
  // A create is offered only from a whole read that found no linked panel; further panels are
  // the deliberate "Add another lab panel" in the linked list, never the extraction seed.
  const canCreateLabPanel = linkedPanels.loaded && !hasSavedPanel;
  const rememberSavedPanel = linkedPanels.remember;

  // Resolve the member the readings will be saved to, so the subtitle can name them.
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const member = members.data?.find((m) => m.id === memberId);
  const memberName = member?.display_name;

  // Lab-report path: extract analytes and open the (shared) lab-panel dialog seeded from them.
  const labCatalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId],
    queryFn: ({ signal }) => api.getLabCatalog(familyId!, signal),
    enabled: !!familyId,
  });
  const [labSeed, setLabSeed] = useState<LabPanelSeed | null>(null);
  const [labOpen, setLabOpen] = useState(false);
  const processingRequest = async <T,>(request: () => Promise<T>, labs = false): Promise<T> => {
    if (labs) assertLabs(); else assertPreview();
    if (scope.denied || scope !== requestScope.current) throw new CancelledError();
    try {
      const result = await request();
      if (labs) assertLabs(); else assertPreview();
      if (scope.denied || scope !== requestScope.current) throw new CancelledError();
      return result;
    } catch (error) {
      if (labs) assertLabs(); else assertPreview();
      if (scope !== requestScope.current || scope.denied) throw new CancelledError();
      if (processingRefusal(error)) {
        scope.denied = true;
        setDeniedScope(scope);
        setRows(null);
        setLabSeed(null);
        setLabOpen(false);
        setShowFullText(false);
        setFocusContext("");
        for (const name of ["extract", "lab-extract"]) {
          const queryKey = [name, familyId, docId];
          void qc.cancelQueries({ queryKey, exact: false });
          qc.removeQueries({ queryKey, exact: false });
        }
      }
      throw error;
    }
  };
  const retryProcessing = (count: number, error: Error) => {
    // A missing stored extraction is an answer, not a transient failure: refetches only
    // re-read stored data and never prepare the document.
    if (scope.denied || processingRefusal(error) || isExtractionNotReady(error)) return false;
    const retry = qc.getDefaultOptions().queries?.retry;
    return typeof retry === "function" ? retry(count, error) : retry === false ? false : count < (typeof retry === "number" ? retry : 3);
  };
  const labQ = useFeatureQuery(["documents", "labs", "lab_extraction"], {
    queryKey: ["lab-extract", familyId, docId, selectedDoc?.member_id],
    queryFn: labGate.guardRead(async ({ signal }) => { assertLabs(); return processingRequest(() => api.labExtractDocument(familyId!, docId, getDateStyle(), signal), true); }),
    retry: retryProcessing,
    enabled: canPreviewLabs,
    staleTime: 0,
    gcTime: 0,
  });

  // Never leave another document's editable suggestions or lab dialog on screen while a new
  // deep link is resolving. Cached extraction data is re-applied by the response effect below.
  useEffect(() => {
    setMemberId("");
    setRows(null);
    setLabSeed(null);
    setLabOpen(false);
    setShowFullText(false);
    setFocusContext("");
  }, [familyId, docId, selectedDoc?.member_id, canPreview]);

  useEffect(() => { if (!canPreviewLabs) { setLabSeed(null); setLabOpen(false); } }, [canPreviewLabs]);

  const labExtract = useMutation({
    mutationFn: labGate.guardRead(async () => { assertLabs(); return processingRequest(() => api.labExtractDocument(familyId!, docId, getDateStyle(), labGate.signal), true); }),
    retry: false,
    onSuccess: (res: Awaited<ReturnType<typeof api.labExtractDocument>>) => {
      if (!currentPreview(true)) return;
      observeReview(res.extraction_review_version);
      setMemberId(res.member_id);
      adoptMember(res.member_id);
      if (res.candidates.length === 0) {
        toast.info("No recognisable lab results in this document.");
        return;
      }
      setLabSeed({
        panelType: res.panel_type_guess,
        collectedOn: res.collected_on,
        documentId: docId,
        results: res.candidates,
      });
      setLabOpen(true);
    },
    // A mapped scan rejection (409/410) says why; anything else stays generic.
    onError: (err) => {
      if (!currentPreview(true)) return;
      if (scope !== requestScope.current || err instanceof CancelledError) return;
      if (isExtractionNotReady(err)) return; // the preparation notice explains it
      toast.error(processingRefusal(err) ?? (
        err instanceof ApiError && (err.message === SCAN_PENDING_ERROR || err.message === SCAN_BLOCKED_ERROR)
          ? err.message
          : "Could not extract lab results."
      ));
    },
  });

  // Extraction runs automatically when a document is chosen (incl. arriving via ?doc=…) —
  // a query (not a manual mutation) so it self-dedupes, retries a transient failure, and
  // can never get wedged in a loading state. Reuses stored text server-side (no re-OCR).
  const extractQ = useFeatureQuery(["documents", "lab_extraction"], {
    queryKey: ["extract", familyId, docId, selectedDoc?.member_id],
    queryFn: previewGate.guardRead(async ({ signal }) => { assertPreview(); return processingRequest(() => api.extractDocument(familyId!, docId, getDateStyle(), signal)); }),
    retry: retryProcessing,
    enabled: canPreview,
    staleTime: 0,
    gcTime: 0,
  });

  // Rows of a fresh read. One stored by an import that failed part-way is still that saved row.
  const reviewRows = (res: { member_id: string; candidates: ExtractedMeasurement[] }): ReviewRow[] => {
    const seen = new Map<string, number>();
    return byNeedsAttention(res.candidates.map((c) => {
      const reading = JSON.stringify(c), n = seen.get(reading) ?? 0;
      seen.set(reading, n + 1);
      const origin = `${originPrefix(familyId!, docId)}${res.member_id}|${n}|${reading}`;
      return savedRows.current.get(origin) ?? { ...toRow(c), origin, saved: false };
    }));
  };
  // Seed the editable review rows whenever a fresh extraction lands.
  useEffect(() => {
    const res = extractQ.data;
    if (!res || extractQ.isFetching || !currentPreview()) return;
    setMemberId(res.member_id);
    adoptMember(res.member_id);
    setRows(reviewRows(res));
  }, [extractQ.data, extractQ.isFetching, canPreview, adoptMember, scope]);

  // Either preview (or the lab action) found no stored text: offer explicit preparation.
  const notReady = [extractQ.error, labQ.error, labExtract.error].some(isExtractionNotReady);

  useEffect(() => {
    if (extractQ.error && currentPreview() && !isExtractionNotReady(extractQ.error)) {
      toast.error(
        extractQ.error instanceof ApiError ? extractQ.error.message : "Could not read document.",
      );
    }
  }, [extractQ.error]);

  const importingErrorId = useId();
  // One create key per suggestion (`ReviewRow.origin`) and the ones already stored, kept while this
  // page is open: importing again after a part-way failure, "Refresh suggestions" included, never
  // stores a reading twice.
  const rowKeys = useRef(new Map<string, string>());
  const savedRows = useRef(new Map<string, ReviewRow>());
  const userId = useAuth().user?.id ?? "";
    const writeOwner = { epoch: sessionEpoch(), userId, familyId: familyId ?? "", subjectId: memberId, endpoint: "measurements" };
  const currentWriteOwner = useRef(writeOwner); currentWriteOwner.current = writeOwner;
  const writeMounted = useRef(true);
  useEffect(() => { writeMounted.current = true; return () => { writeMounted.current = false; }; }, []);

  // The review is pinned ONCE per session/login/family/document, from the first document
  // read fetched after mount (never cached metadata), together with any suggestion already on
  // screen. Scan-interval refetches, live updates and saves never replace it; a suggestion
  // stamped with another version retires it until "Refresh suggestions" re-pins from fresh reads.
  // Twins: Android ParseDocumentScreen ExtractSection / iOS ParseDocumentScreen ExtractSection.
  const reviewScope = `${sessionEpoch()}|${userId}|${familyId ?? ""}|${docId}`;
  const reviewScopeRef = useRef(reviewScope); reviewScopeRef.current = reviewScope;
  const isReviewCurrent = (key: string) => writeMounted.current && key === reviewScopeRef.current && key.startsWith(`${sessionEpoch()}|`);
  const [reviewPin, setReviewPin] = useState<{ key: string; pin: ReviewPin } | null>(null);
  const pin = reviewPin?.key === reviewScope ? reviewPin.pin : null;
  // Its own live read (never the cached metadata above, never the offline cache): a failure
  // leaves the version unknown, which never sends, and never retires the suggestions.
  const pinRead = useQuery({
    queryKey: ["document-review-pin", reviewScope],
    queryFn: ({ signal }) => api.getDocument(familyId!, docId, signal),
    enabled: !!familyId && !!docId && !pin && document.isSuccess && selectedDoc?.id === docId && isReviewable(selectedDoc.parse_status),
    staleTime: 0, gcTime: 0, retry: false,
    refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const freshDoc = pinRead.isSuccess && pinRead.isFetchedAfterMount && !pinRead.isFetching && pinRead.data.id === docId ? pinRead.data : undefined;
  useEffect(() => {
    if (pin || !freshDoc) return;
    const opened = observePreviewVersion(observePreviewVersion(pinReview(freshDoc),
      extractQ.data?.extraction_review_version), labQ.data?.extraction_review_version);
    setReviewPin({ key: reviewScope, pin: opened });
  }, [pin, freshDoc, reviewScope]);
  const observeReview = (version: number | null | undefined) => setReviewPin(prev => {
    if (!prev || prev.key !== reviewScopeRef.current) return prev;
    const next = observePreviewVersion(prev.pin, version);
    return next === prev.pin ? prev : { ...prev, pin: next };
  });
  useEffect(() => { if (extractQ.data) observeReview(extractQ.data.extraction_review_version); }, [extractQ.data]);
  useEffect(() => { if (labQ.data) observeReview(labQ.data.extraction_review_version); }, [labQ.data]);
  const [refreshingKey, setRefreshingKey] = useState<string | null>(null);
  const refreshing = refreshingKey === reviewScope;
  // "Refresh suggestions": re-read the document AND both admitted previews, re-seed the rows and
  // start a new pinned review from those fresh answers. Nothing is sent or queued.
  const refreshSuggestions = async () => {
    const key = reviewScope;
    setRefreshingKey(key);
    try {
      const meta = await document.refetch();
      if (!isReviewCurrent(key)) return;
      const fresh = !meta.error && meta.data?.id === docId ? meta.data : undefined;
      let res: Awaited<ReturnType<typeof extractQ.refetch>> | null = null;
      let labs: Awaited<ReturnType<typeof labQ.refetch>> | null = null;
      if (currentPreview()) {
        [res, labs] = await Promise.all([extractQ.refetch(), canPreviewLabs ? labQ.refetch() : Promise.resolve(null)]);
        if (!isReviewCurrent(key) || !currentPreview()) return;
        // Re-seed the review rows EXPLICITLY: if the extraction output is unchanged,
        // React Query's structural sharing returns the same object reference and the
        // [extractQ.data] effect never refires — a refresh must still reset edits and
        // bring dismissed rows back. A failed refetch keeps its PREVIOUS answer as `data`:
        // never re-seed from that.
        if (res.data && !res.error) {
          setMemberId(res.data.member_id);
          adoptMember(res.data.member_id);
          setRows(reviewRows(res.data));
        }
      }
      if (fresh) {
        // Compare the new pin with every suggestion still on screen: a refetch that failed keeps
        // its previous answer (TanStack retains `data` on error), so a version-7 preview left
        // showing retires a version-8 pin instead of vouching for it.
        let next = pinReview(fresh);
        if (res) next = observePreviewVersion(next, res.data?.extraction_review_version);
        if (labs) next = observePreviewVersion(next, labs.data?.extraction_review_version);
        setReviewPin({ key, pin: next });
      }
      if (!res || res.error || labs?.error) return;
      const n = (res.data?.candidates.length ?? 0) + (labs?.data?.candidates.length ?? 0);
      toast.message(
        n > 0 ? `Found ${n} result(s)` : "No results recognised in this document",
        n === 0
          ? { description: "Read the original document or add lab results by hand." }
          : undefined,
      );
    } catch {
      if (currentPreview()) toast.error("Could not read document.");
    } finally {
      setRefreshingKey(k => (k === key ? null : k));
    }
  };
  const isCurrent = (submitted: typeof writeOwner) => {
    const current = currentWriteOwner.current;
    return writeMounted.current && submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId && submitted.subjectId === current.subjectId;
  };
const importing = useFormWrite<{ documentId: string; entries: { row: ReviewRow; key: string; payload: Parameters<typeof api.createMeasurement>[1] }[] }, number>({
    owner: writeOwner,
    send: async ({ owner, body }) => {
      for (const entry of body.entries) {
        if (savedRows.current.has(entry.row.origin)) continue;
        // Each row re-checks this preview's admission (document, flags, write role) before it is sent.
        assertPreview();
        if (!canEdit) throw new DOMException("Write unavailable", "AbortError");
        await ownWrite(qc, owner.familyId, "measurements", () => api.createMeasurement(owner.familyId, entry.payload, { idempotencyKey: entry.key }), (created) => !("idempotent_replay" in created && created.idempotent_replay === true), () => isCurrent(owner));
        const saved = { ...entry.row, saved: true, include: false }; // as it was stored, corrections included
        savedRows.current.set(saved.origin, saved);
        setRows((prev) => prev && prev.map((r) => (r.origin === saved.origin ? saved : r)));
      }
      return { outcome: "confirmed", result: body.entries.length };
    },
    onAcknowledged: async (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const done = originPrefix(snapshot.owner.familyId, snapshot.body.documentId);
      for (const origin of rowKeys.current.keys()) if (origin.startsWith(done)) rowKeys.current.delete(origin);
      for (const origin of savedRows.current.keys()) if (origin.startsWith(done)) savedRows.current.delete(origin);
      if (!currentPreview() || snapshot.body.documentId !== docId) return;
      // A save reports its own result only: review is never marked automatically.
      toast.success("Imported " + ack.result + " reading(s)"); setRows(null);
    },
  });
  /** A refused reading's key is spent; the ones that landed keep theirs. */
  function startNewImport() {
    for (const origin of rowKeys.current.keys()) if (!savedRows.current.has(origin)) rowKeys.current.delete(origin);
    importing.startNewAfterReview();
  }
  function submitImport() {
    if (!currentPreview() || !canEdit) return;
    const chosen = (rows ?? []).filter((r) => r.include).map(r => ({ r, value: parseNumber(r.value), value2: parseNumber(r.value2) }));
    if (chosen.some(({ r, value, value2 }) => value === null || (metricIsPaired(r.metric_type) && r.value2.trim() && value2 === null))) return;
    const keyFor = (origin: string) => {
      const key = rowKeys.current.get(origin) ?? newIdempotencyKey();
      rowKeys.current.set(origin, key);
      return key;
    };
    const body = { documentId: docId, entries: chosen.map(({ r, value, value2 }) => ({ row: r, key: keyFor(r.origin), payload: {
      member_id: memberId, metric_type: r.metric_type, value: value!,
      value2: metricIsPaired(r.metric_type) ? value2 ?? undefined : undefined,
      unit: r.unit.trim() || undefined,
      // Both cleared keeps the existing server-stamped meaning; the frozen body never changes on Retry.
      measured_at: r.measuredOn && r.measuredTime ? zonedIso(r.measuredOn, r.measuredTime) : undefined,
      source: "lab_import" as const, document_id: docId, overwrite,
    } })) };
    importing.correct(body); void importing.submit(body);
  }

  if (!activeUnit) return <LoadingScreen />;

  const patch = (i: number, p: Partial<ReviewRow>) =>
    setRows((prev) => prev && prev.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const dismiss = (i: number) => setRows((prev) => prev && prev.filter((_, j) => j !== i));

  const includedCount = rows?.filter((r) => r.include).length ?? 0;
  const invalid = (r: ReviewRow) => parseNumber(r.value) === null || (metricIsPaired(r.metric_type) && !!r.value2.trim() && parseNumber(r.value2) === null);
  const incompleteDateTime = (r: ReviewRow) => !!r.measuredOn !== !!r.measuredTime;

  return (
    <div className="">
      <button
        type="button"
        onClick={() => (docId ? navigate(`/documents/${docId}`) : navigate(-1))}
        className="mb-3 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground"
      >
        <ArrowLeft className="size-[18px]" /> {docId ? "Back to document" : "Back"}
      </button>

      <h1 ref={headingRef} tabIndex={-1} className="font-serif text-[30px] font-semibold leading-none tracking-tight">
        Review document results
      </h1>
      <p className="mb-5 mt-2 text-sm text-muted-foreground">
        {selectedDoc ? (
          <>
            From <strong className="font-semibold text-foreground">{selectedDoc.display_name ?? selectedDoc.filename}</strong> ·
            confirm each value in the context it was found before it's saved to{" "}
            {memberName ? (
              <strong className="font-semibold text-foreground">{memberName}'s</strong>
            ) : (
              "the"
            )}{" "}
            record.
          </>
        ) : (
          "Check each measurement in the context it was found, edit anything that's off, then import."
        )}
      </p>

      {/* An unresolved import freezes its document and rows; leaving the page stays possible. */}
      <fieldset disabled={importing.editsLocked} aria-describedby={importingErrorId} className="min-w-0">
      <SectionCard label="Document">
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Document" htmlFor="pd-doc">
            <Select
              id="pd-doc"
              className="w-72 max-w-full"
              value={docId}
              onChange={(e) => {
                const nextDocId = e.target.value;
                const next = new URLSearchParams(params);
                if (nextDocId) {
                  next.set("doc", nextDocId);
                  const ownerId = documents.data?.find((d) => d.id === nextDocId)?.member_id;
                  if (ownerId) next.set("member", ownerId);
                  else next.delete("member");
                } else {
                  next.delete("doc");
                  next.delete("member");
                }
                setParams(next, { replace: true });
              }}
            >
              <option value="">Select a document…</option>
              {selectedDoc && !documents.data?.some(d => d.id === selectedDoc.id) && (
                <option value={selectedDoc.id}>{selectedDoc.display_name ?? selectedDoc.filename}</option>
              )}
              {(documents.data ?? []).map((d) => (
                <option key={d.id} value={d.id}>
                  {d.display_name ?? d.filename}
                </option>
              ))}
            </Select>
          </Field>
          <Button
            onClick={async () => {
              if (!currentPreview()) return;
              await refreshSuggestions();
            }}
            disabled={!canPreview || extractQ.isFetching || refreshing}
          >
            {extractQ.isFetching ? (
              <Spinner className="size-4 text-primary-foreground" />
            ) : (
              <Sparkles />
            )}
            {REFRESH_SUGGESTIONS}
          </Button>
          {selectedDoc?.exclude_from_processing ? <p role="status">This document is excluded from processing.</p>
            : selectedDoc?.scan_status === "pending" ? <p role="status">{SCAN_PENDING_HINT}</p>
            : selectedDoc?.scan_status === "blocked" ? <p role="status">{SCAN_BLOCKED_HINT}</p> : null}
          {selectedDoc && (
            <DocumentViewer
              familyId={familyId!}
              doc={selectedDoc}
              trigger={
                <Button variant="outline">
                  <Eye /> View document
                </Button>
              }
            />
          )}
          {canCreateLabPanel && canPreviewLabs && <WriteGate><Button
            variant="outline"
            onClick={() => { if (currentPreview(true) && canEdit) labExtract.mutate(); }}
            disabled={!canPreviewLabs || labExtract.isPending}
          >
            {labExtract.isPending ? <Spinner className="size-4" /> : <FlaskConical />}
            Extract lab results
          </Button></WriteGate>}
        </div>
        <p className="mt-3 text-xs text-muted-foreground">
          Check suggestions against the original document. Nothing is saved until you confirm.
        </p>
        {!processingDenied && selectedDoc && canCreateLabPanel && <div className="mt-3"><DocumentLabPanelButton familyId={familyId!} doc={selectedDoc} onSaved={rememberSavedPanel} /></div>}
      </SectionCard>
      </fieldset>

      {docId && document.isError && <LoadError variant="inline"
        title="Couldn't load this document. Try again."
        onRetry={() => { void document.refetch().catch(() => {}); }} />}

      {selectedDoc && familyId && <DocumentLabPanels familyId={familyId} doc={selectedDoc} state={linkedPanels} />}
      {labQ.isFetching && <p className="mt-4 text-sm text-muted-foreground" role="status">Looking for lab results…</p>}
      {canCreateLabPanel && canPreviewLabs && labQ.data && labQ.data.candidates.length > 0 && (
        <SectionCard label="Lab results" className="mt-5">
          <p className="mb-3 text-sm text-muted-foreground">Review these lab results together as a panel, with their units and reference ranges.</p>
          <ul className="mb-3 space-y-1 text-sm">{labQ.data.candidates.map((c, i) => (
            <li key={i}>{c.analyte_label}: {formatLabValue(c.analyte, c.value ?? c.value_text, c.unit)} {c.unit}</li>
          ))}</ul>
          <WriteGate><Button onClick={() => {
            if (!currentPreview(true)) return;
            const res = labQ.data;
            setMemberId(res.member_id);
            adoptMember(res.member_id);
            setLabSeed({ panelType: res.panel_type_guess, collectedOn: res.collected_on, documentId: docId, results: res.candidates });
            setLabOpen(true);
          }}>
            Review {labQ.data.candidates.length} lab result{labQ.data.candidates.length === 1 ? "" : "s"}
          </Button></WriteGate>
        </SectionCard>
      )}
      {processingDenied && <p className="mt-4 text-sm text-destructive" role="alert">{privateEgressMessage(409, "private_source", "processing")}</p>}
      {!processingDenied && familyId && notReady && (
        <PrepareDocumentNotice
          familyId={familyId}
          documentId={docId}
          documentPending={selectedDoc?.parse_status === "pending"}
        />
      )}
      {!processingDenied && !notReady && (extractQ.error || labQ.error) && (
        <p className="mt-4 text-sm text-destructive" role="alert">
          {extractQ.error instanceof ApiError ? extractQ.error.message : labQ.error instanceof ApiError ? labQ.error.message : "Couldn't read this document. Try again."}
        </p>
      )}

      {labOpen && canPreviewLabs && member && labCatalog.data && labSeed && (
        <AddLabPanelDialog
          familyId={familyId!}
          member={member}
          catalog={labCatalog.data}
          seed={labSeed}
          open
          onOpenChange={setLabOpen}
          onSaved={rememberSavedPanel}
        />
      )}
      {labOpen && (labCatalog.isError || members.isError) && (
        <p className="mt-4 text-sm text-destructive" role="alert">
          Couldn't open lab review. <button type="button" className="font-semibold underline" onClick={() => {
            void labCatalog.refetch();
            void members.refetch();
          }}>Try again</button>
        </p>
      )}

      {extractQ.isFetching && <LoadingScreen />}

      {canPreview && rows && !extractQ.isFetching && (
        <div className="mt-5 space-y-4">
          <fieldset disabled={importing.editsLocked} aria-describedby={importingErrorId} className="min-w-0">
          <SectionCard
            label={
              rows.length === 0
                ? "No readings found"
                : `${includedCount} of ${rows.length} reading(s) will be imported`
            }
          >
            {rows.length === 0 ? (
              <EmptyState
                icon={<FileSearch />}
                title={labQ.isFetching ? "Looking for lab results…" : labQ.data?.candidates.length ? "No vital signs found" : labQ.error ? "Lab results couldn't be checked" : "No results recognised"}
                description={hasSavedPanel ? "Lab results are saved in the linked panel above." : savedPanels.isError ? "Saved lab panels couldn't be checked. Try again before adding these results." : labQ.data?.candidates.length ? "Lab results are ready to review above." : "You can read the original document and add lab results by hand, linked to this report."}
              />
            ) : (
              <DividedList>
                {rows.map((r, i) => (
                  <div key={i} className={cn("py-3.5", !r.include && "opacity-60")}>
                    {/* On a phone the decision goes on its own line: beside it the reading had about 100 px. */}
                    <div className="flex flex-wrap items-start gap-3">
                      <IconTile tone="teal" size={38}>
                        <Sparkles className="size-[18px]" />
                      </IconTile>
                      <div className="min-w-0 flex-1 space-y-1">
                        {r.context ? (
                          <Context context={r.context} label={r.label} />
                        ) : (
                          <p className="text-xs font-medium text-muted-foreground">
                            Reading {i + 1}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                          {r.context && (
                            <button
                              type="button"
                              onClick={() => {
                                setFocusContext(r.context);
                                setShowFullText(true);
                              }}
                              className="text-xs font-semibold text-primary hover:underline"
                            >
                              Find in document
                            </button>
                          )}
                          <RangeFlag row={r} familyId={familyId} memberId={memberId} />
                          {r.qualifier && (
                            <Badge variant="warning">
                              {r.qualifier} — summary stat, not a moment reading
                            </Badge>
                          )}
                          {r.conflict && (
                            <Badge variant="warning">Readers disagree — {r.conflict}</Badge>
                          )}
                          {r.source === "llm" && (
                            <Badge variant="secondary">
                              AI second reader only — not confirmed by the parser
                            </Badge>
                          )}
                          {r.source === "both" && (
                            <Badge variant="success">Both readers agree</Badge>
                          )}
                          {r.saved && <Badge variant="success">Saved</Badge>}
                        </div>
                      </div>
                      {!r.saved && <WriteGate block className="w-full sm:w-auto">
                        <div className="flex w-full shrink-0 items-center justify-between gap-1 sm:w-auto">
                          {/* An explicit two-way choice, not a label-shows-state toggle (a
                              button reading "Approved" looked like "click to approve" but
                              actually un-approved). The highlighted side is the decision;
                              the verbs match the final "Import N reading(s)" button. */}
                          <div
                            role="group"
                            aria-label={`Import decision for reading ${i + 1}`}
                            className="inline-flex overflow-hidden rounded-lg border"
                          >
                            <button
                              type="button"
                              aria-pressed={r.include}
                              onClick={() => patch(i, { include: true })}
                              className={cn(
                                "inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-semibold transition-colors",
                                r.include
                                  ? "bg-primary text-primary-foreground"
                                  : "bg-card text-muted-foreground hover:text-foreground",
                              )}
                            >
                              <Check className="size-3.5" /> Import
                            </button>
                            <button
                              type="button"
                              aria-pressed={!r.include}
                              onClick={() => patch(i, { include: false })}
                              className={cn(
                                "inline-flex items-center gap-1 border-l px-2.5 py-1.5 text-xs font-semibold transition-colors",
                                !r.include
                                  ? "bg-muted text-foreground"
                                  : "bg-card text-muted-foreground hover:text-foreground",
                              )}
                            >
                              <X className="size-3.5" /> Skip
                            </button>
                          </div>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label="Dismiss"
                            title="Dismiss this reading"
                            onClick={() => dismiss(i)}
                          >
                            <Trash2 className="size-4" />
                          </Button>
                        </div>
                      </WriteGate>}
                    </div>
                    <fieldset disabled={r.saved} className="mt-2.5 flex min-w-0 flex-wrap items-start gap-2 sm:pl-[50px]">
                      <Field label="Measurement" htmlFor={`m-${i}`}>
                        <Select
                          id={`m-${i}`}
                          className="w-44"
                          value={r.metric_type}
                          onChange={(e) => patch(i, { metric_type: e.target.value as MetricType })}
                        >
                          {METRICS.map((m) => (
                            <option key={m.value} value={m.value}>
                              {m.label}
                            </option>
                          ))}
                        </Select>
                      </Field>
                      <DecimalInput label="Value" id={`v-${i}`} className="w-24"
                        value={r.value} onChange={(value) => patch(i, { value })}
                        error={r.include && parseNumber(r.value) === null ? DECIMAL_HINT : undefined} />
                      {metricIsPaired(r.metric_type) && <DecimalInput label="/ Diastolic" id={`v2-${i}`} className="w-24"
                        value={r.value2} onChange={(value2) => patch(i, { value2 })}
                        error={r.include && r.value2.trim() && parseNumber(r.value2) === null ? DECIMAL_HINT : undefined} />}
                      <Field label="Unit" htmlFor={`u-${i}`}>
                        <Input
                          id={`u-${i}`}
                          className="w-24"
                          value={r.unit}
                          onChange={(e) => patch(i, { unit: e.target.value })}
                        />
                      </Field>
                      <Field label={r.detected ? "Date (from document)" : "Date"} htmlFor={`d-${i}`}>
                        <Input
                          id={`d-${i}`}
                          type="date"
                          className="w-40"
                          max={todayIso()}
                          value={r.measuredOn}
                          aria-invalid={r.include && incompleteDateTime(r) || undefined}
                          aria-describedby={r.include && incompleteDateTime(r) ? `dt-${i}-error` : undefined}
                          onChange={(e) => patch(i, { measuredOn: e.target.value })}
                        />
                      </Field>
                      <Field label={r.detected ? "Time (from document)" : "Time"} htmlFor={`t-${i}`}>
                        <Input
                          id={`t-${i}`}
                          type="time"
                          className="w-32"
                          value={r.measuredTime}
                          aria-invalid={r.include && incompleteDateTime(r) || undefined}
                          aria-describedby={r.include && incompleteDateTime(r) ? `dt-${i}-error` : undefined}
                          onChange={(e) => patch(i, { measuredTime: e.target.value })}
                        />
                      </Field>
                    </fieldset>
                    {invalid(r) && r.include && (
                      <p className="mt-1 text-xs text-destructive sm:pl-[50px]">
                        Enter a number to import this.
                      </p>
                    )}
                    {incompleteDateTime(r) && r.include && (
                      <p id={`dt-${i}-error`} className="mt-1 text-xs text-destructive sm:pl-[50px]">
                        Enter both a date and time, or clear both.
                      </p>
                    )}
                  </div>
                ))}
              </DividedList>
            )}
          </SectionCard>
          </fieldset>

          {/* The review itself stays readable for viewers; only the save is a write. */}
          <WriteGate
            fallback={
              rows.length > 0 ? (
                <p className="text-center text-sm text-muted-foreground">
                  You have view-only access — you can review these readings but not import them.
                </p>
              ) : null
            }
          >
            {includedCount > 0 || importing.snapshot ? (
              <div className="space-y-3">
                <fieldset disabled={importing.editsLocked} aria-describedby={importingErrorId} className="min-w-0 space-y-3">
                <p className="text-xs text-muted-foreground">
                  Each reading keeps its own date/time — detected from the document where possible,
                  otherwise today. Adjust any above before importing.
                </p>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="size-4"
                    checked={overwrite}
                    onChange={(e) => setOverwrite(e.target.checked)}
                  />
                  Replace any existing reading at the same date &amp; time (avoids duplicates if you
                  re-import this document)
                </label>
                <Button
                  className="w-full"
                  onClick={() => submitImport()}
                  disabled={importing.editsLocked || includedCount === 0 || rows.some((r) => r.include && (invalid(r) || incompleteDateTime(r)))}
                >
                  {importing.busy && <Spinner className="size-4 text-primary-foreground" />}
                  Import {includedCount} reading(s)
                </Button>
                </fieldset>
                {/* Outside the locked fieldset, so Retry stays usable beside the frozen import. */}
                <FormWriteError id={importingErrorId} write={importing} onRetry={importing.retry} onStartNewAfterReview={startNewImport} />
              </div>
            ) : null}
          </WriteGate>

          {/* The full document text, to expand for context when manually editing a reading.
              "Find in document" on a reading opens this and scrolls to its context. */}
          {extractQ.data?.text_preview && (
            <div>
              <button
                type="button"
                onClick={() => setShowFullText((v) => !v)}
                className="text-sm font-medium text-primary hover:underline"
              >
                {showFullText ? "Hide" : "Show"} full document text
              </button>
              {showFullText && <FullText text={extractQ.data.text_preview} focus={focusContext} />}
            </div>
          )}
        </div>
      )}

      {/* The one review action. Outside every suggestion branch, so it survives an import,
          a preview error, a denied extraction and zero suggestions once metadata is parsed/skipped. */}
      {familyId && selectedDoc && document.isSuccess && selectedDoc.id === docId && isReviewable(selectedDoc.parse_status) && (
        <DocumentReviewSection
          key={reviewScope}
          familyId={familyId}
          document={selectedDoc}
          pin={pin}
          scopeKey={reviewScope}
          isCurrent={isReviewCurrent}
          settling={refreshing || pinRead.isPending || pinRead.isFetching || extractQ.isFetching || labQ.isFetching}
          panelSaved={linkedPanels.savedThisVisit}
          onRetire={() => setReviewPin(prev => (prev && prev.key === reviewScopeRef.current ? { ...prev, pin: retireReview(prev.pin) } : prev))}
          onRefresh={() => { void refreshSuggestions(); }}
          onReviewed={(out) => {
            qc.setQueryData(["document", familyId, docId], out);
            void qc.invalidateQueries({ queryKey: ["documents", familyId] });
          }}
        />
      )}
    </div>
  );
}
