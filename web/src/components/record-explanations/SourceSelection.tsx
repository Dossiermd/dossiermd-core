import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { Schemas } from "@/lib/schema";
import { recordExplanationTitle } from "@/lib/recordExplanationPresentation";
import { SelectedFieldText } from "./ExplanationContent";

export function SourceSelection({source, selected, onChange}: {
  source: Schemas["SourceSnapshot"]; selected: string[]; onChange: (ids: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  return <div className="rounded-lg border p-3">
    <Button variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>Choose specific parts</Button>
    <fieldset hidden={!open} className="mt-2 max-h-72 space-y-1 overflow-y-auto">
      <legend className="text-sm">{recordExplanationTitle(source).title}</legend>
      {source.blocks.map(block => <label key={block.id} className="flex cursor-pointer items-start gap-2 rounded-md p-2 hover:bg-muted/50">
        <input type="checkbox" checked={selected.includes(block.id)} onChange={() => onChange(selected.includes(block.id) ? selected.filter(id => id !== block.id) : [...selected, block.id])} />
        <SelectedFieldText block={block} />
      </label>)}
    </fieldset>
  </div>;
}
