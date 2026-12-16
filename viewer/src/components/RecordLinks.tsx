/**
 * Record ↔ document links, read straight from the archive's own shards.
 *
 * Both directions are derived locally: a document's or study's `linked_record_ids` name the
 * records, and a record's documents are the rows that name it. A link only resolves when the
 * ID AND the person match — a reference to another person's record, or to a row this archive
 * doesn't carry, is skipped rather than guessed from a title. Labels and study dedupe are the
 * app's own pure helpers (`@/lib/documentLinks`, the twins of the native clients), so the copy
 * reads the same here as in the app.
 *
 * No fetch, no query client: a shard that fails to load says so and offers Retry, which asks
 * the loader for the same script again. A missing optional field (an older archive) is a
 * successful empty, never an error.
 */
import { documentName } from "@/lib/documents";
import { linkedRecordOptions, visibleRecordDocuments } from "@/lib/documentLinks";
import { sectionReadError } from "@/lib/readState";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Button } from "@dossiermd/shared/ui/button";
import { FileText, Folder } from "lucide-react";
import { Link } from "react-router-dom";
import { ScanBadge } from "~/components/DocumentPreview";
import type { DatasetKey } from "~/data/contract";
import type { DatasetRows } from "~/data/datasets";
import { useDataset } from "~/data/hooks";
import { ensureDataset } from "~/data/loader";
import { useMemberScope } from "~/data/scope";

type RecordRow = DatasetRows["records"];

/** The History focus address for one record — the person travels with it, so the page opens
 *  that person's card whatever the shell's picker is on. */
export function recordFocusPath(record: Pick<RecordRow, "id" | "member_id">): string {
  return `/history?member=${encodeURIComponent(record.member_id)}&record=${encodeURIComponent(record.id)}`;
}

/** A failed shard read: the sentence, and a Retry that asks the loader again. */
export function LoadRetry({ message, keys }: { message: string; keys: readonly DatasetKey[] }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">
      {message}
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          for (const key of keys) void ensureDataset(key);
        }}
      >
        Retry
      </Button>
    </div>
  );
}

/** "Linked records": the records one document or study is linked to, each opening its card. */
export function LinkedRecordList({
  linkedIds,
  memberId,
}: {
  linkedIds: readonly string[] | undefined;
  memberId: string;
}) {
  const { members } = useMemberScope();
  const records = useDataset("records");
  const member = members.find((m) => m.id === memberId);
  const options = linkedRecordOptions(records.rows, linkedIds ?? [], member, memberId);
  if (records.status === "error") {
    return (
      <section aria-labelledby="linked-records" className="mt-6">
        <h2 id="linked-records" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          Linked records
        </h2>
        <div className="mt-2">
          <LoadRetry message={sectionReadError("linked records")} keys={["records"]} />
        </div>
      </section>
    );
  }
  if (options.length === 0) return null;
  return (
    <section aria-labelledby="linked-records" className="mt-6">
      <h2 id="linked-records" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        Linked records
      </h2>
      <ul className="mt-2 flex flex-wrap gap-2">
        {options.map(({ record, label }) => (
          <li key={record.id}>
            <Link
              to={recordFocusPath(record)}
              className="inline-flex rounded-full border border-border bg-card px-3 py-1 text-xs font-semibold hover:border-primary/40 hover:text-primary"
            >
              {label}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** A record's documents: linked studies once each, then direct files that aren't slices of a
 *  linked study. Metadata links only — never a file path. */
export function RecordDocumentList({ record }: { record: RecordRow }) {
  const documents = useDataset("documents");
  const collections = useDataset("collections");
  const failed = (["documents", "collections"] as const).filter(
    (key) => (key === "documents" ? documents : collections).status === "error",
  );
  if (failed.length > 0) {
    return (
      <div className="mt-2">
        <LoadRetry message="Could not load linked documents." keys={failed} />
      </div>
    );
  }
  const mine = <T extends { member_id: string; linked_record_ids?: string[] | null }>(rows: readonly T[]) =>
    rows.filter((row) => row.member_id === record.member_id && (row.linked_record_ids ?? []).includes(record.id));
  const studies = mine(collections.rows);
  const files = visibleRecordDocuments(mine(documents.rows), studies);
  if (studies.length === 0 && files.length === 0) return null;
  return (
    <ul aria-label={`Documents linked to ${record.title}`} className="mt-2 space-y-1">
      {studies.map((study) => (
        <li key={study.id}>
          <Link to={`/collections/${study.id}`} className="inline-flex items-center gap-2 text-sm hover:text-primary">
            <Folder className="size-4 shrink-0" aria-hidden />
            {study.name}
          </Link>
        </li>
      ))}
      {files.map((doc) => (
        <li key={doc.id} className="flex flex-wrap items-center gap-2">
          <Link to={`/documents/${doc.id}`} className="inline-flex items-center gap-2 text-sm hover:text-primary">
            <FileText className="size-4 shrink-0" aria-hidden />
            {documentName(doc)}
          </Link>
          <ScanBadge doc={doc} />
          {doc.exclude_from_processing && (
            <Badge variant="outline" className="shrink-0">
              private
            </Badge>
          )}
        </li>
      ))}
    </ul>
  );
}
