import { policyDeniedMessage, POLICY_DENIED_MESSAGE } from "@/lib/targetPolicy";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { toast } from "sonner";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Printer, Save, Stethoscope, Trash2 } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { MemberChip } from "@/components/MemberChip";
import { PageHeader } from "@/components/PageHeader";
import { RecipientEmailField } from "@/components/RecipientEmailField";
import { ReportRefusal, reportRefusalOf } from "@/components/ReportRefusal";
import { ReportShareDialog } from "@/components/ReportShareDialog";
import { ACCESS_KINDS, DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { reportPrintUrl } from "@/lib/reportPrint";
import { ReportView } from "@/components/ReportView";
import { ReportReview, reviewRefusalOfError, useReportReview } from "@/components/ReportReview";
import { REPORT_REVIEW_COPY, reviewRefusalMessage, type ReviewScope } from "@/lib/reportReview";
import { useLeaveGuard } from "@/components/settings/SettingsDraftGuard";
import { WriteGate } from "@/components/WriteGate";
import { FormWriteError } from "@/components/FormWriteError";
import { Button } from "@/components/ui/button";
import { CopyRow } from "@/components/ui/copy-row";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LoadError, LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { api, ApiError, sessionEpoch, sessionIdentity } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { resealSchedule } from "@/lib/outwardFlows";
import { useSealsOutward } from "@/lib/useOutwardRefresh";
import { PASSWORD_ONCE, RESEAL_REQUIRED, sealedScheduleStatus } from "@/lib/outwardSharing";
import { dropsCreateKey, newIdempotencyKey } from "@/lib/idempotency";
import { retainedAttempt, useFormWrite } from "@/lib/useFormWrite";
import { useAvailableReportSections } from "@/lib/useReportSections";
import {
  initialReportSections,
  REPORT_SECTION_KEYS,
  REPORT_SECTIONS,
  REVIEW_REQUIRED_STATUS,
  sendableReportSections,
} from "@/lib/report";
import { readState, sectionReadError } from "@/lib/readState";
import type { Schemas } from "@/lib/schema";
import {
  SCHEDULE_CREATE_FAILED,
  SCHEDULE_CREATE_RELOAD_NOTE,
  SCHEDULE_CREATE_RETRY_NOTE,
  SCHEDULE_CREATE_NOTE,
  SCHEDULE_PASSWORD_LEAVE,
  SCHEDULE_PASSWORD_NOTE,
  SCHEDULE_PASSWORD_REPLACE_FAILED,
  SCHEDULE_PASSWORD_REPLACE_TITLE,
  SCHEDULE_PASSWORD_REPLACE_NOTE,
  SCHEDULE_PASSWORD_REPLACE_LABEL,
  SCHEDULE_PASSWORD_TITLE,
  SCHEDULE_PASSWORD_RETRY_NOTE,
  comparableRecipient,
  schedulePasswordRecipient,
  scheduleRecoveredRecipient,
} from "@/lib/sharePasswords";
import type { ReportCadence, ReportSchedule, ReportSection, ReportTemplate } from "@/lib/types";
import { effectiveTimeZone, formatDate } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { recipientValidationError, reportRecipientError } from "@/lib/reportRecipients";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const WINDOW_OPTIONS = [
  { value: "", label: "Default windows" },
  { value: "14", label: "Last 14 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
  { value: "180", label: "Last 180 days" },
  { value: "365", label: "Last year" },
];

const CADENCE_LABELS: Record<ReportCadence, string> = {
  weekly: "Weekly",
  fortnightly: "Fortnightly",
  monthly: "Monthly",
};

type SchedulePassword = { password: string; recipient: string; recoveredRecipient?: boolean };
type ScheduleCreateOperation = {
  id: symbol;
  recipient: string;
  recovering: boolean;
  result: Promise<Schemas["ReportScheduleCreated"]>;
};
// ↔ Android ui/ReportsScreen.kt ReportScheduleWrites.CreateAttempt ↔ iOS Screens/ReportsScreen.swift ReportScheduleWrites.CreateDraft.
type ScheduleAttempt = {
  // Retry key: Android CreateAttempt.key ↔ iOS CreateDraft.submit.key.
  key?: string;
  // Latest typed recipient on web ScheduleAttempt / Android CreateAttempt; iOS CreateDraft.email is frozen while unknown.
  email?: string;
  // Latest typed cadence on web ScheduleAttempt / Android CreateAttempt; iOS CreateDraft.cadence is frozen while unknown.
  cadence?: ReportCadence;
  // Last submitted body, frozen/replayed verbatim while unknown, kept but unread after definite refusal: Android CreateAttempt.firstRequest ↔ iOS CreateDraft.request.
  firstRequest?: Schemas["ReportScheduleCreate"];
  // Whether the request may have committed: Android CreateAttempt.unknown ↔ iOS CreateDraft.unknown.
  unknown: boolean;
  operation?: symbol;
  pending?: ScheduleCreateOperation;
  // ↔ iOS ReportScheduleWrites.createAttemptDropped; Android removes the spent create attempt.
  dropped?: boolean;
  // When the frozen request was first captured: a reopened dialog's Retry keeps
  // the original age, so the canonical six-day retry horizon counts from the first attempt.
  capturedAtMs?: number;
  capturedMonoMs?: number;
};

/** The attempt is over: the server confirmed it, or nothing can replay it. */
function retireAttempt(attempt: ScheduleAttempt) {
  attempt.key = attempt.firstRequest = attempt.email = attempt.cadence = undefined;
  attempt.capturedAtMs = attempt.capturedMonoMs = undefined;
  attempt.unknown = false;
}

/** The print route URL for the current selection — printing happens on a chrome-free
 *  page so the app shell never ends up in the PDF. The ONE full-selection encoder
 *  (lib/reportPrint.ts); sections stay explicit, including all-selected. */
function printUrl(familyId: string, memberId: string, sections: ReportSection[], windowDays: number | null): string {
  return reportPrintUrl({
    familyId,
    memberId,
    selection: { sections, condition_ids: [], hub_ref: null, window_days: windowDays, expires_in_days: 14 },
  });
}

const accessCopy = (key: (typeof ACCESS_KINDS)[number]["key"]) => ACCESS_KINDS.find((k) => k.key === key)!.copy;

/**
 * Reports builder (Data → Reports): pick a person + sections + window, preview the
 * physician-ready report live, print it (via /reports/print), save the definition as a
 * reusable template, and schedule templates to be re-sent by email — each scheduled run
 * mints a fresh password-protected report LINK (the report itself never rides the email).
 */
export function ReportsPage() {
  const format = JSON.stringify(useFormatPreferences());
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const measurementTz = effectiveTimeZone() || "UTC";
  const familyId = activeUnit?.id ?? "";
  const login = `${sessionIdentity()}:${user?.id}`;
  const scopeKey = `${login}:${familyId}`;
  const scopeGeneration = useRef({ key: scopeKey, generation: 0 });
  if (scopeGeneration.current.key !== scopeKey) {
    scopeGeneration.current = { key: scopeKey, generation: scopeGeneration.current.generation + 1 };
  }
  // Returning to a family must not revive callbacks from the form we left.
  const scope = `${scopeKey}:${scopeGeneration.current.generation}`;
  const currentScope = useRef<string | null>(scope);
  currentScope.current = scope;
  useEffect(() => {
    currentScope.current = scope;
    return () => { currentScope.current = null; };
  }, [scope]);
  const qc = useQueryClient();
  const [searchParams] = useSearchParams();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const [memberId, setMemberId] = useState<string>(searchParams.get("member") ?? "");
  const activeMember =
    memberId ||
    (members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "");

  // Only the sections this unit's flags allow are offered or sent (the server 404s an
  // explicit unavailable one); a `?sections=` preset keeps only its safe, available keys.
  const available = useAvailableReportSections();
  const presetParam = searchParams.get("sections");
  const [selected, setSelected] = useState<Set<ReportSection>>(
    () => new Set(initialReportSections(available, presetParam === null ? null : presetParam.split(","))),
  );
  const [windowDays, setWindowDays] = useState<number | null>(() => {
    const w = Number(searchParams.get("window"));
    return Number.isFinite(w) && w >= 7 && w <= 365 ? w : null;
  });

  const availableKey = available.join(",");
  const sections = useMemo(
    () => sendableReportSections(selected, availableKey.split(",") as ReportSection[]),
    [selected, availableKey],
  );

  const templates = useQuery({
    queryKey: ["report-templates", familyId],
    queryFn: () => api.listReportTemplates(familyId),
    enabled: !!familyId,
  });
  const schedules = useQuery({
    queryKey: ["report-schedules", familyId],
    queryFn: () => api.listReportSchedules(familyId),
    enabled: !!familyId,
  });
  const preview = useQuery({
    queryKey: ["report-preview", familyId, activeMember, sections.join(","), windowDays, measurementTz],
    queryFn: () =>
      api.getMemberReport(familyId, activeMember, { sections, window_days: windowDays, tz: measurementTz }),
    enabled: !!familyId && !!activeMember && sections.length > 0,
  });

  // A reviewed template (doctor-v1, the only kind that can be scheduled) needs a
  // current review of exactly this person/sections/window. The receipt stays in memory only.
  const reviewScope: ReviewScope | null = familyId && activeMember && sections.length > 0
    ? { owner: login, familyId, memberId: activeMember, sections, windowDays, conditionIds: [], hubRef: null, expiresInDays: 14, format }
    : null;
  const review = useReportReview(reviewScope);
  // The saved report being reviewed (Schedule on an unreviewed template), else a new template.
  const [reviewTemplate, setReviewTemplate] = useState<ReportTemplate | null>(null);
  const [startPending, setStartPending] = useState(false);
  const sectionsHeading = useRef<HTMLHeadingElement>(null);
  const editSections = () => {
    review.edit();
    sectionsHeading.current?.focus();
  };
  useEffect(() => {
    if (!startPending) return;
    setStartPending(false);
    void review.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [startPending]);
  useEffect(() => setReviewTemplate(null), [scope]);
  const saveReview = useMutation({
    mutationFn: ({ template, token }: { template: ReportTemplate; token: string }) =>
      // A member change is a sharing step-up server-side; keep the one sharing helper.
      withSharingAuth(familyId, (stepUp) => api.updateReportTemplate(familyId, template.id, {
        member_id: activeMember,
        sections,
        window_days: windowDays,
        review_token: token,
      }, { stepUp })),
    onSuccess: (saved) => {
      void qc.invalidateQueries({ queryKey: ["report-templates", familyId] });
      review.reset();
      setReviewTemplate(null);
      toast.success(`Reviewed “${saved.name}”. You can schedule it now.`);
    },
    onError: (err) => {
      const kind = reviewRefusalOfError(err);
      if (kind) review.refuse(kind);
    },
  });
  const [reviewedSaveOpen, setReviewedSaveOpen] = useState(false);

  // A refusal (withdrawn/recovery/busy) wins over any retained earlier preview: never keep
  // showing a report the server just declined to assemble.
  const previewRefusal = preview.isError ? reportRefusalOf(preview.error) : null;

  const [saveOpen, setSaveOpen] = useState(false);
  const [scheduleSelection, setScheduleFor] = useState<(ReportTemplate & { scope: string }) | null>(null);
  const scheduleFor = scheduleSelection?.scope === scope ? scheduleSelection : null;
  const [schedulePassword, setSchedulePassword] = useState<(SchedulePassword & { scope: string }) | null>(null);
  const visiblePassword = schedulePassword?.scope === scope ? schedulePassword : null;
  const showPassword = (password: SchedulePassword) => {
    if (currentScope.current === scope) setSchedulePassword({ ...password, scope });
  };
  useEffect(() => setSchedulePassword(null), [scope]);
  const [creatingSchedule, setCreatingSchedule] = useState(false);
  useEffect(() => setCreatingSchedule(false), [scope]);
  const [passwordSelection, setPasswordFor] = useState<(ReportSchedule & { scope: string }) | null>(null);
  const passwordFor = passwordSelection?.scope === scope ? passwordSelection : null;
  const [deleteTemplate, setDeleteTemplate] = useState<ReportTemplate | null>(null);
  // A lost create may have committed. Closing its modal, or leaving the page, must not give that
  // template a new key: one attempt per login, family and template lives in the session's memory.
  const attemptFor = (templateId: string) => retainedAttempt<ScheduleAttempt>(
    { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: "", endpoint: `report-schedules/${templateId}` },
    () => ({ unknown: false }),
  );
  const scheduleAttempt = scheduleFor ? attemptFor(scheduleFor.id) : undefined;
  const replacingPassword = useRef(false);
  // ADR-0061: a device-sealed family's schedule password is made on this device and only
  // its derived keys are sent, wrapped under that schedule's own id.
  const sealsOutward = useSealsOutward(familyId);
  // A busy security-check lane is a per-schedule wait; only an explicit tap retries.
  const passwordAdmission = useAuthRetry(`schedule-password|${familyId}`);
  const replacePassword = useMutation({
    mutationFn: async ({ family, schedule }: { family: string; scope: string; schedule: ReportSchedule }) =>
      schedule.sealed || sealsOutward
        ? { password: await resealSchedule(family, schedule.id) }
        : api.replaceReportSchedulePassword(family, schedule.id),
    gcTime: 0,
    onSuccess: (result, attempt) => {
      passwordAdmission.clear(`password:${attempt.schedule.id}`);
      if (currentScope.current === attempt.scope) {
        setSchedulePassword({ password: result.password, recipient: attempt.schedule.recipient_email, scope: attempt.scope });
        // This may be the schedule a lost create made. Replaying that create would replace the
        // password just shown, so it is over.
        const lost = attemptFor(attempt.schedule.template_id);
        if (lost.unknown && lost.firstRequest && comparableRecipient(lost.firstRequest.recipient_email) === comparableRecipient(attempt.schedule.recipient_email)) retireAttempt(lost);
      }
      void qc.invalidateQueries({ queryKey: ["report-schedules", attempt.family] });
      replacePassword.reset();
    },
    onError: (error, attempt) => {
      if (passwordAdmission.record(`password:${attempt.schedule.id}`, error)) return;
      if (outcomeUnknown(error)) void qc.invalidateQueries({ queryKey: ["report-schedules", attempt.family] });
    },
    onSettled: () => {
      replacingPassword.current = false;
    },
  });
  const requestPassword = () => {
    if (!passwordFor || replacingPassword.current || creatingSchedule || visiblePassword !== null)
      return;
    replacingPassword.current = true;
    replacePassword.mutate({ family: familyId, scope, schedule: passwordFor });
    setPasswordFor(null);
  };
  const templateRead = readState(templates);
  const scheduleRead = readState(schedules);
  const passwordBusy = creatingSchedule || replacePassword.isPending || visiblePassword !== null;
  // From the send until Done: an answer that lands after the page is gone is never shown.
  useLeaveGuard("schedule-password", passwordBusy, SCHEDULE_PASSWORD_LEAVE, () => setSchedulePassword(null));

  const removeTemplate = useMutation({
    mutationFn: (id: string) => api.deleteReportTemplate(familyId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["report-templates", familyId] }),
  });

  /** Schedule: a reviewed template opens the schedule dialog; any other first needs a review of
   *  exactly its person/sections/window — never a silent upgrade. */
  const scheduleTemplate = (t: ReportTemplate) => {
    if (t.selection_policy_version === "doctor-v1") {
      setScheduleFor({ ...t, scope });
      return;
    }
    loadTemplate(t);
    setReviewTemplate(t);
    setStartPending(true);
  };

  const loadTemplate = (t: ReportTemplate) => {
    setMemberId(t.member_id);
    // A saved definition loads exactly as stored (it is not a fresh review).
    setSelected(new Set(t.sections.filter((k) => REPORT_SECTION_KEYS.includes(k))));
    setWindowDays(t.window_days);
  };

  const toggleSection = (key: ReportSection) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const openPrint = () => window.open(printUrl(familyId, activeMember, sections, windowDays), "_blank");
  // The one doctor-sharing flow, opened with this builder's person, sections and window.
  // Mounted only while open, so a closed page holds no review or shown-once secret.
  const [shareOpen, setShareOpen] = useState(false);
  const shareEntry = useRef<HTMLButtonElement>(null);
  const shareMember = members.data?.find((m) => m.id === activeMember);
  useEffect(() => setShareOpen(false), [scope]);

  if (!familyId || members.isLoading) return <LoadingScreen />;

  return (
    <div>
      <PageHeader
        eyebrow="Data"
        title="Reports"
        description={accessCopy("reports")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <WriteGate>
              <Button ref={shareEntry} data-testid="doctor.entry" onClick={() => setShareOpen(true)} disabled={!shareMember}>
                <Stethoscope className="mr-2 size-4" /> {DOCTOR_SHARING_COPY.ENTRY}
              </Button>
            </WriteGate>
            <WriteGate>
              <Button variant="outline" onClick={() => setSaveOpen(true)} disabled={!activeMember}>
                <Save className="mr-2 size-4" /> Save as template
              </Button>
            </WriteGate>
            <Button variant="outline" onClick={openPrint} disabled={!activeMember || sections.length === 0 || !!previewRefusal}>
              <Printer className="mr-2 size-4" /> Print / Save PDF
            </Button>
          </div>
        }
      />

      <div className="grid gap-6 lg:grid-cols-[340px,minmax(0,1fr)]">
        <div className="space-y-5">
          <Card>
            <CardHeader>
              <CardTitle>Build a report</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <p className="mb-1.5 text-xs font-medium text-muted-foreground">Person</p>
                <MemberChip
                  familyId={familyId}
                  members={members.data ?? []}
                  value={activeMember}
                  onChange={setMemberId}
                />
              </div>
              <div>
                <h3 ref={sectionsHeading} tabIndex={-1} className="mb-1.5 text-xs font-medium text-muted-foreground outline-none">
                  {REPORT_REVIEW_COPY.SECTIONS_HEADING}
                </h3>
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                  {REPORT_SECTIONS.filter((s) => available.includes(s.key) || selected.has(s.key)).map((s) => {
                    // A loaded template may hold a section that is now off: shown, never sent.
                    const off = !available.includes(s.key);
                    return (
                      <label key={s.key} className={`flex items-center gap-2 text-sm ${off ? "text-muted-foreground" : ""}`}>
                        <input
                          type="checkbox"
                          className="size-4 accent-primary"
                          checked={selected.has(s.key) && !off}
                          disabled={off}
                          onChange={() => toggleSection(s.key)}
                        />
                        {s.label}
                        {off && " (not available)"}
                      </label>
                    );
                  })}
                </div>
              </div>
              <Field label="Data window (measurements, food, exercise, sleep)" htmlFor="report-window">
                <select
                  id="report-window"
                  className="h-9 w-full rounded-md border bg-background pl-2 pr-9 text-sm"
                  value={windowDays ? String(windowDays) : ""}
                  onChange={(e) => setWindowDays(e.target.value ? Number(e.target.value) : null)}
                >
                  {WINDOW_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </Field>
              <p className="text-xs text-muted-foreground">{REPORT_REVIEW_COPY.UNSUPPORTED_DOMAINS}</p>
              <WriteGate>
                <Button
                  className="w-full"
                  variant="outline"
                  disabled={!reviewScope || review.loading}
                  onClick={() => { setReviewTemplate(null); void review.start(); }}
                >
                  {REPORT_REVIEW_COPY.REVIEW_ACTION}
                </Button>
              </WriteGate>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Saved reports</CardTitle>
            </CardHeader>
            <CardContent>
              {templateRead.state === "unavailable" ? (
                <LoadError
                  variant="inline"
                  title={sectionReadError("your saved reports")}
                  onRetry={() => void templates.refetch()}
                  retrying={templates.isFetching}
                />
              ) : templateRead.state === "pending" ? (
                <Spinner />
              ) : templateRead.value.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  Build a report, then save it here for one-click reprinting and email schedules.
                </p>
              ) : (
                <div className="space-y-2">
                  {templateRead.value.map((t) => (
                    <TemplateRow
                      key={t.id}
                      template={t}
                      memberName={members.data?.find((m) => m.id === t.member_id)?.display_name}
                      onLoad={() => loadTemplate(t)}
                      onPrint={() =>
                        window.open(printUrl(familyId, t.member_id, sendableReportSections(t.sections, available), t.window_days), "_blank")
                      }
                      onSchedule={() => scheduleTemplate(t)}
                      scheduleBusy={passwordBusy}
                      onDelete={() => setDeleteTemplate(t)}
                    />
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Email schedules</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              <p className="text-xs text-muted-foreground">{accessCopy("schedules")}</p>
              {scheduleRead.state === "unavailable" ? (
                <LoadError
                  variant="inline"
                  title={sectionReadError("your email schedules")}
                  onRetry={() => void schedules.refetch()}
                  retrying={schedules.isFetching}
                />
              ) : scheduleRead.state === "pending" ? (
                <Spinner />
              ) : scheduleRead.value.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  Schedule a saved report and a fresh password-protected link is emailed on a
                  weekly, fortnightly or monthly cadence — the report itself never rides the
                  email.
                </p>
              ) : (
                <div className="space-y-2">
                  {scheduleRead.value.map((s) => (
                    <ScheduleRow
                      key={s.id}
                      schedule={s}
                      familyId={familyId}
                      onReplacePassword={() => setPasswordFor({ ...s, scope })}
                      passwordBusy={passwordBusy || !passwordAdmission.canRetry(`password:${s.id}`)}
                      passwordWait={passwordAdmission.message(`password:${s.id}`)}
                      passwordError={
                        replacePassword.isError && replacePassword.variables?.scope === scope && replacePassword.variables?.schedule.id === s.id &&
                        !passwordAdmission.message(`password:${s.id}`)
                          ? replacePassword.error
                          : null
                      }
                    />
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Live preview — the exact document the print route renders. */}
        <div className="min-w-0 rounded-lg border bg-background p-5 sm:p-6">
          {review.active ? (
            <ReportReview
              review={review}
              memberName={members.data?.find((m) => m.id === activeMember)?.display_name ?? ""}
              available={available}
              onEdit={editSections}
            >
              <div className="space-y-2 border-t pt-4">
                {reviewTemplate ? (
                  <Button
                    className="w-full"
                    disabled={!review.canFinish || saveReview.isPending}
                    onClick={() => review.token && saveReview.mutate({ template: reviewTemplate, token: review.token })}
                  >
                    {`Save review to “${reviewTemplate.name}”`}
                  </Button>
                ) : (
                  <Button className="w-full" disabled={!review.canFinish} onClick={() => setReviewedSaveOpen(true)}>
                    <Save className="mr-2 size-4" /> Save as template
                  </Button>
                )}
                {saveReview.isError && !reviewRefusalOfError(saveReview.error) && (
                  <p role="alert" className="text-sm text-destructive">
                    {policyDeniedMessage(saveReview.error.message) ?? "Couldn't save the review. Try again."}
                  </p>
                )}
              </div>
            </ReportReview>
          ) : sections.length === 0 ? (
            <p className="text-sm text-muted-foreground">Pick at least one section to preview.</p>
          ) : previewRefusal ? (
            <ReportRefusal refusal={previewRefusal} onRetry={() => void preview.refetch()} />
          ) : preview.data ? (
            <ReportView
              report={preview.data}
              metaLine={`Generated ${formatDate(preview.data.generated_at)} · DossierMD`}
              showPrint={false}
            />
          ) : preview.isError ? (
            <p className="text-sm text-destructive">Couldn't assemble the report preview.</p>
          ) : (
            <p className="text-sm text-muted-foreground">Assembling the report…</p>
          )}
        </div>
      </div>

      {shareOpen && shareMember && (
        <ReportShareDialog
          familyId={familyId}
          member={shareMember}
          presetSections={sections}
          presetWindowDays={windowDays}
          open
          onOpenChange={(open) => {
            if (open) return;
            setShareOpen(false);
            requestAnimationFrame(() => shareEntry.current?.focus());
          }}
        />
      )}
      <SaveTemplateDialog
        open={saveOpen}
        onOpenChange={setSaveOpen}
        familyId={familyId}
        memberId={activeMember}
        sections={sections}
        windowDays={windowDays}
      />
      <SaveTemplateDialog
        open={reviewedSaveOpen && review.canFinish}
        onOpenChange={setReviewedSaveOpen}
        familyId={familyId}
        memberId={activeMember}
        sections={sections}
        windowDays={windowDays}
        reviewToken={review.token}
        onReviewRefused={(kind) => { setReviewedSaveOpen(false); review.refuse(kind); }}
        onSaved={() => review.reset()}
      />
      <Dialog open={visiblePassword !== null}>
        <DialogContent
          hideClose
          onEscapeKeyDown={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle>{SCHEDULE_PASSWORD_TITLE}</DialogTitle>
          </DialogHeader>
          {visiblePassword && (
            <>
              <p className="text-sm">{schedulePasswordRecipient(visiblePassword.recipient)}</p>
              {visiblePassword.recoveredRecipient && (
                <p role="alert" className="text-sm">
                  {scheduleRecoveredRecipient(visiblePassword.recipient)}
                </p>
              )}
              <CopyRow label="Password" value={visiblePassword.password} mono />
            </>
          )}
          <p className="text-sm text-muted-foreground">{sealsOutward ? PASSWORD_ONCE : SCHEDULE_PASSWORD_NOTE}</p>
          <Button onClick={() => setSchedulePassword(null)}>Done</Button>
        </DialogContent>
      </Dialog>
      <ScheduleDialog
        key={`${scope}:${scheduleFor?.id ?? "closed"}`}
        template={scheduleFor}
        attempt={scheduleAttempt}
        onPassword={showPassword}
        onPendingChange={(pending) => { if (currentScope.current === scope) setCreatingSchedule(pending); }}
        sealed={sealsOutward}
        onSealedCreated={(created) => {
          // The new schedule is password-required until its keys, wrapped for ITS id, land.
          if (replacingPassword.current || currentScope.current !== scope) return;
          replacingPassword.current = true;
          replacePassword.mutate({ family: familyId, scope, schedule: created });
        }}
        onOpenChange={(open) => { if (!open && currentScope.current === scope) setScheduleFor(null); }}
        familyId={familyId}
      />
      <ConfirmDialog
        open={passwordFor !== null}
        onOpenChange={(open) => !open && setPasswordFor(null)}
        title={SCHEDULE_PASSWORD_REPLACE_TITLE}
        description={SCHEDULE_PASSWORD_REPLACE_NOTE}
        confirmLabel={SCHEDULE_PASSWORD_REPLACE_LABEL}
        onConfirm={requestPassword}
      />
      <ConfirmDialog
        open={deleteTemplate !== null}
        onOpenChange={(open) => !open && setDeleteTemplate(null)}
        title={`Delete "${deleteTemplate?.name ?? ""}"?`}
        description="Its email schedules are removed too. Already-sent links stay valid until they expire (revoke them from the person's page)."
        confirmLabel="Delete"
        onConfirm={() => {
          if (deleteTemplate) removeTemplate.mutate(deleteTemplate.id);
          setDeleteTemplate(null);
        }}
      />
    </div>
  );
}

function TemplateRow({
  template: t,
  memberName,
  onLoad,
  onPrint,
  onSchedule,
  scheduleBusy,
  onDelete,
}: {
  template: ReportTemplate;
  memberName?: string;
  onLoad: () => void;
  onPrint: () => void;
  onSchedule: () => void;
  scheduleBusy: boolean;
  onDelete: () => void;
}) {
  const scope = t.sections.length ? `${t.sections.length} sections` : "all sections";
  return (
    <div className="rounded-md border bg-card p-2.5">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          className="min-w-0 truncate text-left text-sm font-medium hover:underline"
          onClick={onLoad}
          title="Load into the builder"
        >
          {t.name}
        </button>
        <span className="flex shrink-0 items-center gap-0.5">
          <Button variant="ghost" size="icon" aria-label={`Print ${t.name}`} onClick={onPrint}>
            <Printer className="size-4" />
          </Button>
          <WriteGate>
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Schedule ${t.name} by email`}
              onClick={onSchedule}
              disabled={scheduleBusy}
            >
              <CalendarClock className="size-4" />
            </Button>
          </WriteGate>
          <WriteGate>
            <Button variant="ghost" size="icon" aria-label={`Delete ${t.name}`} onClick={onDelete}>
              <Trash2 className="size-4" />
            </Button>
          </WriteGate>
        </span>
      </div>
      <p className="text-xs text-muted-foreground">
        {[memberName, scope, t.window_days ? `last ${t.window_days} days` : null]
          .filter(Boolean)
          .join(" · ")}
      </p>
    </div>
  );
}

/** A refused Resume (409 `report_review_required`): the server's sentence says whether only the
 *  schedule's creator can resume it or the report needs review first. */
function reviewRequiredMessage(error: ApiError): string {
  const detail = error.detail as { code?: unknown; message?: unknown } | undefined;
  return detail?.code === "report_review_required" && typeof detail.message === "string" ? detail.message : REVIEW_REQUIRED_STATUS;
}

function ScheduleRow({
  schedule: s,
  familyId,
  onReplacePassword,
  passwordBusy,
  passwordWait = null,
  passwordError,
}: {
  schedule: ReportSchedule;
  familyId: string;
  onReplacePassword: () => void;
  passwordBusy: boolean;
  /** The busy-lane wait sentence while its deadline runs. */
  passwordWait?: string | null;
  passwordError: Error | null;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const invalidate = () => qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
  const toggle = useMutation({
    mutationFn: (active: boolean) => api.updateReportSchedule(familyId, s.id, { active }),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteReportSchedule(familyId, s.id),
    onSuccess: invalidate,
  });
  // A schedule paused for section review keeps Resume: its creator may resume
  // one paused by someone else's edit, and anyone else gets the server's 409 sentence.
  return (
    <div className="rounded-md border bg-card p-2.5">
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 truncate text-sm font-medium">{s.template_name}</p>
        <span className="flex shrink-0 items-center gap-1.5">
          <WriteGate>
            <Switch
              checked={s.active}
              onCheckedChange={(v) => toggle.mutate(v)}
              aria-label={`${s.active ? "Pause" : "Resume"} schedule for ${s.template_name}`}
            />
          </WriteGate>
          <WriteGate>
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Delete schedule for ${s.template_name}`}
              onClick={() => remove.mutate()}
            >
              <Trash2 className="size-4" />
            </Button>
          </WriteGate>
        </span>
      </div>
      <WriteGate>
        <Button
          variant="ghost"
          size="sm"
          disabled={passwordBusy}
          aria-label={`New password for ${s.template_name}`}
          onClick={onReplacePassword}
        >
          New password
        </Button>
      </WriteGate>
      {passwordWait && <p role="status" className="text-sm text-muted-foreground">{passwordWait}</p>}
      {passwordError && (
        <div role="alert" className="space-y-1 text-sm text-destructive">
          <p>{outcomeUnknown(passwordError) ? UNCONFIRMED_WRITE_MESSAGE : policyDeniedMessage(passwordError.message) ?? (s.sealed ? RESEAL_REQUIRED : SCHEDULE_PASSWORD_REPLACE_FAILED)}</p>
          {outcomeUnknown(passwordError) && <p>{SCHEDULE_PASSWORD_RETRY_NOTE}</p>}
        </div>
      )}
      {toggle.error && <p role="alert" className="text-sm text-destructive">{
        toggle.error instanceof ApiError && toggle.error.status === 404
          ? POLICY_DENIED_MESSAGE
          : toggle.error instanceof ApiError && toggle.error.status === 409
            ? reviewRequiredMessage(toggle.error) : "Could not update the schedule. Try again."
      }</p>}
      <p className="text-xs text-muted-foreground">
        {CADENCE_LABELS[s.cadence] ?? s.cadence} → {s.recipient_email}
        {s.active && s.password_set ? ` · next ${formatDate(s.next_run_at)}` : " · paused"}
        {s.last_status && !policyDeniedMessage(s.last_status) && !sealedScheduleStatus(s.last_status, s.recipient_email) ? ` · last: ${s.last_status}` : ""}
      </p>
      {sealedScheduleStatus(s.last_status, s.recipient_email) && (
        <p className="text-xs text-muted-foreground">{sealedScheduleStatus(s.last_status, s.recipient_email)}</p>
      )}
      {policyDeniedMessage(s.last_status) && <p className="text-xs text-muted-foreground">{POLICY_DENIED_MESSAGE}</p>}
    </div>
  );
}

function SaveTemplateDialog({
  open,
  onOpenChange,
  familyId,
  memberId,
  sections,
  windowDays,
  reviewToken,
  onReviewRefused,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  familyId: string;
  memberId: string;
  sections: ReportSection[];
  windowDays: number | null;
  /** A current review receipt: the saved template is reviewed (doctor-v1) and can be scheduled. */
  reviewToken?: string | null;
  onReviewRefused?: (kind: "review_required" | "report_changed") => void;
  onSaved?: () => void;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const errorId = useId();
  const [name, setName] = useState("");
  const [refusedKind, setRefusedKind] = useState<"review_required" | "report_changed" | null>(null);
  // One frozen attempt and key — the person, name, sections and window. A lost
  // answer keeps the name locked with Retry of the same template; only a verified answer closes.
  const save = useFormWrite<Parameters<typeof api.createReportTemplate>[1], ReportTemplate>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "report-templates" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createReportTemplate(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (err) => {
      const kind = reviewRefusalOfError(err);
      if (kind) {
        setRefusedKind(kind);
        return reviewRefusalMessage(kind);
      }
      return policyDeniedMessage(err instanceof Error ? err.message : null);
    },
    onAcknowledged: (_ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["report-templates", snapshot.owner.familyId] });
      setName("");
      onSaved?.();
      onOpenChange(false);
    },
  });
  // A stale receipt is a definite refusal: nothing was saved, so retire the attempt and review again.
  useEffect(() => {
    if (!refusedKind || !onReviewRefused) return;
    save.clear();
    setRefusedKind(null);
    onReviewRefused(refusedKind);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refusedKind]);
  const [confirmLeave, setConfirmLeave] = useState(false);
  return (
    <>
    <Dialog open={open} onOpenChange={(o) => {
      if (!o && save.busy) return;
      if (!o && save.snapshot && save.phase !== "confirmed") { setConfirmLeave(true); return; }
      onOpenChange(o);
    }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Save this report</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            if (!name.trim()) return;
            const body = { member_id: memberId, name: name.trim(), sections, window_days: windowDays, ...(reviewToken ? { review_token: reviewToken } : {}) };
            save.correct(body);
            void save.submit(body);
          }}
        >
          <fieldset disabled={save.editsLocked} className="min-w-0 space-y-3">
          <Field label="Name" htmlFor="template-name">
            <Input
              id="template-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. GP visit pack"
            />
          </Field>
          <p className="text-xs text-muted-foreground">
            Saves the current person, sections and window for one-click reprinting — and lets you
            schedule it by email.
          </p>
          <Button type="submit" className="w-full" disabled={!name.trim() || save.editsLocked}>
            Save
          </Button>
          </fieldset>
          {save.snapshot && <FormWriteError id={errorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      confirmLabel="Leave" cancelLabel="Keep editing"
      onConfirm={() => { setConfirmLeave(false); save.clear(); setName(""); onOpenChange(false); }} />
    </>
  );
}

function ScheduleDialog({
  template,
  attempt,
  onOpenChange,
  familyId,
  onPassword,
  onPendingChange,
  sealed = false,
  onSealedCreated,
}: {
  template: ReportTemplate | null;
  attempt?: ScheduleAttempt;
  /** A device-sealed family: the create carries no keys; the page then sets the password on
   *  this device, bound to the created schedule's id (ADR-0061). */
  sealed?: boolean;
  onSealedCreated?: (created: ReportSchedule) => void;
  onOpenChange: (open: boolean) => void;
  familyId: string;
  onPassword: (password: SchedulePassword) => void;
  onPendingChange: (pending: boolean) => void;
}) {
  const qc = useQueryClient();
  const [email, setEmail] = useState((attempt?.unknown ? attempt.firstRequest?.recipient_email : attempt?.email) ?? "");
  // TWIN: Android ReportScheduleWrites.CreateAttempt / iOS ReportScheduleWrites.open default to Monthly.
  const [cadence, setCadence] = useState<ReportCadence>((attempt?.unknown ? attempt.firstRequest?.cadence : attempt?.cadence) ?? "monthly");
  const submitting = useRef(false);
  const [pendingCreate, setPendingCreate] = useState(attempt?.pending);
  const [createError, setCreateError] = useState<string | null>(null);
  // The recipient's inline error (preflight or the server's own recipient 422) and
  // the field it focuses. Twin: Android/iOS ReportScheduleWrites + ui/ReportRecipients.
  const [recipientError, setRecipientError] = useState<string | null>(null);
  const recipientField = useRef<HTMLInputElement>(null);
  const [focusRecipient, setFocusRecipient] = useState(0);
  // Escape closes the recipient's visible suggestions before it closes this dialog.
  const suggestionsOpen = useRef(false);
  const trackSuggestions = useCallback((open: boolean) => { suggestionsOpen.current = open; }, []);
  useEffect(() => {
    if (focusRecipient) recipientField.current?.focus();
  }, [focusRecipient]);
  const showRecipientError = (message: string) => {
    setRecipientError(message);
    setFocusRecipient((n) => n + 1);
  };
  const unknownOutcome = attempt?.unknown ?? false;
  // The create is the canonical keyed attempt. Its frozen request and key live on the
  // session-held `attempt` (↔ Android ReportScheduleWrites.CreateAttempt / iOS CreateDraft), so a
  // closed and reopened dialog replays exactly the same body and key; within one opening the
  // canonical presenter shows the unknown outcome with Retry. The replay policy is unchanged:
  // a definite 400/422 refusal of a recovered request reopens editing, a 404/409 drops the key.
  const { user } = useAuth();
  const errorId = useId();
  const create = useFormWrite<Schemas["ReportScheduleCreate"], Schemas["ReportScheduleCreated"]>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: template?.member_id ?? "", endpoint: `report-schedules/${template?.id ?? ""}` },
    send: async (snapshot) => {
      const operation = Symbol();
      const recovering = attempt!.unknown;
      attempt!.operation = operation;
      attempt!.key = snapshot.key;
      attempt!.capturedAtMs = snapshot.capturedAtMs;
      attempt!.capturedMonoMs = snapshot.capturedMonoMs;
      // The raw typed draft (attempt.email/cadence) is recorded by `schedule`; this is the request.
      if (!recovering) attempt!.firstRequest = snapshot.body;
      attempt!.dropped = false;
      submitting.current = true;
      onPendingChange(true);
      setCreateError(null);
      const result = withSharingAuth(familyId, (stepUp) => api.createReportSchedule(familyId, snapshot.body, { idempotencyKey: snapshot.key, stepUp })).then(
        (created) => {
          if (attempt!.operation === operation) {
            qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
            retireAttempt(attempt!);
          }
          return created;
        },
        (error: unknown) => {
          if (attempt!.operation === operation) {
            // ↔ Android/iOS ReportScheduleWrites.create.
            // Body-only validation before key lookup cannot newly refuse a frozen replay; new 400/422 checks must follow reserve.
            if (recovering && error instanceof ApiError && error.isApiResponse && (error.status === 400 || error.status === 422)) {
              const refused = attempt!.firstRequest!;
              attempt!.unknown = false;
              attempt!.email = refused.recipient_email;
              attempt!.cadence = refused.cadence;
            } else if (outcomeUnknown(error)) {
              attempt!.unknown = true;
              void qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
            }
            if (dropsCreateKey(error)) {
              attempt!.dropped = true;
              retireAttempt(attempt!);
            }
          }
          throw error;
        },
      ).finally(() => {
        if (attempt!.operation !== operation) return;
        attempt!.pending = undefined;
        submitting.current = false;
      });
      attempt!.pending = { id: operation, recipient: snapshot.body.recipient_email, recovering, result };
      setPendingCreate(attempt!.pending);
      return { outcome: "confirmed", result: await result };
    },
    failureMessage: (err) => policyDeniedMessage(err instanceof Error ? err.message : null),
  });
  /** Schedule: the canonical Retry while this opening holds the attempt; otherwise the session-held
   *  frozen request (a reopened unknown attempt) or a new request, under the attempt's key. */
  const schedule = () => {
    if (!attempt || submitting.current || attempt.pending || busy) return;
    // A NEW request (or a correction after a definite refusal) is built from what is on screen and
    // is preflighted before any key, busy state or request. An unknown attempt replays its frozen
    // body and key verbatim, whatever a newer preflight would say of it.
    const sendsTyped = !unknownOutcome && (!create.snapshot || (create.phase === "failed" && !create.editsLocked));
    if (sendsTyped) {
      const invalid = reportRecipientError(email, true);
      if (invalid) {
        showRecipientError(invalid);
        return;
      }
    }
    setRecipientError(null);
    const body = unknownOutcome ? attempt.firstRequest! : {
      template_id: template!.id,
      recipient_email: email.trim(),
      cadence,
      shows_password: true,
    };
    if (create.snapshot) {
      // A definite 422 or a declined sharing proof unlocked the fields: send what is on screen
      // now under the same key, never the frozen body behind an edit.
      if (create.phase === "failed" && !create.editsLocked) { create.correct(body); void create.submit(body); return; }
      if (create.canRetry) void create.retry();
      return;
    }
    if (!unknownOutcome) {
      attempt.email = email;
      attempt.cadence = cadence;
    }
    const owner = { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: template?.member_id ?? "", endpoint: `report-schedules/${template?.id ?? ""}` };
    const reused = attempt.key && attempt.capturedAtMs !== undefined && attempt.capturedMonoMs !== undefined;
    void create.submit(body, {
      owner,
      body,
      key: (attempt.key ??= newIdempotencyKey()),
      capturedAtMs: reused ? attempt.capturedAtMs! : Date.now(),
      capturedMonoMs: reused ? attempt.capturedMonoMs! : performance.now(),
    });
  };
  // Reopened dialogs observe the same request; only a mounted dialog in its current scope reveals its result.
  useEffect(() => {
    if (!pendingCreate) return;
    let mounted = true;
    onPendingChange(true);
    void pendingCreate.result.then((result) => {
      if (!mounted || attempt!.operation !== pendingCreate.id) return;
      setPendingCreate(undefined);
      setEmail("");
      onPendingChange(false);
      onOpenChange(false);
      if (sealed || result.sealed) {
        onSealedCreated?.(result as ReportSchedule);
      } else if (result.password) {
        onPassword({
          password: result.password,
          recipient: result.recipient_email,
          recoveredRecipient: pendingCreate.recovering && comparableRecipient(result.recipient_email) !== comparableRecipient(pendingCreate.recipient),
        });
      }
    }, (error: unknown) => {
      if (!mounted || attempt!.operation !== pendingCreate.id) return;
      setPendingCreate(undefined);
      // A definite refusal stored nothing: retire the canonical attempt and keep the existing
      // replay policy's editable form and copy. Only an unknown outcome stays with Retry.
      if (!attempt!.unknown) create.clear();
      // After the outcome/key transitions above: DossierMD's own recipient 422 is the field's
      // inline error (never its msg/input); anything else stays the form's error.
      const recipient = attempt!.unknown ? null : recipientValidationError(error);
      setCreateError(recipient ? null : policyDeniedMessage(error instanceof Error ? error.message : null) ?? SCHEDULE_CREATE_FAILED);
      if (!attempt!.unknown && attempt!.firstRequest) {
        setEmail(attempt!.email!);
        setCadence(attempt!.cadence!);
      }
      if (recipient) showRecipientError(recipient);
      onPendingChange(false);
    });
    return () => { mounted = false; };
  }, [pendingCreate]);
  const busy = !!pendingCreate || create.busy;
  const startOver = () => {
    create.startNewAfterReview();
    retireAttempt(attempt!);
    setEmail("");
    setCadence("monthly");
  };
  return (
    <Dialog
      open={template !== null}
      onOpenChange={(open) => {
        if (!submitting.current && !attempt?.pending && !busy) {
          if (!open && attempt?.unknown) void qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
          if (!open && attempt && !attempt.unknown && !attempt.dropped) {
            attempt.email = email;
            attempt.cadence = cadence;
          }
          onOpenChange(open);
        }
      }}
    >
      <DialogContent
        aria-busy={busy}
        onEscapeKeyDown={(event) => { if (submitting.current || busy || suggestionsOpen.current) event.preventDefault(); }}
        onInteractOutside={(event) => { if (submitting.current || busy) event.preventDefault(); }}
      >
        <DialogHeader>
          <DialogTitle>Email "{template?.name}" on a schedule</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            if (email.trim()) schedule();
          }}
        >
          <fieldset disabled={busy || unknownOutcome || create.editsLocked} className="space-y-3">
            <Field
              label="Send to"
              htmlFor="schedule-email"
              hint="Pick a saved care-team contact or type an address — set once, sent every time"
            >
              <RecipientEmailField
                familyId={familyId}
                value={email}
                onChange={(value) => {
                  if (!unknownOutcome && !submitting.current && !busy) {
                    setEmail(value);
                    setRecipientError(null);
                  }
                }}
                id="schedule-email"
                error={recipientError}
                inputRef={recipientField}
                onSuggestionsOpenChange={trackSuggestions}
              />
            </Field>
            <Field label="Cadence" htmlFor="schedule-cadence">
              <select
                id="schedule-cadence"
                className="h-9 w-full rounded-md border bg-background pl-2 pr-9 text-sm"
                value={cadence}
                onChange={(e) => { if (!unknownOutcome && !submitting.current && !busy) setCadence(e.target.value as ReportCadence); }}
              >
                {(Object.keys(CADENCE_LABELS) as ReportCadence[]).map((c) => (
                  <option key={c} value={c}>
                    {CADENCE_LABELS[c]}
                  </option>
                ))}
              </select>
            </Field>
          </fieldset>
          <p className="text-xs text-muted-foreground">{SCHEDULE_CREATE_NOTE}</p>
          {busy && <p role="status" className="text-sm text-muted-foreground">Scheduling…</p>}
          {create.snapshot ? (
            <FormWriteError id={errorId} write={create} onRetry={schedule}
              recoveryHint={unknownOutcome ? SCHEDULE_CREATE_RETRY_NOTE : undefined}
              onStartNewAfterReview={startOver} />
          ) : unknownOutcome ? (
            // A reopened dialog: the session-held attempt, replayed by Schedule with its key.
            <FormWriteError id={errorId} onRetry={schedule} recoveryHint={SCHEDULE_CREATE_RETRY_NOTE}
              write={{ phase: "failed", error: UNCONFIRMED_WRITE_MESSAGE, busy, canRetry: false, failureRevision: 0 }}
              onStartNewAfterReview={startOver} />
          ) : createError && <p id={errorId} role="alert" className="text-sm text-destructive">{createError}</p>}
          {unknownOutcome && !busy && <p className="text-xs text-muted-foreground">{SCHEDULE_CREATE_RELOAD_NOTE}</p>}
          <Button type="submit" className="w-full" disabled={!email.trim() || busy}>
            Schedule
          </Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
