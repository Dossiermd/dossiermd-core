import { Copy } from "lucide-react";
import { toast } from "@/components/Toast";
import { Field, Input, Textarea } from "@/components/ui";

/** A read-only value with a copy button. The value is shown in full: it is for a secret the person must keep. */
export function CopyField({ label, value, multiline }: { label: string; value: string; multiline?: boolean }) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      toast("Copied");
    } catch {
      toast("Couldn't copy. Select the text and copy it yourself.", "error");
    }
  }
  return (
    <div className="flex items-end gap-2">
      <div className="min-w-0 flex-1">
        <Field label={label}>
          {multiline ? (
            <Textarea readOnly rows={4} className="font-mono text-xs" value={value} onFocus={(e) => e.target.select()} />
          ) : (
            <Input readOnly className="font-mono text-xs" value={value} onFocus={(e) => e.target.select()} />
          )}
        </Field>
      </div>
      <button
        type="button"
        aria-label={`Copy ${label.toLowerCase()}`}
        className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-md border border-border hover:bg-muted"
        onClick={copy}
      >
        <Copy className="size-4" aria-hidden="true" />
      </button>
    </div>
  );
}
