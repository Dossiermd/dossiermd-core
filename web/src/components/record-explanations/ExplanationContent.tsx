import { useFormatPreferences } from "@/lib/formatPreferences";
import { useState } from "react";
import { ExternalLink, History, Info } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/schema";
import { recordExplanationEvidenceNumbers, recordExplanationSections, recordExplanationTitle, recordExplanationDate, recordExplanationFacts } from "@/lib/recordExplanationPresentation";
import { formatDate, formatDateTime, titleCase } from "@/lib/utils";
import { ComparisonContent } from "./ComparisonContent";

type ExplanationResult = Schemas["ExplanationResult"];
type EvidenceBlock = Schemas["EvidenceBlock"];
type SourceSnapshot = Schemas["SourceSnapshot"];
type Statement = Schemas["ExplanationStatement"];

function evidenceFor(result: ExplanationResult, ids: string[]): EvidenceBlock[] {
  const wanted = new Set(ids);
  return result.sources.flatMap(source => source.blocks).filter(block => wanted.has(block.id));
}
function sourceLabel(source: SourceSnapshot): string {
  if (source.record_type) return titleCase(source.record_type);
  if (source.source.kind === "lab_panel") return "Test results";
  if (source.source.kind === "supplement") return "Regimen";
  return titleCase(source.source.kind);
}

// Twins: Android/iOS explanationCoverage. Selection coverage does not prove extraction loss.
function coverageMessages(source: SourceSnapshot): string[] {
  const c = source.coverage, messages: string[] = [];
  const document = source.source.kind === "document", selected = c.scope === "selected_passages";
  if (selected) messages.push(document ? "This explanation uses selected passages from the source." : "This explanation uses selected fields from the source.");
  if (!document) {
    if (!selected && c.completeness === "partial") messages.push("Only part of this source was available.");
    if (c.completeness === "unknown") messages.push("The completeness of this saved source is unknown.");
  } else if (c.pages_total != null && c.pages_read != null) {
    messages.push(c.pages_read === c.pages_total ? `Text was extracted from all ${c.pages_total} pages.` : `Readable text was extracted from ${c.pages_read} of ${c.pages_total} pages.`);
  } else if (!selected && c.completeness !== "unknown") {
    messages.push(c.completeness === "complete" ? "All available text was extracted." : "Only part of the source text was available.");
  }
  if (document && c.pages_total != null && c.pages_read == null) messages.push(`${c.pages_total} pages total.`);
  if (document && c.pages_read != null && c.pages_total == null) messages.push(`Readable text was extracted from ${c.pages_read} pages.`);
  if (document && c.completeness === "unknown") messages.push("The completeness of this saved source is unknown.");
  if (c.text_truncated) messages.push(document ? "Some extracted text was truncated." : "Some source text was truncated.");
  return [...messages, ...(c.warnings ?? [])];
}
function safeReferenceUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  try { const url = new URL(value); return ["https:", "http:"].includes(url.protocol) ? url.toString() : null; } catch { return null; }
}

export function SelectedFieldText({ block }: { block: EvidenceBlock }) {
  return <span>{recordExplanationFacts(block).map((fact, index) => (
    <span key={index} className="block">
      <span className="block text-sm font-medium">{fact.label}</span>
      <span className="line-clamp-2 text-xs text-muted-foreground">{fact.value}</span>
    </span>
  ))}</span>;
}

export function EvidenceButtons({ blocks, numbers, label, onEvidence }: {
  blocks: EvidenceBlock[];
  numbers: Map<string, number>;
  label: string;
  onEvidence?: (evidence: EvidenceBlock) => void;
}) {
  if (!onEvidence) return null;
  return <span className="ml-2 inline-flex flex-wrap gap-1">{blocks.map(block => (
    <Button key={block.id} type="button" variant="ghost" size="sm"
      className="h-auto min-h-8 px-2 py-1 text-xs" onClick={() => onEvidence(block)}
      aria-label={`View source ${numbers.get(block.id)} for ${label}`}>
      [{numbers.get(block.id)}]
    </Button>
  ))}</span>;
}

function SourceFacts({ source, onOpenSource }: {
  source: SourceSnapshot;
  onOpenSource?: (source: SourceSnapshot) => void;
}) {
  const [aboutOpen, setAboutOpen] = useState(false);
  const display = recordExplanationTitle(source);
  return <div className="rounded-lg border bg-muted/30 p-3">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <p className="font-medium">{display.title}</p>
        <p className="text-xs text-muted-foreground">
          {sourceLabel(source)}{` · ${recordExplanationDate(source)}`}
        </p>
      </div>
      {onOpenSource && <Button variant="ghost" size="sm" onClick={() => onOpenSource(source)}>
        <ExternalLink aria-hidden="true" /> Open original
      </Button>}
    </div>
    {coverageMessages(source).map(message => (
      <p key={message} className="mt-2 flex items-start gap-1.5 text-xs text-ochre">
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />{message}
      </p>
    ))}
    {source.coverage.method && <details className="mt-2 text-xs text-muted-foreground"
      onToggle={event => setAboutOpen(event.currentTarget.open)}>
      <summary>About this explanation</summary>
      {aboutOpen && <p>Text method: {source.coverage.method.toUpperCase()}</p>}
    </details>}
    {display.exactFilename && <details className="mt-2 text-xs text-muted-foreground">
      <summary>File details</summary>
      <p className="mt-1 break-all">Exact filename: {display.exactFilename}</p>
    </details>}
  </div>;
}

function BasicFacts({ sources, numbers, onEvidence }: {
  sources: SourceSnapshot[];
  numbers: Map<string, number>;
  onEvidence?: (evidence: EvidenceBlock) => void;
}) {
  return <div className="space-y-3">{sources.map(source => (
    <section key={`${source.source.kind}:${source.source.id}`} aria-label={`Selected details: ${source.title}`}>
      <h3 className="mb-1 font-semibold">{recordExplanationTitle(source).title}</h3>
      <dl className="divide-y rounded-lg border bg-card px-3">
        {source.blocks.flatMap(block => recordExplanationFacts(block, source)).map((fact, index) => (
          <div key={`${fact.evidence.id}:${fact.label}:${index}`}
            className={fact.document ? "space-y-1 py-2" : "grid gap-1 py-2 sm:grid-cols-[10rem_1fr]"}>
            <dt className="text-xs font-semibold text-muted-foreground">{fact.label}</dt>
            <dd className="text-sm">
              {fact.document ? <div className="space-y-2">
                {fact.value.split(/\n\s*\n/).map((paragraph, i) => (
                  <p key={i} className="whitespace-pre-wrap break-words">{paragraph}</p>
                ))}
              </div> : <span className="whitespace-pre-wrap break-words">{fact.value}</span>}
              <EvidenceButtons blocks={[fact.evidence]} numbers={numbers} label={fact.label} onEvidence={onEvidence} />
            </dd>
          </div>
        ))}
      </dl>
    </section>
  ))}</div>;
}

export function OriginalSourceFields({ source, subjectLabel }: { source: SourceSnapshot; subjectLabel: string }) {
  return <section aria-label="Original record fields" className="space-y-3 overflow-y-auto">
    <p className="text-sm text-muted-foreground">For {subjectLabel}</p>
    <SourceFacts source={source} />
    <p className="text-xs text-muted-foreground">Current readable source fields. These are not a saved explanation.</p>
    <BasicFacts sources={[source]} numbers={recordExplanationEvidenceNumbers([source])} />
  </section>;
}

function StatementList({ result, entries, numbers, onEvidence, onSaveQuestion, savingQuestions }: {
  result: ExplanationResult;
  entries: Array<{ statement: Statement; index: number }>;
  numbers: Map<string, number>;
  onEvidence: (evidence: EvidenceBlock) => void;
  onSaveQuestion?: (index: number, saved: boolean) => void;
  savingQuestions?: boolean;
}) {
  return <ul className="space-y-3">{entries.map(({ statement, index }) => {
    const evidence = evidenceFor(result, statement.evidence_ids);
    const saved = (result.saved_question_indices ?? []).includes(index);
    return <li key={`${statement.section}-${index}`} className="rounded-lg border bg-card p-3">
      <p className="whitespace-pre-wrap text-sm leading-6">{statement.text}</p>
      <EvidenceButtons blocks={evidence} numbers={numbers} label={evidence[0]?.label ?? statement.section} onEvidence={onEvidence} />
      {statement.section === "questions" && <div className="mt-2 flex flex-wrap items-center gap-2">
        {saved && <span className="text-xs text-muted-foreground">Saved with this explanation</span>}
        {onSaveQuestion && <Button type="button" variant="outline" size="sm" disabled={savingQuestions}
          onClick={() => onSaveQuestion(index, !saved)}
          aria-label={`${saved ? "Remove saved" : "Save"} question: ${statement.text}`}>
          {saved ? "Remove saved question" : "Save question"}
        </Button>}
      </div>}
    </li>;
  })}</ul>;
}

function Terms({ result, numbers, onEvidence, allowExternalLinks }: {
  result: ExplanationResult;
  numbers: Map<string, number>;
  onEvidence: (evidence: EvidenceBlock) => void;
  allowExternalLinks: boolean;
}) {
  useFormatPreferences();
  return <dl className="space-y-2">{result.terms.map(term => {
    const reference = result.references.find(item => item.id === term.reference_id);
    const url = allowExternalLinks ? safeReferenceUrl(reference?.source_url) : null;
    const evidence = evidenceFor(result, term.evidence_ids);
    return <div key={term.term} className="rounded-lg border bg-card p-3">
      <dt className="font-semibold">{term.term}</dt>
      <dd className="mt-1 text-sm text-muted-foreground">{reference?.definition}</dd>
      {reference && <p className="mt-2 text-xs text-muted-foreground">
        {url ? <a className="underline" href={url} target="_blank" rel="noreferrer">{reference.source_title}</a> : reference.source_title}
        {" · reviewed "}{formatDate(reference.reviewed_on)}
      </p>}
      <EvidenceButtons blocks={evidence} numbers={numbers} label={evidence[0]?.label ?? term.term} onEvidence={onEvidence} />
    </div>;
  })}</dl>;
}

export function ExplanationContent({ result, onEvidence, onOpenSource, subjectLabel, allowExternalLinks = true, isDemo = false, onSaveQuestion, savingQuestions, questionSaveError }: {
  result: ExplanationResult;
  subjectLabel?: string;
  allowExternalLinks?: boolean;
  isDemo?: boolean;
  onEvidence: (evidence: EvidenceBlock) => void;
  onOpenSource?: (source: SourceSnapshot) => void;
  onSaveQuestion?: (index: number, saved: boolean) => void;
  savingQuestions?: boolean;
  questionSaveError?: string;
}) {
  useFormatPreferences();
  const [detailsOpen, setDetailsOpen] = useState(false);
  const primary = result.sources[0];
  const numbers = recordExplanationEvidenceNumbers(result.sources);
  const entries = result.statements.map((statement, index) => ({ statement, index }));
  const sections = primary ? recordExplanationSections(result.statements, result.terms, primary.source.kind) : [];
  return <div className="space-y-5">
    <header>
      {primary && <h1 className="font-serif text-2xl font-semibold">{recordExplanationTitle(primary).title}</h1>}
      <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        {subjectLabel && <span>For {subjectLabel}</span>}
        {primary && <span>{recordExplanationDate(primary)}</span>}
        {result.mode === "explanation" && <Badge>Generated explanation</Badge>}
        {result.historical && <Badge variant="warning"><History aria-hidden="true" className="size-3" /> Saved historical copy</Badge>}
      </div>
    </header>
    {result.comparison && <ComparisonContent result={result} onEvidence={onEvidence} onOpenSource={onOpenSource} />}
    {result.mode === "basic" ? <>
      <section aria-labelledby="basic-record-heading">
        <h2 id="basic-record-heading" className="mb-2 font-serif text-lg font-semibold">Original text and details</h2>
        <p className="mb-3 text-sm text-muted-foreground">{isDemo ? "No AI explanation has been saved for this demo record. You can still explore the original record, its details and comparisons." : "A plain-language explanation isn’t available for this record yet."}</p>
        <BasicFacts sources={result.sources} numbers={numbers} onEvidence={onEvidence} />
      </section>
      {result.terms.length > 0 && <section aria-labelledby="basic-terms-heading">
        <h2 id="basic-terms-heading" className="mb-2 font-serif text-lg font-semibold">Terms explained</h2>
        <Terms result={result} numbers={numbers} onEvidence={onEvidence} allowExternalLinks={allowExternalLinks} />
      </section>}
    </> : sections.map(section => {
      const sectionEntries = entries.filter(entry => entry.statement.section === section.key);
      return <section key={section.key} aria-labelledby={`explanation-${section.key}`}
        className={section.key === "connections" ? "rounded-xl border border-dashed p-3" : undefined}>
        <h2 id={`explanation-${section.key}`} className="mb-2 font-serif text-lg font-semibold">{section.label}</h2>
        {section.key === "terms"
          ? <Terms result={result} numbers={numbers} onEvidence={onEvidence} allowExternalLinks={allowExternalLinks} />
          : <>
            {section.key === "next_steps" && <p className="mb-2 text-xs text-muted-foreground">This plan was recorded at that time. It is not a new instruction.</p>}
            {section.key === "questions" && <p className="mb-2 text-xs text-muted-foreground">These are suggested questions, not source statements.</p>}
            {section.key === "connections" && <p className="mb-3 text-xs text-muted-foreground">These observations come from the related sources you selected. They are separate from the primary record.</p>}
            <StatementList result={result} entries={sectionEntries} numbers={numbers} onEvidence={onEvidence} onSaveQuestion={onSaveQuestion} savingQuestions={savingQuestions} />
          </>}
      </section>;
    })}
    {questionSaveError && <p role="alert" className="text-sm text-destructive">{questionSaveError}</p>}
    {result.mode === "explanation" && <details onToggle={event => setDetailsOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer font-semibold">Selected source details</summary>
      {detailsOpen && <div className="mt-3"><BasicFacts sources={result.sources} numbers={numbers} onEvidence={onEvidence} /></div>}
    </details>}
    <div className="space-y-2">{result.sources.map(source => (
      <SourceFacts key={`${source.source.kind}:${source.source.id}`} source={source} onOpenSource={onOpenSource} />
    ))}</div>
    <p className="text-xs text-muted-foreground">Saved {formatDateTime(result.generated_at)}</p>
  </div>;
}
