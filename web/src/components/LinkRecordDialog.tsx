import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link2, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Select } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { refreshQuery } from "@/lib/realtime";
import { useUnitRole } from "@/lib/roles";
import type { DocumentCollection, DocumentMeta, MedicalRecord } from "@/lib/types";
import { titleCase } from "@/lib/utils";

/**
 * Link a single document OR a whole collection to the records it supports — any
 * record type (condition, medication, procedure, lab result, …), not just
 * conditions. One component, uniform across file types.
 */
export function LinkRecordDialog({
  familyId,
  document,
  collection,
  records,
  onOpenRecord,
}: {
  familyId: string;
  document?: DocumentMeta;
  collection?: DocumentCollection;
  records: MedicalRecord[];
  /** Open a linked record's canonical detail. This dialog closes first, so details never
   *  stack on top of the picker. */
  onOpenRecord?: (record: MedicalRecord) => void;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [pick, setPick] = useState("");

  const isCollection = !!collection;
  const targetId = (document?.id ?? collection?.id)!;
  const memberId = (document?.member_id ?? collection?.member_id)!;
  const linked = document?.linked_record_ids ?? collection?.linked_record_ids ?? [];
  const cacheKey = isCollection ? "collections" : "documents";

  // Patch the cached list so the row's "Records (N)" updates instantly, then
  // revalidate. Works for both documents and collections (same shape field).
  const patchCache = (next: (ids: string[]) => string[]) => {
    qc.setQueriesData<{ id: string; linked_record_ids: string[] }[]>(
      { queryKey: [cacheKey, familyId] },
      // The shared prefix can hold non-list entries; only patch lists.
      (old) =>
        Array.isArray(old)
          ? old.map((x) =>
              x.id === targetId ? { ...x, linked_record_ids: next(x.linked_record_ids) } : x,
            )
          : old,
    );
    qc.invalidateQueries({ queryKey: [cacheKey, familyId] });
    // The single-item detail query the dedicated page reads — and which drives THIS modal's
    // body via its `document`/`collection` prop. Without patching it, linking/unlinking on
    // the document/collection page updated neither the page nor the modal list.
    const detailKey = [isCollection ? "collection" : "document", familyId, targetId];
    qc.setQueryData<{ linked_record_ids: string[] }>(detailKey, (old) =>
      old ? { ...old, linked_record_ids: next(old.linked_record_ids) } : old,
    );
    qc.invalidateQueries({ queryKey: detailKey });
    // The record-side panels show the same association.
    void refreshQuery(qc, ["record-document-links", familyId]);
  };

  const byId = new Map(records.map((c) => [c.id, c]));
  // Only records belonging to the same person as the target can be linked.
  const memberRecords = records.filter((c) => c.member_id === memberId);

  const link = useMutation({
    mutationFn: async (recordId: string) => {
      if (isCollection) await api.linkCollection(familyId, targetId, recordId);
      else await api.linkDocument(familyId, targetId, recordId);
    },
    onSuccess: (_data, recordId) => {
      patchCache((ids) => (ids.includes(recordId) ? ids : [...ids, recordId]));
      setPick("");
      toast.success("Linked");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not link."),
  });
  const unlink = useMutation({
    mutationFn: (recordId: string) =>
      isCollection
        ? api.unlinkCollection(familyId, targetId, recordId)
        : api.unlinkDocument(familyId, targetId, recordId),
    onSuccess: (_data, recordId) => patchCache((ids) => ids.filter((id) => id !== recordId)),
    // A refused unlink keeps the link on screen and says so — never a silent success.
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not unlink."),
  });

  const available = memberRecords.filter((c) => !linked.includes(c.id));
  // The read list is for every role; linking, unlinking and the picker are writes.
  const { canEdit } = useUnitRole();
  if (!canEdit && linked.length === 0) return null;
  const recordLabel = (r: MedicalRecord) => `${r.title} · ${titleCase(r.record_type)}`;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="ghost" size="sm">
          {/* The zero case reads as the action it is — dropping the count made "Records" and
              "Records (1)" look like two different features on adjacent rows. */}
          <Link2 /> {linked.length ? `Records (${linked.length})` : "Link a record"}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Linked records</DialogTitle>
          <DialogDescription>
            Connect this {isCollection ? "study" : "document"} to the records it supports — a
            condition, medication, procedure, lab result, and so on — for a traceable history.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4 space-y-4">
          {linked.length > 0 ? (
            <ul className="space-y-2">
              {linked.map((id) => {
                const r = byId.get(id);
                return (
                  <li
                    key={id}
                    className="flex items-center justify-between gap-2 rounded-md border bg-muted px-3 py-2 text-sm"
                  >
                    {r && onOpenRecord ? (
                      <button
                        type="button"
                        className="truncate text-left hover:text-primary"
                        onClick={() => {
                          setOpen(false);
                          onOpenRecord(r);
                        }}
                      >
                        {recordLabel(r)}
                      </button>
                    ) : (
                      <span className="truncate">{r ? recordLabel(r) : "Record"}</span>
                    )}
                    {canEdit && <Button
                      variant="ghost"
                      size="icon"
                      className="size-7"
                      aria-label="Unlink"
                      onClick={() => unlink.mutate(id)}
                    >
                      <X />
                    </Button>}
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">Not linked to any record yet.</p>
          )}

          {!canEdit ? null : available.length > 0 ? (
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <Select value={pick} onChange={(e) => setPick(e.target.value)} aria-label="Record">
                  <option value="">Add a record…</option>
                  {available.map((c) => (
                    <option key={c.id} value={c.id}>
                      {recordLabel(c)}
                    </option>
                  ))}
                </Select>
              </div>
              <Button disabled={!pick || link.isPending} onClick={() => link.mutate(pick)}>
                Link
              </Button>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              {memberRecords.length === 0
                ? "No records for this person yet — add one on their page first."
                : "All of this person’s records are linked."}
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
