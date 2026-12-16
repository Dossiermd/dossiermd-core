// The ONE explicit "Prepare this document" action, reused by the document row and
// the extraction review. A direct foreground call: no automatic retry, no replay, a
// synchronous double-tap guard, and a session/family/document fence on every completion.
// Twins: Android ui/DocumentPreparation.kt ↔ iOS UI/DocumentPreparation.swift.
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef, useState } from "react";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { api, sessionEpoch } from "@/lib/api";
import {
  PREPARE_DOCUMENT,
  type PreparationState,
  preparationMessage,
} from "@/lib/documentPreparation";

export function usePrepareDocument(familyId: string | undefined, documentId: string) {
  const qc = useQueryClient();
  const key = `${String(sessionEpoch())}|${familyId ?? ""}|${documentId}`;
  const latest = useRef(key);
  latest.current = key;
  const inFlight = useRef<string | null>(null);
  const [entry, setEntry] = useState<{ key: string; state: PreparationState }>({ key, state: "idle" });
  const state: PreparationState = entry.key === key ? entry.state : "idle";

  /** Resolves "queued"/"failed" for the CURRENT scope, or null when skipped or superseded. */
  const prepare = useCallback(async (): Promise<PreparationState | null> => {
    if (!familyId || !documentId || inFlight.current === key) return null;
    inFlight.current = key;
    setEntry({ key, state: "submitting" });
    const current = () => latest.current === key && `${String(sessionEpoch())}|${familyId}|${documentId}` === key;
    try {
      await api.reparseDocument(familyId, documentId);
      if (!current()) return null; // a late answer never publishes into another session/family
      setEntry({ key, state: "queued" });
      void qc.invalidateQueries({ queryKey: ["documents", familyId] });
      void qc.invalidateQueries({ queryKey: ["document", familyId, documentId], exact: true });
      void qc.invalidateQueries({ queryKey: ["extract", familyId, documentId] });
      void qc.invalidateQueries({ queryKey: ["lab-extract", familyId, documentId] });
      return "queued";
    } catch {
      if (!current()) return null;
      setEntry({ key, state: "failed" });
      return "failed";
    } finally {
      if (inFlight.current === key) inFlight.current = null;
    }
  }, [familyId, documentId, key, qc]);

  return { state, prepare };
}

/** The review screen's notice: the exact sentence, plus the write-gated action. */
export function PrepareDocumentNotice({
  familyId,
  documentId,
  documentPending,
}: {
  familyId: string;
  documentId: string;
  documentPending: boolean;
}) {
  const { state, prepare } = usePrepareDocument(familyId, documentId);
  const preparing = state === "queued" || documentPending;
  return (
    <div className="mt-4 space-y-2" role="status">
      <p className="text-sm text-muted-foreground">{preparationMessage(state, documentPending)}</p>
      {!preparing && (
        <WriteGate>
          <Button variant="outline" disabled={state === "submitting"} onClick={() => void prepare()}>
            {PREPARE_DOCUMENT}
          </Button>
        </WriteGate>
      )}
    </div>
  );
}
