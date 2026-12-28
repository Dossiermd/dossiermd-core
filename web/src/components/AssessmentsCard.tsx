import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { ClipboardList } from "lucide-react";
import { Fragment, useMemo } from "react";
import { Link } from "react-router-dom";
import { AssessmentFlagCallout } from "@/components/AssessmentRisk";
import { PollReadError } from "@/components/PollReadError";
import { TakeAssessmentDialog } from "@/components/TakeAssessmentDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { api } from "@/lib/api";
import { assessmentFlags, severeAdvice, severityBadgeClass } from "@/lib/questionnaires";
import { readState, sectionReadError } from "@/lib/readState";
import type { Assessment, Member, QuestionnaireDef } from "@/lib/types";
import { cn, formatDate } from "@/lib/utils";

/**
 * Compact summary of a person's standardized assessments (PHQ-9, GAD-7, …). Shows the
 * latest result per instrument; the full list + trend live on the Assessments page.
 */
export function AssessmentsCard({ familyId, member, canTake = true }: {
  familyId: string;
  member: Member;
  /** False while the feature's setting is unread: results show, new takes wait. */
  canTake?: boolean;
}) {
  useFormatPreferences();
  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId),
    enabled: !!familyId,
    staleTime: Infinity,
  });
  const catalogRead = readState(catalog);
  const assessments = useQuery({
    queryKey: ["assessments", familyId, member.id],
    queryFn: () => api.listAssessments(familyId, { member_id: member.id }),
    enabled: !!familyId && !!member.id,
  });

  const defFor = useMemo(() => {
    const map = new Map<string, QuestionnaireDef>();
    for (const d of catalog.data?.questionnaires ?? []) map.set(d.key, d);
    return (key: string) => map.get(key);
  }, [catalog.data]);

  // Latest result per instrument (rows arrive newest-first from the API). "No assessments yet."
  // only from a read that landed — `?? []` said it over a failed PHQ-9/GAD-7 read too.
  const read = readState(assessments, (rows) => {
    const seen = new Map<string, Assessment>();
    for (const a of rows) if (!seen.has(a.questionnaire_key)) seen.set(a.questionnaire_key, a);
    return [...seen.values()];
  });
  const subject = "this person's assessments";

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex min-w-0 items-center gap-2">
          <ClipboardList className="size-4 shrink-0 text-muted-foreground" /> Assessments
        </CardTitle>
        {canTake && <WriteGate>
          <TakeAssessmentDialog
            familyId={familyId}
            memberId={member.id}
            memberName={member.display_name}
            trigger={
              <Button variant="outline" size="sm" className="shrink-0">
                <ClipboardList /> Take
              </Button>
            }
          />
        </WriteGate>}
      </CardHeader>
      <CardContent className="space-y-2">
        {catalogRead.state === "known" && catalog.isError && (
          <PollReadError
            message={sectionReadError("questionnaires")}
            onRetry={() => void catalog.refetch()}
            checking={catalog.isFetching}
          />
        )}
        {read.state === "known" && assessments.isError && (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void assessments.refetch()}
            checking={assessments.isFetching}
          />
        )}
        {catalogRead.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError("questionnaires")}
            onRetry={() => void catalog.refetch()}
            checking={catalog.isFetching}
          />
        ) : catalogRead.state === "pending" || read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            Checking {catalogRead.state === "pending" ? "questionnaires" : subject}…
          </p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void assessments.refetch()}
            checking={false}
          />
        ) : read.value.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No assessments yet.
            {canTake && <WriteGate>
              {" "}
              Use “Take questionnaire” to record a PHQ-9, GAD-7, fall-risk check, and more.
            </WriteGate>}
          </p>
        ) : (
          <>
            {read.value.map((a) => (
              <Fragment key={a.id}>
                <div className="flex items-center justify-between gap-3 rounded-md border bg-card px-3 py-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">{defFor(a.questionnaire_key)?.short_name ?? a.questionnaire_key}</p>
                    <p className="truncate text-xs text-muted-foreground">
                      {formatDate(a.taken_on)} · {a.score}/{a.max_score}
                    </p>
                  </div>
                  {a.interpretation && (
                    <span
                      className={cn(
                        "shrink-0 rounded-full border px-2 py-0.5 text-xs font-medium",
                        severityBadgeClass(a.severity),
                      )}
                    >
                      {a.interpretation}
                    </span>
                  )}
                </div>
                <AssessmentFlagCallout
                  flags={assessmentFlags(a)}
                  bandSeverity={a.band_severity}
                  category={defFor(a.questionnaire_key)?.category}
                  advice={severeAdvice(defFor(a.questionnaire_key), a.score)}
                  resources={catalog.data?.crisis_resources}
                />
              </Fragment>
            ))}
            <Link
              to={`/assessments?member=${member.id}`}
              className="block pt-1 text-center text-sm text-primary hover:underline"
            >
              View all assessments
            </Link>
            <MedicalDisclaimer>
              Screening scores are a starting point for a conversation with a healthcare
              professional, not a diagnosis.
            </MedicalDisclaimer>
          </>
        )}
      </CardContent>
    </Card>
  );
}
