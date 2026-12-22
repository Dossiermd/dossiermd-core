import { useFormatPreferences } from "@/lib/formatPreferences";
import { ScreeningStatusRow } from "@/components/ScreeningStatusRow";
import { DividedList, ListRow } from "@/components/ui/section";
import { describeSchedule } from "@/lib/doseSchedule";
import { episodeKindLabel } from "@/lib/episodes";
import { HubCopy } from "@/lib/hubs";
import { severityBadgeClass } from "@/lib/questionnaires";
import { NO_PAST_SCREENINGS, type screeningPlan, type ScreeningStatus } from "@/lib/screening";
import { FREQUENCY_LABELS, rowSchedule } from "@/lib/supplements";
import { cn, formatClock, formatDate, formatDateTime, today } from "@/lib/utils";

/**
 * List views for the rich condition-panel kinds (moved from the retired fixed ConditionHubPage
 * so there is ONE of each). PURE: fed the rows an in-app container fetched, or the rows the hub
 * resolver produced for a share link, a print or an archive.
 */

export type ScreeningSubject = Parameters<typeof screeningPlan>[0];

interface EpisodeLike {
  id: string;
  kind: string;
  started_at: string;
  severity?: number | null;
}
interface AssessmentLike {
  id: string;
  questionnaire_key: string;
  score: number;
  max_score?: number | null;
  taken_on: string;
  severity?: string | null;
  interpretation?: string | null;
}
interface DocumentLike {
  id: string;
  filename: string;
  display_name?: string | null;
  document_date?: string | null;
}
interface MedicationLike {
  id: string;
  name: string;
  dose?: number | null;
  dose_unit?: string | null;
  frequency: string;
  schedule?: unknown;
  started_on: string | null;
  reminder_times?: string[] | null;
}

const empty = (text: string) => <p className="py-4 text-sm text-muted-foreground">{text}</p>;

export function EpisodesListView({ episodes, kinds = [] }: { episodes: EpisodeLike[]; kinds?: string[] }) {
  useFormatPreferences();
  const shown = episodes.filter((e) => kinds.length === 0 || kinds.includes(e.kind)).slice(0, 5);
  if (shown.length === 0) return empty("No episodes in this window.");
  return (
    <DividedList>
      {shown.map((e) => (
        <ListRow
          key={e.id}
          title={episodeKindLabel(e.kind)}
          subtitle={[formatDateTime(e.started_at), e.severity != null ? `severity ${e.severity}/10` : null].filter(Boolean).join(" · ")}
        />
      ))}
    </DividedList>
  );
}

export function AssessmentsListView({ assessments, questionnaireKey }: { assessments: AssessmentLike[]; questionnaireKey?: string }) {
  useFormatPreferences();
  const shown = assessments.filter((a) => !questionnaireKey || a.questionnaire_key === questionnaireKey).slice(0, 5);
  if (shown.length === 0) return empty("Nothing taken yet.");
  return (
    <DividedList>
      {shown.map((a) => (
        <ListRow
          key={a.id}
          title={`${a.questionnaire_key.toUpperCase()} — ${a.score}${a.max_score ? `/${a.max_score}` : ""}`}
          subtitle={formatDate(a.taken_on)}
          trailing={
            a.severity ? (
              <span className={cn("rounded-full border px-2 py-0.5 text-[10px] font-semibold", severityBadgeClass(a.severity))}>
                {a.interpretation ?? a.severity}
              </span>
            ) : undefined
          }
        />
      ))}
    </DividedList>
  );
}

export function DocumentsListView({ documents, onOpen }: { documents: DocumentLike[]; onOpen?: (id: string) => void }) {
  useFormatPreferences();
  if (documents.length === 0) return empty(HubCopy.noDocuments);
  return (
    <DividedList>
      {documents.slice(0, 6).map((d) => (
        <ListRow
          key={d.id}
          title={d.display_name ?? d.filename}
          subtitle={d.document_date ? formatDate(d.document_date) : undefined}
          onClick={onOpen ? () => onOpen(d.id) : undefined}
        />
      ))}
    </DividedList>
  );
}

export function MedicationsListView({ items }: { items: MedicationLike[] }) {
  if (items.length === 0) return empty("No current medications.");
  const labels = FREQUENCY_LABELS as Record<string, string>;
  return (
    <DividedList>
      {items.map((s) => (
        <ListRow
          key={s.id}
          title={s.name}
          subtitle={[
            [s.dose, s.dose_unit].filter((v) => v != null && v !== "").join(" "),
            // The readable schedule; a row that predates schedules keeps its frequency label.
            s.schedule ? describeSchedule(rowSchedule(s, today()), formatClock) : (labels[s.frequency] ?? s.frequency),
          ]
            .filter(Boolean)
            .join(" · ")}
        />
      ))}
    </DividedList>
  );
}

export function ScreeningListView({ statuses: all, deceased }: { statuses: ScreeningStatus[]; deceased?: boolean | null }) {
  // Someone who has died has past checks only: no gaps, and nothing recommended.
  const statuses = deceased ? all.filter((p) => p.state === "past") : all;
  if (statuses.length === 0) return empty(deceased ? NO_PAST_SCREENINGS : "None of these checks apply yet.");
  return (
    <>
      <DividedList>
        {statuses.map((p) => (
          <ScreeningStatusRow key={p.def.key} p={p} />
        ))}
      </DividedList>
      {!deceased && (
        <p className="mt-2 text-xs text-muted-foreground">
          Recommended checks for this condition — your local programme may differ.
        </p>
      )}
    </>
  );
}
