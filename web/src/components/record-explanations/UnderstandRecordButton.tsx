import { Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useRouteFocus } from "@/components/RouteFocus";
import type { FocusRef } from "@dossiermd/shared/ui/focus";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import { recordExplanationTitle } from "@/lib/recordExplanationPresentation";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { ExplanationOriginal } from "./OriginalRecordFields";
import { RecordExplanationPanel } from "./RecordExplanationPanel";

type Source = Schemas["SourceRef"];
export function UnderstandRecordButton({ familyId, source, excluded, fallbackFocusRef }: {
  familyId: string; source: Source; excluded: boolean; fallbackFocusRef?: FocusRef;
}) {
  const flag = useFeatureFlags();
  const { user } = useAuth();
  const [epoch, setEpoch] = useState(sessionIdentity);
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<{ source: Source; id: string } | null>(null);
  const [original, setOriginal] = useState<{source: Source; title: string} | null>(null);
  const [title, setTitle] = useState("Help me understand this record");
  const { fallbackRef } = useRouteFocus();
  const heading = useRef<HTMLHeadingElement>(null);
  const originalFocus = useRef<HTMLElement | null>(null);
  const originalFallback = useRef<HTMLElement | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const reader = useRef<HTMLDivElement>(null);
  const originalReturn = useRef<{element: HTMLElement | null; scroll: number} | null>(null);
  const scope = `${user?.id}:${epoch}:${familyId}:${source.kind}:${source.id}`;
  useEffect(() => {
    const cleared = () => setEpoch(sessionIdentity());
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
  }, []);
  useEffect(() => { setSelected(null); setOriginal(null); setTitle("Help me understand this record"); }, [scope]);
  const activeSource = selected?.source ?? source;
  const openOriginal = (snapshot?: Schemas["SourceSnapshot"]) => {
    originalReturn.current = { element: document.activeElement instanceof HTMLElement ? document.activeElement : null, scroll: reader.current?.scrollTop ?? 0 };
    originalFocus.current = originalReturn.current.element;
    const parentTitle = originalFocus.current?.closest('[role="dialog"]')?.getAttribute("aria-labelledby");
    originalFallback.current = parentTitle ? originalFocus.current!.ownerDocument.getElementById(parentTitle) : heading.current;
    setOriginal({ source: snapshot?.source ?? activeSource, title: snapshot ? recordExplanationTitle(snapshot).title : title });
  };
  if (!flag("record_explanations")) return null;
  return <>
    <Button ref={trigger} variant="outline" size="sm" onClick={() => setOpen(true)}><Sparkles aria-hidden="true" /> Understand this record</Button>
    <Dialog open={open} onOpenChange={setOpen} returnFocusRef={trigger} fallbackFocusRef={fallbackFocusRef ?? fallbackRef}>
      <DialogContent className="flex h-[94dvh] max-w-4xl flex-col overflow-hidden">
        <DialogHeader><DialogTitle ref={heading} tabIndex={-1}>{title}</DialogTitle></DialogHeader>
        <Button variant="outline" className="self-start" onClick={() => openOriginal()}>Show original</Button>
        <div ref={reader} data-record-reader className="min-h-0 flex-1 overflow-y-auto">
          <RecordExplanationPanel key={`${scope}:${activeSource.kind}:${activeSource.id}`} familyId={familyId} source={activeSource} excluded={excluded && activeSource.id === source.id && activeSource.kind === source.kind} active={open}
            fallbackFocusRef={heading} requestedId={selected?.id} onOpenSource={openOriginal} onTitle={setTitle}
            onOpenSaved={(id, next) => {setOriginal(null); setSelected({source: next, id}); if (reader.current) reader.current.scrollTop = 0;}} />
        </div>
        <Dialog open={!!original} onOpenChange={value => {if (!value) setOriginal(null);}} returnFocusRef={originalFocus} fallbackFocusRef={originalFallback}>
          <DialogContent className="flex h-[90dvh] max-w-4xl flex-col overflow-hidden" onCloseAutoFocus={() => {
            if (reader.current && originalReturn.current) reader.current.scrollTop = originalReturn.current.scroll;
            originalFocus.current = originalReturn.current?.element ?? null;
          }}>
            <DialogHeader><DialogTitle>Original · {original?.title}</DialogTitle></DialogHeader>
            <Button variant="outline" className="self-start" onClick={() => setOriginal(null)}>Back to record</Button>
            {original && <section className="flex min-h-0 flex-1 flex-col overflow-y-auto" aria-label={`Original source: ${original.title}`}>
              <ExplanationOriginal familyId={familyId} source={original.source} excluded={excluded && original.source.id === source.id && original.source.kind === source.kind} />
            </section>}
          </DialogContent>
        </Dialog>
      </DialogContent>
    </Dialog>
  </>;
}
