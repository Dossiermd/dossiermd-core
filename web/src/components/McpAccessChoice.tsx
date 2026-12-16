import { ACCESS_READ_HINT, ACCESS_WRITE_HINT, scopeLabel, VIEWER_READ_ONLY_NOTE, type McpScope } from "@/lib/aiAssistants";

/**
 * The one "Access" choice for an AI assistant (Read only / Read and add entries), shared by the
 * token mint on the AI assistants page and the consent page. Read is always offered; write only
 * when `writeOffered`. `viewerNote` explains why write is missing for a view-only login.
 * Twins: one component per native client.
 */
export function McpAccessChoice({ name, legend, scope, onChange, writeOffered, viewerNote }: {
  name: string;
  legend: string;
  scope: McpScope;
  onChange: (scope: McpScope) => void;
  writeOffered: boolean;
  viewerNote: boolean;
}) {
  const choices: McpScope[] = writeOffered ? ["read", "write"] : ["read"];
  const chosen: McpScope = writeOffered ? scope : "read";
  return (
    <fieldset className="space-y-1.5">
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      {choices.map((value) => (
        <label key={value} className="flex cursor-pointer items-start gap-2 text-sm">
          <input type="radio" name={name} className="mt-1" checked={chosen === value} onChange={() => onChange(value)} />
          <span>
            <span className="font-medium">{scopeLabel(value)}</span>{" "}
            <span className="text-muted-foreground">— {value === "write" ? ACCESS_WRITE_HINT : ACCESS_READ_HINT}</span>
          </span>
        </label>
      ))}
      {viewerNote && <p className="text-sm text-muted-foreground">{VIEWER_READ_ONLY_NOTE}</p>}
    </fieldset>
  );
}
