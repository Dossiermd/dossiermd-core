import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { DocumentLabPanelButton } from "@/components/DocumentLabPanelButton";
import { WriteGate } from "@/components/WriteGate";
import { Button, buttonVariants } from "@/components/ui/button";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import type { DocumentMeta, LabPanel } from "@/lib/types";

export const ADD_ANOTHER_LAB_PANEL = "Add another lab panel";
export const editSavedPanelLabel = (panel: Pick<LabPanel, "panel_name">) => `Edit saved panel: ${panel.panel_name}`;
export const openSavedPanelLabel = (panel: Pick<LabPanel, "panel_name">) => `Open saved panel: ${panel.panel_name}`;
export const SAVED_PANELS_READ_FAILED = "Couldn't check saved lab panels. Try again.";

/**
 * Every lab panel linked to one document. The family's whole panel history is read (a panel can
 * belong to another person in the family) and filtered here by `document_id`; an incomplete read
 * says nothing, so nothing is offered from it. Kept under a family key, never a person's.
 * A panel saved on this visit stays listed while the list catches up.
 * Twins: Android ui/DocumentLabPanels.kt ↔ iOS UI/DocumentLabPanels.swift.
 */
export function useDocumentLabPanels(familyId: string | undefined, documentId: string, enabled = true) {
  const query = useFeatureQuery(["labs"], {
    queryKey: ["lab-panels", familyId, "document-links"],
    queryFn: ({ signal }) => historyWindow((page) => api.listLabPanels(familyId!, undefined, page), signal),
    select: (history) => (history.complete ? history.items : undefined),
    enabled: !!familyId && !!documentId && enabled,
  });
  const [confirmed, setConfirmed] = useState<{ documentId: string; panels: LabPanel[] }>({ documentId, panels: [] });
  useEffect(() => { setConfirmed((c) => (c.documentId === documentId ? c : { documentId, panels: [] })); }, [documentId]);
  const listed = query.data;
  const panels = useMemo(() => {
    const own = confirmed.documentId === documentId ? confirmed.panels : [];
    // A panel saved on this visit replaces its listed copy (an edit shows at once).
    const fromList = (listed ?? []).filter((p) => p.document_id === documentId)
      .map((p) => own.find((o) => o.id === p.id) ?? p);
    return [...fromList, ...own.filter((p) => !fromList.some((l) => l.id === p.id))];
  }, [listed, confirmed, documentId]);
  /** Whether the list was read whole: only then may a create be offered. */
  const loaded = query.isSuccess && !!listed;
  const remember = (panel: LabPanel) => setConfirmed((c) => {
    const own = c.documentId === documentId ? c.panels : [];
    return { documentId, panels: [...own.filter((p) => p.id !== panel.id), panel] };
  });
  /** A panel was saved (created or edited) on this visit. */
  const savedThisVisit = confirmed.documentId === documentId && confirmed.panels.length > 0;
  return { query, panels, loaded, remember, savedThisVisit };
}

export type DocumentLabPanelsState = ReturnType<typeof useDocumentLabPanels>;

/** The linked-panel list: one "Edit saved panel" choice per panel, saved by its own id, a Retry
 *  when the read failed (never a create) and "Add another lab panel" (a blank manual draft) only
 *  after a whole read found at least one. */
export function DocumentLabPanels({ familyId, doc, state }: { familyId: string; doc: DocumentMeta; state: DocumentLabPanelsState }) {
  const { query, panels, loaded, remember } = state;
  const [editing, setEditing] = useState<LabPanel | null>(null);
  const editingOpen = !!editing;
  const members = useFeatureQuery(["labs"], {
    queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId), enabled: editingOpen,
  });
  const catalog = useFeatureQuery(["labs"], {
    queryKey: ["lab-catalog", familyId], queryFn: ({ signal }) => api.getLabCatalog(familyId, signal), enabled: editingOpen,
  });
  useEffect(() => { setEditing(null); }, [familyId, doc.id]);
  const editMember = editing ? members.data?.find((m) => m.id === editing.member_id) : undefined;
  const editFailed = editingOpen && (members.isError || catalog.isError || (members.isSuccess && !editMember));

  if (query.isError && !panels.length) {
    return (
      <div className="mt-4" role="alert">
        <p className="text-sm text-destructive">{SAVED_PANELS_READ_FAILED}</p>
        <Button variant="outline" onClick={() => void query.refetch()}>Try again</Button>
      </div>
    );
  }
  if (!panels.length) return null;
  return (
    <SectionCard label="Lab results" className="mt-5">
      <p className="mb-3 text-sm text-muted-foreground">
        {panels.length === 1 ? "Saved as a lab panel" : `Saved as ${panels.length} lab panels`}
      </p>
      <ul className="flex flex-wrap gap-2">
        {panels.map((p) => (
          <li key={p.id}>
            <WriteGate fallback={
              <Link className={buttonVariants({ variant: "outline" })}
                to={`/labs/${encodeURIComponent(p.member_id)}?panel=${encodeURIComponent(p.id)}`}>
                {openSavedPanelLabel(p)}
              </Link>
            }>
              <Button variant="outline" onClick={() => setEditing(p)}>{editSavedPanelLabel(p)}</Button>
            </WriteGate>
          </li>
        ))}
      </ul>
      {query.isError && (
        <div className="mt-3" role="alert">
          <p className="text-sm text-destructive">{SAVED_PANELS_READ_FAILED}</p>
          <Button variant="outline" onClick={() => void query.refetch()}>Try again</Button>
        </div>
      )}
      {editFailed && <p role="alert" className="mt-2 text-sm text-destructive">Couldn't open lab entry. Try again.</p>}
      {loaded && <div className="mt-3"><DocumentLabPanelButton familyId={familyId} doc={doc} label={ADD_ANOTHER_LAB_PANEL} onSaved={remember} /></div>}
      {editing && editMember && catalog.data && (
        <AddLabPanelDialog
          familyId={familyId} member={editMember} catalog={catalog.data}
          panel={editing}
          open={editingOpen} onOpenChange={(o) => { if (!o) setEditing(null); }}
          onSaved={remember}
        />
      )}
    </SectionCard>
  );
}
