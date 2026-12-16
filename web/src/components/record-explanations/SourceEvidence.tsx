import { useEffect, useRef } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { recordExplanationTitle, recordExplanationDate } from "@/lib/recordExplanationPresentation";
import type { Schemas } from "@/lib/schema";

/** Exact selected source text. PDF page/location highlighting is deliberately not implied. */
export function SourceEvidence({
  evidence,
  onClose,
  source,
  onOpenSource,
  autoFocus = true,
  pending = false,
}: {
  autoFocus?: boolean;
  pending?: boolean;
  evidence: Schemas["EvidenceBlock"];
  onClose: () => void;
  source?: Schemas["SourceSnapshot"];
  onOpenSource?: (source: Schemas["SourceSnapshot"]) => void;
}) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!autoFocus) return;
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: "nearest" });
  }, [evidence.id, autoFocus]);
  return (
    <aside ref={panel} tabIndex={-1} className="self-start rounded-xl border bg-muted/30 p-4" aria-labelledby="source-evidence-title">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p id="source-evidence-title" className="font-semibold">
            Selected source text
          </p>
          <p className="text-xs text-muted-foreground">{pending ? "Checking access…" : evidence.label}</p>
        </div>
        <Button variant="ghost" size="icon" aria-label="Close source text" onClick={onClose}>
          <X />
        </Button>
      </div>
      {!pending && source && <p className="text-sm">{recordExplanationTitle(source).title}{` · ${recordExplanationDate(source)}`}</p>}
      {source && onOpenSource && <Button variant="outline" size="sm" disabled={pending} onClick={() => onOpenSource(source)}>Open original</Button>}
      <blockquote className="mt-3 whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3 text-sm leading-6">
        {pending ? "" : evidence.text}
      </blockquote>
      <p className="mt-2 text-xs text-muted-foreground">
        {evidence.source.kind === "document"
          ? "This is the extracted passage used as evidence. It is not a verified highlight in the original file."
          : "This is the exact selected source field used as evidence."}
      </p>
    </aside>
  );
}
