import { useFormatPreferences } from "@/lib/formatPreferences";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatDate } from "@/lib/utils";
import type { Schemas } from "@/lib/schema";

export interface RelatedSourceOption {
  source: Schemas["SourceRef"];
  title: string;
  subtitle?: string;
  memberId: string;
  occurredOn?: string | null;
  /** A record candidate's canonical date label (year/unknown-aware). */
  dateLabel?: string;
  reason?: string;
}
export function RelatedOptionLabel({option}: {option: RelatedSourceOption}) {
  useFormatPreferences();
  return <span><span className="block text-sm font-medium">{option.title}</span><span className="block text-xs text-muted-foreground">{option.dateLabel ?? (option.occurredOn ? formatDate(option.occurredOn) : "Date not recorded")}{option.subtitle ? ` · ${option.subtitle}` : ""}</span>{option.reason && <span className="block text-xs text-muted-foreground">{option.reason}</span>}</span>;
}
/** Callers supply authorized candidates; membership is also checked at this boundary. */
export function RelatedRecordPicker({primaryMemberId, options, selected, max = 5, onChange, onLoadMore, loadingMore, readError, loading}: {
  primaryMemberId: string; options: RelatedSourceOption[]; selected: Schemas["SourceRef"][]; max?: number;
  onChange: (sources: Schemas["SourceRef"][]) => void; onLoadMore?: () => void; loadingMore?: boolean;
  /** Shown when the candidate lists failed to load: then an empty list is not "no records". */
  readError?: ReactNode;
  /** A candidate list has not answered yet: an empty list is not "no records" until it has. */
  loading?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [count, setCount] = useState(3);
  const selectedKeys = new Set(selected.map(item => `${item.kind}:${item.id}`));
  const eligible = options.filter(item => item.memberId === primaryMemberId);
  const matches = eligible.filter(item => `${item.title} ${item.subtitle ?? ""}`.toLowerCase().includes(search.toLowerCase()));
  const visible = new Set(matches.slice(0, count).map(item => `${item.source.kind}:${item.source.id}`));
  return <div className="space-y-2">
    <Button variant="outline" aria-expanded={open} onClick={() => setOpen(!open)}>Add related records</Button>
    {open && <fieldset className="space-y-2 rounded-lg border p-3">
      <legend className="px-1 text-sm font-semibold">Related records</legend>
      <p className="text-xs text-muted-foreground">Choose up to {max} records for context. Nothing is included until you select it.</p>
      <Input type="search" aria-label="Search related records" placeholder="Search loaded records" value={search} onChange={event => {setSearch(event.target.value); setCount(3);}} />
      {eligible.filter(item => visible.has(`${item.source.kind}:${item.source.id}`) || selectedKeys.has(`${item.source.kind}:${item.source.id}`)).map(item => {
        const key = `${item.source.kind}:${item.source.id}`, checked = selectedKeys.has(key);
        return <label key={key} className="flex cursor-pointer items-start gap-2 rounded-md p-2 hover:bg-muted/60">
          <input type="checkbox" checked={checked} disabled={!checked && selected.length >= max} onChange={() => onChange(checked ? selected.filter(source => `${source.kind}:${source.id}` !== key) : [...selected, item.source])} />
          <RelatedOptionLabel option={item} />
        </label>;
      })}
      {readError}
      {!matches.length && !readError && (loading
        ? <p role="status" className="text-sm">Loading records…</p>
        : <p className="text-sm">No matching records loaded.</p>)}
      {matches.length > count && <Button variant="ghost" onClick={() => setCount(count + 10)}>Show more</Button>}
      {onLoadMore && <Button variant="ghost" disabled={loadingMore} onClick={onLoadMore}>Load more records</Button>}
    </fieldset>}
  </div>;
}
