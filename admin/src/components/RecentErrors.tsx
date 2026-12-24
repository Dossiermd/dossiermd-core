import { Copy, ExternalLink } from "lucide-react";
import { useState } from "react";
import { Drawer } from "@/components/Drawer";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, cx, Field, Textarea } from "@/components/ui";
import type { RecentError } from "@/lib/api";
import { bugReportSections, bugReportText, bugReportUrl, errorTitle, MAX_DOING, PRIVATE_REPORT_URL } from "@/lib/bugReport";
import { timeAgo } from "@/lib/format";
import { formatUtc } from "@/lib/secopsLabels";

/** 502, 503 and 504 are answers the server chose: something it needs was busy or down. */
const refused = (error: RecentError) => error.status > 500;

export function RecentErrors({ errors }: { errors: RecentError[] | null }) {
  const [open, setOpen] = useState<RecentError | null>(null);
  // The page asks again every few seconds. An open report outlives a list that changed or failed.
  return (
    <>
      <List errors={errors} onReport={setOpen} />
      <Drawer open={open !== null} title="Report this error" onClose={() => setOpen(null)}>
        {open && <Report error={open} />}
      </Drawer>
    </>
  );
}

function List({ errors, onReport }: { errors: RecentError[] | null; onReport: (error: RecentError) => void }) {
  if (errors === null)
    return (
      <Card className="text-sm text-muted-foreground">
        The recent errors are unavailable, because Redis did not answer. The API's log still has them.
      </Card>
    );
  if (errors.length === 0)
    return <Card className="text-sm text-muted-foreground">No server errors in the last 7 days.</Card>;
  return (
    <>
      <Card>
        <ul className="divide-y divide-border">
          {errors.map((error) => (
            <li key={error.request_id} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0">
              <Badge tone={refused(error) ? "warning" : "destructive"}>{error.status}</Badge>
              <div className="min-w-0 flex-1 basis-64">
                <div className="break-words font-mono text-xs">
                  {error.method} {error.route}
                </div>
                <div className="mt-0.5 text-sm text-muted-foreground">
                  {error.error ?? "No exception"} · {error.count === 1 ? "once" : `${error.count} times`} ·{" "}
                  <span title={formatUtc(error.last_at)}>{timeAgo(error.last_at)}</span>
                </div>
              </div>
              <Button
                variant="outline"
                aria-label={`Report ${error.status} on ${error.method} ${error.route}`}
                onClick={() => onReport(error)}
              >
                Report
              </Button>
            </li>
          ))}
        </ul>
      </Card>
      <p className="mt-2 text-xs text-muted-foreground">
        From every API process, for the last 7 days. An entry never holds an address, a name or health data.
      </p>
    </>
  );
}

function Report({ error }: { error: RecentError }) {
  const [doing, setDoing] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(bugReportText(error, doing));
      toast("Report copied");
    } catch {
      toast("Couldn't copy. Select the text and copy it yourself.", "error");
    }
  }
  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">
        {refused(error)
          ? "The server gave this answer on purpose, because something it needs was busy or down. Check that service before you report a bug."
          : "The server crashed on this request. Nothing is sent until you send it yourself."}
      </p>
      <Field
        label="What was happening? (optional)"
        hint="Issues are public. Leave out names, health data, passwords and your server's address."
      >
        <Textarea
          rows={3}
          maxLength={MAX_DOING}
          placeholder="For example: opened the food diary for the first time"
          value={doing}
          onChange={(e) => setDoing(e.target.value)}
        />
      </Field>
      <div className="space-y-1.5">
        <h3 className="text-sm font-medium">The whole report</h3>
        <div className="space-y-3 rounded-md border border-border bg-muted p-4 text-sm">
          <p className="break-words font-medium">{errorTitle(error)}</p>
          <dl className="space-y-3">
            {bugReportSections(error, doing).map(({ heading, body, code }) => (
              <div key={heading}>
                <dt className="text-xs text-muted-foreground">{heading}</dt>
                <dd className={cx("whitespace-pre-wrap break-words", code && "mt-1 font-mono text-xs")}>{body}</dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {!error.extension && (
          <a
            href={bugReportUrl(error, doing)}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-h-11 items-center gap-2 rounded-md bg-primary px-3.5 py-2 text-sm font-medium text-primary-foreground hover:opacity-90"
          >
            <ExternalLink className="size-4" aria-hidden="true" /> Open a GitHub issue
          </a>
        )}
        <Button variant="outline" onClick={copy}>
          <Copy className="size-4" aria-hidden="true" /> Copy report
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">
        {error.extension ? (
          "This error is in an installed extension, not in DossierMD itself. Copy the report and send it to whoever maintains the extension."
        ) : (
          <>
            Could someone use this to see or change data that isn't theirs? Don't open an issue.{" "}
            <a className="font-medium text-primary underline" href={PRIVATE_REPORT_URL} target="_blank" rel="noopener noreferrer">
              Report it privately
            </a>{" "}
            and paste the copied report there.
          </>
        )}
      </p>
    </div>
  );
}
