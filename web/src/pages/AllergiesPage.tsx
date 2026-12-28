import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { PollReadError } from "@/components/PollReadError";
import { PageHeader } from "@/components/PageHeader";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { WriteGate } from "@/components/WriteGate";
import { EmptyState, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, IconTile, ListRow, SectionCard, StatusPill } from "@/components/ui/section";
import {
  ALLERGY_SEVERITY,
  allergenIcon,
  allergyPatternLabel,
  allergySeverityRank,
  allergyTone,
  isAllergyEmergency,
  isAllergyRecord,
} from "@/lib/allergies";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { usePrivateOmitted } from "@/lib/privateOmitted";
import { readState, sectionReadError } from "@/lib/readState";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { recordDateRangeLabel } from "@/lib/records";
import type { MedicalRecord } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";


// Severity → tinted status pill. Severe/life-threatening read clay (alert), moderate ochre,
// mild a quiet muted — the design's editorial accent set.
const SEV_PILL: Record<string, string> = {
  mild: "bg-muted text-muted-foreground",
  moderate: "bg-ochre-tint text-ochre",
  severe: "bg-clay-tint text-clay",
  "life-threatening": "bg-clay-tint text-clay",
};


/**
 * Allergies & intolerances — a focused view over allergy/intolerance records, with
 * life-threatening ones surfaced in an emergency banner up top. Add/edit reuses the
 * canonical record dialogs so it never diverges from the rest of the record system.
 */
export function AllergiesPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [detail, setDetail] = useState<MedicalRecord | null>(null);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled: !!familyId,
  });

  // The person comes from the global header switcher — no per-page selector.
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember: memberId } = useMemberRoute({ basePath: "/allergies", selfId });

  const privateLeftOut = usePrivateOmitted(["records"], null, activeUnit?.id);

  if (!activeUnit) return <LoadingScreen />;

  const person = members.data?.find((m) => m.id === memberId) ?? members.data?.[0];

  // Queries do not retry, so a REJECTED read is not loading: `records.data ?? []` turned a failed
  // read into "No known allergies or intolerances recorded" — a false clinical negative.
  // The negative copy below is only ever rendered from a read that landed.
  const allergies = readState(records, (rows) => rows.filter(isAllergyRecord));
  // `memberId` is "" only while the people read has not answered (this page has no "everyone"
  // view). Falling back to every record then listed the WHOLE family's allergies, unnamed, under
  // the header's person — so until the person is known, nobody's allergies are shown.
  const people = readState(members);
  const personUnknown = !memberId && people.state !== "known";
  const shown =
    allergies.state === "known" ? allergies.value.filter((r) => r.member_id === memberId) : [];
  // Active = ongoing (no end date); sort emergencies first, then by descending severity.
  const active = shown.filter((r) => !r.ended_on);
  const resolved = shown.filter((r) => r.ended_on);
  active.sort((a, b) => allergySeverityRank(b) - allergySeverityRank(a));
  const emergencies = active.filter((r) => isAllergyEmergency(r.details?.severity));

  return (
    <div className="">
      <PageHeader
        title="Allergies & intolerances"
        actions={
          person && (
            <WriteGate>
              <AddRecordDialog
                familyId={activeUnit.id}
                member={person}
                defaultType="allergy"
                allowedTypes={["allergy", "intolerance"]}
                primary
              />
            </WriteGate>
          )
        }
      />


      {personUnknown && people.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("the people in this household")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      ) : personUnknown || allergies.state === "pending" ? (
        <PageSkeleton kind="list" rows={4} />
      ) : allergies.state === "unavailable" ? (
        <PollReadError
          message={sectionReadError("this person's allergies")}
          onRetry={() => void records.refetch()}
          checking={false}
        />
      ) : (
        <div className="space-y-4">
          {emergencies.length > 0 && (
            <SectionCard className="border-destructive/40 bg-destructive/10">
              <div className="mb-3 flex items-center gap-2.5">
                <span className="grid size-8 place-items-center rounded-[9px] bg-destructive text-destructive-foreground [&_svg]:size-[18px]">
                  <ShieldAlert />
                </span>
                <p className="text-[13px] font-bold uppercase tracking-[0.02em] text-destructive">
                  Emergency — severe
                </p>
              </div>
              <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))]">
                {emergencies.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => setDetail(r)}
                    className="flex items-center gap-3 rounded-xl bg-card px-3.5 py-3 text-left transition-colors hover:opacity-90"
                  >
                    <span className="size-2 shrink-0 rounded-full bg-destructive" />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-semibold">{r.title}</p>
                      {r.details?.reaction && (
                        <p className="truncate text-[11px] font-medium text-muted-foreground">
                          {r.details.reaction}
                        </p>
                      )}
                    </div>
                    <span className="shrink-0 rounded-full bg-destructive px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-destructive-foreground">
                      {ALLERGY_SEVERITY[r.details?.severity ?? ""]?.shortLabel}
                    </span>
                  </button>
                ))}
              </div>
            </SectionCard>
          )}

          {active.length === 0 && resolved.length === 0 ? (
            /* "None recorded" is reassuring clinical information, not a missing feature — so
               this is the quiet EmptyState, never a blurred fake-data upsell. */
            <EmptyState
              icon={<ShieldCheck />}
              title={privateLeftOut ? "No allergies or intolerances shown" : "No known allergies or intolerances recorded"}
              description={privateLeftOut
                ? "Private entries are left out, so there may be one that isn't on this page."
                : "That's worth knowing in itself — clinicians ask for it at every visit. If one is ever diagnosed, add it here so it's on hand."}
              action={
                person ? (
                  <WriteGate>
                    <AddRecordDialog
                      familyId={activeUnit.id}
                      member={person}
                      defaultType="allergy"
                      allowedTypes={["allergy", "intolerance"]}
                    />
                  </WriteGate>
                ) : undefined
              }
            />
          ) : (
            <>
              {active.length > 0 && (
                <SectionCard label="Active">
                  <DividedList>
                    {active.map((r) => (
                      <AllergyRow
                        key={r.id}
                        r={r}
                        onOpen={() => setDetail(r)}
                      />
                    ))}
                  </DividedList>
                </SectionCard>
              )}
              {resolved.length > 0 && (
                <SectionCard label="Resolved · past" bodyClassName="opacity-70">
                  <DividedList>
                    {resolved.map((r) => (
                      <AllergyRow
                        key={r.id}
                        r={r}
                        onOpen={() => setDetail(r)}
                      />
                    ))}
                  </DividedList>
                </SectionCard>
              )}
            </>
          )}

          <p className="text-xs text-muted-foreground">
            Manage any of these from a person's page too — see{" "}
            <Link to="/people" className="text-primary underline">
              People
            </Link>
            .
          </p>
        </div>
      )}

      <RecordDetailDialog
        record={detail}
        onOpenChange={(o) => !o && setDetail(null)}
        familyId={activeUnit.id}
      />
    </div>
  );
}

function AllergyRow({ r, onOpen }: { r: MedicalRecord; onOpen: () => void }) {
  useFormatPreferences();
  const sev = r.details?.severity;
  const label = sev ? ALLERGY_SEVERITY[sev]?.shortLabel : null;
  const Icon = allergenIcon(r);
  return (
    <ListRow
      onClick={onOpen}
      leading={
        <IconTile tone={allergyTone(r)} size={38}>
          <Icon />
        </IconTile>
      }
      title={r.title}
      subtitle={[
        r.record_type === "allergy" ? "Allergy" : "Intolerance",
        r.details?.pattern ? allergyPatternLabel(r.details.pattern) : null,
        r.details?.reaction || null,
        recordDateRangeLabel(r),
      ]
        .filter(Boolean)
        .join(" · ")}
      trailing={
        label ? (
          <StatusPill className={sev ? SEV_PILL[sev] : "bg-muted text-muted-foreground"}>
            {label}
          </StatusPill>
        ) : undefined
      }
    />
  );
}
