import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Stethoscope } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { PollReadError } from "@/components/PollReadError";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { PersonTimeline } from "@/components/PersonTimeline";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, Dot, ListRow, SectionCard, type Tone } from "@/components/ui/section";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { useShouldShowSetup } from "@/lib/onboarding";
import { readState, sectionReadError, type ReadState } from "@/lib/readState";
import { codedTermLabel, recordDateGroup, recordDateLabel, recordDateRangeLabel, recordStatus } from "@/lib/records";
import type { MedicalRecord } from "@/lib/types";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** Conditions shown before the pinned summary collapses behind "Show all". */
const CONDITIONS_PREVIEW = 6;

/** The "when" descriptor for a problem-list row: an open condition reads "since <start>",
 *  a closed one the canonical range; a year stays a year and an undated one says so. */
function conditionWhen(record: MedicalRecord): string {
  if (record.ended_on) return recordDateRangeLabel(record);
  const start = recordDateLabel(record);
  return recordDateGroup(record).kind === "unknown" ? start : `since ${start}`;
}

/**
 * The pinned problem list — this person's conditions & diagnoses, always at the top.
 *
 * Why it exists: the chronological stream below is (correctly) *everything* dated, which for
 * an active person means routine appointments — physio, exercise classes — outnumber diagnoses
 * many times over and push the actual medical history off the bottom of the page. A page called
 * "Medical history" has to open with what a medical history is FOR. Nothing is hidden or
 * removed by this: every condition here also appears in the timeline below, and the timeline's
 * category filter chips are untouched.
 *
 * Ordering is clinical rather than purely chronological — ACTIVE conditions first (newest
 * first), then resolved ones (newest first). In a problem list a resolved recent complaint
 * must not outrank a long-standing ongoing diagnosis.
 *
 * Rows are the shared `ListRow` primitive (one concept, one component) opening the canonical
 * `RecordDetailDialog` — the same dialog the timeline entries open.
 */
function ConditionsSummary({
  familyId,
  records,
  onRetry,
}: {
  familyId: string;
  records: ReadState<MedicalRecord[]>;
  onRetry: () => void;
}) {
  useFormatPreferences();
  const [showAll, setShowAll] = useState(false);
  const [detail, setDetail] = useState<MedicalRecord | null>(null);

  const rows = records.state === "known" ? records.value : null;
  const conditions = useMemo(() => {
    const rank = (r: MedicalRecord) => (r.ended_on ? 1 : 0); // active (0) before resolved (1)
    return (rows ?? [])
      .filter((r) => r.record_type === "condition")
      .sort(
        (a, b) =>
          rank(a) - rank(b) || (b.occurred_on ?? "").localeCompare(a.occurred_on ?? ""),
      );
  }, [rows]);

  // A read that FAILED is not "no diagnoses": returning null there dropped the problem list off
  // the page without a word. It keeps its place and says what it could not read.
  if (records.state === "unavailable")
    return (
      <section aria-label="Conditions and diagnoses" className="mb-4">
        <SectionCard>
          <h2 className="mb-3 font-serif text-lg font-semibold tracking-tight text-foreground">
            Conditions &amp; diagnoses
          </h2>
          <PollReadError
            message={sectionReadError("this person's conditions")}
            onRetry={onRetry}
            checking={false}
          />
        </SectionCard>
      </section>
    );

  // A person with no diagnoses recorded (a small history, or a brand-new one) gets no pinned
  // section at all rather than an empty card — the timeline below stands on its own (and says
  // "Checking" while the shared records read is still pending).
  if (conditions.length === 0) return null;

  const day = today();
  const activeCount = conditions.filter((r) => recordStatus(r, day) !== "Resolved").length;
  const summary = [
    activeCount ? `${activeCount} ongoing` : null,
    conditions.length - activeCount ? `${conditions.length - activeCount} resolved` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const visible = showAll ? conditions : conditions.slice(0, CONDITIONS_PREVIEW);

  return (
    <section aria-label="Conditions and diagnoses" className="mb-4">
      <SectionCard>
        <div className="mb-3">
          <h2 className="font-serif text-lg font-semibold tracking-tight text-foreground">
            Conditions &amp; diagnoses
          </h2>
          <p className="text-[12px] font-medium text-muted-foreground">{summary}</p>
        </div>
        <DividedList>
          {visible.map((r) => {
            const status = recordStatus(r, day);
            const resolved = status === "Resolved";
            const coded = codedTermLabel(r.code_system, r.code, r.code_display);
            // Hereditary stands out (clay); a resolved condition is muted, an active one sage.
            const tone: Tone = r.is_hereditary ? "clay" : resolved ? "muted" : "sage";
            return (
              <ListRow
                key={r.id}
                onClick={() => setDetail(r)}
                leading={<Dot tone={tone} />}
                title={r.title}
                subtitle={[conditionWhen(r), coded].filter(Boolean).join(" · ") || undefined}
                trailing={
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    {resolved ? (
                      <Badge className="border-transparent bg-muted text-muted-foreground">
                        {status}
                      </Badge>
                    ) : (
                      <Badge variant="success">{status}</Badge>
                    )}
                    {r.is_hereditary && <Badge variant="warning">Hereditary</Badge>}
                  </div>
                }
              />
            );
          })}
        </DividedList>
        {conditions.length > CONDITIONS_PREVIEW && (
          <button
            type="button"
            onClick={() => setShowAll((v) => !v)}
            aria-expanded={showAll}
            className="mt-3 text-[12px] font-semibold text-primary hover:underline"
          >
            {showAll ? "Show fewer" : `Show all ${conditions.length}`}
          </button>
        )}
      </SectionCard>

      <RecordDetailDialog
        familyId={familyId}
        record={detail}
        onOpenChange={(o) => !o && setDetail(null)}
      />
    </section>
  );
}

export function MedicalHistoryPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const roster = readState(members);
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/history", selfId });
  const member = members.data?.find((m) => m.id === activeMember);

  // This person's records drive three things: the pinned "Conditions & diagnoses" summary,
  // the first-run setup, and (a web↔Android parity fix) the header add-button this page
  // previously lacked. Deliberately the SAME query key + fetcher `PersonTimeline` uses, so
  // the summary and the timeline below share one request rather than issuing two.
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, activeMember],
    queryFn: ({ signal }) => api.listRecords(familyId!, { member_id: activeMember }, signal),
    enabled: !!familyId && !!activeMember,
  });
  const recEmpty = records.isSuccess && (records.data?.length ?? 0) === 0;
  const recordsRead = readState(records);
  const histFirstRun = useShouldShowSetup("records", recEmpty);

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="mx-auto max-w-[820px]">
      <PageHeader
        title="Medical history"
        actions={
          <>
            <Link className={buttonVariants({variant: "outline"})} to={`/allergies?member=${activeMember}`}>Allergies</Link>
            {member && <WriteGate><AddRecordDialog familyId={activeUnit.id} member={member} primary /></WriteGate>}
          </>
        }
      />

      {member && (
        <PageSetup
          pageKey="records"
          icon={<Stethoscope />}
          title="Add a condition or diagnosis"
          description="Record conditions, procedures, visits and more — your medical timeline builds up like the preview behind this."
          sample="list"
          empty={recEmpty}
          action={
            <AddRecordDialog
              familyId={activeUnit.id}
              member={member}
              trigger={<Button>Add a condition or diagnosis</Button>}
            />
          }
        />
      )}

      {member ? (
        !histFirstRun && (
          <>
            <ConditionsSummary
              familyId={activeUnit.id}
              records={recordsRead}
              onRetry={() => void records.refetch()}
            />
            {/* Everything dated, newest first, with the category filter chips — unchanged.
                The label makes it explicit that the summary above is a pin, not a filter:
                appointments, documents and tests are all still here. */}
            <section aria-label="Full timeline">
              <h2 className="mb-2 px-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">
                Full timeline
              </h2>
              <PersonTimeline
                familyId={activeUnit.id}
                memberId={activeMember}
                memberName={member.display_name}
              />
            </section>
          </>
        )
      ) : roster.state === "unavailable" ? (
        // Queries do not retry, so a rejected roster is not loading either: the skeleton here
        // stood forever over it. Say so, and offer the way out.
        <PollReadError
          message={sectionReadError("this medical history")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      ) : (
        <PageSkeleton kind="list" rows={5} />
      )}
    </div>
  );
}
