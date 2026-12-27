import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { useState } from "react";
import { CapabilityStatus } from "@/components/CapabilityStatus";
import { ReportRefusal, reportRefusalOf, type ReportRefusalState } from "@/components/ReportRefusal";
import { ReportView } from "@/components/ReportView";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadingScreen } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { ForegroundRetryNotice } from "@/components/ForegroundRetryNotice";
import { foregroundRetryFromError } from "@/lib/foregroundAdmission";
import { api, ApiError } from "@/lib/api";
import { LINK_UNAVAILABLE_MESSAGE } from "@/lib/reportAvailability";
import { formatDate, formatDateTime } from "@/lib/utils";
import { capabilityKey, useCapability } from "@/lib/useCapability";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { asOfLine, ENTER_PASSWORD, LINK_KEY_MISSING, snapshotNote } from "@/lib/outwardSharing";
import { REPORT_LINK_PURPOSES } from "@/lib/outwardOpen";
import { useSealedKeys } from "@/lib/useSealedCopy";
import { bytesToUtf8 } from "@/lib/tnoCrypto";
import type { Report, ReportShareMeta } from "@/lib/types";
import type { Capability } from "@/lib/useCapability";

/**
 * Public, NO-AUTH read-only physician report — served from an opened `/report#token=…` share
 * link: the bootstrap exchanged the fragment for an in-memory handle, and every read
 * is a POST carrying it (no bearer token, no token in any URL). Renders only
 * the sections the link was scoped to; a withdrawn link (404, or an older server's 410) shows
 * one fixed sentence and never a stale report.
 * The report body itself is the shared `ReportView` (one renderer for the public link,
 * the in-app Reports builder, and the print route).
 */
export function ReportPage() {
  useFormatPreferences();
  const cap = useCapability("report");
  const [password, setPassword] = useState("");
  const [submitted, setSubmitted] = useState<string | null>(null);
  // A nonsecret counter keys each password attempt; the password itself never enters a key.
  const [unlock, setUnlock] = useState(0);
  const ready = cap.status === "ready";

  // Cheap, no-PHI probe: does this link need a password? Drives the gate before we
  // ever fetch the report itself.
  const meta = useQuery({
    queryKey: capabilityKey(cap, "report-meta"),
    queryFn: () => cap.withHandle((handle) => api.getSharedReportMeta(handle)),
    enabled: ready,
    retry: false,
    // A refused read never retries on focus/reconnect — only the explicit button.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const needsPassword = meta.data?.requires_password ?? false;
  // A link that carried a key fragment is always a sealed copy: if the server says otherwise,
  // nothing (no password, no report read) is sent to it.
  const keyed = ready && cap.clientKey() !== null;

  const report = useQuery({
    queryKey: capabilityKey(cap, "report", unlock),
    queryFn: () => cap.withHandle((handle) => api.getSharedReport(handle, submitted ?? undefined)),
    enabled: ready && meta.isSuccess && !meta.data?.sealed && !keyed && (!needsPassword || submitted !== null),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  if (!ready) return <Shell><CapabilityStatus cap={cap} unavailable={<Unavailable />} /></Shell>;
  if (meta.isLoading) return <LoadingScreen />;
  if (meta.isError) {
    // A6 keeps its own restore-gate path (reportRefusalOf below).
    const busy = foregroundRetryFromError(meta.error);
    if (busy && busy.code !== "restore_gate_busy") {
      return (
        <Shell>
          <ForegroundRetryNotice key={busy.wait.deadlineEpochSeconds} retry={busy} onRetry={() => void meta.refetch()} />
        </Shell>
      );
    }
    const refused = reportRefusalOf(meta.error, true);
    return (
      <Shell>
        {refused ? <Unavailable refusal={refused} onRetry={() => void meta.refetch()} /> : <Errored />}
      </Shell>
    );
  }

  // ADR-0061: a device-sealed copy is fetched as ciphertext and opened here, in memory.
  if (meta.data?.sealed) return <SealedReport cap={cap} meta={meta.data} />;
  if (keyed) return <Shell><Unavailable /></Shell>;

  // Password gate — shown before the first submit, and again (with an error) on a
  // wrong password.
  const wrongPassword =
    report.isError && report.error instanceof ApiError && report.error.status === 401;
  if (needsPassword && (submitted === null || wrongPassword)) {
    return (
      <Shell>
        <PasswordGate
          value={password}
          onChange={setPassword}
          onSubmit={() => { setSubmitted(password); setUnlock((n) => n + 1); }}
          loading={report.isFetching}
          error={wrongPassword ? "That password didn't work. Please try again." : undefined}
        />
      </Shell>
    );
  }

  if (report.isLoading || report.isFetching) return <LoadingScreen />;
  if (report.isError || !report.data) {
    // A busy verifier keeps the submitted password; Try again refetches it once.
    // A6 keeps its own restore-gate path (reportRefusalOf below).
    const busy = foregroundRetryFromError(report.error);
    if (busy && busy.code !== "restore_gate_busy") {
      return (
        <Shell>
          <ForegroundRetryNotice key={busy.wait.deadlineEpochSeconds} retry={busy} onRetry={() => void report.refetch()} />
        </Shell>
      );
    }
    const refused = reportRefusalOf(report.error, true);
    return (
      <Shell>
        {refused ? <Unavailable refusal={refused} onRetry={() => void report.refetch()} /> : <Errored />}
      </Shell>
    );
  }

  const r = report.data;
  return (
    <Shell>
      <ReportView
        report={r}
        metaLine={`Shared via DossierMD · generated ${formatDate(r.generated_at)} · expires ${formatDate(r.expires_at)}`}
        forPrint
      />
    </Shell>
  );
}

/** A device-sealed report (or scheduled run, or emergency copy): the link key from the
 *  fragment, the password turned into a proof on this device, the envelope opened in memory. */
function SealedReport({ cap, meta }: { cap: Capability; meta: ReportShareMeta }) {
  const keys = useSealedKeys(meta, cap.clientKey);
  const [password, setPassword] = useState("");
  const copy = useQuery({
    queryKey: capabilityKey(cap, "report-sealed", keys.unlock),
    queryFn: async () => {
      const opened = await keys.open((auth) => cap.withHandle((handle) => api.getSealedReport(handle, auth)), REPORT_LINK_PURPOSES);
      return { asOf: opened.meta.as_of, report: JSON.parse(bytesToUtf8(opened.body)) as Report };
    },
    enabled: keys.ready,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  if (keys.missingKey) return <Shell><KeyMissing /></Shell>;
  if (keys.unsupported) return <Shell><Errored /></Shell>;
  if (keys.needsPassword) {
    return (
      <Shell>
        <PasswordGate
          value={password}
          onChange={setPassword}
          onSubmit={() => void keys.submitPassword(password)}
          loading={keys.deriving}
          intro={ENTER_PASSWORD}
          error={keys.wrongPassword ? "That password didn't work. Please try again." : undefined}
        />
      </Shell>
    );
  }
  if (copy.isLoading || copy.isFetching) return <LoadingScreen />;
  if (copy.isError || !copy.data) {
    const busy = foregroundRetryFromError(copy.error);
    if (busy && busy.code !== "restore_gate_busy") {
      return (
        <Shell>
          <ForegroundRetryNotice key={busy.wait.deadlineEpochSeconds} retry={busy} onRetry={() => void copy.refetch()} />
        </Shell>
      );
    }
    const refused = reportRefusalOf(copy.error, true);
    return (
      <Shell>
        {refused ? <Unavailable refusal={refused} onRetry={() => void copy.refetch()} /> : <Errored />}
      </Shell>
    );
  }
  const r = copy.data.report;
  return (
    <Shell>
      <div className="mb-3 space-y-1 text-sm text-muted-foreground" role="note">
        <p className="font-medium text-ink-1">{asOfLine(formatDateTime(copy.data.asOf))}</p>
        <p>{snapshotNote(formatDate(copy.data.asOf))}</p>
      </div>
      <ReportView
        report={r}
        metaLine={`Shared via DossierMD · generated ${formatDate(r.generated_at)} · expires ${formatDate(r.expires_at)}`}
        forPrint
      />
    </Shell>
  );
}

function KeyMissing() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Report unavailable</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">{LINK_KEY_MISSING}</CardContent>
    </Card>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-background">
      <main className="mx-auto max-w-3xl px-4 py-8 sm:px-6">
        <div className="mb-5 flex items-center gap-2.5">
          <BrandMark boxed size={30} />
          <span className="font-semibold tracking-tight">
            Dossier<span className="text-primary">MD</span>
          </span>
          <span className="ml-auto text-[11px] font-medium text-ink-3">Physician report</span>
        </div>
        {children}
      </main>
    </div>
  );
}

function PasswordGate({
  value,
  onChange,
  onSubmit,
  loading,
  error,
  intro = "This report is password-protected. Enter the password the patient shared with you to view it.",
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  loading: boolean;
  error?: string;
  intro?: string;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Lock className="size-5" /> Password required
        </CardTitle>
      </CardHeader>
      <CardContent>
        <p className="mb-3 text-sm text-muted-foreground">{intro}</p>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) onSubmit();
          }}
        >
          {/* eslint-disable-next-line jsx-a11y/no-autofocus */}
          <Input
            type="password"
            autoFocus
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder="Password"
            aria-label="Report password"
          />
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <Button type="submit" className="w-full" disabled={!value.trim() || loading}>
            View report
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function Unavailable({
  refusal = { message: LINK_UNAVAILABLE_MESSAGE, retryAfterSeconds: null },
  onRetry,
}: {
  refusal?: ReportRefusalState;
  onRetry?: () => void;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Report unavailable</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        <ReportRefusal refusal={refusal} onRetry={onRetry} />
        {refusal.retryAfterSeconds === null && <p className="mt-2">Ask the patient for a fresh link.</p>}
      </CardContent>
    </Card>
  );
}

function Errored() {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Couldn't load this report</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        Something went wrong loading this report. Please try again later.
      </CardContent>
    </Card>
  );
}
