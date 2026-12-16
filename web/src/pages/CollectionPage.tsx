import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useRouteHeading } from "@/components/RouteFocus";
import { useFileSaveOwner } from "@/lib/useFileSaveOwner";
import { classifyBlob } from "@/lib/fileSafety";
import { collectionScanStatus } from "@/lib/fileScan";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Download, Layers, Microscope, ScanLine } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { CornerstoneViewer } from "@/components/CornerstoneViewer";
import { DicomSeriesViewer } from "@/components/DicomSeriesViewer";
import { DocumentRow } from "@/components/DocumentRow";
import { FileScanBadge, ScanPendingDescription } from "@/components/FileScanBadge";
import { LinkRecordDialog } from "@/components/LinkRecordDialog";
import { LinkedRecordChips } from "@/components/LinkedRecordChips";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { WriteGate } from "@/components/WriteGate";
import { PollReadError } from "@/components/PollReadError";
import { ShareLinkDialog } from "@/components/ShareLinkDialog";
import { Button } from "@/components/ui/button";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { SectionCard, SectionLabel } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import { isFileServable, scanRefetchInterval } from "@/lib/fileScan";
import { isViewableImageSlice, renderDicomToPng } from "@/lib/dicom";
import { documentName, documentTypeLabel, formatBytes, isScanCollection } from "@/lib/documents";
import type { MedicalRecord } from "@/lib/types";
import { downloadGeneratedFile, formatDate } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/** Dedicated full page for a scan collection (e.g. a DICOM study) — its viewers,
 *  metadata, sharing, and the individual slices. Reached from global search. */
export function CollectionPage() {
  const headingRef = useRouteHeading();
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const { collectionId } = useParams();
  const navigate = useNavigate();

  const waitId = useId();
  const scanSeen = useRef<{ at: number | null }>({ at: null });
  const col = useFeatureQuery(["documents"], {
    queryKey: ["collection", familyId, collectionId],
    queryFn: ({ signal }) => api.getCollection(familyId!, collectionId!, signal),
    enabled: !!familyId && !!collectionId,
    // Poll while any slice is still being virus-checked (5 s, backing off; see lib/fileScan.ts).
    refetchInterval: (q) => scanRefetchInterval(q.state.data?.documents, scanSeen.current),
  });
  // A collection carries no status of its own: it is "checking" while any slice is.
  const scanStatus = collectionScanStatus(col.data?.documents ?? []);
  const checking = !isFileServable(scanStatus);
  const saveCurrent = useFileSaveOwner(`${familyId}|${collectionId}|${scanStatus}`);
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  // The study's own person's records — the linked-record list and the link dialog
  // only ever offer same-person records.
  const ownerId = col.data?.member_id ?? null;
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, { memberId: ownerId }],
    queryFn: ({ signal }) => api.listRecords(familyId!, { member_id: ownerId! }, signal),
    enabled: !!familyId && !!ownerId,
  });
  // Scoped to this study: a route change never leaves an old record's dialog open.
  const [opened, setOpened] = useState<{ collectionId?: string; record: MedicalRecord } | null>(null);
  const openRecord = opened && opened.collectionId === collectionId ? opened.record : null;
  const setOpenRecord = (record: MedicalRecord | null) =>
    setOpened(record ? { collectionId, record } : null);

  // The in-app imaging viewer (thumbs, series stack, advanced viewer) is only for a scan study —
  // a filed email is a collection too — and is gateable (plan-tiered on hosted); downloads always
  // work regardless.
  const flag = useFeatureFlags();
  const scan = col.data ? isScanCollection(col.data.document_type, col.data.documents) : false;
  const canView = scan && flag("imaging_viewer");

  // Image slices we can render an inline preview for (skip DICOMDIR/readme sidecars).
  const slices = useMemo(
    () => (canView ? (col.data?.documents ?? []).filter((d) => isViewableImageSlice(d.filename) && isFileServable(d.scan_status, d.file_available)) : []),
    [col.data, canView],
  );

  // doc id -> rendered preview url ("" = couldn't render, undefined = still loading).
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  // Slices whose download FAILED — kept apart from "" so a failed read isn't shown as "no preview".
  const [failedThumbs, setFailedThumbs] = useState<ReadonlySet<string>>(new Set());
  const [active, setActive] = useState(0);

  // Render each slice to a preview on demand (sequential, so the dark panel fills
  // top-to-bottom without firing dozens of decodes at once). Reuses the read-only
  // rasteriser in lib/dicom.ts; non-DICOM image files fall back to a direct blob.
  useEffect(() => {
    if (!familyId || slices.length === 0) return;
    let cancelled = false;
    const objectUrls: string[] = [];
    setThumbs({});
    setFailedThumbs(new Set());
    setActive(0);
    (async () => {
      for (const d of slices) {
        if (cancelled) break;
        try {
          const blob = await api.downloadDocument(familyId, d.id);
          const safety = await classifyBlob(d.filename, d.content_type, blob);
          if (cancelled) return;
          let url = safety.previewKind === "dicom" ? await renderDicomToPng(await blob.arrayBuffer()) : null;
          if (!url && safety.previewKind === "image") url = URL.createObjectURL(blob.slice(0, blob.size, safety.contentType));
          if (cancelled) {
            if (url?.startsWith("blob:")) URL.revokeObjectURL(url);
            break;
          }
          if (url?.startsWith("blob:")) objectUrls.push(url);
          setThumbs((t) => ({ ...t, [d.id]: url ?? "" }));
        } catch {
          if (!cancelled) {
            setThumbs((t) => ({ ...t, [d.id]: "" }));
            setFailedThumbs((f) => new Set(f).add(d.id));
          }
        }
      }
    })();
    return () => {
      cancelled = true;
      for (const u of objectUrls) URL.revokeObjectURL(u);
    };
  }, [familyId, slices]);

  // Only the server saying so is "not found" (mirrors DocumentPage). An outage, a timeout or a
  // 5xx is a read that didn't come back, so that offers a retry; cached data still renders.
  // TWIN: Android Documents.kt collection detail ("Could not load this collection. Try again.").
  const notFound = col.error instanceof ApiError && col.error.status === 404;
  if (!familyId || (col.isFetching && !col.data)) return <LoadingScreen />;
  if (notFound || (!col.data && !col.isError)) {
    return (
      <div className="py-16 text-center">
        <p className="text-muted-foreground">This collection couldn't be found.</p>
        <Button variant="outline" className="mt-4" onClick={() => navigate("/documents")}>
          Back to documents
        </Button>
      </div>
    );
  }
  if (!col.data) {
    return (
      <div className="mx-auto max-w-md space-y-4 py-16 text-center">
        <PollReadError
          message="Couldn't load this collection. Nothing has been lost."
          onRetry={() => void col.refetch()}
          checking={false}
        />
        <Button variant="outline" onClick={() => navigate("/documents")}>
          Back to documents
        </Button>
      </div>
    );
  }

  const c = col.data;
  const owner = members.data?.find((m) => m.id === c.member_id);
  const count = c.documents.length;

  async function download() {
    try {
      const blob = await api.downloadCollection(familyId!, c.id);
      if (saveCurrent()) downloadGeneratedFile(c.id, "zip", blob);
    } catch (err) {
      // The mapped 409/410 scan copy reaches the user; anything else stays generic.
      toast.error(err instanceof ApiError ? err.message : "Download failed");
    }
  }

  return (
    <div className="mx-auto max-w-[1040px]">
      <button
        type="button"
        onClick={() => navigate(-1)}
        className="mb-3 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground"
      >
        <ArrowLeft className="size-[18px]" /> Back to Documents
      </button>

      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 ref={headingRef} tabIndex={-1}
            className="truncate font-serif text-[30px] font-semibold leading-none tracking-tight"
            title={c.name}
          >
            {c.name}
          </h1>
          <p className="mt-1.5 text-[12.5px] font-medium text-muted-foreground">
            {owner && (
              <>
                <Link
                  to={`/people/${owner.id}`}
                  className="font-semibold text-foreground hover:text-primary"
                >
                  {owner.display_name}
                </Link>
                {" · "}
              </>
            )}
            {documentTypeLabel(c.document_type)} · {count} {scan ? "image" : "file"}
            {count === 1 ? "" : "s"} ·{" "}
            {formatBytes(c.size_bytes)}
            {c.collection_date ? ` · ${formatDate(c.collection_date)}` : ""}
          </p>
        </div>
        <FileScanBadge status={scanStatus} />
        <ShareLinkDialog familyId={familyId} collection={c} scanStatus={scanStatus} />
        {records.data && (
          <WriteGate>
            <LinkRecordDialog
              familyId={familyId}
              collection={c}
              records={records.data}
              onOpenRecord={setOpenRecord}
            />
          </WriteGate>
        )}
      </div>
      {/* Read for every role: each linked record opens its canonical detail. */}
      <div className="mb-4">
        <LinkedRecordChips
          records={records.data ?? []}
          linkedIds={c.linked_record_ids}
          member={owner}
          memberId={c.member_id}
          onOpen={setOpenRecord}
        />
      </div>
      <RecordDetailDialog
        familyId={familyId}
        record={openRecord}
        onOpenChange={(open) => !open && setOpenRecord(null)}
      />

      <div className="grid gap-4 lg:grid-cols-[220px_1fr]">
        {/* Series / viewer controls */}
        <SectionCard label={scan ? "Series" : "Files"}>
          <div className="rounded-[10px] bg-accent px-3 py-2.5 text-[12px] font-semibold text-primary">
            {c.name} · {count}
          </div>
          <div className="mt-3 flex flex-col gap-2">
            {canView && checking && (
              <Button
                variant="outline"
                size="sm"
                className="w-full justify-start"
                disabled
                aria-describedby={waitId}
              >
                <Layers className="size-4" /> View series
              </Button>
            )}
            {canView && !checking && (
              <DicomSeriesViewer
                familyId={familyId}
                collectionId={c.id}
                name={c.name}
                trigger={
                  <Button variant="outline" size="sm" className="w-full justify-start">
                    <Layers className="size-4" /> View series
                  </Button>
                }
              />
            )}
            {canView && checking && (
              <Button
                variant="outline"
                size="sm"
                className="w-full justify-start"
                disabled
                aria-describedby={waitId}
              >
                <Microscope className="size-4" /> Advanced viewer
              </Button>
            )}
            {canView && !checking && (
              <CornerstoneViewer
                familyId={familyId}
                collectionId={c.id}
                name={c.name}
                trigger={
                  <Button
                    variant="outline"
                    size="sm"
                    className="w-full justify-start"
                    title="Advanced viewer"
                  >
                    <Microscope className="size-4" /> Advanced viewer
                  </Button>
                }
              />
            )}
            {scan && !canView && (
              <p className="px-0.5 text-xs text-muted-foreground">
                The in-app imaging viewer isn't included in your plan — download the series to
                view it.
              </p>
            )}
            <Button
              variant="outline"
              size="sm"
              className="w-full justify-start"
              onClick={download}
              disabled={checking}
              aria-describedby={checking ? waitId : undefined}
            >
              <Download className="size-4" /> Download .zip
            </Button>
            {checking && <ScanPendingDescription id={waitId} />}
          </div>
        </SectionCard>

        {/* Inline preview panel + slices */}
        <div className="space-y-4">
          {slices.length > 0 && (
            <div className="rounded-lg border border-input bg-black p-4 shadow-card">
              <div className="grid grid-cols-4 gap-2">
                {slices.map((d, i) => {
                  const url = thumbs[d.id];
                  return (
                    <button
                      key={d.id}
                      type="button"
                      onClick={() => setActive(i)}
                      title={documentName(d)}
                      aria-label={`Slice ${i + 1} of ${slices.length}${
                        failedThumbs.has(d.id) ? ", couldn't load" : ""
                      }`}
                      className={`grid aspect-square place-items-center overflow-hidden rounded-lg bg-zinc-900 transition-[box-shadow] ${
                        i === active ? "ring-2 ring-primary" : "hover:ring-1 hover:ring-white/25"
                      }`}
                    >
                      {url === undefined ? (
                        <Spinner className="size-4 text-zinc-500" />
                      ) : failedThumbs.has(d.id) ? (
                        <span className="px-1 text-[10px] font-medium text-zinc-400">
                          Couldn't load
                        </span>
                      ) : url ? (
                        <img
                          src={url}
                          alt={documentName(d)}
                          className="size-full object-cover"
                          loading="lazy"
                        />
                      ) : (
                        <ScanLine className="size-5 text-zinc-600" />
                      )}
                    </button>
                  );
                })}
              </div>
              <p className="mt-3 px-0.5 text-[11px] font-medium text-zinc-400">
                {c.name} · slice {active + 1} of {slices.length} · scroll the series viewer to page
                through the stack
              </p>
            </div>
          )}

          <div>
            <SectionLabel className="mb-2.5">
              {scan ? "Images in this study" : "Files in this collection"}
            </SectionLabel>
            <div className="grid gap-2.5">
              {c.documents.map((d) => (
                <DocumentRow key={d.id} familyId={familyId} doc={d} />
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
