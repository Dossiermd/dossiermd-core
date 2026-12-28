import { archivePreviewKind } from "~/data/fileTargets";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { SavedExplanationLinks } from "./RecordExplanations";
/**
 * Documents — the raw files an archive carries, and the studies they were grouped into.
 *
 * The archive's own `documents/` folder is the canonical copy; this is the index over it, so
 * every row links straight at the real file (`file_path`, verbatim — see `DocumentPreview`).
 * A file the archive holds no bytes for (still being checked, or removed, at export) carries
 * the app's scan label instead, and never a link to a path that isn't there.
 * Type icons and labels come from the app (`@/lib/documents`) so a lab report looks like a
 * lab report in both places.
 *
 * Collections (a scan study, an uploaded folder) get their own page: DICOM slices are the one
 * thing a browser can't open, and the exporter's pre-rendered previews are what makes the
 * study browsable at all.
 */
import { documentName, documentTypeIcon, documentTypeLabel, formatBytes } from "@/lib/documents";
import { formatDate, titleCase } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { documentConditionOptions, validConditionSelection } from "@/lib/documentLinks";
import { cn } from "@/lib/utils";
import { FileText, Folder } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, Navigate, useParams, useSearchParams } from "react-router-dom";
import {
  DicomPreview,
  DocumentPreview,
  ScanBadge,
  documentHref,
} from "~/components/DocumentPreview";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { LinkedRecordList, LoadRetry } from "~/components/RecordLinks";
import type { PreviewEntry } from "~/data/contract";
import type { CollectionRow, DocumentRow } from "~/data/datasets";
import { useBoot, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

// --- index ---------------------------------------------------------------------------

export function DocumentsIndex() {
  const { memberId, members } = useMemberScope();
  const [params] = useSearchParams();
  const { rows: documents, status } = useMemberRows("documents", memberId);
  const { rows: collections, status: collectionsStatus } = useMemberRows("collections", memberId);
  // Twin of the app's library filter: only the shown person's conditions, ID identity,
  // and a stored choice filters only while the current options still offer it.
  const records = useMemberRows("records", memberId);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const options = useMemo(
    () => documentConditionOptions(records.rows, members, memberId),
    [records.rows, members, memberId],
  );
  const conditionIds = validConditionSelection(selected, options);

  // The app's search route for a file (`/documents?doc=`), so a result opens the document.
  const wanted = params.get("doc");
  if (wanted) return <Navigate to={`/documents/${wanted}`} replace />;

  // Grouped slices show as their study's card; a study and a loose file each match on their
  // OWN links (an older archive's study carries none, which is no match, never an error).
  const matches = (linked: readonly string[] | null | undefined) =>
    conditionIds.size === 0 || (linked ?? []).some((id) => conditionIds.has(id));
  const toggle = (id: string) => {
    const next = new Set(conditionIds);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
  };
  const shownCollections = collections.filter((c) => matches(c.linked_record_ids));
  const loose = documents.filter((d) => !d.collection_id && matches(d.linked_record_ids));
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";
  const chip = (on: boolean) =>
    cn(
      "min-h-[36px] rounded-full px-3 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
      on ? "bg-accent text-primary" : "border border-border bg-card text-muted-foreground hover:bg-muted",
    );

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Documents"
        subtitle="Every file in this archive. The originals are in its documents/ folder — these rows link straight at them."
      />
      {documents.length === 0 && collections.length === 0 ? (
        <SectionEmpty
          status={[status, collectionsStatus]}
          icon={<FileText />}
          loading="Loading documents…"
          title="No documents in this archive"
          description="Files uploaded in the app are exported in their original format and listed here."
        />
      ) : (
        <div className="space-y-8">
          {records.status === "error" && (
            <LoadRetry message="Could not load condition filters. Try again." keys={["records"]} />
          )}
          {options.length > 0 && (
            <div role="group" aria-label="Filter by condition" className="flex flex-wrap items-center gap-1.5">
              <span className="mr-1 text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-3">
                Conditions
              </span>
              <button type="button" onClick={() => setSelected(new Set())} aria-pressed={conditionIds.size === 0} className={chip(conditionIds.size === 0)}>
                All
              </button>
              {options.map((c) => (
                <button key={c.id} type="button" onClick={() => toggle(c.id)} aria-pressed={conditionIds.has(c.id)} className={chip(conditionIds.has(c.id))}>
                  {c.label}
                </button>
              ))}
            </div>
          )}
          {shownCollections.length > 0 && (
            <section aria-labelledby="documents-collections">
              <h2
                id="documents-collections"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Studies &amp; folders
              </h2>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                {shownCollections.map((c) => (
                  <CollectionCard key={c.id} collection={c} owner={name(c.member_id)} />
                ))}
              </div>
            </section>
          )}
          <section aria-labelledby="documents-files">
            <h2
              id="documents-files"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Files
            </h2>
            <div className="mt-3 space-y-2">
              {loose.map((doc) => (
                <DocumentRowCard
                  key={doc.id}
                  doc={doc}
                  owner={memberId == null ? name(doc.member_id) : null}
                />
              ))}
              {loose.length === 0 && (
                <p className="text-sm text-muted-foreground">
                  {conditionIds.size > 0
                    ? "No loose files are linked to the chosen conditions."
                    : "Every file here belongs to a study above."}
                </p>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

function DocumentRowCard({ doc, owner }: { doc: DocumentRow; owner: string | null }) {
  useFormatPreferences();
  const Icon = documentTypeIcon(doc.document_type);
  return (
    <Card className="p-3 transition-colors hover:border-primary/40">
      <Link to={`/documents/${doc.id}`} className="flex items-center gap-3 hover:text-primary">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent text-accent-foreground">
          <Icon className="size-4" aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate font-medium">{documentName(doc)}</span>
          <span className="block truncate text-xs text-muted-foreground">
            {[
              titleCase(documentTypeLabel(doc.document_type)),
              owner,
              doc.document_date ? formatDate(doc.document_date) : null,
              formatBytes(doc.size_bytes),
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </span>
        <ScanBadge doc={doc} />
        {doc.exclude_from_processing && (
          <Badge variant="outline" className="shrink-0">
            private
          </Badge>
        )}
      </Link>
      <SavedExplanationLinks source={{ kind: "document", id: doc.id }} />
    </Card>
  );
}

function CollectionCard({ collection, owner }: { collection: CollectionRow; owner: string }) {
  useFormatPreferences();
  return (
    <Card className="p-4 transition-colors hover:border-primary/40">
      <Link to={`/collections/${collection.id}`} className="flex items-start gap-3 hover:text-primary">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent text-accent-foreground">
          <Folder className="size-4" aria-hidden />
        </span>
        <span className="min-w-0">
          <span className="block truncate font-semibold">{collection.name}</span>
          <span className="block truncate text-xs text-muted-foreground">
            {[
              titleCase(documentTypeLabel(collection.document_type)),
              owner,
              collection.collection_date ? formatDate(collection.collection_date) : null,
              `${collection.document_count} file${collection.document_count === 1 ? "" : "s"}`,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </span>
      </Link>
    </Card>
  );
}

// --- one document ---------------------------------------------------------------------

export function DocumentDetail() {
  useFormatPreferences();
  const { id: documentId } = useParams();
  const boot = useBoot();
  const { members } = useMemberScope();
  // Not member-scoped: a link to a file must open whoever the picker is currently on.
  const { rows: documents, status } = useMemberRows("documents", null);
  const doc = documents.find((d) => d.id === documentId);

  if (!doc) {
    return (
      <div className="mx-auto max-w-4xl">
        <PageHeader title="Document" back={{ to: "/documents", label: "All documents" }} />
        <SectionEmpty
          status={status}
          icon={<FileText />}
          loading="Loading the document…"
          title="This archive has no document with that address"
          description="It may have been added after the export, or the link is from another archive."
        />
      </div>
    );
  }

  const owner = members.find((m) => m.id === doc.member_id)?.display_name;
  const preview = boot?.previews?.[doc.id];
  const href = documentHref(doc);
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={documentName(doc)}
        back={
          doc.collection_id
            ? { to: `/collections/${doc.collection_id}`, label: "Back to the study" }
            : { to: "/documents", label: "All documents" }
        }
        subtitle={[
          titleCase(documentTypeLabel(doc.document_type)),
          owner,
          doc.document_date ? formatDate(doc.document_date) : null,
          formatBytes(doc.size_bytes),
        ]
          .filter(Boolean)
          .join(" · ")}
      />
      <DocumentPreview doc={doc} preview={preview} />
      <LinkedRecordList linkedIds={doc.linked_record_ids} memberId={doc.member_id} />
      {href && (
        <p className="mt-4 text-xs text-ink-3">
          In the archive at{" "}
          <code className="rounded bg-muted px-1 py-0.5 text-foreground">{href}</code>.
        </p>
      )}
    </div>
  );
}

// --- one collection ---------------------------------------------------------------------

export function CollectionDetail() {
  useFormatPreferences();
  const { id: collectionId } = useParams();
  const boot = useBoot();
  const { members } = useMemberScope();
  const { rows: collections, status } = useMemberRows("collections", null);
  const { rows: documents, status: documentsStatus } = useMemberRows("documents", null);
  const collection = collections.find((c) => c.id === collectionId);
  const slices = useMemo(
    () =>
      documents
        .filter((d) => d.collection_id === collectionId)
        .sort((a, b) => a.filename.localeCompare(b.filename)),
    [documents, collectionId],
  );

  if (!collection) {
    return (
      <div className="mx-auto max-w-4xl">
        <PageHeader title="Study" back={{ to: "/documents", label: "All documents" }} />
        <SectionEmpty
          status={status}
          icon={<Folder />}
          loading="Loading the study…"
          title="This archive has no study with that address"
          description="It may have been created after the export, or the link is from another archive."
        />
      </div>
    );
  }

  const owner = members.find((m) => m.id === collection.member_id)?.display_name;
  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader
        title={collection.name}
        back={{ to: "/documents", label: "All documents" }}
        subtitle={[
          titleCase(documentTypeLabel(collection.document_type)),
          owner,
          collection.collection_date ? formatDate(collection.collection_date) : null,
          `${slices.length} file${slices.length === 1 ? "" : "s"}`,
        ]
          .filter(Boolean)
          .join(" · ")}
      />
      <div className="mb-6">
        <LinkedRecordList linkedIds={collection.linked_record_ids} memberId={collection.member_id} />
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {slices.map((doc) => (
          <SliceTile key={doc.id} doc={doc} preview={boot?.previews?.[doc.id]} />
        ))}
      </div>
      {slices.length === 0 && (
        <SectionEmpty
          status={documentsStatus}
          icon={<Folder />}
          loading="Loading the study’s files…"
          title="This study lists no files"
          description="Its files may have been moved out of the study before the export."
        />
      )}
    </div>
  );
}

function SliceTile({ doc, preview }: { doc: DocumentRow; preview?: PreviewEntry }) {
  const kind = archivePreviewKind(doc);
  const Icon = documentTypeIcon(doc.document_type);
  const href = documentHref(doc);
  return (
    <Card className="overflow-hidden p-0 transition-colors hover:border-primary/40">
      <Link to={`/documents/${doc.id}`} className="block">
        {href === null ? (
          <span className="flex h-40 w-full flex-col items-center justify-center gap-2 bg-muted/40 text-muted-foreground">
            <Icon className="size-8" aria-hidden />
            <ScanBadge doc={doc} />
          </span>
        ) : kind === "image" ? (
          <img src={href} alt={documentName(doc)} className="h-40 w-full bg-black object-contain" />
        ) : kind === "dicom" ? (
          <DicomPreview doc={doc} preview={preview} className="h-40 rounded-none border-0" />
        ) : (
          // Filed emails and their attachments get their type's icon, rather than a scan preview.
          <span className="flex h-40 w-full items-center justify-center bg-muted/40 text-muted-foreground">
            <Icon className="size-8" aria-hidden />
          </span>
        )}
        <span className="block truncate px-3 py-2 text-xs font-medium">{documentName(doc)}</span>
      </Link>
    </Card>
  );
}
