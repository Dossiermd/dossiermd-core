import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Allergies & intolerances — the records that matter in an emergency, first.
 *
 * The severity vocabulary, the ordering and the allergen icons are the app's
 * (`@/lib/allergies`), so a life-threatening allergy reads as urgently offline as online —
 * which is the whole reason this page is not flag-gated in the app's nav either.
 */
import {
  allergenIcon,
  allergyPatternLabel,
  allergySeverityRank,
  allergyTone,
  ALLERGY_SEVERITY,
  isAllergyEmergency,
  isAllergyRecord,
} from "@/lib/allergies";
import type { MedicalRecord } from "@/lib/types";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { IconTile } from "@dossiermd/shared/ui/section";
import { TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { recordDates } from "~/data/display";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

export function Allergies() {
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("records", memberId);
  const allergies = useMemo(
    () =>
      (rows as MedicalRecord[])
        .filter(isAllergyRecord)
        // Emergencies first, then by descending severity, then alphabetically — the app's
        // own ordering, so the row a paramedic needs is the row at the top.
        .sort(
          (a, b) => allergySeverityRank(b) - allergySeverityRank(a) || a.title.localeCompare(b.title),
        ),
    [rows],
  );
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";
  const emergencies = allergies.filter((r) => isAllergyEmergency(r.details?.severity));

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Allergies"
        subtitle="Allergies and intolerances recorded in this archive, most serious first."
      />
      {allergies.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<TriangleAlert />}
          loading="Loading records…"
          title="No allergies in this archive"
          description="Allergies and intolerances recorded in the app appear here with their reaction and severity."
        />
      ) : (
        <div className="space-y-6">
          {emergencies.length > 0 && (
            <Card className="border-clay/40 p-4">
              <p className="text-sm font-semibold">
                {emergencies.length} severe or life-threatening
                {emergencies.length === 1 ? " allergy" : " allergies"} recorded:{" "}
                {emergencies.map((r) => r.title).join(", ")}.
              </p>
            </Card>
          )}
          <section aria-labelledby="allergy-list">
            <h2 id="allergy-list" className="sr-only">
              Every allergy and intolerance
            </h2>
            <div className="space-y-3">
              {allergies.map((record) => (
                <AllergyCard
                  key={record.id}
                  record={record}
                  who={showMember ? name(record.member_id) : null}
                />
              ))}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

function AllergyCard({ record, who }: { record: MedicalRecord; who: string | null }) {
  useFormatPreferences();
  const Icon = allergenIcon(record);
  const severity = record.details?.severity;
  const chip = severity ? ALLERGY_SEVERITY[severity] : undefined;
  const pattern = allergyPatternLabel(record.details?.pattern);
  return (
    <Card className="flex items-start gap-3 p-4">
      <IconTile tone={allergyTone(record)}>
        <Icon aria-hidden />
      </IconTile>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="font-semibold">{record.title}</span>
          <span className="text-xs uppercase tracking-[0.1em] text-ink-3">
            {record.record_type}
          </span>
          {chip && (
            <Badge variant={chip.variant} className="shrink-0">
              {chip.label}
            </Badge>
          )}
          {who && <span className="text-xs text-muted-foreground">{who}</span>}
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          {[
            record.details?.reaction ? `Reaction: ${record.details.reaction}` : null,
            pattern && pattern !== "Not specified" ? pattern : null,
            recordDates(record),
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {record.body && <p className="mt-1 text-sm text-muted-foreground">{record.body}</p>}
      </div>
    </Card>
  );
}
