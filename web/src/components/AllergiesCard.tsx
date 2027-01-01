import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { AlertTriangle } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { PollReadError } from "@/components/PollReadError";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { IconTile } from "@/components/ui/section";
import {
  ALLERGY_SEVERITY,
  allergenIcon,
  allergySeverityRank,
  allergyTone,
  isAllergyEmergency,
  isAllergyRecord,
} from "@/lib/allergies";
import { personRecordsQuery, recordRows } from "@/lib/allRecords";
import { PRIVATE_NONE_SHOWN, usePrivateOmitted } from "@/lib/privateOmitted";
import { readState, sectionReadError } from "@/lib/readState";
import type { Member, MedicalRecord } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Read-only summary of a person's allergies & intolerances on their profile — mirrors the
 *  Supplements / Measurements cards. Add/edit lives on the Allergies page (one home). */
export function AllergiesCard({
  familyId,
  member,
  add,
}: {
  familyId: string;
  member: Member;
  /** An add form for a page that is not one tap from the Allergies page's own. */
  add?: ReactNode;
}) {
  const [detail, setDetail] = useState<MedicalRecord | null>(null);
  // Scope to this person's records (not the whole family's) — allergies/intolerances are two
  // record types, so we can't push a single record_type filter, but member_id already bounds it.
  const records = useFeatureQuery([], {
    ...personRecordsQuery(familyId, member.id), select: recordRows,
    enabled: !!familyId,
  });

  // "None recorded." about ALLERGIES is the one empty state that can get someone hurt, so it is
  // said only from a read that landed — `?? []` turned a failed or pending read into it.
  const read = readState(records, (rows) =>
    rows
      .filter((r) => r.member_id === member.id && isAllergyRecord(r))
      .sort((a, b) => allergySeverityRank(b) - allergySeverityRank(a)),
  );
  const current = read.state === "pending" || read.state === "unavailable" ? [] : read.value.filter((r) => !r.ended_on);
  const privateLeftOut = usePrivateOmitted(["records"], member.id, familyId);
  const subject = "this person's allergies";

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <AlertTriangle className="size-4 text-muted-foreground" /> Allergies &amp; intolerances
        </CardTitle>
        <div className="flex items-center gap-2">
          {add}
          <Link to={`/allergies?member=${member.id}`} className="py-2 text-sm font-medium text-primary hover:underline">
            Manage allergies
          </Link>
        </div>
      </CardHeader>
      <CardContent className="space-y-2">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void records.refetch()}
            checking={false}
          />
        ) : current.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            {privateLeftOut ? PRIVATE_NONE_SHOWN : read.value.length ? "None current." : "None recorded."}
            {!add && <WriteGate>
              {" "}
              <Link to={`/allergies?member=${member.id}`} className="text-primary hover:underline">
                Add on the Allergies page
              </Link>
              .
            </WriteGate>}
          </p>
        ) : (
          <>
            {current.map((r) => {
              const sev = r.details?.severity ? ALLERGY_SEVERITY[r.details.severity] : null;
              const Icon = allergenIcon(r);
              return (
                <button
                  type="button"
                  key={r.id}
                  onClick={() => setDetail(r)}
                  className={cn(
                    "flex w-full items-center gap-3 rounded-md border bg-card p-3 text-left transition-colors hover:border-primary/40",
                    isAllergyEmergency(r.details?.severity) && "border-destructive/40",
                  )}
                >
                  <IconTile tone={allergyTone(r)} size={36}>
                    <Icon />
                  </IconTile>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{r.title}</p>
                    <p className="text-xs text-muted-foreground">
                      {r.record_type === "allergy" ? "Allergy" : "Intolerance"}
                      {r.details?.reaction ? ` · ${r.details.reaction}` : ""}
                    </p>
                  </div>
                  {sev && (
                    <Badge variant={sev.variant} className="shrink-0 font-normal">
                      {sev.label}
                    </Badge>
                  )}
                </button>
              );
            })}
          </>
        )}
      </CardContent>
      <RecordDetailDialog
        record={detail}
        onOpenChange={(o) => !o && setDetail(null)}
        familyId={familyId}
      />
    </Card>
  );
}
