import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/AdminShell";
import { Badge, Button, Card, EmptyState, Spinner } from "@/components/ui";
import { api, type EmailInHealth } from "@/lib/api";
import { formatLocal, formatUtc } from "@/lib/secopsLabels";
import { useLoad } from "@/lib/useLoad";

type Status = EmailInHealth["statuses"][number]["status"];
type Reason = NonNullable<EmailInHealth["drops"]>[number]["reason"];
type Scanner = EmailInHealth["scanner"];

const STATUS: Record<Status, string> = {
  received: "Waiting to be processed",
  processing: "Being processed",
  policy_paused: "Paused until the person agrees to the processing statement",
  ready: "Ready to file",
  held: "Held: sender not trusted",
  failed: "Failed",
  filed: "Filed",
  discarded: "Discarded",
  expired: "Expired",
};

const VIA: Record<EmailInHealth["receipts"][number]["via"], string> = {
  postmark: "Postmark webhook",
  imap: "IMAP mailbox",
  cli: "Command line",
};

const EMAIL_DROPS: Partial<Record<Reason, string>> = {
  too_large: "Larger than the size limit",
  unknown_address: "Unknown or turned-off address",
  not_accepted: "Email in is off or not agreed to for that address",
  rate_limited: "Over the daily limit for one address",
  inbox_full: "The family's Inbox is full",
};

const ATTACHMENT_DROPS: Partial<Record<Reason, string>> = {
  unscanned: "The malware scan could not finish",
  infected: "Malware found",
  blocked_type: "File type not allowed",
  blocked_container: "Archive, protected or broken file",
  too_many_parts: "Too many attachments in one email",
  logo: "Logo",
  tracking_pixel: "Tracking image",
  signature: "Signature file",
  vcard: "Contact card",
};

const SCANNER: Record<Scanner["state"], { label: string; tone: "muted" | "success" | "destructive" }> = {
  off: { label: "Off", tone: "muted" },
  checking: { label: "Checking", tone: "muted" },
  verified: { label: "Verified", tone: "success" },
  unverified: { label: "Failed", tone: "destructive" },
  unavailable: { label: "No answer", tone: "destructive" },
};

function Time({ iso }: { iso: string }) {
  return (
    <>
      {formatUtc(iso)} <span className="text-muted-foreground">({formatLocal(iso)})</span>
    </>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-8">
      <h2 className="mb-3 text-lg font-semibold">{title}</h2>
      <Card>{children}</Card>
    </section>
  );
}

interface CountRow {
  label: string;
  last_24h: number;
  last_7d: number;
}

function Counts({ heading, rows, empty }: { heading: string; rows: CountRow[]; empty: string }) {
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <table className="w-full text-sm">
      <thead className="border-b border-border text-left text-xs text-muted-foreground">
        <tr>
          <th className="py-1.5 font-medium">{heading}</th>
          <th className="py-1.5 text-right font-medium">Last 24 hours</th>
          <th className="py-1.5 text-right font-medium">Last 7 days</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.label} className="border-b border-border last:border-0">
            <td className="py-1.5">{row.label}</td>
            <td className="py-1.5 text-right">{row.last_24h.toLocaleString()}</td>
            <td className="py-1.5 text-right">{row.last_7d.toLocaleString()}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ScannerWarning({ state }: { state: Scanner["state"] }) {
  if (state !== "unverified" && state !== "unavailable") return null;
  return (
    <div
      role="alert"
      className="flex gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm"
    >
      <AlertTriangle className="size-5 shrink-0 text-destructive" aria-hidden />
      <div className="space-y-2">
        <p className="font-semibold">
          {state === "unverified"
            ? "Every attachment is being dropped: the malware scanner failed its limits check"
            : "Incoming mail is waiting: the malware scanner does not answer"}
        </p>
        <p>
          {state === "unverified"
            ? "ClamAV is running without the size limits Email in needs. This happens when it still runs with an old configuration. Recreate it:"
            : "ClamAV can take a few minutes to load its signatures after a start. Email in tries each email again for a few minutes; one that already reads Failed needs Try again in the person's Inbox. If this lasts, read ClamAV's log and recreate it:"}
        </p>
        <pre className="overflow-x-auto rounded bg-muted px-3 py-2 font-mono text-xs">
          docker compose --profile scan up -d --force-recreate clamav
        </pre>
        <p>If you run your own ClamAV, give it the limits from the malware scanning guide and restart it.</p>
      </div>
    </div>
  );
}

function dropRows(drops: NonNullable<EmailInHealth["drops"]>, labels: Partial<Record<Reason, string>>) {
  return drops.flatMap((d) => {
    const label = labels[d.reason];
    return label ? [{ ...d, label }] : [];
  });
}

/** Whether forwarded mail arrives. Counts, times and fixed codes: the server sends nothing else. */
export function EmailInPage() {
  const { data, error, loading, reload } = useLoad(() => api.emailInHealth());

  return (
    <>
      <PageHeader
        title="Email in"
        subtitle="Whether forwarded mail arrives, and what is dropped. Counts for the whole installation: no addresses, senders or content."
        action={
          <Button variant="outline" onClick={reload} disabled={loading}>
            Refresh
          </Button>
        }
      />
      {loading && !data && <Spinner />}
      {error && <EmptyState title="Couldn't load Email in" hint={error} />}
      {data && !error && (
        <>
          {data.configured && <ScannerWarning state={data.scanner.state} />}
          {!data.configured && (
            <p className="mt-4 text-sm">
              Email in is not set up on this installation, or its processing statement is incomplete.
            </p>
          )}

          {data.configured && !data.switched_on && (
            <p className="mt-4 text-sm">
              Email in is turned off in Feature flags, so new mail is not accepted. Mail from an IMAP
              mailbox is dropped and counted below. The Postmark webhook refuses it, and that is not
              counted.
            </p>
          )}

          <Section title="Last email received">
            <table className="w-full text-sm">
              <thead className="border-b border-border text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1.5 font-medium">Entry point</th>
                  <th className="py-1.5 font-medium">Set up</th>
                  <th className="py-1.5 font-medium">Last email</th>
                </tr>
              </thead>
              <tbody>
                {data.receipts.map((r) => (
                  <tr key={r.via} className="border-b border-border last:border-0">
                    <td className="py-1.5">{VIA[r.via]}</td>
                    <td className="py-1.5">{r.configured ? "Yes" : "No"}</td>
                    <td className="py-1.5">
                      {r.last_received_at ? <Time iso={r.last_received_at} /> : "None on record"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Section>

          <Section title="Emails received, by status now">
            <Counts
              heading="Status"
              rows={data.statuses.map((s) => ({ ...s, label: STATUS[s.status] }))}
              empty="No email received in the last 7 days."
            />
          </Section>

          {data.drops ? (
            <>
              <Section title="Emails dropped">
                <Counts
                  heading="Reason"
                  rows={dropRows(data.drops, EMAIL_DROPS)}
                  empty="No email dropped in the last 7 days."
                />
                <p className="mt-3 text-xs text-muted-foreground">
                  An email that the mail service delivers again is counted again.
                </p>
              </Section>
              <Section title="Attachments dropped">
                <Counts
                  heading="Reason"
                  rows={dropRows(data.drops, ATTACHMENT_DROPS)}
                  empty="No attachment dropped in the last 7 days."
                />
                <p className="mt-3 text-xs text-muted-foreground">
                  Attachments of emails marked private are not counted.
                </p>
              </Section>
            </>
          ) : (
            <Section title="Dropped mail">
              <p className="text-sm">
                The drop counts are unavailable, so this is not a sign that nothing was dropped. Try
                again in a minute.
              </p>
            </Section>
          )}

          <Section title="Malware scanner limits check">
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={SCANNER[data.scanner.state].tone}>{SCANNER[data.scanner.state].label}</Badge>
              {data.scanner.checked_at ? (
                <span>
                  Last checked <Time iso={data.scanner.checked_at} />
                </span>
              ) : data.scanner.state !== "off" ? (
                <span>The first check is still running. Refresh in a moment.</span>
              ) : (
                <span>Malware scanning is off, so attachments are not scanned.</span>
              )}
            </p>
          </Section>
        </>
      )}
    </>
  );
}
