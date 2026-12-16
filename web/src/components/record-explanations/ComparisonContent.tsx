import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/schema";
import {
  comparisonReasonText,
  recordExplanationEvidenceNumbers,
  recordExplanationFacts,
  recordExplanationDate,
} from "@/lib/recordExplanationPresentation";

type ExplanationResult = Schemas["ExplanationResult"];
type EvidenceBlock = Schemas["EvidenceBlock"];
type SourceSnapshot = Schemas["SourceSnapshot"];

const GROUPS = [
  ["changed", "What changed"],
  ["same", "What stayed the same"],
  ["cannot_compare", "What cannot be compared"],
] as const;

function literalValue(blocks: EvidenceBlock[], sources: SourceSnapshot[]): string {
  if (!blocks.length) return "Not recorded in this selection";
  return blocks.flatMap(block => recordExplanationFacts(block, sources.find(source => source.source.kind === block.source.kind && source.source.id === block.source.id))).map(fact => `${fact.label}: ${fact.value}`).join("; ");
}

function sourceHeading(source: SourceSnapshot): string {
  return `${source.title} · ${recordExplanationDate(source)}`;
}

/** Pure literal comparison. The caller owns evidence focus and source navigation. */
export function ComparisonContent({
  result,
  onEvidence,
  onOpenSource,
}: {
  result: ExplanationResult;
  onEvidence: (evidence: EvidenceBlock) => void;
  onOpenSource?: (source: SourceSnapshot) => void;
}) {
  const comparison = result.comparison;
  const current = result.sources[0];
  const earlier = result.sources[1];
  if (!comparison || !current || !earlier) return null;
  const numbers = recordExplanationEvidenceNumbers(result.sources);
  const byId = new Map(result.sources.flatMap(source => source.blocks).map(block => [block.id, block]));

  return <section aria-labelledby="record-comparison-heading" className="space-y-4">
    <div>
      <h2 id="record-comparison-heading" className="font-serif text-xl font-semibold">Comparison of selected records</h2>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        {[{ label: "Earlier selection", source: earlier }, { label: "Current selection", source: current }].map(({ label, source }) => (
          <div key={label} className="rounded-lg border bg-card p-3">
            <p className="text-xs font-semibold text-muted-foreground">{label}</p>
            <p>{sourceHeading(source)}</p>
            {onOpenSource && <Button type="button" variant="ghost" size="sm" onClick={() => onOpenSource(source)}>Open original</Button>}
          </div>
        ))}
      </div>
    </div>
    {GROUPS.map(([status, heading]) => {
      const items = comparison.items.filter(item => item.status === status);
      if (!items.length) return null;
      return <section key={status} aria-labelledby={`comparison-${status}`}>
        <h3 id={`comparison-${status}`} className="mb-2 font-serif text-lg font-semibold">{heading}</h3>
        <div className="space-y-3">
          {items.map((item, index) => {
            const left = item.left_evidence_ids.flatMap(id => byId.get(id) ?? []);
            const right = item.right_evidence_ids.flatMap(id => byId.get(id) ?? []);
            return <article key={`${item.label}:${index}`} className="rounded-lg border bg-card p-3">
              <h4 className="font-semibold">{item.label}</h4>
              <div className="mt-2 grid gap-3 sm:grid-cols-2">
                {[{ side: "earlier", label: "Earlier", blocks: left }, { side: "current", label: "Current", blocks: right }].map(column => <div key={column.side}>
                  <p className="text-xs font-semibold text-muted-foreground">{column.label}</p>
                  <p className="whitespace-pre-wrap text-sm">{literalValue(column.blocks, result.sources)}</p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {column.blocks.map(block => <Button
                      key={block.id}
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-auto min-h-8 px-2 py-1 text-xs"
                      onClick={() => onEvidence(block)}
                      aria-label={`View ${column.side} source ${numbers.get(block.id)} for ${item.label}`}
                    >[{numbers.get(block.id)}]</Button>)}
                  </div>
                </div>)}
              </div>
              {item.reason && <p className="mt-2 text-xs text-muted-foreground">{comparisonReasonText(item.reason)}</p>}
            </article>;
          })}
        </div>
      </section>;
    })}
  </section>;
}
