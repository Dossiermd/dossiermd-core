import { FileText, Stethoscope } from "lucide-react";
import { useMemo, useState } from "react";
import { CollectionRow } from "@/components/CollectionRow";
import { DocumentRow } from "@/components/DocumentRow";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { DOCUMENT_TYPES } from "@/lib/documents";
import { documentConditionOptions, validConditionSelection } from "@/lib/documentLinks";
import type {
  DocumentCollection,
  DocumentMeta,
  DocumentType,
  MedicalRecord,
  Member,
} from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * The person page's Documents card: a filter bar (by linked condition + document type
 * + date sort) over that person's collections and loose documents, plus a "Share these"
 * action that opens {@link ReportShareDialog} pre-scoped to documents and the selected
 * condition(s). Reuses the canonical {@link CollectionRow}/{@link DocumentRow} and the
 * same condition-filter pattern as the standalone DocumentsPage.
 *
 * Note: the share link filters documents by *condition* (server-side, via
 * RecordDocumentLink) — the type filter is view-only, so a shared report still includes
 * all types of the chosen condition's linked documents.
 */
export function PersonDocumentsCard({
  familyId,
  member,
  documents,
  collections,
  records,
  recordsWhole,
}: {
  familyId: string;
  member: Member;
  documents: DocumentMeta[];
  collections: DocumentCollection[];
  records: MedicalRecord[];
  /** Whether `records` came from a read that landed and left no private entry out. */
  recordsWhole: boolean;
}) {
  // Stored per family + person: a chip picked for one person never filters another's files.
  const scope = `${familyId}|${member.id}`;
  const [selection, setSelection] = useState<{ scope: string; ids: Set<string> }>({
    scope,
    ids: new Set(),
  });
  const [type, setType] = useState<DocumentType | "">("");
  const [sort, setSort] = useState("newest");

  // The library's own option/label helper, for this person only (defensive against extra rows).
  const conditions = useMemo(
    () => documentConditionOptions(records, [member], member.id),
    [records, member],
  );
  // The same set limits what is shared, and none means everything, so only a whole read may drop a
  // pick. TWIN: the phones' `keptConditionSelection`.
  const conditionIds = useMemo(() => {
    if (selection.scope !== scope) return new Set<string>();
    return recordsWhole ? validConditionSelection(selection.ids, conditions) : selection.ids;
  }, [selection, scope, conditions, recordsWhole]);
  const matchesCondition = (linked: string[]) =>
    conditionIds.size === 0 || linked.some((id) => conditionIds.has(id));
  const matchesType = (t: string) => !type || t === type;
  const toggleCondition = (id: string) => {
    const next = new Set(conditionIds);
    next.has(id) ? next.delete(id) : next.add(id);
    setSelection({ scope, ids: next });
  };

  const shownCollections = collections.filter(
    (c) => matchesCondition(c.linked_record_ids) && matchesType(c.document_type),
  );
  const shownDocuments = documents.filter(
    (d) => matchesCondition(d.linked_record_ids) && matchesType(d.document_type),
  );

  // One date-sorted feed interleaving collections and loose documents (undated last).
  const dir = sort === "oldest" ? 1 : -1;
  const feed = [
    ...shownCollections.map((c) => ({ kind: "collection" as const, date: c.collection_date, data: c })),
    ...shownDocuments.map((d) => ({ kind: "document" as const, date: d.document_date, data: d })),
  ].sort((a, b) => {
    if (!a.date && !b.date) return 0;
    if (!a.date) return 1;
    if (!b.date) return -1;
    return a.date < b.date ? dir : a.date > b.date ? -dir : 0;
  });

  const hasAny = collections.length > 0 || documents.length > 0;

  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2">
            <FileText className="size-4 text-muted-foreground" /> Documents
          </CardTitle>
          {hasAny && (
            <WriteGate>
              <ReportShareDialog
                familyId={familyId}
                member={member}
                presetSections={["documents"]}
                presetConditionIds={[...conditionIds]}
                trigger={
                  <Button variant="outline" size="sm">
                    <Stethoscope /> {conditionIds.size > 0 ? "Share these" : "Share documents"}
                  </Button>
                }
              />
            </WriteGate>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {hasAny && (
          <>
            <div className="space-y-1">
              <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                Filters
              </p>
              <div className="flex flex-wrap gap-2">
                <Select
                  className="w-auto min-w-0 max-w-[10rem]"
                  value={type}
                  onChange={(e) => setType(e.target.value as DocumentType)}
                  aria-label="Filter by type"
                >
                  <option value="">All types</option>
                  {DOCUMENT_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>
                <Select
                  className="w-auto min-w-0 max-w-[10rem]"
                  value={sort}
                  onChange={(e) => setSort(e.target.value)}
                  aria-label="Sort by date"
                >
                  <option value="newest">Newest first</option>
                  <option value="oldest">Oldest first</option>
                </Select>
              </div>
            </div>

            {(conditions.length > 0 || conditionIds.size > 0) && (
              <div className="space-y-1">
                <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                  Conditions
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setSelection({ scope, ids: new Set() })}
                    aria-pressed={conditionIds.size === 0}
                    className={cn(
                      "rounded-full border px-2.5 py-1 text-xs transition-colors",
                      conditionIds.size === 0
                        ? "border-primary bg-primary/10 text-primary"
                        : "text-muted-foreground hover:bg-muted",
                    )}
                  >
                    All
                  </button>
                  {conditions.map((c) => {
                    const on = conditionIds.has(c.id);
                    return (
                      <button
                        key={c.id}
                        type="button"
                        onClick={() => toggleCondition(c.id)}
                        aria-pressed={on}
                        className={cn(
                          "rounded-full border px-2.5 py-1 text-xs transition-colors",
                          on
                            ? "border-primary bg-primary/10 text-primary"
                            : "text-muted-foreground hover:bg-muted",
                        )}
                      >
                        {c.label}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}

        {!hasAny ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No documents yet.<WriteGate> Use “Upload document”.</WriteGate>
          </p>
        ) : feed.length > 0 ? (
          feed.map((item) =>
            item.kind === "collection" ? (
              <CollectionRow
                key={`c-${item.data.id}`}
                familyId={familyId}
                collection={item.data}
                records={records}
              />
            ) : (
              <DocumentRow
                key={`d-${item.data.id}`}
                familyId={familyId}
                doc={item.data}
                records={records}
              />
            ),
          )
        ) : (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No documents match the filter.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
