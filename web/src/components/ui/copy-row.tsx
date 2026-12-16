import { Check, Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useClipboard } from "@/lib/clipboard";

/**
 * A copyable read-only value row (URL / password) — the shared "reveal once" cell used by
 * every capability-link dialog (document/collection share, physician report, intake link).
 * One concept, one component: don't inline a per-dialog copy.
 *
 * The tick shows only after the browser really copied (useClipboard). When it couldn't — on a
 * plain-http origin it never can — the full value is shown unclipped and select-all, with a
 * line telling the user to copy it themselves.
 *
 * `wrap` shows the whole value across as many lines as it needs (never an ellipsis, never a sideways
 * scroll) — for a value the person has to be able to read in full, like an invite link.
 */
export function CopyRow({ label, value, mono, wrap }: { label: string; value: string; mono?: boolean; wrap?: boolean }) {
  const { copied, failed, copy } = useClipboard();
  const didCopy = copied === value;
  const didFail = failed === value;
  return (
    <div className="min-w-0">
      <p className="mb-1 text-xs font-medium text-muted-foreground">{label}</p>
      {/* flex-wrap: when even the truncated cell's padding and the button cannot share the line
          (320 px at 200% text, measured by web/e2e doctor-sharing.spec.ts), Copy moves under the
          value instead of pushing the row wider than its container. */}
      <div className={`flex min-w-0 flex-wrap gap-2 ${wrap ? "items-start" : "items-center"}`}>
        <code
          className={`min-w-0 flex-1 select-all ${didFail || wrap ? "break-all" : "truncate"} rounded-md border bg-muted px-2 py-1.5 text-xs ${mono ? "tracking-wider" : ""}`}
        >
          {value}
        </code>
        <Button
          variant="outline"
          size="icon"
          className="size-8 shrink-0"
          aria-label={`Copy ${label}`}
          onClick={() => void copy(value)}
        >
          {didCopy ? <Check className="text-success" /> : <Copy />}
        </Button>
      </div>
      <p role="status" className={didFail ? "mt-1 text-xs text-muted-foreground" : "sr-only"}>
        {didFail
          ? `Couldn't copy automatically — select the ${label.toLowerCase()} above and copy it yourself.`
          : didCopy
            ? `${label} copied`
            : ""}
      </p>
    </div>
  );
}

/** Best-effort clipboard copy without a toast (the caller's mutation shows its own). */
export async function copyQuiet(text: string) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    /* ignore — the value is shown for manual copy */
  }
}
