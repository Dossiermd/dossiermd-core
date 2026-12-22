import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Genetics — variants, their classification and what they were tested for.
 *
 * The classification vocabulary and its colour are the app's (`@/lib/genetics`:
 * `classificationTone`), which matches on a lowercased prefix so a free-text classification
 * still colours sensibly.
 *
 * Genetics is Tier-2 by default — it never leaves the owner's device except through this
 * archive, which is their own copy. A variant marked "keep private" is shown here (it is
 * their record) and labelled, exactly as the regimen page labels a private medication.
 */
import { classificationTone } from "@/lib/genetics";
import { formatDate } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { StatusPill } from "@dossiermd/shared/ui/section";
import { Dna } from "lucide-react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

export function Genetics() {
  useFormatPreferences();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("genetic_variants", memberId);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Genetics"
        subtitle="Variants recorded in this archive, with the classification the report gave them."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Dna />}
          loading="Loading variants…"
          title="No genetic variants in this archive"
          description="Variants recorded in the app appear here with their gene, zygosity and classification."
        />
      ) : (
        <div className="space-y-3">
          {[...rows]
            .sort((a, b) => a.gene.localeCompare(b.gene))
            .map((variant) => (
              <Card key={variant.id} className="p-4">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                  <span className="font-semibold">{variant.gene}</span>
                  {variant.variant && (
                    <span className="font-mono text-sm text-muted-foreground">
                      {variant.variant}
                    </span>
                  )}
                  {variant.classification && (
                    <StatusPill className={classificationTone(variant.classification)}>
                      {variant.classification}
                    </StatusPill>
                  )}
                  {variant.exclude_from_processing && (
                    <Badge variant="outline" className="shrink-0">
                      kept private
                    </Badge>
                  )}
                  {showMember && (
                    <span className="text-xs text-muted-foreground">
                      {name(variant.member_id)}
                    </span>
                  )}
                </div>
                <p className="mt-1 text-sm text-muted-foreground">
                  {[
                    variant.zygosity,
                    variant.condition,
                    variant.lab,
                    variant.tested_on ? `tested ${formatDate(variant.tested_on)}` : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
                {variant.notes && (
                  <p className="mt-1 text-sm text-muted-foreground">{variant.notes}</p>
                )}
              </Card>
            ))}
          <p className="text-xs text-ink-3">
            A record of what a report said, not an interpretation of it — genetic findings are
            read with a clinician.
          </p>
        </div>
      )}
    </div>
  );
}
