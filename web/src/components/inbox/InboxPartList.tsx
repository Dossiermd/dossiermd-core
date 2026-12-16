import { withAbortSignals } from "@/lib/abortSignals";
import { useFeatureReadGate } from "@/lib/featureFlags";
import { useState } from "react";
import { DocumentPreview } from "@/components/DocumentPreview";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { StatusPill } from "@/components/ui/section";
import { api } from "@/lib/api";
import { DOCUMENT_TYPES, formatBytes } from "@/lib/documents";
import { dropReasonLabel, labHintLabel, type InboxPart, type PartChoice } from "@/lib/inbox";
import type { DocumentType } from "@/lib/types";

/**
 * A forwarded email's attachments: what will be filed (include + type) and what was left out
 * (logos, tracking images, signature files, blocked files). Without `choices` it is read-only —
 * a held item lists names only and never previews (it hasn't been opened).
 */
export function InboxPartList({
  familyId,
  itemId,
  parts,
  choices,
  onChange,
  previewable,
  includeCalendarParts = false,
}: {
  familyId: string;
  itemId: string;
  parts: InboxPart[];
  choices?: Record<string, PartChoice> | null;
  onChange?: (partId: string, choice: PartChoice) => void;
  previewable: boolean;
  includeCalendarParts?: boolean;
}) {
  const gate = useFeatureReadGate([], `${familyId}|${itemId}`);
  const [preview, setPreview] = useState<InboxPart | null>(null);
  const kept = parts.filter((p) => p.kind === "attachment" || (includeCalendarParts && p.kind === "ics"));
  const dropped = parts.filter((p) => p.kind === "dropped");
  if (kept.length === 0 && dropped.length === 0) return null;

  return (
    <div className="space-y-4">
      {kept.length > 0 && (
        <section aria-labelledby={`${itemId}-attachments`}>
          <h3 id={`${itemId}-attachments`} className="mb-1 text-sm font-semibold">
            Attachments
          </h3>
          <ul className="divide-y divide-border">
            {kept.map((p) => {
              const choice = choices?.[p.part_id];
              const hint = labHintLabel(p.lab_hint);
              return (
                <li key={p.part_id} className="flex flex-wrap items-center gap-3 py-2">
                  {choice && onChange && (
                    <input
                      type="checkbox"
                      className="size-4 accent-primary"
                      aria-label={`Include ${p.filename}`}
                      checked={choice.include}
                      onChange={(e) => onChange(p.part_id, { ...choice, include: e.target.checked })}
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    {previewable && p.kind === "attachment" ? (
                      <button
                        type="button"
                        className="max-w-full truncate text-left text-sm font-medium text-primary hover:underline"
                        onClick={() => setPreview(p)}
                      >
                        {p.filename}
                      </button>
                    ) : (
                      <p className="truncate text-sm font-medium">{p.filename}</p>
                    )}
                    <p className="text-[12px] text-muted-foreground">{formatBytes(p.size)}</p>
                  </div>
                  {p.password_needed && (
                    <StatusPill className="bg-ochre-tint text-ochre">Password needed</StatusPill>
                  )}
                  {hint && <StatusPill className="bg-accent text-primary">{hint}</StatusPill>}
                  {p.password_needed && choice && onChange && (
                    <Field label="Document password" htmlFor={`${itemId}-password-${p.part_id}`}>
                      <Input
                        id={`${itemId}-password-${p.part_id}`}
                        type="password"
                        autoComplete="off"
                        value={choice.password ?? ""}
                        disabled={!choice.include}
                        onChange={(e) =>
                          onChange(p.part_id, { ...choice, password: e.target.value || undefined })
                        }
                      />
                    </Field>
                  )}
                  {choice && onChange && (
                    <Select
                      className="w-44"
                      aria-label={`Type for ${p.filename}`}
                      value={choice.document_type}
                      onChange={(e) =>
                        onChange(p.part_id, { ...choice, document_type: e.target.value as DocumentType })
                      }
                    >
                      {DOCUMENT_TYPES.map((t) => (
                        <option key={t.value} value={t.value}>
                          {t.label}
                        </option>
                      ))}
                    </Select>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {dropped.length > 0 && (
        <section aria-labelledby={`${itemId}-dropped`}>
          <h3 id={`${itemId}-dropped`} className="mb-1 text-sm font-semibold">
            Left out
          </h3>
          <ul className="space-y-1 text-[13px] text-muted-foreground">
            {dropped.map((p) => (
              <li key={p.part_id}>
                <span className="font-medium text-foreground">{p.filename}</span> ·{" "}
                {dropReasonLabel(p.drop_reason)}
              </li>
            ))}
          </ul>
        </section>
      )}
      <Dialog open={!!preview && gate.allowed} onOpenChange={(o) => !o && setPreview(null)}>
        <DialogContent className="flex h-[80vh] max-w-4xl flex-col overflow-hidden">
          <DialogHeader>
            <DialogTitle className="truncate pr-8">{preview?.filename}</DialogTitle>
            <DialogDescription className="sr-only">Attachments</DialogDescription>
          </DialogHeader>
          {preview && gate.allowed && (
            <DocumentPreview
              familyId={familyId}
              doc={{
                id: `${itemId}:${preview.part_id}`,
                filename: preview.filename,
                content_type: preview.content_type,
              }}
              fill
              trustResponseType
              load={gate.guardRead(signal => withAbortSignals([signal, gate.signal], combined => api.downloadInboxPart(familyId, itemId, preview.part_id, combined)))}
            />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
