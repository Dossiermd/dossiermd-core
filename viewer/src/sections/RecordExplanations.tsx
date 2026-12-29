import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ExplanationContent } from "@/components/record-explanations/ExplanationContent";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { Schemas } from "@/lib/schema";
import { recordExplanationTitle, recordExplanationDate } from "@/lib/recordExplanationPresentation";
import { formatDateTime } from "@/lib/utils";
import { PageHeader } from "~/components/PageHeader";
import { useBoot, useDataset } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import type { PortableExplanationRow } from "~/data/datasets";
import { decodeExplanation } from "~/data/recordExplanations";
import { useRouteFocus } from "~/shell/RouteFocus";

type SourceRef = Schemas["SourceRef"];

/** One reusable backlink from every archived original to its derived saved copies. */
export function SavedExplanationLinks({ source }: { source: SourceRef }) {
  const { rows } = useDataset("record_explanations");
  const found = rows.map(decodeExplanation).filter(row => row?.links.some(link => link.source.kind === source.kind && link.source.id === source.id));
  if (!found.length) return null;
  return <Link className="mt-2 inline-block text-sm underline" to={`/record-explanations?source=${source.kind}:${source.id}`}>Saved explanations ({found.length})</Link>;
}

export function RecordExplanations() {
  useFormatPreferences();
  const unchecked = useBoot()?.manifest.explanation_notices?.generation_verification_unavailable ?? 0;
  const { memberId, members } = useMemberScope();
  const { rows, status } = useDataset("record_explanations");
  const { rows: records } = useDataset("records");
  const { rows: documents } = useDataset("documents");
  const { rows: panels } = useDataset("lab_panels");
  const { rows: supplements } = useDataset("supplements");
  const [params, setParams] = useSearchParams();
  const [evidence, setEvidence] = useState<Schemas["EvidenceBlock"] | null>(null);
  const citationButton = useRef<HTMLElement | null>(null);
  const { fallbackRef } = useRouteFocus();
  const openingOriginal = useRef(false);
  const openEvidence = (block: Schemas["EvidenceBlock"]) => {
    citationButton.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    openingOriginal.current = false;
    setEvidence(block);
  };
  const decoded = useMemo(() => rows.map(decodeExplanation), [rows]);
  const readable = decoded.filter((row): row is PortableExplanationRow => row !== null).filter(row => !memberId || row.member_id === memberId);
  const sourceFilter = params.get("source");
  const visible = readable.filter(row => !sourceFilter || row.links.some(link => `${link.source.kind}:${link.source.id}` === sourceFilter));
  const selected = visible.find(row => row.id === params.get("id"));
  const evidenceSource = evidence && selected?.result.sources.find(source => source.source.kind === evidence.source.kind && source.source.id === evidence.source.id);
  const originalLink = (source: SourceRef) => {
    if (source.kind === "document") return documents.some(d => d.id === source.id) ? `/documents/${source.id}` : null;
    if (source.kind === "lab_panel") return panels.some(p => p.id === source.id) ? `/labs/${source.id}` : null;
    if (source.kind === "record") return records.some(r => r.id === source.id) ? `/history?record=${source.id}` : null;
    const row = supplements.find(s => s.id === source.id);
    return row ? `/${row.kind === "medication" ? "medications" : "supplements"}?item=${row.id}` : null;
  };
  const unavailable = status === "error" || decoded.some(row => row === null) || (params.has("id") && !selected);
  return <div className="mx-auto max-w-3xl space-y-5">
    <PageHeader title="Saved explanations" subtitle="Derived explanations saved with this archive. Read the original records alongside them." />
    {!selected && unchecked > 0 && <p className="rounded-lg border p-3 text-sm">{unchecked} saved explanation{unchecked === 1 ? " was" : "s were"} preserved as historical copies because model configuration could not be checked.</p>}
    {unavailable && <p role="alert" className="rounded-lg border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground">Some saved explanations are unavailable because their data is damaged or uses an unsupported version.</p>}
    {!visible.length && !unavailable && <p role={status === "loading" || status === "idle" ? "status" : undefined} className="text-sm text-muted-foreground">{status === "loading" || status === "idle" ? "Loading saved explanations…" : "No saved explanations in this archive."}</p>}
    {!selected && visible.map(row => <div key={row.id} className="space-y-2 rounded-lg border bg-card p-4">
      <p className="font-semibold">{row.result.sources[0].title}</p>
      <p className="text-sm text-muted-foreground">{formatDateTime(row.result.generated_at)}</p>
      <Button variant="outline" onClick={() => { const next = new URLSearchParams(params); next.set("id", row.id); setParams(next); }}>Read saved explanation</Button>
    </div>)}
    {selected && <>
      <Button variant="ghost" onClick={() => { const next = new URLSearchParams(params); next.delete("id"); setParams(next); }}>All saved explanations</Button>
      {(selected.disposition === "generation_verification_unavailable" || selected.origin.disposition === "generation_verification_unavailable") && <p className="rounded-lg border p-3 text-sm">Model configuration was not checked when this historical copy was exported. It is preserved for your records.</p>}
      <ExplanationContent result={selected.result} subjectLabel={members.find(m => m.id === selected.result.sources[0].member_id)?.display_name ?? "Person not identified in this archive"} onEvidence={openEvidence} allowExternalLinks={false} />
      <section aria-label="Archived originals" className="space-y-2">
        {selected.result.sources.map(s => {
          const href = originalLink(s.source);
          return <p key={s.source.id}>{href ? <Link className="underline" to={href}>Open archived original: {s.title}</Link> : <span>Original unavailable in this archive: {s.title}</span>}</p>;
        })}
      </section>
    </>}
    {/* The citation that opened it, else this page's registered h1: the shared Dialog
        restores once at teardown, without scrolling, and never to the page body. Opening the
        original is a navigation, so the destination (its heading or exact card) owns focus. */}
    <Dialog open={evidence !== null} onOpenChange={open => { if (!open) setEvidence(null); }}
      returnFocusRef={citationButton} fallbackFocusRef={fallbackRef}>
      <DialogContent className="max-h-[85vh] overflow-y-auto" onCloseAutoFocus={event => {
        if (!openingOriginal.current) return;
        openingOriginal.current = false;
        event.preventDefault();
      }}>
        <DialogHeader><DialogTitle>Saved source passage</DialogTitle><DialogDescription>This is the source snapshot saved with the explanation.</DialogDescription></DialogHeader>
        {evidenceSource && <p className="text-sm font-medium">{recordExplanationTitle(evidenceSource).title}{` · ${recordExplanationDate(evidenceSource)}`}</p>}
        <blockquote className="whitespace-pre-wrap break-words text-sm">{evidence?.text}</blockquote>
        {evidence && (originalLink(evidence.source) ? <Link className="underline" to={originalLink(evidence.source)!} onClick={() => { openingOriginal.current = true; }}>Open archived original</Link> : <p className="text-sm text-muted-foreground">Original unavailable in this archive.</p>)}
      </DialogContent>
    </Dialog>
  </div>;
}
