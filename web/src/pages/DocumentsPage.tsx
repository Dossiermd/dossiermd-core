import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, FileText, Folder, FolderUp, List, Sparkles, Tag, Upload } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { CollectionRow } from "@/components/CollectionRow";
import { DocumentRow } from "@/components/DocumentRow";
import { PageHeader } from "@/components/PageHeader";
import { StorageQuotaBanner } from "@/components/StorageQuotaBanner";
import { UploadCollectionDialog } from "@/components/UploadCollectionDialog";
import { UploadDocumentDialog } from "@/components/UploadDocumentDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { scanRefetchInterval } from "@/lib/fileScan";
import { useFeatureFlags } from "@/lib/featureFlags";
import { updateDocumentLists } from "@/lib/documentLists";
import { DOCUMENT_TYPES } from "@/lib/documents";
import { documentConditionOptions, validConditionSelection } from "@/lib/documentLinks";
import { useMemberRoute } from "@/lib/memberRoute";
import type { DocumentMeta, DocumentType } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

// A filter <select> styled as a rounded pill — teal-tinted while a non-default value is
// active, matching the design's teal-tint filter chips.
const pillFilter = (active: boolean) =>
  cn(
    "w-auto min-w-0 max-w-[12rem] rounded-full font-medium",
    active && "border-transparent bg-accent font-semibold text-primary",
  );

export function DocumentsPage() {
  const navigate = useNavigate();
  // Extraction is gateable (plan-tiered on hosted) — hide its header entry point.
  const flag = useFeatureFlags();
  const { activeUnit } = useUnit();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;

  // Person comes from the global header switcher (via useMemberRoute); no per-page picker.
  // It rides `?member=` since the path segment is taken by /documents/:documentId.
  const { activeMember: memberId } = useMemberRoute({
    basePath: "/documents",
    selfId: "",
    mode: "query",
  });
  const [type, setType] = useState<DocumentType | "">("");
  // "" = all years. On first load we default this to the most-recent year (see the effect below)
  // so the initial render is bounded — the dropdown still offers every year + "All years".
  const [year, setYear] = useState("");
  const yearDefaulted = useRef(false);
  // Encodes both the dimension (document's own date vs upload date) and direction, so a single
  // control offers 4 options. Upload date is the useful fallback when backfilling undated docs.
  const [sortKey, setSortKey] = useState("document_date:newest");
  // "list" = the flat date-sorted feed; "folders" = grouped by tag + linked condition.
  const [view, setView] = useState<"list" | "folders">("list");
  const [sortBy, sort] = sortKey.split(":") as ["document_date" | "uploaded", string];
  // Multi-select of condition record ids; empty = all. Filters by linked_record_ids. Scoped to
  // the family: a stored ID only filters while the current person's options still offer it.
  const [selection, setSelection] = useState<{ familyId: string | undefined; ids: Set<string> }>({
    familyId: undefined,
    ids: new Set(),
  });
  const [confirmDoc, setConfirmDoc] = useState<DocumentMeta | null>(null);
  // The two upload dialogs are opened from the "Upload" dropdown, so they run in
  // controlled mode here. Opening is deferred to the next tick so the Radix menu
  // can finish closing first (it returns focus on close, which would otherwise
  // steal it from the dialog).
  const [uploadDocOpen, setUploadDocOpen] = useState(false);
  const [uploadCollectionOpen, setUploadCollectionOpen] = useState(false);
  const openLater = (fn: () => void) => setTimeout(fn, 0);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  // Scoped to the addressed person, so chips never offer another person's conditions.
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, { memberId: memberId || null }],
    queryFn: ({ signal }) =>
      api.listRecords(familyId!, { member_id: memberId || undefined }, signal),
    enabled: !!familyId,
  });
  const conditionOptions = useMemo(
    () => documentConditionOptions(records.data ?? [], members.data ?? [], memberId || null),
    [records.data, members.data, memberId],
  );
  // The selection that may filter now: this family's IDs still offered for this person.
  const conditionIds = useMemo(
    () =>
      selection.familyId === familyId
        ? validConditionSelection(selection.ids, conditionOptions)
        : new Set<string>(),
    [selection, familyId, conditionOptions],
  );
  // Distinct years are fetched independently of the year filter (metadata is Tier-0, so this
  // returns just the plaintext dates without decrypting content) — otherwise the dropdown would
  // collapse to whatever year is currently selected. Scoped by member so it mirrors the list.
  const docYears = useFeatureQuery(["documents"], {
    queryKey: ["document-years", familyId, { memberId }],
    queryFn: ({ signal }) =>
      api.listDocuments(familyId!, { member_id: memberId || undefined, ungrouped: true }, signal),
    enabled: !!familyId,
  });
  const years = useMemo(
    () =>
      (
        Array.from(
          new Set((docYears.data ?? []).map((d) => d.document_date?.slice(0, 4)).filter(Boolean)),
        ) as string[]
      )
        .sort()
        .reverse(),
    [docYears.data],
  );
  // Default the year filter to the most-recent year once, on first load.
  useEffect(() => {
    if (!yearDefaulted.current && years.length > 0) {
      yearDefaulted.current = true;
      setYear(years[0]);
    }
  }, [years]);

  const scanSeen = useRef<{ at: number | null }>({ at: null });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { memberId, type, year, sortKey, ungrouped: true }],
    queryFn: ({ signal }) =>
      api.listDocuments(familyId!, {
        member_id: memberId || undefined,
        document_type: (type || undefined) as DocumentType | undefined,
        year: year ? Number(year) : undefined,
        sort,
        sort_by: sortBy,
        ungrouped: true, // grouped slices show as collection cards, not loose rows
      }, signal),
    // Wait for the years fetch so we apply the recent-year default before the first list fetch,
    // avoiding an initial unbounded all-years load.
    enabled: !!familyId && docYears.isSuccess,
    // Poll while a file is still being virus-checked (5 s, backing off; see lib/fileScan.ts).
    refetchInterval: (q) => scanRefetchInterval(q.state.data, scanSeen.current),
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId, { memberId }],
    queryFn: ({ signal }) => api.listCollections(familyId!, { member_id: memberId || undefined }, signal),
    enabled: !!familyId,
  });

  const memberName = (id: string) =>
    members.data?.find((m) => m.id === id)?.display_name ?? "Unknown";

  const del = useMutation({
    mutationFn: (id: string) => api.deleteDocument(familyId!, id),
    onSuccess: (_data, id) => {
      updateDocumentLists(qc, familyId!, (items) => items.filter((d) => d.id !== id));
      qc.invalidateQueries({ queryKey: ["documents", familyId] });
      toast.success("Document deleted");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not delete."),
  });
  const delCollection = useMutation({
    mutationFn: (id: string) => api.deleteCollection(familyId!, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["collections", familyId] });
      qc.invalidateQueries({ queryKey: ["documents", familyId] });
      toast.success("Collection deleted");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not delete."),
  });
  const [confirmCollection, setConfirmCollection] = useState<{ id: string; name: string } | null>(
    null,
  );

  if (!activeUnit) return <LoadingScreen />;

  const matchesCondition = (linked: string[]) =>
    conditionIds.size === 0 || linked.some((id) => conditionIds.has(id));
  const toggleCondition = (id: string) => {
    const next = new Set(conditionIds);
    next.has(id) ? next.delete(id) : next.add(id);
    setSelection({ familyId, ids: next });
  };
  const conditionLabel = new Map(conditionOptions.map((o) => [o.id, o.label]));
  const shownDocuments = (documents.data ?? []).filter((d) => matchesCondition(d.linked_record_ids));
  const shownCollections = (collections.data ?? []).filter((c) =>
    matchesCondition(c.linked_record_ids),
  );

  // One date-sorted list interleaving collections with loose documents (collections no
  // longer float to a separate section at the top). Undated items sort last either way.
  const dir = sort === "oldest" ? 1 : -1;
  const feed = [
    ...shownCollections.map((c) => ({
      kind: "collection" as const,
      date: sortBy === "uploaded" ? c.created_at : c.collection_date,
      data: c,
    })),
    ...shownDocuments.map((d) => ({
      kind: "document" as const,
      date: sortBy === "uploaded" ? d.created_at : d.document_date,
      data: d,
    })),
  ].sort((a, b) => {
    if (!a.date && !b.date) return 0;
    if (!a.date) return 1;
    if (!b.date) return -1;
    return a.date < b.date ? dir : a.date > b.date ? -dir : 0;
  });

  // One item renderer shared by the flat list and every folder, so rows never diverge.
  const renderItem = (item: (typeof feed)[number]) =>
    item.kind === "collection" ? (
      <CollectionRow
        key={`c-${item.data.id}`}
        familyId={activeUnit.id}
        collection={item.data}
        records={records.data}
        ownerName={memberName(item.data.member_id)}
        ownerHref={`/people/${item.data.member_id}`}
        onDelete={() => setConfirmCollection({ id: item.data.id, name: item.data.name })}
      />
    ) : (
      <DocumentRow
        key={`d-${item.data.id}`}
        familyId={activeUnit.id}
        doc={item.data}
        records={records.data}
        ownerName={memberName(item.data.member_id)}
        ownerHref={`/people/${item.data.member_id}`}
        onDelete={() => setConfirmDoc(item.data)}
      />
    );

  // Folder view: one folder per user tag (documents carry tags) and one per linked
  // condition (documents + collections), plus an "Unfiled" bucket. An item filed in
  // several places appears in each — folders are views, not moves.
  const folders: { key: string; label: string; icon: "tag" | "condition"; items: typeof feed }[] =
    [];
  if (view === "folders") {
    const byTag = new Map<string, typeof feed>();
    const byCondition = new Map<string, typeof feed>();
    const unfiled: typeof feed = [];
    for (const item of feed) {
      const tags = item.kind === "document" ? (item.data.tags ?? []) : [];
      const linked = item.data.linked_record_ids ?? [];
      for (const t of tags) byTag.set(t, [...(byTag.get(t) ?? []), item]);
      for (const rid of linked) byCondition.set(rid, [...(byCondition.get(rid) ?? []), item]);
      if (tags.length === 0 && linked.length === 0) unfiled.push(item);
    }
    for (const [rid, items] of byCondition) {
      const title =
        conditionLabel.get(rid) ?? (records.data ?? []).find((r) => r.id === rid)?.title;
      if (title) folders.push({ key: `r-${rid}`, label: title, icon: "condition", items });
    }
    folders.sort((a, b) => a.label.localeCompare(b.label));
    const tagFolders = [...byTag.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([t, items]) => ({ key: `t-${t}`, label: `#${t}`, icon: "tag" as const, items }));
    folders.push(...tagFolders);
    if (unfiled.length > 0)
      folders.push({ key: "unfiled", label: "Unfiled", icon: "tag", items: unfiled });
  }

  return (
    <div className="">
      <PageHeader
        title="Documents"
        actions={
          members.data ? (
            <WriteGate>
              {flag("lab_extraction") && (
                <Button variant="outline" onClick={() => navigate("/documents/extract")}>
                  <Sparkles /> Extract
                </Button>
              )}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button>
                    <Upload /> Upload document <ChevronDown />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => openLater(() => setUploadDocOpen(true))}>
                    <FileText /> Upload document
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onSelect={() => openLater(() => setUploadCollectionOpen(true))}
                  >
                    <FolderUp /> Upload folder or scan series
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </WriteGate>
          ) : undefined
        }
      />

      {members.data && (
        <>
          <UploadDocumentDialog
            familyId={activeUnit.id}
            members={members.data}
            defaultMemberId={memberId || undefined}
            open={uploadDocOpen}
            onOpenChange={setUploadDocOpen}
          />
          <UploadCollectionDialog
            familyId={activeUnit.id}
            members={members.data}
            defaultMemberId={memberId || undefined}
            open={uploadCollectionOpen}
            onOpenChange={setUploadCollectionOpen}
          />
        </>
      )}

      <StorageQuotaBanner className="mb-4" />

      <div className="mb-4 flex flex-wrap gap-2">
        <Select className={pillFilter(!!type)} value={type} onChange={(e) => setType(e.target.value as DocumentType)} aria-label="Filter by type">
          <option value="">All types</option>
          {DOCUMENT_TYPES.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </Select>
        <Select className={pillFilter(!!year)} value={year} onChange={(e) => setYear(e.target.value)} aria-label="Filter by year">
          <option value="">All years</option>
          {years.map((y) => (
            <option key={y} value={y}>
              {y}
            </option>
          ))}
        </Select>
        <Select
          className={pillFilter(sortKey !== "document_date:newest")}
          value={sortKey}
          onChange={(e) => setSortKey(e.target.value)}
          aria-label="Sort"
        >
          <option value="document_date:newest">Document date · newest</option>
          <option value="document_date:oldest">Document date · oldest</option>
          <option value="uploaded:newest">Upload date · newest</option>
          <option value="uploaded:oldest">Upload date · oldest</option>
        </Select>
        <div className="ml-auto inline-flex overflow-hidden rounded-full border" role="group" aria-label="View">
          <button
            type="button"
            aria-pressed={view === "list"}
            onClick={() => setView("list")}
            className={cn(
              "inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold transition-colors",
              view === "list" ? "bg-accent text-primary" : "bg-card text-muted-foreground hover:text-foreground",
            )}
          >
            <List className="size-3.5" /> List
          </button>
          <button
            type="button"
            aria-pressed={view === "folders"}
            onClick={() => setView("folders")}
            className={cn(
              "inline-flex items-center gap-1.5 border-l px-3 py-1.5 text-xs font-semibold transition-colors",
              view === "folders" ? "bg-accent text-primary" : "bg-card text-muted-foreground hover:text-foreground",
            )}
          >
            <Folder className="size-3.5" /> Folders
          </button>
        </div>
      </div>

      {/* Filter by condition(s) — pick one or more to see only their linked documents.
          Handy for isolating a condition's paperwork (e.g. before sharing it). */}
      {records.isError && (
        <div role="alert" className="mb-4 flex flex-wrap items-center gap-2 text-sm text-destructive">
          Could not load condition filters. Try again.
          <Button variant="outline" size="sm" onClick={() => void records.refetch()}>
            Retry
          </Button>
        </div>
      )}
      {conditionOptions.length > 0 && (
        <div className="mb-4 flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-3">
            Conditions
          </span>
          <button
            type="button"
            onClick={() => setSelection({ familyId, ids: new Set() })}
            aria-pressed={conditionIds.size === 0}
            className={cn(
              "rounded-full px-3 py-1 text-xs font-semibold transition-colors",
              conditionIds.size === 0
                ? "bg-accent text-primary"
                : "border border-border bg-card text-muted-foreground hover:bg-muted",
            )}
          >
            All
          </button>
          {conditionOptions.map((c) => {
            const on = conditionIds.has(c.id);
            return (
              <button
                key={c.id}
                type="button"
                onClick={() => toggleCondition(c.id)}
                aria-pressed={on}
                className={cn(
                  "rounded-full px-3 py-1 text-xs font-semibold transition-colors",
                  on
                    ? "bg-accent text-primary"
                    : "border border-border bg-card text-muted-foreground hover:bg-muted",
                )}
              >
                {c.label}
              </button>
            );
          })}
        </div>
      )}

      {documents.isLoading || docYears.isLoading ? (
        <PageSkeleton kind="list" rows={5} />
      ) : feed.length > 0 ? (
        view === "folders" ? (
          <div className="grid gap-3">
            {folders.map((f) => (
              <Disclosure
                key={f.key}
                label={
                  <span className="inline-flex items-center gap-2">
                    {f.icon === "condition" ? (
                      <Folder className="size-4 text-primary" aria-hidden />
                    ) : (
                      <Tag className="size-4 text-muted-foreground" aria-hidden />
                    )}
                    <span className="font-medium">{f.label}</span>
                    <span className="text-xs tabular-nums text-muted-foreground">
                      {f.items.length}
                    </span>
                  </span>
                }
              >
                <div className="grid gap-3 pt-2">{f.items.map(renderItem)}</div>
              </Disclosure>
            ))}
          </div>
        ) : (
          <div className="grid gap-3">{feed.map(renderItem)}</div>
        )
      ) : type || year || conditionIds.size > 0 ? (
        <div className="rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center">
          <FileText className="mx-auto size-8 text-muted-foreground" aria-hidden />
          <h2 className="mt-3 text-base font-semibold">No documents match your filters</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            Try a different document type, year, or condition, or clear your filters to see everything.
          </p>
          <Button
            type="button"
            variant="outline"
            className="mt-4"
            onClick={() => {
              setType("");
              setYear("");
              setSelection({ familyId, ids: new Set() });
            }}
          >
            Clear filters
          </Button>
        </div>
      ) : (
        <BlurredPreview
          icon={<FileText />}
          title="No documents yet"
          description="Upload a letter, lab result, or report — or a scan folder. Everything is encrypted before it’s stored."
          sample="list"
          action={
            members.data ? (
              <WriteGate>
                <UploadDocumentDialog
                  familyId={activeUnit.id}
                  members={members.data}
                  defaultMemberId={memberId || undefined}
                />
              </WriteGate>
            ) : undefined
          }
        />
      )}

      <ConfirmDialog
        open={!!confirmDoc}
        onOpenChange={(o) => !o && setConfirmDoc(null)}
        destructive
        title={confirmDoc ? `Delete ${confirmDoc.display_name ?? confirmDoc.filename}?` : ""}
        description="This permanently deletes the document. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => {
          if (confirmDoc) del.mutate(confirmDoc.id, { onSuccess: () => setConfirmDoc(null) });
        }}
      />

      <ConfirmDialog
        open={!!confirmCollection}
        onOpenChange={(o) => !o && setConfirmCollection(null)}
        destructive
        title={confirmCollection ? `Delete "${confirmCollection.name}"?` : ""}
        description="This permanently deletes the whole collection and all its files. This can't be undone."
        confirmLabel="Delete collection"
        loading={delCollection.isPending}
        onConfirm={() => {
          if (confirmCollection)
            delCollection.mutate(confirmCollection.id, {
              onSuccess: () => setConfirmCollection(null),
            });
        }}
      />
    </div>
  );
}
