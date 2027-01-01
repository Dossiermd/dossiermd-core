import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Heart, Plus, Stethoscope } from "lucide-react";
import { forwardRef, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { AllergiesCard } from "@/components/AllergiesCard";
import { PollReadError } from "@/components/PollReadError";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { PersonTimeline } from "@/components/PersonTimeline";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, IconTile, ListRow, SectionCard } from "@/components/ui/section";
import { personRecordsQuery, recordRows } from "@/lib/allRecords";
import { api } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import { hubPageName, hubPath } from "@/lib/hubEditor";
import { useMemberRoute } from "@/lib/memberRoute";
import { useShouldShowSetup } from "@/lib/onboarding";
import { PRIVATE_NONE_SHOWN, usePrivateOmitted } from "@/lib/privateOmitted";
import { readState, sectionReadError, type ReadState } from "@/lib/readState";
import { codedTermLabel, recordDateGroup, recordDateLabel, recordDateRangeLabel, recordStatus } from "@/lib/records";
import type { MedicalRecord, Member } from "@/lib/types";
import { useMemberHubs } from "@/lib/useHubs";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/** The "when" descriptor for a problem-list row: an open condition reads "Since <start>",
 *  a closed one the canonical range; a year stays a year and an undated one says so. */
function conditionWhen(record: MedicalRecord): string {
  if (record.ended_on) return recordDateRangeLabel(record);
  const start = recordDateLabel(record);
  return recordDateGroup(record).kind === "unknown" ? start : `Since ${start}`;
}

/**
 * This person's conditions, always above the timeline: the stream below is everything dated, so
 * routine appointments would otherwise push the diagnoses off the page. Ongoing ones are all
 * shown, newest first; resolved ones open on request. Every one is also on the timeline.
 * TWIN: Android `medicalHistorySections` and iOS `MedicalHistoryScreen.swift`.
 */
function ConditionsSummary({
  familyId,
  member,
  records,
  onRetry,
}: {
  familyId: string;
  member: Member;
  records: ReadState<MedicalRecord[]>;
  onRetry: () => void;
}) {
  useFormatPreferences();
  const flag = useFeatureFlags();
  const hubsOn = flag("condition_hubs");
  const hubs = useMemberHubs(familyId, hubsOn ? member.id : "");
  const privateLeftOut = usePrivateOmitted(["records"], member.id, familyId);
  const [showResolved, setShowResolved] = useState(false);
  const [detail, setDetail] = useState<MedicalRecord | null>(null);

  const rows = records.state === "known" ? records.value : null;
  const conditions = useMemo(
    () =>
      (rows ?? [])
        .filter((r) => r.record_type === "condition")
        .sort((a, b) => (b.occurred_on ?? "").localeCompare(a.occurred_on ?? "")),
    [rows],
  );

  // A read that FAILED is not "no diagnoses": returning null there dropped the problem list off
  // the page without a word. It keeps its place and says what it could not read.
  if (records.state === "unavailable")
    return (
      <section aria-label="Conditions" className="mb-4">
        <SectionCard>
          <h2 className="mb-3 font-serif text-lg font-semibold tracking-tight text-foreground">
            Conditions
          </h2>
          <PollReadError
            message={sectionReadError("this person's conditions")}
            onRetry={onRetry}
            checking={false}
          />
        </SectionCard>
      </section>
    );

  // The timeline below says "Checking" while the shared records read is still pending.
  if (!rows) return null;

  const day = today();
  const isResolved = (r: MedicalRecord) => recordStatus(r, day) === "Resolved";
  const ongoing = conditions.filter((r) => !isResolved(r));
  const resolved = conditions.filter(isResolved);

  return (
    <section aria-label="Conditions" className="mb-4">
      <SectionCard>
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="font-serif text-lg font-semibold tracking-tight text-foreground">Conditions</h2>
          <WriteGate>
            <AddRecordDialog familyId={familyId} member={member} allowedTypes={["condition"]} trigger={<AddButton name="Add a condition" />} />
          </WriteGate>
        </div>
        {ongoing.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {privateLeftOut ? PRIVATE_NONE_SHOWN : resolved.length ? "None current." : "None recorded."}
          </p>
        )}
        <DividedList>
          {(showResolved ? [...ongoing, ...resolved] : ongoing).map((r) => {
            const coded = codedTermLabel(r.code_system, r.code, r.code_display);
            const hub = hubsOn ? hubs.data?.find((h) => h.record_id === r.id && !h.hidden) : undefined;
            return (
              <div key={r.id}>
                <ListRow
                  onClick={() => setDetail(r)}
                  leading={<IconTile tone="clay"><Heart /></IconTile>}
                  title={r.title}
                  subtitle={[conditionWhen(r), coded].filter(Boolean).join(" · ") || undefined}
                  trailing={
                    <div className="flex shrink-0 flex-col items-end gap-1">
                      {isResolved(r) ? <Badge variant="secondary">Resolved</Badge> : <Badge variant="warning">Ongoing</Badge>}
                      {r.is_hereditary && <Badge variant="outline">Hereditary</Badge>}
                    </div>
                  }
                />
                {hub && (
                  <Link
                    to={hubPath(hub.id)}
                    className="flex items-center justify-between border-t py-2.5 text-sm font-semibold text-primary hover:underline"
                  >
                    Open {hubPageName(hub.title, r.title)}
                    <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
                  </Link>
                )}
              </div>
            );
          })}
        </DividedList>
        {resolved.length > 0 && (
          <button
            type="button"
            onClick={() => setShowResolved((v) => !v)}
            aria-expanded={showResolved}
            className="mt-3 text-[12px] font-semibold text-primary hover:underline"
          >
            {showResolved ? "Hide resolved" : `${resolved.length} resolved`}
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

/** "+ Add" on a card; `name` says what it adds to a screen reader. Spreads the dialog trigger's props. */
const AddButton = forwardRef<HTMLButtonElement, { name: string }>(({ name, ...props }, ref) => (
  <Button ref={ref} variant="ghost" size="sm" aria-label={name} {...props}>
    <Plus /> Add
  </Button>
));
AddButton.displayName = "AddButton";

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

  // This person's records drive three things: the Conditions card,
  // the first-run setup, and (a web↔Android parity fix) the header add-button this page
  // previously lacked. Deliberately the SAME query `PersonTimeline` uses, so
  // the summary and the timeline below share one request rather than issuing two.
  const records = useFeatureQuery([], {
    ...personRecordsQuery(familyId!, activeMember), select: recordRows,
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
          member && <WriteGate><AddRecordDialog familyId={activeUnit.id} member={member} primary /></WriteGate>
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
        <>
          {!histFirstRun && (
            <ConditionsSummary
              familyId={activeUnit.id}
              member={member}
              records={recordsRead}
              onRetry={() => void records.refetch()}
            />
          )}
          {/* Also on the first run: a person with no diagnosis can still have an allergy. */}
          <section aria-label="Allergies" className="mb-4">
            <AllergiesCard
              familyId={activeUnit.id}
              member={member}
              add={
                <WriteGate>
                  <AddRecordDialog
                    familyId={activeUnit.id}
                    member={member}
                    defaultType="allergy"
                    allowedTypes={["allergy", "intolerance"]}
                    trigger={<AddButton name="Add an allergy" />}
                  />
                </WriteGate>
              }
            />
          </section>
          {!histFirstRun && (
            <section aria-label="Timeline">
              <h2 className="mb-2 px-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">Timeline</h2>
              <PersonTimeline
                familyId={activeUnit.id}
                memberId={activeMember}
                memberName={member.display_name}
              />
            </section>
          )}
        </>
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
