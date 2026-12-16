import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import { useContext, useEffect, useId } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ReportRefusal, reportRefusalOf } from "@/components/ReportRefusal";
import { useReportReview } from "@/components/ReportReview";
import { ReportView } from "@/components/ReportView";
import { Button } from "@/components/ui/button";
import { LoadingScreen, Spinner } from "@/components/ui/feedback";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { reportIsEmpty, reportRendererComplete, reportSectionLabel, REPORT_SECTION_KEYS } from "@/lib/report";
import { isFullScopePrintUrl, readReportPrintScope, type ReportPrintScope } from "@/lib/reportPrint";
import { canContinueReview, REPORT_REVIEW_COPY, reviewNeedsAcknowledgment, type ReviewScope } from "@/lib/reportReview";
import { api, ApiError, sessionIdentity } from "@/lib/api";
import { useUnitRole } from "@/lib/roles";
import { useAvailableReportSections } from "@/lib/useReportSections";
import type { ReportSection } from "@/lib/types";
import { effectiveTimeZone, formatDate } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Chrome-free print view, an authenticated route rendered OUTSIDE the AppShell so the browser's
 * "Save as PDF" captures only the report. It never opens the print dialog by itself: the person
 * reviews what this page shows and prints with one deliberate click, and a report this renderer
 * cannot show completely (document metadata) is held.
 *
 * A full-scope URL (lib/reportPrint.ts — person, explicit sections, conditions, hub,
 * window, expiry) is parsed strictly BEFORE any request. Someone who may share re-reviews that
 * exact selection through the scoped preview POST, so conditions and hub-only scope are never
 * dropped; a view-only member prints an ordinary selection through the authorized read GET, and
 * a narrowed one, an invalid or mismatched URL, or a failed scoped preview is held — never a
 * fallback to the broader GET. The legacy `?member=&sections=&window=` URL keeps its GET print.
 */
export function ReportPrintPage() {
  useFormatPreferences();
  const [searchParams] = useSearchParams();
  const { activeUnit } = useUnit();
  const { canEdit } = useUnitRole();
  const familyId = activeUnit?.id ?? "";

  if (!isFullScopePrintUrl(searchParams)) {
    const memberId = searchParams.get("member") ?? "";
    // Omitted = the server's safe defaults. A given list goes to the server as-is, so an empty or
    // unknown selection is refused (shown below) rather than silently broadened.
    const rawSections = searchParams.get("sections");
    const sections =
      rawSections === null
        ? undefined
        : (rawSections.split(",").map((s) => s.trim()).filter(Boolean) as ReportSection[]);
    const w = Number(searchParams.get("window"));
    const windowDays = Number.isFinite(w) && w >= 7 && w <= 365 ? w : null;
    return <ReadPrint familyId={familyId} memberId={memberId} sections={sections} windowDays={windowDays} />;
  }

  if (!familyId) return <LoadingScreen />;
  const scope = readReportPrintScope(searchParams);
  if (!scope || scope.familyId !== familyId) return <PrintHold back={scope} />;
  const s = scope.selection;
  const narrowed = (s.condition_ids ?? []).length > 0 || !!s.hub_ref;
  if (canEdit) return <ScopedPrint key={searchParams.toString()} scope={scope} />;
  // A view-only member has no review authority: an ordinary selection prints through the read GET;
  // a narrowed one has no matching authorized read yet and stays held.
  if (narrowed) return <PrintHold back={scope} />;
  return (
    <ReadPrint
      familyId={familyId}
      memberId={scope.memberId}
      sections={(s.sections ?? []) as ReportSection[]}
      windowDays={s.window_days ?? null}
    />
  );
}

/** Back to the builder with the ordinary part of the selection kept (Reports reads these). */
function backHref(scope: ReportPrintScope | null): string {
  if (!scope) return "/reports";
  const params = new URLSearchParams({ member: scope.memberId });
  if (!scope.selection.hub_ref) params.set("sections", (scope.selection.sections ?? []).join(","));
  if (scope.selection.window_days != null) params.set("window", String(scope.selection.window_days));
  return `/reports?${params.toString()}`;
}

function PrintHold({ back, error }: { back: ReportPrintScope | null; error?: string | null }) {
  return (
    <main className="mx-auto max-w-3xl space-y-3 px-4 py-8">
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <p role="status" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
        {DOCTOR_SHARING_COPY.PRINT_SCOPE_UNSUPPORTED}
      </p>
      <Link className="text-sm underline" to={backHref(back)}>
        ← Back to Reports
      </Link>
    </main>
  );
}

/** The person's own review of exactly this print selection: the scoped preview's report, its
 *  effective scope and exclusions, a fresh relatives acknowledgment, then one deliberate Print. */
function ScopedPrint({ scope }: { scope: ReportPrintScope }) {
  const format = JSON.stringify(useFormatPreferences());
  const user = useContext(AuthContext)?.user;
  const available = useAvailableReportSections();
  const ackId = useId();
  const s = scope.selection;
  const reviewScope: ReviewScope = {
    owner: `${sessionIdentity()}:${user?.id ?? ""}`,
    familyId: scope.familyId,
    memberId: scope.memberId,
    sections: s.sections ?? [],
    windowDays: s.window_days ?? null,
    conditionIds: s.condition_ids ?? [],
    hubRef: s.hub_ref ?? null,
    expiresInDays: s.expires_in_days,
    format,
  };
  const review = useReportReview(reviewScope);
  const key = JSON.stringify(reviewScope);
  // Each scope (incl. an owner or format change) is reviewed afresh; a late answer for an older
  // one is retired by the review state's generation and never renders or prints.
  useEffect(() => {
    void review.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const preview = review.state.preview;
  const report = preview?.report;
  if (review.error != null && !review.loading) {
    const refused = reportRefusalOf(review.error);
    return refused ? (
      <main className="mx-auto max-w-3xl space-y-3 px-4 py-8">
        <ReportRefusal refusal={refused} onRetry={() => void review.start()} />
        <PrintHoldNote back={scope} />
      </main>
    ) : (
      <PrintHold back={scope} error={review.error instanceof ApiError ? review.error.message : "Couldn't assemble this report."} />
    );
  }
  if (!report) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-8">
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Spinner className="size-4" /> Assembling the report…
        </p>
      </main>
    );
  }

  const complete = reportRendererComplete(report);
  const needsAck = reviewNeedsAcknowledgment(review.state);
  const printReady = complete && canContinueReview(review.state);
  const included = report.sections as ReportSection[];
  const excluded = REPORT_SECTION_KEYS.filter((k) => available.includes(k) && !included.includes(k));
  return (
    <div className="min-h-screen bg-background">
      <main className="mx-auto max-w-3xl px-4 py-8 sm:px-6">
        <div className="mb-5 flex items-center gap-2.5 print:hidden">
          <Link to={backHref(scope)} className="text-sm text-muted-foreground underline">
            ← Back to Reports
          </Link>
          <span className="ml-auto text-[11px] font-medium text-ink-3">Print view</span>
        </div>
        <div className="mb-5 space-y-3 print:hidden">
          <h2 className="text-base font-semibold">{REPORT_REVIEW_COPY.REVIEW_HEADING}</h2>
          <dl className="grid grid-cols-[auto,minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Person</dt>
            <dd className="break-words">{report.member_name}</dd>
            <dt className="text-muted-foreground">Window</dt>
            <dd>{report.window_days ? `Last ${report.window_days} days` : "Default windows"}</dd>
            <dt className="text-muted-foreground">Included</dt>
            <dd className="break-words">{report.hub ? report.hub.title : included.map((k) => reportSectionLabel(k)).join(", ")}</dd>
            {!report.hub && excluded.length > 0 && (
              <>
                <dt className="text-muted-foreground">{REPORT_REVIEW_COPY.EXCLUDED_HEADING}</dt>
                <dd>{excluded.map((k) => reportSectionLabel(k)).join(", ")}</dd>
              </>
            )}
          </dl>
          <p className="text-xs text-muted-foreground">{REPORT_REVIEW_COPY.UNSUPPORTED_DOMAINS}</p>
          {!complete && (
            <p role="status" aria-live="polite" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
              {REPORT_REVIEW_COPY.WEB_RENDERER_HOLD}
            </p>
          )}
          {complete && needsAck && (
            <label htmlFor={`${ackId}-ack`} className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
              <input
                id={`${ackId}-ack`}
                type="checkbox"
                className="mt-0.5"
                checked={review.state.acknowledgedHereditary}
                onChange={(e) => review.acknowledge(e.target.checked)}
              />
              <span>{REPORT_REVIEW_COPY.HEREDITARY_ACK}</span>
            </label>
          )}
          <Button onClick={() => window.print()} disabled={!printReady}>
            <Printer className="mr-2 size-4" /> {DOCTOR_SHARING_COPY.PRINT_ACTION}
          </Button>
        </div>
        {reportIsEmpty(report) ? (
          <p className="text-sm text-muted-foreground">{REPORT_REVIEW_COPY.EMPTY_REPORT}</p>
        ) : (
          <ReportView
            report={report}
            metaLine={`Generated ${formatDate(report.generated_at)} · DossierMD`}
            forPrint
            showPrint={false}
          />
        )}
      </main>
    </div>
  );
}

function PrintHoldNote({ back }: { back: ReportPrintScope }) {
  return (
    <Link className="text-sm underline" to={backHref(back)}>
      ← Back to Reports
    </Link>
  );
}

/** The authorized read GET print (the legacy URL, and a view-only member's ordinary selection):
 *  no review receipt, the same explicit Print and documents hold. */
function ReadPrint({
  familyId,
  memberId,
  sections,
  windowDays,
}: {
  familyId: string;
  memberId: string;
  sections: ReportSection[] | undefined;
  windowDays: number | null;
}) {
  const measurementTz = effectiveTimeZone() || "UTC";
  const report = useQuery({
    queryKey: ["report-print", familyId, memberId, sections?.join(",") ?? null, windowDays, measurementTz],
    queryFn: () => api.getMemberReport(familyId, memberId, { sections, window_days: windowDays, tz: measurementTz }),
    enabled: !!familyId && !!memberId,
    retry: false,
  });

  const refused = report.isError ? reportRefusalOf(report.error) : null;

  if (!memberId) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-8 text-sm text-muted-foreground">
        No person selected. <Link className="underline" to="/reports">Back to Reports</Link>.
      </main>
    );
  }
  if (report.isLoading || !familyId) return <LoadingScreen />;
  if (refused) {
    return (
      <main className="mx-auto max-w-3xl space-y-3 px-4 py-8">
        <ReportRefusal refusal={refused} onRetry={() => void report.refetch()} />
        <Link className="text-sm underline" to="/reports">
          Back to Reports
        </Link>
      </main>
    );
  }
  if (report.isError || !report.data) {
    return (
      <main className="mx-auto max-w-3xl px-4 py-8 text-sm text-destructive">
        Couldn't assemble this report.{" "}
        <Link className="underline" to="/reports">
          Back to Reports
        </Link>
        .
      </main>
    );
  }

  const complete = reportRendererComplete(report.data);
  return (
    <div className="min-h-screen bg-background">
      <main className="mx-auto max-w-3xl px-4 py-8 sm:px-6">
        <div className="mb-5 flex items-center gap-2.5 print:hidden">
          <Link to="/reports" className="text-sm text-muted-foreground underline">
            ← Back to Reports
          </Link>
          <span className="ml-auto text-[11px] font-medium text-ink-3">Print view</span>
        </div>
        <div className="mb-5 space-y-3 print:hidden">
          <h2 className="text-base font-semibold">{REPORT_REVIEW_COPY.REVIEW_HEADING}</h2>
          {!complete && (
            <p role="status" aria-live="polite" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
              {REPORT_REVIEW_COPY.WEB_RENDERER_HOLD}
            </p>
          )}
          <Button onClick={() => window.print()} disabled={!complete}>
            <Printer className="mr-2 size-4" /> {DOCTOR_SHARING_COPY.PRINT_ACTION}
          </Button>
        </div>
        <ReportView
          report={report.data}
          metaLine={`Generated ${formatDate(report.data.generated_at)} · DossierMD`}
          forPrint
          showPrint={false}
        />
      </main>
    </div>
  );
}
