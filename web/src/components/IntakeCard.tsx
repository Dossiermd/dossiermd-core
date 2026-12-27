import { PrivateCreationNote } from "./IntakeWizard";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ClipboardList, Send, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { HistoryContinuation } from "@/components/HistoryContinuation";
import { IntakeDialog } from "@/components/IntakeDialog";
import { IntakeLinkDialog } from "@/components/IntakeLinkDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { SectionCard } from "@/components/ui/section";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { historyWindow, HISTORY_LOADING, type HistoryRead } from "@/lib/historyPage";
import {
  INTAKE_ALREADY_REVIEWED_MESSAGE,
  INTAKE_DETAIL_UNAVAILABLE_MESSAGE,
  intakeErrorMessage,
  loadedCountLabel,
} from "@/lib/intakeMessages";
import { useUnitRole } from "@/lib/roles";
import type { Schemas } from "@/lib/schema";
import type { Member } from "@/lib/types";
import { formatDateTime } from "@/lib/utils";

type Summary = Schemas["IntakeSubmissionSummaryOut"];

const DOMAIN_LABELS: Record<string, string> = {
  demographics: "Profile",
  conditions: "Conditions",
  medications: "Medications",
  allergies: "Allergies",
  procedures: "Procedures",
  family_history: "Family history",
  immunizations: "Vaccines",
  screeners: "Screeners",
};

const SOURCE_LABELS: Record<string, string> = {
  local: "Filled in-app",
  link: "Via intake link",
  invite: "Via invite",
};

/** Queries `apply_intake` can change — invalidated after approving a submission. */
function invalidateChart(qc: ReturnType<typeof useQueryClient>, familyId: string, memberId: string) {
  for (const key of [
    ["records", familyId],
    ["member", familyId, memberId],
    ["members", familyId],
    ["tree", familyId],
    ["supplements", familyId],
    ["assessments", familyId],
    ["hereditary-risk", familyId],
    ["family-history", familyId],
    ["measurements", familyId], // a birth date decides which ranges are suggested
  ]) {
    qc.invalidateQueries({ queryKey: key });
  }
}

/** The domain list at `key` of the RAW saved answers (legacy rows may hold anything). */
function rows(answers: Record<string, unknown>, key: string): Record<string, unknown>[] {
  const list = answers[key];
  return Array.isArray(list) ? list.filter((r): r is Record<string, unknown> => !!r && typeof r === "object" && !Array.isArray(r)) : [];
}
const text = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

/** A short "what's in this submission" line per answer, read from the raw saved answers: only
 *  label/display strings, never a coded system (a legacy `code_system` may be any JSON value). */
function answerLines(answers: Record<string, unknown> | null | undefined): string[] {
  if (!answers) return [];
  const lines: string[] = [];
  for (const c of rows(answers, "conditions")) { const l = text(c.label); if (l) lines.push(`Condition: ${l}`); }
  for (const m of rows(answers, "medications")) { const n = text(m.name); if (n) lines.push(`Medication: ${n}`); }
  for (const a of rows(answers, "allergies")) {
    const s = text(a.substance);
    if (s) lines.push(`${a.type === "intolerance" ? "Intolerance" : "Allergy"}: ${s}`);
  }
  for (const p of rows(answers, "procedures")) { const n = text(p.name); if (n) lines.push(`Procedure: ${n}`); }
  for (const f of rows(answers, "family_history")) {
    const c = text(f.condition), r = text(f.relative);
    if (c) lines.push(`Family history: ${c}${r ? ` (${r})` : ""}`);
  }
  for (const i of rows(answers, "immunizations")) { const v = text(i.vaccine); if (v) lines.push(`Vaccine: ${v}`); }
  return lines;
}

/** Approve/reject refusal copy: a fixed intake sentence, else the existing generic copy. */
function reviewError(err: unknown, fallback: string): string {
  if (!(err instanceof ApiError)) return fallback;
  return intakeErrorMessage(err.status, err.detail)
    ?? (err.status === 404 ? "This submission is no longer available." : err.message);
}

/** The detail cache key: family + submission + session generation. */
const detailKey = (familyId: string, submissionId: string) => ["intake-submission", familyId, submissionId, sessionEpoch()];

function ReviewRow({
  familyId,
  memberId,
  submission,
}: {
  familyId: string;
  memberId: string;
  submission: Summary;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  // The answers are fetched only once "View submitted details" is opened, never for every row.
  const detail = useQuery({
    queryKey: detailKey(familyId, submission.id),
    queryFn: ({ signal }) => api.getIntakeSubmission(familyId, submission.id, signal),
    enabled: open,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const loaded = detail.isSuccess && !!detail.data;
  const chips = loaded ? Object.entries(detail.data.summary ?? {}).filter(([, n]) => n > 0) : [];
  const lines = loaded ? answerLines(detail.data.answers) : [];

  // One write per tap, even for a synchronous double activation before React re-renders.
  const writing = useRef(false);
  const done = () => {
    qc.removeQueries({ queryKey: ["intake-submission", familyId, submission.id] });
    void qc.invalidateQueries({ queryKey: ["intake-submissions", familyId] });
  };
  const failed = (err: unknown, fallback: string) => {
    const message = reviewError(err, fallback);
    if (message === INTAKE_ALREADY_REVIEWED_MESSAGE) setReviewed(true);
    toast.error(message);
  };
  const apply = useMutation({
    mutationFn: () => api.applyIntakeSubmission(familyId, submission.id),
    onSuccess: () => {
      invalidateChart(qc, familyId, memberId);
      done();
      toast.success("Submission approved and added to the profile");
    },
    onError: (err) => failed(err, "Could not approve this submission."),
    onSettled: () => { writing.current = false; },
  });
  const reject = useMutation({
    mutationFn: () => api.rejectIntakeSubmission(familyId, submission.id),
    onSuccess: () => {
      done();
      toast.success("Submission rejected");
    },
    onError: (err) => failed(err, "Could not reject this submission."),
    onSettled: () => { writing.current = false; },
  });
  const run = (m: typeof apply | typeof reject) => {
    if (writing.current) return;
    writing.current = true;
    m.mutate();
  };
  const busy = apply.isPending || reject.isPending;

  return (
    <div className="space-y-2.5 rounded-xl border bg-card p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="outline" className="font-normal">
          {SOURCE_LABELS[submission.source] ?? submission.source}
        </Badge>
        <span className="text-xs text-muted-foreground">{formatDateTime(submission.created_at)}</span>
      </div>
      <Disclosure label="View submitted details" open={open} onOpenChange={setOpen}>
        {detail.isError ? (
          <div className="flex flex-wrap items-center gap-2 py-1">
            <p role="alert" className="text-sm text-muted-foreground">{INTAKE_DETAIL_UNAVAILABLE_MESSAGE}</p>
            <Button size="sm" variant="outline" onClick={() => void detail.refetch()} disabled={detail.isFetching}>
              Try again
            </Button>
          </div>
        ) : !loaded ? (
          <p role="status" className="py-1 text-sm text-muted-foreground">{HISTORY_LOADING}</p>
        ) : chips.length === 0 && lines.length === 0 ? (
          <p className="py-1 text-xs text-muted-foreground">No answers were provided.</p>
        ) : (
          <div className="space-y-2 py-1">
            {chips.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {chips.map(([domain, n]) => (
                  <span key={domain} className="rounded-full bg-muted px-2 py-0.5 text-xs">
                    {DOMAIN_LABELS[domain] ?? domain}: {n}
                  </span>
                ))}
              </div>
            )}
            {lines.length > 0 && (
              <ul className="space-y-1 text-sm text-muted-foreground">
                {lines.map((l, i) => (
                  <li key={i}>{l}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Disclosure>
      <PrivateCreationNote />
      {reviewed && (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm text-muted-foreground">{INTAKE_ALREADY_REVIEWED_MESSAGE}</p>
          <Button size="sm" variant="outline" onClick={done}>Refresh the list</Button>
        </div>
      )}
      <div className="flex items-center gap-2">
        {/* Approve only once this row's answers were actually read; reject needs no answers. */}
        <Button size="sm" onClick={() => run(apply)} disabled={busy || !loaded}>
          <Check /> Approve
        </Button>
        <Button size="sm" variant="outline" onClick={() => run(reject)} disabled={busy}>
          <X /> Reject
        </Button>
      </div>
    </div>
  );
}

/**
 * The person-page home for health-history intake (one concept, one component). It offers
 * three surfaces, gated by role: start the guided in-app wizard (member+), send a
 * fill-in link to a relative (admin), and review link-sourced submissions before they
 * touch the chart (admin). It's hidden entirely for linked/shared-in people (their data
 * lives in their own account).
 *
 * The review list is the server's paged metadata for THIS person; a row's answers
 * are read only when its details are opened.
 */
export function IntakeCard({ familyId, member }: { familyId: string; member: Member }) {
  const { canManage } = useUnitRole();
  const qc = useQueryClient();

  const pendingKey = ["intake-submissions", familyId, member.id, "pending"];
  const read: HistoryRead<Summary> = (page) =>
    api.listIntakeSubmissions(familyId, { status: "pending", member_id: member.id }, page);
  const pending = useQuery({
    queryKey: pendingKey,
    queryFn: ({ signal }) => historyWindow(read, signal),
    enabled: canManage,
  });
  // Decrypted answers never outlive the role or family they were read under.
  useEffect(() => {
    if (!canManage) qc.removeQueries({ queryKey: ["intake-submission", familyId] });
  }, [qc, canManage, familyId]);
  useEffect(() => () => { qc.removeQueries({ queryKey: ["intake-submission", familyId] }); }, [qc, familyId]);

  const unavailable = pending.error instanceof ApiError && pending.error.status === 404;
  const history = unavailable ? undefined : pending.data;
  const items = history?.items ?? [];

  return (
    <SectionCard label="Health-history intake">
      <p className="mb-3 text-sm text-muted-foreground">
        Capture {member.display_name}'s history in one guided questionnaire — conditions,
        medications, allergies, family history and more — or send a secure link to a relative to
        fill it in for you.
      </p>
      <div className="flex flex-wrap gap-2">
        <WriteGate>
          <IntakeDialog
            familyId={familyId}
            member={member}
            trigger={
              <Button variant="outline" size="sm">
                <ClipboardList /> Start intake
              </Button>
            }
          />
        </WriteGate>
        {canManage && (
          <IntakeLinkDialog
            familyId={familyId}
            member={member}
            trigger={
              <Button variant="outline" size="sm">
                <Send /> Send questionnaire
              </Button>
            }
          />
        )}
      </div>

      {canManage && history && (items.length > 0 || !history.complete) && (
        <div className="mt-4 space-y-2">
          {history.complete ? (
            <p className="text-sm font-medium">Pending review · {items.length}</p>
          ) : (
            <div>
              <p className="text-sm font-medium">Pending review</p>
              <p className="text-xs text-muted-foreground">{loadedCountLabel(items.length)}</p>
            </div>
          )}
          {items.map((sub) => (
            <ReviewRow key={sub.id} familyId={familyId} memberId={member.id} submission={sub} />
          ))}
          <HistoryContinuation queryKey={pendingKey} history={history} read={read} />
        </div>
      )}
    </SectionCard>
  );
}
