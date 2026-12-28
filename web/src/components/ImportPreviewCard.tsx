import { useFormatPreferences } from "@/lib/formatPreferences";
import { CheckCircle2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, ListRow, SectionLabel } from "@/components/ui/section";
import { Callout } from "@/help/components";
import type { ImportIssue, ImportPreview, ImportRun, Member } from "@/lib/types";
import {
  importIssueAction, importPreviewIssues, importPreviewWarnings, importSeriesText,
} from "@/lib/importPreview";
import { cn, formatDate } from "@/lib/utils";

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

// Twins: Android ui/ImportSection.kt ↔ iOS Screens/ImportDataScreen.swift.
function IssueDetails({ issue }: { issue: ImportIssue }) {
  return (
    <div className="space-y-1 break-words">
      {issue.column && <p className="font-medium">{issue.column}</p>}
      <p>{issue.message}</p>
      <p>{importIssueAction(issue.code)}</p>
    </div>
  );
}

/** One figure in the New / Already there / Unreadable / In file row. */
function Figure({ label, value, tone }: { label: string; value: number; tone?: string }) {
  return (
    <div>
      <dt className="text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
        {label}
      </dt>
      <dd
        className={cn(
          "mt-1 font-serif text-[26px] font-semibold leading-none tabular-nums",
          tone,
        )}
      >
        {value.toLocaleString()}
      </dd>
    </div>
  );
}

/**
 * The outcome detail block, LIFTED from an earlier import dialog (since retired) rather
 * than re-invented: the "Units tidied: Kilogrammes → kg" line and the itemised "Refused as
 * implausible" rows with metric / value / unit / date / reason. Two things changed:
 *
 * 1. the values come from the PREVIEW, which is the whole point — that dialog could only itemise
 *    refusals AFTER the write; this states them before committing;
 * 2. the closing sentence is tensed for the state it renders in. The committed copy is the
 *    original byte for byte; on a preview nothing has landed yet, so "did land" would be a
 *    false statement about the user's record.
 */
function OutcomeDetails({
  preview,
  committed,
}: {
  preview: ImportPreview;
  committed: boolean;
}) {
  useFormatPreferences();
  const tidied = Object.entries(preview.normalised_units ?? {});
  if (tidied.length === 0 && preview.rejected.length === 0) return null;

  return (
    <div className="rounded-md border bg-muted p-3 text-sm">
      {tidied.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Units tidied: {tidied.map(([from, to]) => `${from} → ${to}`).join(", ")}.
        </p>
      )}

      {preview.rejected.length > 0 && (
        <div className="mt-2">
          <p className="text-xs font-medium">Refused as implausible</p>
          <ul className="mt-1 max-h-32 space-y-0.5 overflow-y-auto text-xs text-muted-foreground">
            {preview.rejected.map((r, i) => (
              // eslint-disable-next-line react/no-array-index-key
              <li key={i}>
                {r.metric ?? "reading"} {r.value ?? "—"}
                {r.unit ? ` ${r.unit}` : ""}
                {r.measured_at ? ` on ${formatDate(r.measured_at)}` : ""} — {r.reason}
              </li>
            ))}
          </ul>
          <p className="mt-1 text-xs text-muted-foreground">
            Fix these in the file and import it again — the readings that{" "}
            {committed ? "did" : "do"} land won&rsquo;t be duplicated.
          </p>
        </div>
      )}
    </div>
  );
}

/**
 * The dry run, rendered IN PLACE in the Import data hero — deliberately not a modal. A
 * transient dialog is where the old importer hid its result; the page states what a file
 * WOULD do before anything is written, and then what it DID.
 *
 * Count vocabulary is the server's and is never re-derived here: `staged` is
 * "would be written", `created` is "was written", and "In file" is the single permitted sum
 * `rows + truncated + skipped` — every addend travels in the payload.
 *
 * Changing the person RE-RUNS the preview rather than re-targeting the staged run: every
 * figure on screen (duplicates, staged, truncated, and each series) was computed by deduping
 * against THAT person's history, so committing elsewhere would leave all of them false at the
 * moment they matter most. Same for the format tap.
 *
 * MOUNT CONTRACT: callers pass `key={preview.run_id}`. The two Selects hold local state
 * seeded from `preview`, and the key remount is what resets them on a new preview.
 */
export function ImportPreviewCard({
  preview,
  result = null,
  members,
  formats,
  onMemberChange,
  onFormatChange,
  onCommit,
  onDone,
  onViewReadings,
  busy = false,
}: {
  preview: ImportPreview;
  /** The completed run. Present => the card renders its "was written" state. */
  result?: ImportRun | null;
  members: Member[];
  formats: { value: string; label: string }[];
  onMemberChange: (memberId: string) => void;
  onFormatChange: (format: string) => void;
  onCommit: () => void;
  onDone: () => void;
  /** Optional navigation to view the imported readings. */
  onViewReadings?: () => void;
  /** A re-preview or the commit is in flight. */
  busy?: boolean;
}) {
  useFormatPreferences();
  const [person, setPerson] = useState(preview.member_id);
  const [fmt, setFmt] = useState(preview.format);
  const committed = result !== null;

  // Renders as "New" (preview) / "Imported" (committed) and drives the primary button's
  // label — deliberately NOT named after either source field. In the uncommitted branch
  // this holds `preview.staged`, so a local literally called `created` would carry the
  // value of `staged`: the exact conflation this split exists to prevent.
  const headlineCount = committed ? result.created : preview.staged;
  const duplicates = committed ? result.duplicates : preview.duplicates;
  const skipped = committed ? result.skipped : preview.skipped;
  const rows = committed ? result.rows : preview.rows;
  const truncated = committed ? result.truncated : preview.truncated;
  const inFile = rows + truncated + skipped;

  const unreadable = rows === 0;
  const nothingNew = !unreadable && headlineCount === 0;
  const headline = committed
    ? headlineCount === 0
      ? "Nothing new was imported"
      : `${headlineCount.toLocaleString()} ${plural(headlineCount, "reading", "readings")} imported`
    : unreadable
      ? "We couldn’t read this file"
      : nothingNew
        ? "Nothing new to import"
        : `${headlineCount.toLocaleString()} new ${plural(headlineCount, "reading", "readings")} ready to import`;

  const formatLabel = formats.find((f) => f.value === preview.format)?.label ?? preview.format;
  const issues = importPreviewIssues(preview);
  const rowIssues = issues.filter((i) => i.row != null && skipped > 0);
  const fileIssues = issues.filter((i) => i.row == null || skipped === 0);

  return (
    <div className="space-y-4">
      <div>
        <SectionLabel tone="teal">{committed ? "Imported" : "Ready to import"}</SectionLabel>
        <h2 className="mt-2 font-serif text-[26px] font-semibold leading-tight tracking-tight">
          {headline}
        </h2>
        <p className="mt-1 text-[13px] text-muted-foreground">
          {preview.filename} · read as {formatLabel}
        </p>
      </div>

      <dl className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(110px,1fr))]">
        <Figure label={committed ? "Imported" : "New"} value={headlineCount} tone="text-primary" />
        <Figure label="Already there" value={duplicates} />
        <Figure label="Unreadable" value={skipped} tone={skipped > 0 ? "text-clay" : undefined} />
        <Figure label="In file" value={inFile} />
      </dl>

      {preview.span_start && preview.span_end && (
        <p className="text-[13px] text-muted-foreground">
          Covering {formatDate(preview.span_start)} – {formatDate(preview.span_end)}.
        </p>
      )}

      {/* The dedup guarantee, stated on EVERY run — including the one where it did nothing. */}
      <p className="flex items-start gap-2 text-[13px] text-muted-foreground">
        <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-sage" aria-hidden="true" />
        {duplicates > 0
          ? `${duplicates.toLocaleString()} ${plural(duplicates, "reading is", "readings are")} already in your record and ${committed ? "were" : "will be"} skipped.`
          : "No duplicates found in this file."}
      </p>

      {preview.series.length > 0 && (
        <div>
          <SectionLabel className="mb-1">What&rsquo;s in it</SectionLabel>
          <DividedList>
            {preview.series.map((s) => {
              return (
                <ListRow
                  key={`${s.metric_type}:${s.custom_metric ?? ""}`}
                  wrap
                  title={s.label}
                  subtitle={
                    <>
                      <span className="block">{`${s.count.toLocaleString()} ${plural(s.count, "reading", "readings")} · ${formatDate(s.first_at)} – ${formatDate(s.last_at)}`}</span>
                      <span className="block font-serif text-[15px] font-semibold tabular-nums text-foreground">
                        {importSeriesText(s)}
                      </span>
                    </>
                  }
                />
              );
            })}
          </DividedList>
        </div>
      )}

      {/* Whole-file messages. They are a SEPARATE list from the row errors precisely so a file
          with 25+ bad rows can no longer bury the "only the first N readings" notice. */}
      {importPreviewWarnings(preview).map((w) => (
        <Callout key={w} kind="warning">
          <p>{w}</p>
        </Callout>
      ))}

      {fileIssues.map((issue, index) => (
        // eslint-disable-next-line react/no-array-index-key
        <Callout key={index} kind="warning">
          <p className="font-medium">File problem</p>
          <IssueDetails issue={issue} />
        </Callout>
      ))}

      {rowIssues.length > 0 && (
        <Disclosure
          label={`${skipped.toLocaleString()} ${plural(skipped, "row", "rows")} we couldn’t read`}
        >
          <ul className="space-y-3 text-xs text-muted-foreground">
            {rowIssues.map((issue, index) => (
              // eslint-disable-next-line react/no-array-index-key
              <li key={index}><IssueDetails issue={issue} /></li>
            ))}
          </ul>
          {rowIssues.length < skipped && (
            <p className="text-xs text-muted-foreground">
              Showing the first {rowIssues.length}.
            </p>
          )}
        </Disclosure>
      )}

      <OutcomeDetails preview={preview} committed={committed} />

      {!committed && (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="Person"
            htmlFor="import-member"
            hint="Changing this reads the file again against that person's history."
          >
            <Select
              id="import-member"
              value={person}
              disabled={busy}
              onChange={(e) => {
                setPerson(e.target.value);
                onMemberChange(e.target.value);
              }}
            >
              {members.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.display_name}
                  {m.is_self ? " (you)" : ""}
                </option>
              ))}
            </Select>
          </Field>

          {preview.detection !== "certain" && (
            <Field
              label="Read as"
              htmlFor="import-format"
              hint="We guessed from the file itself. Change it if that's wrong and we'll read it again."
            >
              <Select
                id="import-format"
                value={fmt}
                disabled={busy}
                onChange={(e) => {
                  setFmt(e.target.value);
                  onFormatChange(e.target.value);
                }}
              >
                {formats.map((f) => (
                  <option key={f.value} value={f.value}>
                    {f.label}
                  </option>
                ))}
              </Select>
            </Field>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        {committed ? (
          <>
            {onViewReadings && (
              <Button className="h-auto min-h-10 max-w-full whitespace-normal" onClick={onViewReadings}>
                View readings
              </Button>
            )}
            <Button variant="outline" className="h-auto min-h-10 max-w-full whitespace-normal" onClick={onDone}>
              Import another file
            </Button>
          </>
        ) : (
          <>
            {headlineCount > 0 && (
              <Button className="h-auto min-h-10 max-w-full whitespace-normal" onClick={onCommit} disabled={busy}>
                {busy && <Spinner decorative className="size-4 text-primary-foreground" />}
                Import {headlineCount.toLocaleString()} {plural(headlineCount, "reading", "readings")}
              </Button>
            )}
            <Button
              variant={headlineCount > 0 ? "ghost" : "outline"}
              className="h-auto min-h-10 max-w-full whitespace-normal"
              onClick={onDone}
              disabled={busy}
            >
              {headlineCount > 0 ? "Cancel" : "Choose another file"}
            </Button>
          </>
        )}
      </div>
    </div>
  );
}
